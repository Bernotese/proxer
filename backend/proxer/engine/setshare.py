"""Give an app set of the workspace to others: as an archive, or as a pull request to a hub (docs/app-sets.md).

Before a set leaves, ``clean`` takes addresses, DNS names and mail addresses of this homelab out of its texts and says
what a person has to look at. A value of the secret store in a file stops everything. What is published is exactly what
the preview showed: its ``digest`` has to be repeated.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import tarfile
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from ipaddress import ip_address
from pathlib import Path
from typing import Any

import httpx
import yaml

from .appsets import SET_FILE, AppSet, AppSetError, LoadedSet, compose_services, example, load_set
from .modules import Module, check_inputs

README = "README.md"
DATABASE = {"bundled": "in a container of its own", "existing": "on a server that is there already",
            "new": "on a new server"}
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.]*\w)")
MAIL = re.compile(r"[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}")
LOCAL_NAME = re.compile(r"(?i)(?<![\w.-])(?:[a-z0-9-]+\.)+(?:local|lan|home|internal|fritz\.box|home\.arpa)(?![\w-])")
PASSWORD = re.compile(r"(?i)\b([a-z_]*(?:password|passwd|secret|token|api_?key))\b[\"']?"
                      r"\s*[:=]\s*[\"']?([^\s\"'{}$,\[\]]{4,})")
LEAK = "holds a value of the secret store: take it out"
DOCUMENTATION = ("192.0.2.", "198.51.100.", "203.0.113.")


@dataclass
class Known:
    """What is private here. ``names`` are DNS names and zones, ``words`` machines and accounts."""
    addresses: set[str] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    words: set[str] = field(default_factory=set)
    secrets: set[str] = field(default_factory=set)  # values of the secret store


@dataclass
class Shared:
    files: dict[str, str]
    changes: list[dict[str, Any]]  # what was replaced: {file, line, what, by}. Not what stood there
    check: list[dict[str, Any]]  # what a person has to look at: {file, line, text}
    problems: list[str]  # why the hub would not take it

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.files, sort_keys=True).encode()).hexdigest()


def clean(files: dict[str, str], known: Known) -> Shared:
    out = Shared({}, [], [], [])
    names = sorted((n.lower().strip(".") for n in known.names if "." in n and not n.endswith("example.com")),
                   key=len, reverse=True)
    own = re.compile(rf"(?<![\w.-])(?:[A-Za-z0-9-]+\.)*(?:{'|'.join(map(re.escape, names))})(?![\w-])", re.I) \
        if names else None
    words = sorted((w for w in known.words if len(w) > 2), key=len, reverse=True)
    word = re.compile(rf"(?<![\w-])(?:{'|'.join(map(re.escape, words))})(?![\w-])", re.I) if words else None

    for name, text in files.items():
        for value in known.secrets:
            if len(value) >= 8 and value in text:
                if re.fullmatch(r"[a-z_-]+", value):  # a plain word: most likely no password here
                    out.check.append({"file": name, "line": text[:text.index(value)].count("\n") + 1,
                                      "text": "a word here is also a value of the secret store"})
                else:
                    out.problems.append(f"{name} {LEAK}")
        lines = []
        for no, line in enumerate(text.splitlines(keepends=True), 1):
            def swap(what: str, by: str, no: int = no, name: str = name) -> str:
                out.changes.append({"file": name, "line": no, "what": what, "by": by})
                return by

            def address(m: re.Match[str], swap: Any = swap) -> str:
                try:
                    ip = ip_address(m[0])
                except ValueError:
                    return m[0]
                if m[0] in known.addresses or (ip.is_private and not ip.is_loopback and not ip.is_unspecified
                                               and not m[0].startswith(DOCUMENTATION)):
                    return swap("address", "192.0.2.10")
                return m[0]

            line = MAIL.sub(lambda m, s=swap: m[0] if m[0].lower().endswith("@example.com") else
                            s("mail address", "admin@example.com"), line)
            if own:
                line = own.sub(lambda m, s=swap: s("DNS name", "app.example.com"), line)
            line = LOCAL_NAME.sub(lambda m, s=swap: s("DNS name", "app.example.com"), line)
            line = IPV4.sub(address, line)
            if word and (m := word.search(line)):
                out.check.append({"file": name, "line": no, "text": f"`{m[0]}` is also the name of a machine or an "
                                                                    "account here"})
            if m := PASSWORD.search(line):
                out.check.append({"file": name, "line": no, "text": f"{m[1]} has a fixed value: is it a password?"})
            lines.append(line)
        out.files[name] = "".join(lines)
    return out


def load_texts(files: dict[str, str], tmp: Path) -> LoadedSet:
    """These files as a set, in ``tmp``."""
    try:
        head = AppSet(**yaml.safe_load(files[SET_FILE]))
    except (ValueError, TypeError, yaml.YAMLError) as e:
        raise AppSetError(f"{SET_FILE} does not load: {str(e).splitlines()[0][:200]}") from None
    folder = tmp / head.id / head.version
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text)
    return load_set(folder)


def problems(found: LoadedSet, hub_modules: set[str], here: dict[str, Module]) -> list[str]:
    """What the checks of the hub would refuse, said before anything is sent."""
    out, spec = list(found.errors), found.spec
    if spec is None or out:
        return out
    out += [f"{key} is missing" for key in ("description", "category", "min_proxer") if not getattr(spec, key)]
    out += [f"question '{key}' has no label" for key, q in spec.ask.items() if not q.label]
    db = spec.needs.database
    for use in db.options if db else [None]:
        try:
            derived = example(spec, Path(found.path), use)
        except AppSetError as e:
            out.append(str(e))
            continue
        for placed in [*derived.shared, *derived.own]:
            mid = placed.module.id
            if mid not in hub_modules:
                out.append(f"module '{mid}' is not in the hub: submit it there first")
            elif mid in here:
                out += check_inputs(here[mid], placed.module.inputs)
        for value in (v for m in derived.modules for v in m.inputs.values()):
            if isinstance(value, str) and "services:" in value:
                try:
                    yaml.safe_load(value)
                except yaml.YAMLError:
                    out.append("the compose file is not valid YAML once it is filled in" + (f" ({use})" if use else ""))
        out += [f"service '{s['service']}' has no fixed image version ({s['image']})"
                for s in compose_services(derived.modules) if "no fixed image version" in s["risks"]]
    return list(dict.fromkeys(out))


def readme(found: LoadedSet) -> str:
    """The README every set in a hub has."""
    spec = found.spec
    assert spec is not None
    derived = example(spec, Path(found.path))
    modules = list(dict.fromkeys(p.module.id for p in [*derived.shared, *derived.own]))
    images = list(dict.fromkeys(s["image"] for s in compose_services(derived.modules)))
    db, m = spec.needs.database, spec.machine
    facts = [("Category", spec.category), ("Modules", ", ".join(f"[{i}](../../modules/{i})" for i in modules)),
             ("Containers", ", ".join(f"`{i}`" for i in images)),
             ("Database", f"{', '.join(db.engine)}: {', or '.join(DATABASE[o] for o in db.options)}" if db else ""),
             ("Machine", f"{m.cores} cores, {m.memory_mb} MB of memory, {m.root_gb} GB disk" if m else ""),
             ("More", spec.homepage)]
    out = [f"# {spec.name}", "", spec.description, ""]
    if spec.notes.strip():
        out += [spec.notes.strip(), ""]
    out += [f"- **{k}:** {v}" for k, v in facts if v] + [""]
    if spec.ask:
        out += ["## Questions", "", "| Question | Key | Type | Default | Notes |", "|---|---|---|---|---|"]
        for key, q in spec.ask.items():
            default = "" if q.default in (None, "", []) else f"`{json.dumps(q.default)}`"
            kind = q.type + (f": {', '.join(q.options)}" if q.options else "")
            row = [q.label or key, f"`{key}`", kind, default, q.help + (" Required." if q.required else "")]
            out.append("| " + " | ".join(c.replace("|", "\\|").replace("\n", " ").strip() for c in row) + " |")
    return "\n".join(out).rstrip() + "\n"


def share(files: dict[str, str], known: Known, hub_modules: set[str], here: dict[str, Module]) -> Shared:
    """What would become public, and whether the hub would take it."""
    out = clean(files, known)
    with tempfile.TemporaryDirectory(prefix="proxer-share-") as tmp:
        try:
            found = load_texts(out.files, Path(tmp))
        except AppSetError as e:
            out.problems.append(str(e))
            return out
        out.problems += problems(found, hub_modules, here)
        if README not in out.files and found.spec is not None and not found.errors:
            try:
                out.files[README] = readme(found)
            except AppSetError as e:
                out.problems.append(str(e))
    out.problems = list(dict.fromkeys(out.problems))
    return out


def archive(set_id: str, files: dict[str, str]) -> bytes:
    """The archive of a set, in the form a hub publishes. The same files give the same bytes."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name in ["", *sorted(files)]:
            info = tarfile.TarInfo(f"{set_id}/{name}" if name else set_id)
            info.mode, info.type = (0o644, tarfile.REGTYPE) if name else (0o755, tarfile.DIRTYPE)
            body = files[name].encode() if name else b""
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return gzip.compress(raw.getvalue(), mtime=0)


# --- the pull request -------------------------------------------------------------------------------------------
def repository(sources: Iterable[str]) -> str:
    """owner/name of the GitHub repository behind the first hub that has one."""
    for url in sources:
        if m := re.match(r"https://raw\.githubusercontent\.com/([\w.-]+/[\w.-]+)/", url):
            return m[1]
    return ""


class SubmitError(Exception):
    """GitHub did not take it. Never holds the token."""


class GitHub:
    API = "https://api.github.com"

    def __init__(self, token: str, transport: httpx.BaseTransport | None = None, wait: float = 2.0):
        self.wait = wait
        self.client = httpx.Client(base_url=self.API, timeout=30, transport=transport, headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "proxer",
            "X-GitHub-Api-Version": "2022-11-28"})

    def call(self, method: str, path: str, body: dict | None = None, missing: bool = False) -> Any:
        try:
            r = self.client.request(method, path, json=body)
        except httpx.HTTPError as e:
            raise SubmitError(f"GitHub did not answer ({type(e).__name__})") from None
        if missing and r.status_code == 404:
            return None
        if r.status_code >= 400:
            try:
                said = str(r.json().get("message", ""))[:200]
            except (ValueError, AttributeError):
                said = ""
            hint = {401: ": the token is not valid", 403: ": the token may not do this (it has to be a classic "
                                                          "token with the scope public_repo)"}.get(r.status_code, "")
            raise SubmitError(f"GitHub answered {r.status_code}{hint}{f' ({said})' if said else ''}")
        return r.json() if r.content else {}

    def submit(self, repo: str, set_id: str, version: str, files: dict[str, str], title: str, text: str) -> str:
        """Put the set on a branch, in the repository itself or in a fork, and open the pull request. Its URL."""
        target = self.call("GET", f"/repos/{repo}")
        base = target["default_branch"]
        head_repo = repo
        if not (target.get("permissions") or {}).get("push"):
            head_repo = self.call("POST", f"/repos/{repo}/forks", {"default_branch_only": True})["full_name"]
            for _ in range(15):  # a fork is made in the background
                if self.call("GET", f"/repos/{head_repo}/git/ref/heads/{base}", missing=True):
                    break
                time.sleep(self.wait)
            else:
                raise SubmitError("GitHub is still making the fork: try again in a minute")
        start = self.call("GET", f"/repos/{repo}/git/ref/heads/{base}")["object"]["sha"]
        folder = f"app-sets/{set_id}"
        there = self.call("GET", f"/repos/{repo}/contents/{folder}?ref={start}", missing=True) or []
        tree = [{"path": f"{folder}/{n}", "mode": "100644", "type": "blob", "content": t} for n, t in files.items()]
        tree += [{"path": f"{folder}/{f['name']}", "mode": "100644", "type": "blob", "sha": None}
                 for f in there if isinstance(f, dict) and f.get("type") == "file" and f["name"] not in files]
        made = self.call("POST", f"/repos/{head_repo}/git/trees", {"base_tree": start, "tree": tree})
        commit = self.call("POST", f"/repos/{head_repo}/git/commits",
                           {"message": title, "tree": made["sha"], "parents": [start]})
        branch = f"app-set/{set_id}-{version}"
        if self.call("GET", f"/repos/{head_repo}/git/ref/heads/{branch}", missing=True):
            self.call("PATCH", f"/repos/{head_repo}/git/refs/heads/{branch}", {"sha": commit["sha"], "force": True})
        else:
            self.call("POST", f"/repos/{head_repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
        head = f"{head_repo.partition('/')[0]}:{branch}"
        if found := self.call("GET", f"/repos/{repo}/pulls?state=open&head={head}"):
            return str(found[0]["html_url"])
        pull = self.call("POST", f"/repos/{repo}/pulls", {"title": title, "body": text, "base": base, "head": head,
                                                          "maintainer_can_modify": head_repo != repo})
        return str(pull["html_url"])
