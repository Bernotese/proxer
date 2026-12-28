"""The hub client: modules and images are installed from a published index (docs/hub.md).

A *source* is the URL of an ``index.json``. Its last fetched copy is cached in ``.proxer/hub/`` (outside
git); a source that was never fetched has no index, except the official one, for which the snapshot
inside Proxer (``hub_snapshot/``) stands in. Nothing here fetches an index by itself: ``Hub.refresh()``
does (the scheduler and ``POST /api/hub/refresh`` call it). Archives are downloaded when a version is
previewed or installed, verified against the index's SHA-256 and unpacked under strict rules.

App sets (docs/app-sets.md) come the same way, but every version is a folder of its own (``sets/<id>/<version>/``)
and stays as long as an app uses it: a newer one is installed next to it.

What came from a hub is recorded in ``hub.lock.yaml`` in the workspace; the state of a module, image or app set
(``hub``, ``modified``, ``own``) is derived from that entry and the current files. Every action that
changes the workspace is one commit.

For the migration of older workspaces these functions work without a ``Hub`` object and without
network: ``copy_snapshot_module``, ``snapshot_module_entry``, ``snapshot_image_entry``, ``read_lock``
and ``write_lock``.
"""
from __future__ import annotations

import difflib
import hashlib
import io
import itertools
import json
import logging
import os
import shutil
import tarfile
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urljoin

import yaml
from pydantic import ValidationError

from . import __version__, yamlcache
from .engine import appsets
from .engine.appsets import AppSetError, LoadedSet, helper_info, load_set
from .engine.modules import SEMVER_RE, Module, load_module, version_text, version_tuple
from .models import HUB_INDEX, ID_RE, INSTANCE_RE, Image
from .store import Store

log = logging.getLogger(__name__)

FORMAT = 1  # the newest index format this Proxer reads
SNAPSHOT_DIR = Path(__file__).parent / "hub_snapshot"
LOCK_FILE = "hub.lock.yaml"
BUNDLED = "bundled"  # lock source: the snapshot inside Proxer
UPLOAD = "upload"  # lock source: an archive uploaded by a person
MAX_FILE = 1024 * 1024  # one file of a module
MAX_TOTAL = 5 * 1024 * 1024  # all files of a module
MAX_ARCHIVE = 6 * 1024 * 1024  # the compressed archive
MAX_INDEX = 16 * 1024 * 1024
MAX_ENTRIES = 2000
ALLOWED_TOP = {"module.yaml", "README.md", "templates", "files"}
LOCK_KINDS = ("modules", "images", "app_sets")  # an app set is locked per version, as <id>/<version>
# Fields images did not have from the start: left out of the hash while they are unset, so an image that was installed
# before they came still counts as unchanged.
LATER_IMAGE_FIELDS = ("appliance", "web")
LOCAL_IMAGE_FIELDS = ("node", "storage", "schedule")  # belong to an installation, never to the hub
Fetch = Callable[[str, int], bytes]


class HubError(Exception):
    """A refused hub action. ``status`` is the HTTP status the API answers with, ``extra`` goes into the
    answer next to ``detail`` (``used_by``, ``requires_missing``)."""

    def __init__(self, message: str, status: int = 409, **extra: Any):
        super().__init__(message)
        self.status, self.extra = status, extra


# --- hashes ------------------------------------------------------------------------------------------
def module_files(folder: Path) -> list[Path]:
    """Every file below a module folder, in the order of its POSIX relative path; files and folders
    starting with a dot and ``__pycache__`` are left out."""
    files = [p for p in folder.rglob("*") if p.is_file() and not any(
        part.startswith(".") or part == "__pycache__" for part in p.relative_to(folder).parts)]
    return sorted(files, key=lambda p: p.relative_to(folder).as_posix())


def tree_hash(folder: Path) -> str:
    """The tree hash of a module folder (docs/hub.md, section 4): names and contents, no modes or times."""
    h = hashlib.sha256()
    for p in module_files(folder):
        h.update(f"{p.relative_to(folder).as_posix()}\0".encode())
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def definition_hash(definition: dict | Image) -> str:
    """The definition hash of an image (docs/hub.md, section 4)."""
    img = definition if isinstance(definition, Image) else Image(**definition)
    data = img.model_dump(mode="json")
    data = {k: v for k, v in data.items() if k not in LATER_IMAGE_FIELDS or v}
    text = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _local_image_hash(img: Image) -> str:
    """The hash that is compared with the lock: the installation's own fields do not count."""
    return definition_hash(img.model_copy(update=dict.fromkeys(LOCAL_IMAGE_FIELDS)))


# --- hub.lock.yaml -----------------------------------------------------------------------------------
def read_lock(workspace: Path) -> dict[str, dict[str, dict[str, str]]]:
    """``hub.lock.yaml`` of a workspace as ``{"modules": {id: {source, version, sha256}}, "images": {...},
    "app_sets": {"<id>/<version>": {...}}}``. A missing file gives empty maps; so does one that does not read
    (logged), and entries that are not a mapping with the three keys are left out."""
    out: dict[str, dict[str, dict[str, str]]] = {kind: {} for kind in LOCK_KINDS}
    path = workspace / LOCK_FILE
    if not path.exists():
        return out
    try:
        data = yamlcache.load(path.read_text()) or {}
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as e:
        log.warning("%s does not read and is ignored (%s)", LOCK_FILE, type(e).__name__)
        return out
    for kind in out:
        entries = data.get(kind) if isinstance(data, dict) else None
        for key, entry in (entries or {}).items() if isinstance(entries, dict) else []:
            if isinstance(entry, dict) and all(isinstance(entry.get(k), str) for k in ("source", "sha256")) \
                    and entry.get("version") is not None:
                out[kind][str(key)] = {"source": entry["source"], "version": version_text(entry["version"]),
                                       "sha256": entry["sha256"]}
    return out


def write_lock(workspace: Path, lock: dict[str, dict[str, dict[str, str]]]) -> None:
    """Write ``hub.lock.yaml`` (atomically, ids sorted, so the same lock gives the same file). Does not
    commit and does not drop entries: the caller decides what the lock holds."""
    data = {kind: {key: {"source": e["source"], "version": version_text(e["version"]), "sha256": e["sha256"]}
                   for key, e in sorted((lock.get(kind) or {}).items())}
            for kind in LOCK_KINDS if kind != "app_sets" or lock.get(kind)}
    path = workspace / LOCK_FILE
    tmp = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
    tmp.write_text("# Written by Proxer: what came from a hub, and in which version. Not for editing by hand.\n"
                   + yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    tmp.replace(path)


# --- index -------------------------------------------------------------------------------------------
def check_index(data: Any) -> dict:
    """A fetched or bundled index, checked and normalised (versions newest first). Entries that do not
    have the form of docs/hub.md are left out; an index that is no index at all is refused."""
    if not isinstance(data, dict) or not isinstance(data.get("format"), int) or isinstance(data["format"], bool):
        raise HubError("not a hub index (no format)", 502)
    if data["format"] > FORMAT:
        raise HubError(f"the index has format {data['format']}, this Proxer reads up to {FORMAT}: update Proxer", 502)
    out: dict[str, Any] = {"format": data["format"], "name": str(data.get("name") or ""),
                           "homepage": str(data.get("homepage") or ""), "modules": {}, "retired": {}, "images": {},
                           "sets": {}, "app_sets": {}}
    given = [(kind, mid, rec) for kind in ("modules", "retired", "app_sets")
             for mid, rec in (data[kind] if isinstance(data.get(kind), dict) else {}).items()]
    for kind, mid, rec in given:
        versions = [v for v in (rec.get("versions") if isinstance(rec, dict) else None) or [] if _version_ok(v)]
        if not isinstance(mid, str) or not (INSTANCE_RE if kind == "app_sets" else ID_RE).match(mid) or not versions:
            log.debug("hub index: entry %r is left out (not in the documented form)", str(mid)[:60])
            continue
        versions.sort(key=lambda v: version_tuple(v["version"]), reverse=True)
        out[kind][mid] = {"latest": versions[0]["version"], "versions": versions}
    images = data.get("images")
    for iid, rec in (images if isinstance(images, dict) else {}).items():
        try:
            ok = isinstance(rec, dict) and SEMVER_RE.match(str(rec.get("version"))) and isinstance(iid, str) \
                and Image(**rec["image"]).id == iid and not any(rec["image"].get(k) for k in LOCAL_IMAGE_FIELDS)
        except (ValidationError, TypeError, KeyError):
            ok = False
        if not ok:
            log.debug("hub index: image entry %r is left out (not in the documented form)", str(iid)[:60])
            continue
        out["images"][iid] = rec
    sets = data.get("sets")
    for sid, rec in (sets if isinstance(sets, dict) else {}).items():
        if isinstance(sid, str) and isinstance(rec, dict) and isinstance(rec.get("modules", []), list):
            out["sets"][sid] = {"name": str(rec.get("name") or sid), "description": str(rec.get("description") or ""),
                                "modules": [str(m) for m in rec.get("modules") or []],
                                "images": [str(i) for i in rec.get("images") or []]}
    return out


def _version_ok(v: Any) -> bool:
    return isinstance(v, dict) and isinstance(v.get("version"), str) and bool(SEMVER_RE.match(v["version"])) \
        and isinstance(v.get("archive"), str) and isinstance(v.get("sha256"), str) and len(v["sha256"]) == 64 \
        and all(isinstance(v.get(k, []), list) for k in ("requires", "modules", "images"))


def snapshot_index(snapshot: Path = SNAPSHOT_DIR) -> dict | None:
    """The index of the bundled snapshot, or None when this build carries none."""
    path = snapshot / "index.json"
    try:
        return _json_file(path, check=True)
    except (OSError, ValueError, HubError) as e:
        log.warning("the bundled hub snapshot does not read (%s)", type(e).__name__)
        return None


_json_memo: dict[str, tuple[tuple[int, int], Any]] = {}


def _json_file(path: Path, check: bool = False) -> Any:
    """A JSON file, parsed once per change of the file (the catalog is read with every module list)."""
    st = path.stat()
    key, stamp = str(path), (st.st_mtime_ns, st.st_size)
    hit = _json_memo.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    data = json.loads(path.read_text())
    if check:
        data = check_index(data)
    _json_memo[key] = (stamp, data)
    return data


def http_fetch(url: str, limit: int) -> bytes:
    """GET a public URL, at most ``limit`` bytes."""
    import httpx

    try:
        with httpx.stream("GET", url, timeout=20, follow_redirects=True) as r:
            if r.status_code != 200:
                raise HubError(f"{url}: HTTP {r.status_code}", 502)
            chunks, size = [], 0
            for chunk in r.iter_bytes():
                size += len(chunk)
                if size > limit:
                    raise HubError(f"{url}: larger than {limit} bytes", 502)
                chunks.append(chunk)
            return b"".join(chunks)
    except httpx.HTTPError as e:
        raise HubError(f"{url}: {type(e).__name__}: {str(e)[:200]}", 502) from None


# --- archives ----------------------------------------------------------------------------------------
def unpack_module(data: bytes, dest: Path, module_id: str | None = None) -> Module:
    """Unpack a module archive into ``dest/<id>/`` and load it. Refused (HubError 422, nothing usable is
    left in ``dest``): an absolute path or ``..``, anything but regular files and folders, a top folder
    other than one ``<id>/`` (``module_id`` when given), entries other than module.yaml, README.md,
    templates/ and files/, hidden files, a file above 1 MiB or more than 5 MiB in all, a module.yaml whose
    id is not ``<id>``, and a module that does not load without errors."""
    try:
        top = _extract(data, dest, module_id)
    except (tarfile.TarError, EOFError, OSError, ValueError) as e:
        raise HubError(f"not a readable module archive ({type(e).__name__})", 422) from None
    folder = dest / top
    if not (folder / "module.yaml").is_file():
        shutil.rmtree(folder, ignore_errors=True)
        raise HubError("the archive has no module.yaml", 422)
    mod = load_module(folder, "workspace")
    if mod.errors:
        shutil.rmtree(folder, ignore_errors=True)
        raise HubError(f"module {top} does not load: {'; '.join(mod.errors)[:600]}", 422)
    return mod


def unpack_app_set(data: bytes, dest: Path, set_id: str | None = None) -> LoadedSet:
    """Unpack the archive of an app set into ``dest/<id>/<version>/`` and load it. The rules are those of
    a module archive, but the top folder holds ``set.yaml`` and the files of the set side by side."""
    with tempfile.TemporaryDirectory(dir=dest, prefix=".set-") as tmp:
        try:
            top = _extract(data, Path(tmp), set_id, appsets.SET_FILE)
        except (tarfile.TarError, EOFError, OSError, ValueError) as e:
            raise HubError(f"not a readable archive of an app ({type(e).__name__})", 422) from None
        try:
            head = yaml.safe_load((Path(tmp) / top / appsets.SET_FILE).read_text())
            version = str(head.get("version"))
        except (yaml.YAMLError, OSError, UnicodeDecodeError, AttributeError) as e:
            raise HubError(f"app {top}: {appsets.SET_FILE} does not read ({type(e).__name__})", 422) from None
        if not INSTANCE_RE.match(top) or not SEMVER_RE.match(version):
            raise HubError(f"app {top[:60]!r}: not a usable id or version", 422)
        folder = dest / top / version
        folder.parent.mkdir(parents=True, exist_ok=True)
        if folder.exists():
            shutil.rmtree(folder)
        os.replace(Path(tmp) / top, folder)
    found = load_set(folder)
    if found.errors or found.spec is None:
        shutil.rmtree(folder, ignore_errors=True)
        raise HubError(f"app {top} does not load: {'; '.join(found.errors)[:600]}", 422)
    return found


def _is_app_set(data: bytes) -> bool:
    """Whether an uploaded archive holds an app set. What is wrong with it is said when it is unpacked."""
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            return any(PurePosixPath(m.name).parts[1:] == (appsets.SET_FILE,)
                       for m in itertools.islice(tar, MAX_ENTRIES))
    except (tarfile.TarError, EOFError, OSError, ValueError):
        return False


def _allowed(rel: list[str], member: tarfile.TarInfo, meta: str) -> bool:
    """Whether an entry belongs into the archive of a module or, with ``meta`` = set.yaml, of an app set."""
    if meta == appsets.SET_FILE:
        return len(rel) == 1 and member.isreg() and bool(appsets.FILE_NAME_RE.match(rel[0])) \
            and member.size <= appsets.MAX_FILE
    if rel[0] not in ALLOWED_TOP:
        return False
    if rel[0] in ("templates", "files"):
        return len(rel) > 1 or member.isdir()
    return len(rel) == 1 and member.isreg()


def _extract(data: bytes, dest: Path, module_id: str | None, meta_file: str = "module.yaml") -> str:
    if len(data) > MAX_ARCHIVE:
        raise HubError("the archive is too large", 422)
    top: str | None = module_id
    files: list[tuple[PurePosixPath, bytes, bool]] = []
    total = count = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar:
            count += 1
            if count > MAX_ENTRIES:
                raise HubError("the archive has too many entries", 422)
            name = member.name
            if name.startswith("/") or "\\" in name or "\0" in name:
                raise HubError(f"archive entry {name[:80]!r}: absolute or unusual path", 422)
            parts = [p for p in PurePosixPath(name).parts if p != "."]
            if not parts or ".." in parts:
                raise HubError(f"archive entry {name[:80]!r}: path leaves the module folder", 422)
            if not (member.isreg() or member.isdir()):
                raise HubError(f"archive entry {name[:80]!r}: only regular files and folders are allowed "
                               "(no links, no devices)", 422)
            if top is None:
                top = parts[0]
            if parts[0] != top or not ID_RE.match(top):
                raise HubError(f"the archive must hold one top folder <id>/ (found {parts[0][:60]!r}"
                               + (f", expected {top!r})" if module_id else ")"), 422)
            rel = parts[1:]
            if not rel:
                if not member.isdir():
                    raise HubError("the archive's top entry must be a folder", 422)
                continue
            if any(p.startswith(".") or p == "__pycache__" for p in rel):
                raise HubError(f"archive entry {name[:80]!r}: hidden files do not belong in a module", 422)
            if not _allowed(rel, member, meta_file):
                what = "only module.yaml, README.md, templates/ and files/ belong in a module" \
                    if meta_file == "module.yaml" else \
                    f"an app has plain files of up to {appsets.MAX_FILE // 1024} KiB next to its set.yaml"
                raise HubError(f"archive entry {name[:80]!r}: {what}", 422)
            if member.isdir():
                continue
            if member.size > MAX_FILE:
                raise HubError(f"archive entry {name[:80]!r}: larger than 1 MiB", 422)
            total += member.size
            if total > MAX_TOTAL:
                raise HubError("the module is larger than 5 MiB in all", 422)
            fh = tar.extractfile(member)
            body = fh.read(MAX_FILE + 1) if fh else b""
            if len(body) != member.size:
                raise HubError(f"archive entry {name[:80]!r}: damaged", 422)
            files.append((PurePosixPath(*rel), body, bool(member.mode & 0o111)))
    if top is None:
        raise HubError("the archive is empty", 422)
    folder = dest / top
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    try:
        for rel_path, body, executable in files:
            target = folder.joinpath(*rel_path.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
            target.chmod(0o755 if executable else 0o644)
        meta = yaml.safe_load((folder / meta_file).read_text()) if (folder / meta_file).is_file() else {}
        if isinstance(meta, dict) and meta.get("id", top) != top:
            raise HubError(f"{meta_file} has the id {str(meta.get('id'))[:60]!r}, the archive's folder is {top!r}", 422)
    except (HubError, OSError, yaml.YAMLError, UnicodeDecodeError) as e:
        shutil.rmtree(folder, ignore_errors=True)
        if isinstance(e, HubError):
            raise
        raise HubError(f"the archive does not unpack into a module ({type(e).__name__})", 422) from None
    return top


def _verified(data: bytes, entry: dict, what: str) -> bytes:
    got = hashlib.sha256(data).hexdigest()
    if got != str(entry.get("sha256", "")).lower():
        raise HubError(f"{what}: the checksum of the archive does not match the index (expected "
                       f"{str(entry.get('sha256'))[:64]}, got {got}); nothing was installed", 422)
    return data


# --- the bundled snapshot (also used by the migration of older workspaces) ----------------------------
def _snapshot_archive(module_id: str, snapshot: Path) -> tuple[dict, bytes] | None:
    index = snapshot_index(snapshot) or {"modules": {}, "retired": {}}
    rec = index["modules"].get(module_id) or index["retired"].get(module_id)
    if not rec:
        return None
    entry = rec["versions"][0]
    path = (snapshot / entry["archive"]).resolve()
    if not path.is_relative_to(snapshot.resolve()):
        raise HubError(f"module {module_id}: the snapshot's archive path leaves the snapshot", 422)
    try:
        data = path.read_bytes()
    except OSError as e:
        raise HubError(f"module {module_id}: its archive is missing in the bundled snapshot "
                       f"({type(e).__name__})", 500) from None
    return entry, _verified(data, entry, f"module {module_id} (bundled)")


def copy_snapshot_module(workspace: Path, module_id: str, *, snapshot: Path = SNAPSHOT_DIR,
                         overwrite: bool = False) -> dict[str, str]:
    """Unpack the bundled snapshot's version of a module into ``<workspace>/modules/<id>/``, unchanged
    (checksum and archive rules apply), and return its lock entry ``{source: "bundled", version, sha256}``.
    Writes nothing else: no lock file, no commit. Raises HubError when the snapshot does not have the
    module, and when the folder exists and ``overwrite`` is not set."""
    hit = _snapshot_archive(module_id, snapshot)
    if hit is None:
        raise HubError(f"module {module_id} is not in the bundled snapshot", 404)
    entry, data = hit
    target = workspace / "modules" / module_id
    if target.exists() and not overwrite:
        raise HubError(f"modules/{module_id}/ exists already")
    (workspace / "modules").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=workspace / "modules", prefix=".hub-") as tmp:
        unpack_module(data, Path(tmp), module_id)
        sha = tree_hash(Path(tmp) / module_id)
        if target.exists():
            shutil.rmtree(target)
        os.replace(Path(tmp) / module_id, target)
    return {"source": BUNDLED, "version": entry["version"], "sha256": sha}


def snapshot_module_entry(module_id: str, *, snapshot: Path = SNAPSHOT_DIR) -> dict[str, str] | None:
    """The lock entry a module of the bundled snapshot has (``source: bundled``, its version, the tree hash
    of the module as the snapshot delivers it), without touching a workspace. None when the snapshot
    does not have the module."""
    hit = _snapshot_archive(module_id, snapshot)
    if hit is None:
        return None
    entry, data = hit
    with tempfile.TemporaryDirectory(prefix="proxer-hub-") as tmp:
        unpack_module(data, Path(tmp), module_id)
        return {"source": BUNDLED, "version": entry["version"], "sha256": tree_hash(Path(tmp) / module_id)}


def snapshot_image_entry(image_id: str, *, snapshot: Path = SNAPSHOT_DIR) -> dict[str, str] | None:
    """The lock entry an image of the bundled snapshot has (``source: bundled``, its version, its
    definition hash). None when the snapshot does not have the image."""
    rec = (snapshot_index(snapshot) or {}).get("images", {}).get(image_id)
    if not rec:
        return None
    return {"source": BUNDLED, "version": rec["version"], "sha256": definition_hash(rec["image"])}


# --- who uses a module -------------------------------------------------------------------------------
def module_users(store: Store, module_id: str) -> list[str]:
    """Everything in the workspace that names the module: ``vm:<name>``, ``host:<name>``, ``baseline``,
    ``job:<id>``, ``image:<id>`` (its ``vm_defaults``), ``app:<id>`` (its set)."""
    users = [f"vm:{vm.name}" for vm in store.list_vms() if any(s.id == module_id for s in vm.modules)]
    users += [f"host:{h.name}" for h in store.list_hosts() if any(s.id == module_id for s in h.modules)]
    if any(s.id == module_id for s in store.load_baseline().modules):
        users.append("baseline")
    users += [f"job:{jd.id}" for jd in store.list_jobdefs()
              if any(s.id == module_id for st in jd.stages for step in st.steps for s in step.modules or [])]
    users += [f"image:{img.id}" for img in store.list_images() if module_id in img.vm_defaults.modules]
    for app in store.list_apps():
        found = store.get_set(app.set, app.version)
        try:
            derived = store.app_modules(app)
            used = {p.module.id for p in [*derived.own, *derived.shared, *store.app_leftovers(app, derived)]}
        except AppSetError:
            used = {m.id for m in found.spec.modules} if found and found.spec else set()
        if module_id in used:
            users.append(f"app:{app.id}")
    return users


def needed_by(store: Store, module_id: str) -> list[str]:
    """A warning per module of the workspace that has ``module_id`` in its `requires`."""
    return [f"the module '{m.id}' needs '{module_id}': a machine with '{m.id}' lacks what it builds on until "
            f"'{module_id}' is back" for m in store.modules().values() if module_id in m.requires and m.id != module_id]


# --- the client --------------------------------------------------------------------------------------
@dataclass
class Source:
    url: str
    index: dict | None
    ok: bool = True
    error: str = ""
    fetched_at: float | None = None
    bundled: bool = False

    @property
    def name(self) -> str:  # what the lock and the catalog call it
        return BUNDLED if self.bundled else self.url

    def public(self) -> dict:
        return {"url": self.url, "name": (self.index or {}).get("name") or "", "ok": self.ok, "error": self.error,
                "fetched_at": self.fetched_at, "bundled": self.bundled}


SEARCH_KINDS = ("modules", "images", "sets", "app_sets")


def _is_installed(kind: str, item: dict) -> bool:
    """Is this entry of the catalog in the workspace (a set of modules: all of it)."""
    return not item["missing"] if kind == "sets" else bool(item["installed"])


def _search_hit(kind: str, item: dict, usable: dict[str, bool]) -> dict:
    """One entry of the catalog as Hub.search returns it: the same keys for every kind. The texts are made text:
    an index of somebody's own hub may hold a number as a name. ``usable``: module id -> this Proxer can run it."""
    here = item.get("installed")
    if isinstance(here, list):  # an app set: its versions in the workspace, the newest first
        here = here[0] if here else None
    hit = {"id": item["id"], "kind": kind, "name": str(item.get("name") or item["id"]),
           "description": str(item.get("description") or ""), "category": str(item.get("category") or "").strip(),
           "latest": str(item.get("latest") or item.get("version") or ""), "installed": here,
           "update": item.get("update"), "compatible": bool(item.get("compatible", True)),
           "requires": list((item.get("requires") if kind == "modules" else item.get("modules")) or [])}
    if kind == "sets":  # as good as its modules: installing it stops at one this Proxer cannot run
        hit |= {"images": item.get("images") or [], "missing": item["missing"],
                "compatible": all(usable.get(m, False) for m in hit["requires"])}
    if item.get("helper_for"):
        hit["helper_for"] = item["helper_for"]
    return hit


class Hub:
    def __init__(self, store: Store, fetch: Fetch | None = None, snapshot: Path = SNAPSHOT_DIR,
                 version: str | None = None):
        self.store = store
        self.fetch: Fetch = fetch or http_fetch
        self.snapshot = snapshot
        self.version = version or __version__  # the Proxer version min_proxer is compared with
        self.cache_dir = store.state_dir / "hub"
        self._refreshing = threading.Lock()

    # --- sources and their cached indexes -------------------------------------------------------
    def _urls(self) -> tuple[list[str], int]:
        try:
            cfg = self.store.load_settings().hub
            return list(cfg.sources), cfg.refresh_hours
        except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
            log.debug("hub sources: proxer.yaml does not load (%s), using the official hub", type(e).__name__)
            return [HUB_INDEX], 24

    def _cache_file(self, url: str) -> Path:
        return self.cache_dir / f"index-{hashlib.sha256(url.encode()).hexdigest()[:20]}.json"

    def _cached(self, url: str) -> dict:
        try:
            data = _json_file(self._cache_file(url))
            return data if isinstance(data, dict) and data.get("url") == url else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            log.warning("the cached hub index of %s does not read (%s)", url, type(e).__name__)
            return {}

    def _write_json(self, path: Path, data: Any) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)

    def sources(self) -> list[Source]:
        out = []
        for url in self._urls()[0]:
            cached = self._cached(url)
            index, error = cached.get("index"), str(cached.get("error") or "")
            if isinstance(index, dict):
                out.append(Source(url, index, not error, error, cached.get("fetched_at")))
                continue
            snap = snapshot_index(self.snapshot) if url == HUB_INDEX else None
            if snap is not None:
                out.append(Source(url, snap, not error, error, None, bundled=True))
            else:
                out.append(Source(url, None, False, error or "not fetched yet"))
        return out

    def refresh(self) -> list[Source]:
        """Fetch every source's index now. A source that cannot be reached keeps its last cached index."""
        with self._refreshing:
            for url in self._urls()[0]:
                cached = self._cached(url)
                try:
                    index = check_index(json.loads(self.fetch(url, MAX_INDEX)))
                    cached = {"url": url, "index": index, "fetched_at": int(time.time()), "error": ""}
                    log.info("hub index fetched: %s (%d modules, %d images)", url, len(index["modules"]),
                             len(index["images"]))
                except (HubError, ValueError, OSError) as e:
                    msg = str(e) if isinstance(e, HubError) else f"not a hub index ({type(e).__name__})"
                    log.warning("hub index not fetched: %s", msg[:300])
                    cached = {"url": url, "index": cached.get("index"), "fetched_at": cached.get("fetched_at"),
                              "error": msg[:300]}
                self._write_json(self._cache_file(url), cached)
            self._write_json(self.cache_dir / "refresh.json", {"at": int(time.time())})
        return self.sources()

    def checked_at(self) -> int | None:
        try:
            return int(_json_file(self.cache_dir / "refresh.json")["at"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def refresh_if_due(self, now: float | None = None, wait: bool = False) -> bool:
        """Called on every scheduler tick: fetch the indexes when ``hub.refresh_hours`` have passed since
        the last attempt (in a thread of its own: a slow hub never holds the schedules up)."""
        hours = self._urls()[1]
        last = self.checked_at()
        if not hours or (last is not None and (now or time.time()) - last < hours * 3600) \
                or self._refreshing.locked():
            return False

        def run() -> None:
            try:
                self.refresh()
            except Exception:  # a background refresh must never take the service down
                log.exception("hub refresh failed")

        if wait:
            run()
        else:
            threading.Thread(target=run, daemon=True, name="proxer-hub-refresh").start()
        return True

    # --- looking things up ----------------------------------------------------------------------
    def compatible(self, min_proxer: Any) -> bool:
        return version_tuple(min_proxer or "0.0.0") <= version_tuple(self.version)

    def _find(self, kind: str, key: str) -> tuple[Source, dict] | None:
        """The first source that has the id wins."""
        for src in self.sources():
            rec = (src.index or {}).get(kind, {}).get(key)
            if rec:
                return src, rec
        return None

    def _all(self, kind: str) -> dict[str, tuple[Source, dict]]:
        out: dict[str, tuple[Source, dict]] = {}
        for src in self.sources():
            for key, rec in (src.index or {}).get(kind, {}).items():
                out.setdefault(key, (src, rec))
        return out

    def _best(self, rec: dict) -> dict | None:
        """The newest version this Proxer can run."""
        return next((v for v in rec["versions"] if self.compatible(v.get("min_proxer"))), None)

    def _version(self, module_id: str, version: str | None, kind: str = "modules") -> tuple[Source, dict]:
        what = f"{'app' if kind == 'app_sets' else 'module'} {module_id}"
        hit = self._find(kind, module_id)
        if hit is None:
            raise HubError(f"{what} is not in the hub", 404)
        src, rec = hit
        if version:
            entry = next((v for v in rec["versions"] if v["version"] == version), None)
            if entry is None:
                raise HubError(f"{what} has no version {version} in the hub (it has "
                               f"{', '.join(v['version'] for v in rec['versions'])})", 404)
        else:
            entry = self._best(rec) or rec["versions"][0]
        if not self.compatible(entry.get("min_proxer")):
            raise HubError(f"{what} {entry['version']} needs Proxer {entry.get('min_proxer')} or newer "
                           f"(this is {self.version})")
        return src, entry

    def _archive(self, src: Source, module_id: str, entry: dict, kind: str = "module") -> bytes:
        """The archive of a version, verified. Downloads are kept in the cache (a preview is usually
        followed by the install)."""
        what = f"{kind} {module_id} {entry['version']}"
        archive = entry["archive"]
        if src.bundled:
            path = (self.snapshot / archive).resolve()
            if not path.is_relative_to(self.snapshot.resolve()):
                raise HubError(f"{what}: the archive path leaves the snapshot", 422)
            try:
                return _verified(path.read_bytes(), entry, what)
            except OSError as e:
                raise HubError(f"{what}: its archive is missing in the bundled snapshot ({type(e).__name__})",
                               500) from None
        if "://" in archive or archive.startswith("//"):
            if not archive.startswith("https://"):
                raise HubError(f"{what}: the archive must be a path relative to the index or an https:// URL", 422)
            url = archive
        else:
            url = urljoin(src.url, archive)
        kept = self.cache_dir / "archives" / f"{str(entry['sha256']).lower()}.tar.gz"
        if kept.name[:64].isalnum() and kept.is_file():
            try:
                return _verified(kept.read_bytes(), entry, what)
            except HubError:
                kept.unlink(missing_ok=True)
        data = _verified(self.fetch(url, MAX_ARCHIVE), entry, what)
        if kept.name[:64].isalnum():
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.write_bytes(data)
        return data

    def _tmp(self) -> tempfile.TemporaryDirectory:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        return tempfile.TemporaryDirectory(dir=self.cache_dir, prefix="tmp-")

    def _stage(self, tmp: Path, src: Source, module_id: str, entry: dict) -> tuple[Module, str]:
        """Download, verify and unpack a version into ``tmp/<id>/``; the module and its tree hash."""
        mod = unpack_module(self._archive(src, module_id, entry), tmp, module_id)
        if version_text(mod.version) != entry["version"]:
            raise HubError(f"module {module_id}: the archive holds version {version_text(mod.version)}, the index "
                           f"says {entry['version']}", 422)
        return mod, tree_hash(tmp / module_id)

    # --- state ----------------------------------------------------------------------------------
    def _module_folder(self, module_id: str) -> Path:
        return self.store.modules_dir / module_id

    def _has_module(self, module_id: str) -> bool:
        return bool(ID_RE.match(module_id)) and (self._module_folder(module_id) / "module.yaml").is_file()

    def _own_version(self, module_id: str) -> str:
        try:
            data = yamlcache.load((self._module_folder(module_id) / "module.yaml").read_text()) or {}
            return version_text(data.get("version", 1))
        except (yaml.YAMLError, OSError, UnicodeDecodeError, AttributeError):
            return "0.0.0"

    def module_state(self, module_id: str, lock: dict | None = None) -> dict | None:
        """``{version, state}`` of a module in the workspace (None when it has no folder there)."""
        if not self._has_module(module_id):
            return None
        entry = (lock or read_lock(self.store.root))["modules"].get(module_id)
        if entry is None:
            return {"version": self._own_version(module_id), "state": "own"}
        same = tree_hash(self._module_folder(module_id)) == entry["sha256"]
        return {"version": entry["version"], "state": "hub" if same else "modified"}

    def _image_file(self, image_id: str) -> Path:
        return self.store.images_dir / f"{image_id}.yaml"

    def _has_image(self, image_id: str) -> bool:
        return bool(ID_RE.match(image_id)) and self._image_file(image_id).is_file()

    def image_state(self, image_id: str, lock: dict | None = None) -> dict | None:
        """``{version, state}`` of an image in the workspace (None when it has no file there). The
        installation's own fields (node, storage, schedule) do not make an image ``modified``."""
        if not self._has_image(image_id):
            return None
        entry = (lock or read_lock(self.store.root))["images"].get(image_id)
        if entry is None:
            return {"version": None, "state": "own"}
        img = self.store.get_image(image_id)
        same = img is not None and _local_image_hash(img) == entry["sha256"]
        return {"version": entry["version"], "state": "hub" if same else "modified"}

    def _module_update(self, installed: dict | None, rec: dict | None) -> str | None:
        if not installed or installed["state"] == "own" or not rec:
            return None
        best = self._best(rec)
        return best["version"] if best and version_tuple(best["version"]) > version_tuple(installed["version"]) \
            else None

    def _image_update(self, installed: dict | None, rec: dict | None) -> str | None:
        if not installed or installed["state"] == "own" or not rec or not self.compatible(rec.get("min_proxer")):
            return None
        return rec["version"] if version_tuple(rec["version"]) > version_tuple(installed["version"]) else None

    # --- reading --------------------------------------------------------------------------------
    def catalog(self) -> dict:
        lock = read_lock(self.store.root)
        sources = self.sources()
        modules, images, sets = [], [], []
        seen_m: dict[str, tuple[Source, dict]] = {}
        seen_i: dict[str, tuple[Source, dict]] = {}
        seen_s: dict[str, dict] = {}
        for src in sources:
            for key, rec in (src.index or {}).get("modules", {}).items():
                seen_m.setdefault(key, (src, rec))
            for key, rec in (src.index or {}).get("images", {}).items():
                seen_i.setdefault(key, (src, rec))
            for key, rec in (src.index or {}).get("sets", {}).items():
                seen_s.setdefault(key, rec)
        for mid, (src, rec) in sorted(seen_m.items()):
            best = self._best(rec)
            shown = best or rec["versions"][0]
            installed = self.module_state(mid, lock)
            modules.append({
                "id": mid, **helper_info(mid),
                "name": shown.get("name") or mid, "description": shown.get("description") or "",
                "category": shown.get("category") or "Other", "icon": shown.get("icon") or "",
                "homepage": shown.get("homepage") or "", "os": shown.get("os") or [],
                "requires": shown.get("requires") or [], "conflicts": shown.get("conflicts") or [],
                "latest": shown["version"], "versions": [v["version"] for v in rec["versions"]],
                "min_proxer": shown.get("min_proxer") or "", "compatible": best is not None, "source": src.name,
                "installed": installed, "update": self._module_update(installed, rec)})
        for iid, (src, rec) in sorted(seen_i.items()):
            installed = self.image_state(iid, lock)
            images.append({
                "id": iid, "name": rec.get("name") or rec["image"].get("name") or iid,
                "description": rec.get("description") or "", "os": rec.get("os") or rec["image"].get("os") or "other",
                "version": rec["version"], "min_proxer": rec.get("min_proxer") or "",
                "compatible": self.compatible(rec.get("min_proxer")), "source": src.name, "image": rec["image"],
                "installed": installed, "update": self._image_update(installed, rec)})
        for sid, rec in sorted(seen_s.items()):
            missing = [m for m in rec["modules"] if not self._has_module(m)] \
                + [i for i in rec["images"] if not self._has_image(i)]
            sets.append({"id": sid, **rec, "missing": missing})
        return {"sources": [s.public() for s in sources], "modules": modules, "images": images, "sets": sets,
                "app_sets": self._app_sets(lock),
                "updates": sum(1 for x in [*modules, *images] if x["update"])}

    def search(self, q: str = "", kind: str | None = None, category: str | None = None,
               installed: bool | None = None, limit: int = 25, offset: int = 0) -> dict:
        """The catalog in a short form, narrowed down: for a caller that cannot take all of it at once.

        ``q``: words that must all be in the id, name, description or category, whatever their case. ``kind``: one
        of SEARCH_KINDS. ``installed``: only what is in the workspace, or only what is not. The best ``limit`` hits
        from ``offset`` on; ``total``, ``kinds`` and ``categories`` count every match (``categories`` before the
        category filter, so the others stay in view)."""
        cat = self.catalog()
        words = q.lower().split()
        usable = {m["id"]: bool(m["compatible"]) for m in cat["modules"]}
        found = []
        for k in SEARCH_KINDS if kind is None else (kind,):
            for item in cat[k]:
                hit = _search_hit(k, item, usable)
                text = " ".join((hit["id"], hit["name"], hit["description"], hit["category"])).lower()
                if not all(w in text for w in words) or (installed is not None and installed != _is_installed(k, item)):
                    continue
                title = f"{hit['id']} {hit['name']}".lower()
                rank = 0 if words and hit["id"] == " ".join(words) else 1 if all(w in title for w in words) else 2
                found.append((rank, SEARCH_KINDS.index(k), hit["id"], hit))
        categories = Counter(h["category"] for *_, h in found if h["category"])
        if wanted := (category or "").strip().lower():
            found = [f for f in found if f[3]["category"].lower() == wanted]
        found.sort(key=lambda f: f[:3])
        return {"total": len(found), "offset": offset, "hits": [h for *_, h in found[offset:offset + limit]],
                "kinds": dict(Counter(h["kind"] for *_, h in found)),
                "categories": [{"category": c, "count": n} for c, n in sorted(categories.items())]}

    def updates(self) -> dict:
        cat = self.catalog()
        return {"checked_at": self.checked_at(),
                "modules": [{"id": m["id"], "name": m["name"], "installed": m["installed"]["version"],
                             "latest": m["update"], "state": m["installed"]["state"]}
                            for m in cat["modules"] if m["update"]],
                "images": [{"id": i["id"], "name": i["name"], "installed": i["installed"]["version"],
                            "latest": i["update"], "state": i["installed"]["state"]}
                           for i in cat["images"] if i["update"]],
                "app_sets": [{"id": s["id"], "name": s["name"], "installed": s["installed"][0]["version"],
                              "latest": s["update"], "state": s["installed"][0]["state"]}
                             for s in cat["app_sets"] if s["update"]]}

    def modules_info(self) -> dict[str, dict]:
        """The ``hub`` field of every module in the workspace: ``{state, version, source, update}``."""
        lock = read_lock(self.store.root)
        known = self._all("modules")
        out = {}
        for d in sorted(self.store.modules_dir.iterdir()) if self.store.modules_dir.is_dir() else []:
            st = self.module_state(d.name, lock)
            if st is None:
                continue
            entry = lock["modules"].get(d.name)
            rec = known.get(d.name, (None, None))[1]
            out[d.name] = {"state": st["state"], "version": entry["version"] if entry else None,
                           "source": entry["source"] if entry else None,
                           "update": self._module_update(st, rec)}
        return out

    def images_info(self) -> dict[str, dict]:
        """The ``hub`` field of every image in the workspace, like modules_info(). The state comes from the
        lock, not from the index: an image stays a hub image when its id is gone from the hub."""
        lock = read_lock(self.store.root)
        known = self._all("images")
        out = {}
        for p in sorted(self.store.images_dir.glob("*.yaml")):
            st = self.image_state(p.stem, lock)
            if st is None:
                continue
            entry = lock["images"].get(p.stem)
            out[p.stem] = {"state": st["state"], "version": entry["version"] if entry else None,
                           "source": entry["source"] if entry else None,
                           "update": self._image_update(st, known.get(p.stem, (None, None))[1])}
        return out

    def image_catalog(self) -> list[dict]:
        """``GET /api/images/catalog``: the hub's images as full image definitions."""
        return [{**Image(**i["image"]).model_dump(), "version": i["version"], "source": i["source"],
                 "added": i["installed"] is not None} for i in self.catalog()["images"]]

    def preview(self, module_id: str, version: str | None = None) -> dict:
        src, entry = self._version(module_id, version)
        loaded = self.store.modules()
        with self._tmp() as tmp:
            mod, _ = self._stage(Path(tmp), src, module_id, entry)
            new = Path(tmp) / module_id
            files = _compare(self._module_folder(module_id) if self._has_module(module_id) else None, new)
            commands = [str(body[k]) for raw in [*mod.steps, *mod.handlers.values(), *mod.remove]
                        if isinstance(raw, dict) and isinstance(body := raw.get("command"), dict)
                        for k in ("cmd", "unless", "onlyif") if body.get(k)]
            commands += [str(c["command"]) for c in mod.checks if isinstance(c, dict) and c.get("command")]
            public = mod.public(explain=True)
            public["path"] = ""
        return {"id": module_id, "version": entry["version"], "source": src.name, "module": public,
                "commands": commands, "files": files,
                "requires_missing": [r for r in entry.get("requires") or [] if r not in loaded],
                "installed": self.module_state(module_id)}

    def image_preview(self, image_id: str) -> dict:
        hit = self._find("images", image_id)
        if hit is None:
            raise HubError(f"image {image_id} is not in the hub", 404)
        _, rec = hit
        installed = self.image_state(image_id)
        diff = ""
        if installed:
            cur = self.store.get_image(image_id)
            new = self._merged_image(rec, cur)
            old_text = self._image_file(image_id).read_text()
            diff = _diff(old_text.encode(), self.store.image_text(new).encode(), f"images/{image_id}.yaml")
        return {"id": image_id, "version": rec["version"], "image": rec["image"], "installed": installed,
                "update": self._image_update(installed, rec), "diff": diff}

    @staticmethod
    def _merged_image(rec: dict, current: Image | None) -> Image:
        """The hub's definition, with the installation's own fields of the image that is there."""
        img = Image(**rec["image"])
        if current is not None:
            img = img.model_copy(update={k: getattr(current, k) for k in LOCAL_IMAGE_FIELDS})
        return img

    # --- app sets -------------------------------------------------------------------------------
    def _set_folder(self, set_id: str, version: str) -> Path:
        return self.store.sets_dir / set_id / version

    def app_set_state(self, set_id: str, version: str, lock: dict | None = None) -> dict | None:
        """``{version, state}`` of one version in the workspace (None when it is not there)."""
        if self.store.get_set(set_id, version) is None:
            return None
        entry = (lock or read_lock(self.store.root))["app_sets"].get(f"{set_id}/{version}")
        same = entry is not None and tree_hash(self._set_folder(set_id, version)) == entry["sha256"]
        return {"version": version, "state": "own" if entry is None else "hub" if same else "modified"}

    def _app_sets(self, lock: dict) -> list[dict]:
        here: dict[str, list[dict]] = {}
        for s in self.store.list_sets():  # the newest version of each first
            here.setdefault(s.id, []).append(self.app_set_state(s.id, s.version, lock))  # type: ignore[arg-type]
        out = []
        for sid, (src, rec) in sorted(self._all("app_sets").items()):
            best, installed = self._best(rec), here.get(sid, [])
            shown = best or rec["versions"][0]
            newer = best and any(i["state"] != "own" for i in installed) \
                and version_tuple(best["version"]) > version_tuple(installed[0]["version"])
            out.append({"id": sid, "name": str(shown.get("name") or sid),
                        **{k: str(shown.get(k) or "") for k in ("description", "icon", "homepage", "min_proxer")},
                        "category": str(shown.get("category") or "Other"), "modules": shown.get("modules") or [],
                        "images": shown.get("images") or [], "machine": shown.get("machine"),
                        "database": shown.get("database"), "latest": shown["version"],
                        "versions": [v["version"] for v in rec["versions"]], "compatible": best is not None,
                        "source": src.name, "installed": installed,
                        "update": best["version"] if best and newer else None})
        return out

    def _stage_set(self, tmp: Path, src: Source, set_id: str, entry: dict) -> LoadedSet:
        found = unpack_app_set(self._archive(src, set_id, entry, "app"), tmp, set_id)
        if found.version != entry["version"]:
            raise HubError(f"app {set_id}: the archive holds version {found.version}, the index says "
                           f"{entry['version']}", 422)
        return found

    def app_set_preview(self, set_id: str, version: str | None = None) -> dict:
        """A version before it is installed: its questions, modules and files, what its compose file starts
        with the default answers, and the diff against the workspace (this version, else the newest there)."""
        src, entry = self._version(set_id, version, "app_sets")
        lock, mods, offered = read_lock(self.store.root), self.store.modules(), self._all("modules")
        with self._tmp() as tmp:
            found = self._stage_set(Path(tmp), src, set_id, entry)
            assert found.spec is not None  # it loads
            there = self.store.get_set(set_id, found.version) or self.store.get_set(set_id)
            old = Path(there.path) if there else None
            files = _compare(old, Path(found.path))
            derived = appsets.example(found.spec, Path(found.path))
            optional = {m.id for m in found.spec.modules if m.when is not True}  # an answer switches them on or off
            return {"id": set_id, "version": found.version, "source": src.name,
                    "set": found.spec.model_dump(mode="json"),
                    "texts": {**appsets.set_files(Path(found.path)),
                              appsets.SET_FILE: (Path(found.path) / appsets.SET_FILE).read_text()},
                    "files": files, "compared_with": there.version if there else None,
                    "services": appsets.compose_services(derived.modules),
                    "modules": [{"id": m, "installed": m in mods, "in_hub": m in offered,
                                 "optional": m in optional} for m in dict.fromkeys(
                        p.module.id for p in [*derived.shared, *derived.own])],
                    "installed": self.app_set_state(set_id, found.version, lock)}

    def install_app_set(self, set_id: str, version: str | None = None, replace: bool = False,
                        author: str | None = None) -> dict:
        """Write one version into ``sets/<id>/<version>/``. Other versions stay, and so do the apps on them.
        ``replace`` puts back what was changed here. Its modules come when an app is saved."""
        with self.store.change(f"proxer: get the app {set_id} from the hub", author) as ch:
            src, entry = self._version(set_id, version, "app_sets")
            version = entry["version"]
            lock = read_lock(self.store.root)
            st = self.app_set_state(set_id, version, lock)
            if st and (st["state"] == "hub" or not replace):
                raise HubError(f"the app {set_id} {version} is in the workspace already" + (
                    "" if st["state"] == "hub" else ", with changes made here; replace puts the hub's version there"),
                    state=st["state"])
            with self._tmp() as tmp:
                found = self._stage_set(Path(tmp), src, set_id, entry)
                target = self._set_folder(set_id, version)
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    shutil.rmtree(target)
                os.replace(found.path, target)
            lock["app_sets"][f"{set_id}/{version}"] = {"source": src.name, "version": version,
                                                       "sha256": tree_hash(target)}
            self._save_lock(lock)
            log.info("hub: got the app %s %s", set_id, version)
            ch.message = f"proxer: get the app {set_id} {version} from the hub"
        return {"id": set_id, "version": version, "commit": ch.commit or ""}

    # --- changing the workspace -----------------------------------------------------------------
    def _save_lock(self, lock: dict) -> None:
        """Entries whose module, image or app set is gone from the workspace are dropped with every hub action."""
        lock["modules"] = {k: v for k, v in lock["modules"].items() if self._has_module(k)}
        lock["images"] = {k: v for k, v in lock["images"].items() if self._has_image(k)}
        lock["app_sets"] = {k: v for k, v in lock["app_sets"].items() if self._set_folder(*_split(k)).is_dir()}
        write_lock(self.store.root, lock)

    def drop_lock_entries(self) -> bool:
        """Bring the lock in line after something was removed some other way (DELETE /api/modules).
        Does not commit."""
        with self.store.lock:
            lock = read_lock(self.store.root)
            before = [set(lock[kind]) for kind in LOCK_KINDS]
            if not (self.store.root / LOCK_FILE).exists():
                return False
            self._save_lock(lock)
            return before != [set(lock[kind]) for kind in LOCK_KINDS]

    def _plan(self, module_id: str, version: str | None, with_requires: bool, have: set[str],
              planned: dict[str, tuple[Source, dict]]) -> None:
        """Put the module and, first, the modules it requires that are missing into ``planned``."""
        src, entry = self._version(module_id, version)
        missing = [r for r in entry.get("requires") or [] if r not in have and r not in planned and r != module_id]
        if missing and not with_requires:
            raise HubError(f"module {module_id} requires {', '.join(missing)}: install "
                           f"{'it' if len(missing) == 1 else 'them'} first, or install with its requirements",
                           requires_missing=missing)
        have = have | {module_id}  # a cycle ends here
        for req in missing:
            if self._find("modules", req) is None:
                raise HubError(f"module {module_id} requires {req}, which is neither in the workspace nor in the hub",
                               requires_missing=[req])
            self._plan(req, None, True, have, planned)
        planned.setdefault(module_id, (src, entry))

    def _place(self, tmp: Path, planned: dict[str, tuple[Source, dict]], lock: dict) -> list[dict]:
        """Stage everything first (so a bad archive leaves the workspace alone), then move it in."""
        staged = {mid: self._stage(tmp, src, mid, entry) for mid, (src, entry) in planned.items()}
        self.store.modules_dir.mkdir(parents=True, exist_ok=True)
        for mid, (_, sha) in staged.items():
            target = self._module_folder(mid)
            if target.exists():
                shutil.rmtree(target)
            os.replace(tmp / mid, target)
            src, entry = planned[mid]
            lock["modules"][mid] = {"source": src.name, "version": entry["version"], "sha256": sha}
        return [{"id": mid, "version": planned[mid][1]["version"]} for mid in staged]

    def install(self, module_id: str, version: str | None = None, with_requires: bool = True,
                author: str | None = None) -> dict:
        with self.store.change(f"proxer: install module {module_id} from the hub", author) as ch:
            if self._has_module(module_id):
                raise HubError(f"module {module_id} is in the workspace already (update it instead)")
            planned: dict[str, tuple[Source, dict]] = {}
            self._plan(module_id, version, with_requires, self._have(), planned)
            lock = read_lock(self.store.root)
            with self._tmp() as tmp:
                installed = self._place(Path(tmp), planned, lock)
            self._save_lock(lock)
            what = ", ".join(f"{i['id']} {i['version']}" for i in installed)
            log.info("hub: installed %s", what)
            ch.message = f"proxer: install from the hub: {what}"
        return {"installed": installed, "commit": ch.commit or ""}

    def _have(self) -> set[str]:
        """Module ids a requirement is met by: everything that loads (workspace and, while they exist,
        the modules inside Proxer)."""
        return set(self.store.modules())

    def update(self, module_id: str, version: str | None = None, mode: str | None = None,
               author: str | None = None) -> dict:
        if mode not in (None, "replace", "keep"):
            raise HubError("mode must be replace or keep", 422)
        with self.store.change(f"proxer: update module {module_id} from the hub", author) as ch:
            lock = read_lock(self.store.root)
            st = self.module_state(module_id, lock)
            if st is None:
                raise HubError(f"module {module_id} is not in the workspace", 404)
            if st["state"] == "own":
                raise HubError(f"module {module_id} was written here, it did not come from a hub: there is nothing "
                               "to update")
            src, entry = self._version(module_id, version)
            newer = version_tuple(entry["version"]) > version_tuple(st["version"])
            if not newer and (version is None or (entry["version"] == st["version"] and st["state"] == "hub")):
                raise HubError(f"module {module_id} is at {st['version']} already; the hub has nothing newer for "
                               "this Proxer")
            if st["state"] == "modified" and mode is None:
                raise HubError(f"module {module_id} was changed here. Say what to do with the changes: mode "
                               "replace takes the new version and drops them, mode keep leaves the files alone "
                               "and only records the new version", state="modified")
            with self._tmp() as tmp:
                if st["state"] == "modified" and mode == "keep":
                    _, sha = self._stage(Path(tmp), src, module_id, entry)
                    lock["modules"][module_id] = {"source": src.name, "version": entry["version"], "sha256": sha}
                    installed: list[dict] = []
                else:
                    planned: dict[str, tuple[Source, dict]] = {}
                    self._plan(module_id, entry["version"], True, self._have(), planned)
                    installed = [i for i in self._place(Path(tmp), planned, lock) if i["id"] != module_id]
            self._save_lock(lock)
            state = self.module_state(module_id, lock)["state"]  # type: ignore[index]
            log.info("hub: module %s is now at %s (%s)", module_id, entry["version"], state)
            ch.message = f"proxer: update module {module_id} to {entry['version']} from the hub" \
                + (" (local changes kept)" if state == "modified" else "")
        return {"id": module_id, "version": entry["version"], "state": state, "installed": installed,
                "commit": ch.commit or ""}

    def remove(self, module_id: str, author: str | None = None) -> dict:
        with self.store.change(f"proxer: remove module {module_id}", author) as ch:
            st = self.module_state(module_id)
            if st is None:
                raise HubError(f"module {module_id} is not in the workspace", 404)
            if st["state"] == "own":
                raise HubError(f"module {module_id} was written here, it did not come from a hub: delete it on "
                               "the Modules page (DELETE /api/modules/<id>)")
            users = module_users(self.store, module_id)
            if users:
                raise HubError(f"module {module_id} is still used by {', '.join(users)}; remove it there first",
                               used_by=users)
            warnings = needed_by(self.store, module_id)
            shutil.rmtree(self._module_folder(module_id))
            self._save_lock(read_lock(self.store.root))
            log.info("hub: removed module %s", module_id)
        return {"removed": module_id, "commit": ch.commit or "", "warnings": warnings}

    def upload(self, data: bytes, replace: bool = False, author: str | None = None) -> dict:
        """Install a module or an app set from an uploaded archive (the same rules as for one from a hub)."""
        if _is_app_set(data):
            return self._upload_app_set(data, replace, author)
        with self.store.change("proxer: install a module from an upload", author) as ch, self._tmp() as tmp:
            mod = unpack_module(data, Path(tmp))
            if self._has_module(mod.id) and not replace:
                raise HubError(f"module {mod.id} is in the workspace already (upload with replace to overwrite it)")
            sha = tree_hash(Path(tmp) / mod.id)
            target = self._module_folder(mod.id)
            self.store.modules_dir.mkdir(parents=True, exist_ok=True)
            if target.exists():
                shutil.rmtree(target)
            os.replace(Path(tmp) / mod.id, target)
            lock = read_lock(self.store.root)
            version = version_text(mod.version)
            lock["modules"][mod.id] = {"source": UPLOAD, "version": version, "sha256": sha}
            self._save_lock(lock)
            log.info("hub: installed module %s %s from an upload", mod.id, version)
            ch.message = f"proxer: install module {mod.id} {version} from an upload"
        return {"installed": [{"id": mod.id, "version": version}], "commit": ch.commit or ""}

    def _upload_app_set(self, data: bytes, replace: bool, author: str | None) -> dict:
        """It is the workspace's own set afterwards: no hub has news for it."""
        with self.store.change("proxer: add an app from an upload", author) as ch, self._tmp() as tmp:
            found = unpack_app_set(data, Path(tmp))
            target = self._set_folder(found.id, found.version)
            if target.exists() and not replace:
                raise HubError(f"the app {found.id} {found.version} is in the workspace already (upload with replace "
                               "to overwrite it)")
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                shutil.rmtree(target)
            os.replace(found.path, target)
            lock = read_lock(self.store.root)
            if lock["app_sets"].pop(f"{found.id}/{found.version}", None):
                self._save_lock(lock)
            log.info("hub: got the app %s %s from an upload", found.id, found.version)
            ch.message = f"proxer: add the app {found.id} {found.version} from an upload"
        return {"installed": [{"id": found.id, "version": found.version}], "kind": "app-set",
                "commit": ch.commit or ""}

    def _image_rec(self, image_id: str) -> tuple[Source, dict]:
        hit = self._find("images", image_id)
        if hit is None:
            raise HubError(f"image {image_id} is not in the hub", 404)
        if not self.compatible(hit[1].get("min_proxer")):
            raise HubError(f"image {image_id} {hit[1]['version']} needs Proxer {hit[1].get('min_proxer')} or newer "
                           f"(this is {self.version})")
        return hit

    def _put_image(self, image_id: str, src: Source, rec: dict, lock: dict, write: bool = True) -> None:
        if write:
            self.store.save_image(self._merged_image(rec, self.store.get_image(image_id)))
        lock["images"][image_id] = {"source": src.name, "version": rec["version"],
                                    "sha256": definition_hash(rec["image"])}

    def add_image(self, image_id: str, author: str | None = None, default: bool = False) -> dict:
        """``default``: make it the default image of new machines when the settings name none (or one that
        does not exist), in the same commit."""
        with self.store.change(f"proxer: add image {image_id} from the hub", author) as ch:
            if self._has_image(image_id):
                raise HubError(f"image {image_id} is in the workspace already")
            src, rec = self._image_rec(image_id)
            lock = read_lock(self.store.root)
            self._put_image(image_id, src, rec, lock)
            self._save_lock(lock)
            is_default = False
            if default:
                st = self.store.load_settings()
                if not st.default_image or (st.default_image not in st.templates
                                            and not self._has_image(st.default_image)):
                    st.default_image = image_id
                    self.store.save_settings(st, commit=False)
                is_default = st.default_image == image_id
            log.info("hub: added image %s %s", image_id, rec["version"])
            ch.message = f"proxer: add image {image_id} {rec['version']} from the hub"
        return {"id": image_id, "version": rec["version"], "default": is_default, "commit": ch.commit or ""}

    def update_image(self, image_id: str, mode: str | None = None, author: str | None = None) -> dict:
        if mode not in (None, "replace", "keep"):
            raise HubError("mode must be replace or keep", 422)
        with self.store.change(f"proxer: update image {image_id} from the hub", author) as ch:
            lock = read_lock(self.store.root)
            st = self.image_state(image_id, lock)
            if st is None:
                raise HubError(f"image {image_id} is not in the workspace", 404)
            if st["state"] == "own":
                raise HubError(f"image {image_id} was written here, it did not come from a hub: there is nothing "
                               "to update")
            src, rec = self._image_rec(image_id)
            if version_tuple(rec["version"]) <= version_tuple(st["version"]):
                raise HubError(f"image {image_id} is at {st['version']} already; the hub has nothing newer")
            if st["state"] == "modified" and mode is None:
                raise HubError(f"image {image_id} was changed here. Say what to do with the changes: mode replace "
                               "takes the new definition and drops them, mode keep leaves the file alone and only "
                               "records the new version", state="modified")
            self._put_image(image_id, src, rec, lock, write=not (st["state"] == "modified" and mode == "keep"))
            self._save_lock(lock)
            state = self.image_state(image_id, lock)["state"]  # type: ignore[index]
            log.info("hub: image %s is now at %s (%s)", image_id, rec["version"], state)
            ch.message = f"proxer: update image {image_id} to {rec['version']} from the hub" \
                + (" (local changes kept)" if state == "modified" else "")
        return {"id": image_id, "version": rec["version"], "state": state, "commit": ch.commit or ""}

    def install_set(self, set_id: str, images: bool = False, author: str | None = None,
                    baseline: bool = False) -> dict:
        """Install what is missing of a set; what is in the workspace already is skipped. ``baseline``: also
        put the set's modules into baseline.yaml (entries that are there stay as they are), in the same
        commit."""
        with self.store.change(f"proxer: install the modules of {set_id} from the hub", author) as ch:
            rec = next((s for s in self.catalog()["sets"] if s["id"] == set_id), None)
            if rec is None:
                raise HubError(f"set {set_id} is not in the hub", 404)
            planned: dict[str, tuple[Source, dict]] = {}
            have = self._have()
            for mid in rec["modules"]:
                if not self._has_module(mid) and mid not in planned:
                    self._plan(mid, None, True, have, planned)
            # While modules still ship inside Proxer a requirement may be met by one of those: it stays there.
            planned = {k: v for k, v in planned.items() if not self._has_module(k)}
            wanted = [(i, *self._image_rec(i)) for i in (rec["images"] if images else []) if not self._has_image(i)]
            lock = read_lock(self.store.root)
            with self._tmp() as tmp:
                installed = self._place(Path(tmp), planned, lock)
            for iid, src, irec in wanted:
                self._put_image(iid, src, irec, lock)
            self._save_lock(lock)
            added: list[str] = []
            if baseline:
                from .models import Baseline, ModuleSelection

                base = self.store.load_baseline() if (self.store.root / "baseline.yaml").exists() \
                    else Baseline(modules=[])
                there = {m.id for m in base.modules}
                added = [m for m in dict.fromkeys(rec["modules"]) if m not in there]
                if added:
                    base.modules += [ModuleSelection(id=m) for m in added]
                    self.store.save_baseline(base, actor=author or "user")
            log.info("hub: installed set %s (%d modules, %d images)", set_id, len(installed), len(wanted))
        return {"installed": installed, "images": [w[0] for w in wanted], "baseline": added,
                "commit": ch.commit or ""}


def _split(key: str) -> tuple[str, str]:
    """The id and version of an app set's lock entry; one that is no such key names a folder nobody has."""
    sid, _, version = key.partition("/")
    return (sid, version) if INSTANCE_RE.match(sid) and SEMVER_RE.match(version) else ("-", "-")


def _compare(old: Path | None, new: Path) -> list[dict]:
    """What changes from one folder to another, file by file."""
    new_files = {p.relative_to(new).as_posix(): p for p in module_files(new)}
    old_files = {p.relative_to(old).as_posix(): p for p in module_files(old)} if old else {}
    files = []
    for rel in sorted(set(new_files) | set(old_files)):
        a = old_files[rel].read_bytes() if rel in old_files else None
        b = new_files[rel].read_bytes() if rel in new_files else None
        status = "added" if a is None else "removed" if b is None else "same" if a == b else "changed"
        files.append({"path": rel, "status": status, "diff": "" if status == "same" else _diff(a, b, rel)})
    return files


def _diff(old: bytes | None, new: bytes | None, path: str) -> str:
    """Unified diff from the workspace's file to the new one; a file that is not text gives a note."""
    try:
        a = (old or b"").decode().splitlines(keepends=True)
        b = (new or b"").decode().splitlines(keepends=True)
    except UnicodeDecodeError:
        return "(binary file)\n"
    return "".join(line if line.endswith("\n") else line + "\n" for line in difflib.unified_diff(
        a, b, fromfile=f"a/{path}" if old is not None else "/dev/null",
        tofile=f"b/{path}" if new is not None else "/dev/null"))


# --- writing a snapshot (make hub-snapshot) -----------------------------------------------------------
def build_snapshot(dest: Path, url: str = HUB_INDEX, fetch: Fetch = http_fetch) -> dict:
    """Write the bundled snapshot from a published hub: the index cut down to the latest version of every
    module and app set, with relative archive paths, and those archives, each one verified and unpacked once to prove
    it installs. ``dest`` is replaced as a whole only when everything checked out.

    A module of the old snapshot that the hub no longer has is kept under ``retired``: the catalog does
    not offer it, but a workspace from 0.12 that uses it still gets its copy (docs/hub.md, section 7)."""
    index = check_index(json.loads(fetch(url, MAX_INDEX)))
    before = snapshot_index(dest) if (dest / "index.json").is_file() else None
    kept = {**before["retired"], **before["modules"]} if before else {}
    index["retired"] = {mid: rec for mid, rec in kept.items() if mid not in index["modules"]}
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".hub-snapshot-") as tmp:
        out = Path(tmp) / "snapshot"
        out.mkdir()
        for mid, rec in sorted(index["modules"].items()):
            entry = dict(rec["versions"][0])
            archive = entry["archive"]
            data = _verified(fetch(archive if archive.startswith("https://") else urljoin(url, archive),
                                   MAX_ARCHIVE), entry, f"module {mid}")
            with tempfile.TemporaryDirectory(dir=tmp) as scratch:
                mod = unpack_module(data, Path(scratch), mid)
                if version_text(mod.version) != entry["version"]:
                    raise HubError(f"module {mid}: the archive holds {version_text(mod.version)}, the index says "
                                   f"{entry['version']}", 422)
            entry["archive"] = f"modules/{mid}/{mid}-{entry['version']}.tar.gz"
            (out / entry["archive"]).parent.mkdir(parents=True)
            (out / entry["archive"]).write_bytes(data)
            index["modules"][mid] = {"latest": entry["version"], "versions": [entry]}
        for sid, rec in sorted(index["app_sets"].items()):
            entry = dict(rec["versions"][0])
            archive = entry["archive"]
            data = _verified(fetch(archive if archive.startswith("https://") else urljoin(url, archive),
                                   MAX_ARCHIVE), entry, f"app {sid}")
            with tempfile.TemporaryDirectory(dir=tmp) as scratch:
                if unpack_app_set(data, Path(scratch), sid).version != entry["version"]:
                    raise HubError(f"app {sid}: the archive does not hold {entry['version']}", 422)
            entry["archive"] = f"app-sets/{sid}/{sid}-{entry['version']}.tar.gz"
            (out / entry["archive"]).parent.mkdir(parents=True)
            (out / entry["archive"]).write_bytes(data)
            index["app_sets"][sid] = {"latest": entry["version"], "versions": [entry]}
        for mid in index["retired"]:
            hit = _snapshot_archive(mid, dest)
            assert hit is not None  # it is from this index
            (out / hit[0]["archive"]).parent.mkdir(parents=True)
            (out / hit[0]["archive"]).write_bytes(hit[1])
        (out / "index.json").write_text(json.dumps(index, indent=2, sort_keys=True) + "\n")
        if dest.exists():
            shutil.rmtree(dest)
        os.replace(out, dest)
    return index


def _snapshot_main() -> int:
    import sys

    try:
        index = build_snapshot(SNAPSHOT_DIR, os.environ.get("PROXER_HUB_INDEX", HUB_INDEX))
    except HubError as e:
        print(f"hub snapshot not written: {e}", file=sys.stderr)
        return 1
    print(f"hub snapshot: {len(index['modules'])} modules, {len(index['images'])} images, {len(index['sets'])} sets, "
          f"{len(index['app_sets'])} app sets in {SNAPSHOT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_snapshot_main())
