"""Before an update of Proxer itself: what is installed, what an update would install, what changes,
how much disk space is free and which rollback points exist (GET /api/update).

It only reads. The update is run by root: ``proxer.sh`` on the Proxmox host, ``proxer-update`` in the container, or
the root-owned service that a request from the web UI wakes (selfupdate.py). Everything here is read with the rights
of the web service:

- the installed version from the package, the commit from the source checkout;
- what the install follows from the ``proxer-update`` wrapper the installer wrote (it is never executed);
- the releases with one ``git ls-remote`` on the source's own remote and, for a repository on github.com,
  the release notes from its public API (releasenotes.py reads them). Only when asked (``lookup``, and by the daily
  check, see selfupdate.py), a person always gets
  a new answer, the rest takes one of the last few minutes; the last answer is kept in ``state`` over a restart;
- free disk space with statvfs;
- the rollback points from the list the installer publishes (``rollback-points``): the points themselves
  hold the secrets and are readable by root only.

What cannot be known from inside the container (the snapshot ``proxer.sh`` takes on the host, the host's
storage) is reported as not available, with the reason.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import releasenotes
from .config import DOCS_SITE
from .statefile import load_json

log = logging.getLogger(__name__)

DOCS = DOCS_SITE + "operate/update/"
HOST_COMMAND = 'bash -c "$(curl -fsSL https://raw.githubusercontent.com/Bernotese/proxer/main/install/proxer.sh)"'
CACHE_SECONDS = 600
ASKED_SECONDS = 10  # a person who asks gets a new answer, a double click does not ask twice
GIT_TIMEOUT = 20
# Rule of thumb for "enough space": the new program is built beside the running one (Python environment,
# Node.js and the UI build, temporary) and a rollback point is saved.
BUILD_BYTES = 1024 ** 3
FORMAT = 1  # of the kept answer; another one is asked again
VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
FOLLOW = re.compile(r"then export (PROXER_VERSION|PROXER_REF)=(\S+); fi")


@dataclass
class Paths:
    """Where the installer puts things (install/proxer-install.sh). Tests name their own."""
    src: Path = Path("/opt/proxer/src")
    wrapper: Path = Path("/usr/local/bin/proxer-update")
    rollback_list: Path = Path("/opt/proxer/rollback-points")
    rollback_dir: Path = Path("/var/lib/proxer-rollback")
    data: Path = Path("/var/lib/proxer")


def _key(version: str) -> tuple[int, int, int] | None:
    m = VERSION.match(version.strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def repo_label(url: str) -> str:
    """The repository address without the credentials it may carry (https://user:token@host/...)."""
    return re.sub(r"^([a-z+]+://)[^/@]*@", r"\1", url.strip())


def github_repo(url: str) -> str | None:
    """``owner/name`` for a repository on github.com, else None."""
    u = urlsplit(repo_label(url))
    if u.scheme not in ("https", "http") or (u.hostname or "").lower() != "github.com":
        return None
    parts = [p for p in u.path.removesuffix("/").removesuffix(".git").split("/") if p]
    return "/".join(parts) if len(parts) == 2 and all(re.fullmatch(r"[\w.-]+", p) for p in parts) else None


def _origin(src: Path) -> str | None:
    """The remote of the source checkout, read from its config file (no git call)."""
    try:
        text = (src / ".git" / "config").read_text()
    except OSError:
        return None
    m = re.search(r'^\[remote "origin"\][^\[]*?^\s*url\s*=\s*(\S+)', text, re.M | re.S)
    return m[1] if m else None


def _commit(src: Path) -> str | None:
    try:
        head = (src / ".git" / "HEAD").read_text().strip()
        if head.startswith("ref: "):
            head = (src / ".git" / head[5:]).read_text().strip()
    except OSError:
        return None
    return head[:12] if re.fullmatch(r"[0-9a-f]{40,64}", head) else None


def read_source(paths: Paths) -> dict:
    """Where this install came from: a git repository, a local source checkout (tarball), or neither."""
    if (paths.src / ".git").is_dir():
        url = _origin(paths.src)
        return {"kind": "git", "repo": repo_label(url) if url else None, "commit": _commit(paths.src)}
    if paths.src.is_dir() and (paths.src / "install" / "proxer-install.sh").is_file():
        return {"kind": "local", "repo": None, "commit": None}
    return {"kind": "unknown", "repo": None, "commit": None}


def read_follows(paths: Paths) -> dict:
    """What ``proxer-update`` installs when nothing else is named, from the wrapper's own line."""
    try:
        m = FOLLOW.search(paths.wrapper.read_text())
    except OSError:
        m = None
    if not m:
        return {"kind": "unknown", "value": None}
    if m[1] == "PROXER_REF":
        return {"kind": "branch", "value": m[2]}
    if m[2] == "latest":
        return {"kind": "latest", "value": None}
    return {"kind": "release", "value": m[2].removeprefix("v")}


def read_rollback(paths: Paths) -> dict:
    """The rollback points as the installer listed them after the last update (newest first)."""
    try:
        lines = paths.rollback_list.read_text().splitlines()
    except OSError:
        return {"available": False, "points": [],
                "reason": f"The rollback points are in {paths.rollback_dir}, which only root reads (they hold the "
                          "secrets). The installer lists them for this page from the next update on; until "
                          "then: proxer-rollback --list (as root in the container)."}
    points = []
    for line in lines:
        cols = line.split("\t")
        if len(cols) < 4 or not re.fullmatch(r"[A-Za-z0-9._+-]+", cols[0]):
            continue
        points.append({"name": cols[0], "version": cols[1], "created": cols[2],
                       "size": int(cols[3]) if cols[3].isdigit() else None})
    points.sort(key=lambda p: p["name"], reverse=True)
    return {"available": True, "points": points, "reason": ""}


def read_disk(paths: Paths, last_point: int | None) -> dict:
    """Free space where an update writes. ``needed`` is a rule of thumb, not a measurement."""
    spots = [("Program and build", paths.src.parent), ("Data and workspace", paths.data),
             ("Rollback points", paths.rollback_dir)]
    volumes: dict[int, dict] = {}
    for label, path in spots:
        probe = path
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        try:
            dev = os.stat(probe).st_dev
            usage = shutil.disk_usage(probe)
        except OSError as e:
            log.debug("disk usage of %s: %s", probe, type(e).__name__)
            continue
        vol = volumes.setdefault(dev, {"paths": [], "uses": [], "free": usage.free, "total": usage.total})
        vol["paths"].append(str(path))
        vol["uses"].append(label)
    needed = BUILD_BYTES + (last_point or 0)
    out = list(volumes.values())
    for vol in out:
        vol["low"] = vol["free"] < needed
    return {"available": bool(out), "volumes": out, "needed": needed,
            "basis": "about 1 GiB for the build" + (" plus the size of the last rollback point" if last_point
                                                    else " (the size of a rollback point is not known yet)"),
            "reason": "" if out else "The free space could not be read."}


def _run_git(args: list[str], cwd: Path) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true", "LC_ALL": "C"}
    done = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=GIT_TIMEOUT,
                          check=False)
    if done.returncode != 0:
        raise RuntimeError("git ls-remote failed")
    return done.stdout


@dataclass
class UpdateCheck:
    paths: Paths = field(default_factory=Paths)
    installed: str = ""
    run_git: Callable[[list[str], Path], str] = _run_git
    transport: httpx.BaseTransport | None = None
    now: Callable[[], float] = time.monotonic
    state: Path | None = None  # where the last answer of the repository is kept
    _cache: dict | None = None
    _cache_at: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # --- the repository (network) -------------------------------------------------------------
    def _tags(self) -> list[str]:
        # The remote's name instead of its address: an access token in the address is never an argument.
        out = self.run_git(["-c", f"safe.directory={self.paths.src}", "ls-remote", "--tags", "--refs", "origin", "v*"],
                           self.paths.src)
        tags = {t for t in re.findall(r"refs/tags/v(\d+\.\d+\.\d+)$", out, re.M)}
        return sorted(tags, key=lambda t: _key(t) or (0, 0, 0))

    def _releases(self, repo: str) -> dict[str, dict]:
        with httpx.Client(transport=self.transport, timeout=httpx.Timeout(10.0, connect=5.0),
                          follow_redirects=False) as client:
            r = client.get(f"https://api.github.com/repos/{repo}/releases", params={"per_page": 100},
                           headers={"Accept": "application/vnd.github+json", "User-Agent": "proxer"})
        r.raise_for_status()
        out = {}
        for rel in r.json():
            version = str(rel.get("tag_name") or "").removeprefix("v")
            if _key(version) and not rel.get("draft"):
                out[version] = {"name": str(rel.get("name") or "")[:120], "published": rel.get("published_at"),
                                "url": rel.get("html_url") if str(rel.get("html_url", "")).startswith("https://")
                                else None, **releasenotes.parse(str(rel.get("body") or ""))}
        return out

    def _lookup(self, source: dict) -> dict:
        """The release tags of the repository and, where it has them, the release notes."""
        at = datetime.now(UTC).isoformat(timespec="seconds")
        try:
            tags = self._tags()
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            log.info("update check: the releases could not be read (%s)", type(e).__name__)
            where = source.get("repo") or "the repository"
            return {"checked": True, "ok": False, "at": at, "tags": [], "notes": None, "notes_reason": "",
                    "error": f"The releases of {where} could not be read. Is the container offline, or does the "
                             "repository need an access token only root has?"}
        notes, reason = None, "This repository is not on github.com: the release notes are not read."
        repo = github_repo(source.get("repo") or "")
        if repo:
            try:
                mine = _key(self.installed) or (0, 0, 0)
                notes = {v: n for v, n in self._releases(repo).items() if (_key(v) or mine) > mine}
                reason = ""
            except (httpx.HTTPError, ValueError, TypeError, AttributeError) as e:
                log.info("update check: the release notes could not be read (%s)", type(e).__name__)
                reason = "The release notes could not be read from api.github.com (offline, or its rate limit)."
        return {"checked": True, "ok": True, "at": at, "tags": tags, "notes": notes, "notes_reason": reason,
                "error": None}

    def _remote(self, source: dict, lookup: bool, max_age: float) -> dict:
        with self._lock:
            if self._cache is None:
                self._cache, self._cache_at = self._kept(source), float("-inf")
            fresh = self._cache is not None and self.now() - self._cache_at < max_age
            # An answer is kept; a failure is tried again with the next request that asks.
            if lookup and not (fresh and self._cache and self._cache["ok"]):
                self._cache, self._cache_at = self._lookup(source), self.now()
                self._keep(source, self._cache)
            if self._cache is not None:
                return self._cache
        return {"checked": False, "ok": False, "at": None, "tags": [], "notes": None, "notes_reason": "",
                "error": None}

    def _kept(self, source: dict) -> dict | None:
        """The last answer of this repository from before a restart: shown, but not taken as fresh."""
        data = load_json(self.state, {}) if self.state else {}
        remote = data.get("remote")
        good = isinstance(remote, dict) and data.get("repo") == source["repo"] and data.get("format") == FORMAT
        return remote if good else None

    def _keep(self, source: dict, remote: dict) -> None:
        if self.state is None:
            return
        try:
            self.state.parent.mkdir(exist_ok=True)
            tmp = self.state.with_name(f".{self.state.name}.tmp")
            tmp.write_text(json.dumps({"format": FORMAT, "repo": source["repo"], "remote": remote}))
            tmp.replace(self.state)
        except OSError as e:
            log.warning("update check: the answer could not be kept (%s)", type(e).__name__)

    def can_look(self) -> bool:
        """Whether there is a repository to ask."""
        return read_source(self.paths)["kind"] == "git"

    # --- the answer ---------------------------------------------------------------------------
    def status(self, lookup: bool = False, max_age: float = CACHE_SECONDS) -> dict:
        """Everything the page shows. ``lookup``: also ask the repository (the only thing that leaves the
        container), unless its last answer is younger than ``max_age`` seconds. Nothing is written, changed
        or started."""
        source = read_source(self.paths)
        follows = read_follows(self.paths)
        rollback = read_rollback(self.paths)
        last = rollback["points"][0]["size"] if rollback["points"] else None
        can_look = source["kind"] == "git"
        remote = self._remote(source, lookup, max_age) if can_look else {
            "checked": False, "ok": False, "at": None, "tags": [], "notes": None, "notes_reason": "", "error": None}
        target = self._target(source, follows, remote)
        return {
            "installed": {"version": self.installed, "commit": source["commit"]},
            "source": {"kind": source["kind"], "repo": source["repo"]},
            "follows": follows,
            "remote": {"checked": remote["checked"], "ok": remote["ok"], "at": remote["at"], "error": remote["error"],
                       "latest": remote["tags"][-1] if remote["tags"] else None, "possible": can_look},
            "target": target,
            "changes": self._changes(source, remote, target),
            "disk": read_disk(self.paths, last),
            "rollback": rollback,
            "host": {"available": False,
                     "reason": "The snapshot of the container and the free space of its storage belong to the "
                               "Proxmox host. Proxer inside the container cannot see them and has no rights "
                               "there; proxer.sh on the host reports both when it runs."},
            "procedure": self._procedure(source),
        }

    def _target(self, source: dict, follows: dict, remote: dict) -> dict:
        """The version an update would install, and how it relates to the installed one."""
        if source["kind"] == "local":
            return {"version": None, "state": "local",
                    "detail": "Installed from a local source checkout: there is no repository to ask. An update "
                              "installs whatever checkout you pass to proxer.sh --source."}
        if source["kind"] != "git":
            return {"version": None, "state": "unknown",
                    "detail": "This Proxer was not set up by the installer (a development or package install): "
                              "update it the way it was installed."}
        if follows["kind"] == "branch":
            return {"version": None, "state": "branch",
                    "detail": f"This install follows the branch {follows['value']} (development), not releases: "
                              "an update installs its newest commit. PROXER_VERSION=latest proxer-update "
                              "switches to releases."}
        latest = remote["tags"][-1] if remote["tags"] else None
        if follows["kind"] == "release":
            version, pinned = follows["value"], True
        elif follows["kind"] == "latest":
            version, pinned = latest, False
        else:
            return {"version": None, "state": "unknown",
                    "detail": "What this install follows could not be read from proxer-update."}
        if version is None:
            detail = remote["error"] or "Not looked up yet: \"Check for updates\" asks the repository."
            return {"version": None, "state": "unknown", "detail": detail}
        mine, theirs = _key(self.installed), _key(version)
        if mine is None or theirs is None:
            state, detail = "unknown", f"The versions {self.installed} and {version} cannot be compared."
        elif theirs > mine:
            state, detail = "update", f"Newer than the installed Proxer {self.installed}."
        elif theirs == mine:
            state, detail = "current", f"Proxer {version} is installed; an update installs the same version again."
        else:
            state, detail = "newer_installed", (f"The installed Proxer {self.installed} is newer than "
                                                f"{version}, which an update would install.")
        if pinned:
            detail += f" This install is pinned to release {version}."
            if latest and (_key(latest) or (0,)) > (theirs or (0,)):
                detail += (f" The newest release is {latest}: PROXER_VERSION=latest proxer-update installs it "
                           "and follows releases again.")
        return {"version": version, "state": state, "detail": detail}

    def _changes(self, source: dict, remote: dict, target: dict) -> dict:
        """The releases after the installed one, up to the one an update installs."""
        none = {"available": False, "releases": [], "compare_url": None, "breaking": {
            "state": "unknown", "items": [], "unread": [], "mark": ""}}
        if source["kind"] != "git":
            return {**none, "reason": "No repository to compare with: see the changes in your source checkout."}
        if target["state"] == "branch":
            return {**none, "reason": "A branch has no release notes: see its commits in the repository."}
        if not remote["ok"]:
            return {**none, "reason": remote["error"] or "Not looked up yet."}
        mine, upto = _key(self.installed), _key(target["version"] or "")
        if mine is None or upto is None:
            return {**none, "reason": "The versions cannot be compared."}
        between = [t for t in remote["tags"] if mine < (_key(t) or mine) <= upto]
        notes = remote["notes"] or {}
        releases = [{"version": t, "name": "", "published": None, "url": None, "sections": [], "breaking": [],
                     "notes_available": t in notes, **notes.get(t, {})} for t in reversed(between)]
        repo = github_repo(source.get("repo") or "")
        compare = (f"https://github.com/{repo}/compare/v{self.installed}...v{target['version']}"
                   if repo and between else None)
        return {"available": True, "releases": releases, "compare_url": compare, "reason": remote["notes_reason"],
                "breaking": self._breaking(releases)}

    @staticmethod
    def _breaking(releases: list[dict]) -> dict:
        """The breaking changes of all releases in between. ``unknown``: some notes could not be read (``unread``),
        whatever the others say. ``mark`` names this very list: who starts the update has seen it."""
        items = [{"version": r["version"], "text": t} for r in releases for t in r["breaking"]]
        unread = [r["version"] for r in releases if not r["notes_available"]]
        mark = hashlib.sha256(json.dumps([[r["version"] for r in releases], items, unread]).encode()).hexdigest()[:16]
        return {"state": "unknown" if unread else "some" if items else "none", "items": items, "unread": unread,
                "mark": mark}

    def _procedure(self, source: dict) -> dict:
        if source["kind"] == "local":
            steps = [{"where": "On the Proxmox host",
                      "command": "bash proxer.sh --source <checkout of the new version>",
                      "what": "snapshot of the container, rollback point, then the update from your checkout"}]
        else:
            steps = [{"where": "On the Proxmox host", "command": HOST_COMMAND,
                      "what": "snapshot of the container, rollback point, then the update (recommended)"},
                     {"where": "In the container, as root", "command": "proxer-update",
                      "what": "rollback point, then the update; no snapshot of the container"}]
        steps.append({"where": "In the container, as root", "command": "proxer-rollback",
                      "what": "back to the newest rollback point; it names the version and the date and asks first"})
        return {"steps": steps, "docs": DOCS}
