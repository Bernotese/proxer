"""Updates of apps: what an app-install would change about one that runs, and what must not change on the way.

``.proxer/apps-running.json`` remembers per app the set, its version and the images its compose file started, written by
the run that set them up (``installed`` 0: that run did not finish yet). It stays when the app is
removed: its data does too.

``parts`` in it: the app's own modules that were set up, or begun, on its machine. One that the answers switch off stays
there, marked ``off``, until its `remove` steps have run (``leftovers``), whatever happens in between: a run that breaks
off, another answer, a new version without the module.
"""
from __future__ import annotations

import re
import time
from typing import Any, NamedTuple

from ..models import App, ModuleSelection
from .appsets import Derived, Placed, compose_services
from .imageversions import parse_ref
from .modules import Module, base_id

BACKUP_AGE = 24 * 3600
EARLIER = 20  # versions that ran before, per app: a restored backup may bring one of them back
DATABASES = {"postgres": "PostgreSQL", "mariadb": "MariaDB", "mysql": "MySQL", "mongo": "MongoDB"}


class Update(NamedTuple):
    before: str  # the version that runs
    images: list[tuple[str, str, str]]  # (service, image that runs, image that comes)
    jumps: list[str]  # databases that would start with another major version

    @property
    def text(self) -> str:
        return ", ".join(f"{s}: {_short(a)} -> {_short(b)}" for s, a, b in self.images)


def _short(image: str) -> str:
    return image.partition("@")[0].rsplit("/", 1)[-1] or "none"


def images_of(found: Derived) -> dict[str, str]:
    return {f"{s['module']}/{s['service']}": s["image"] for s in compose_services(found.modules)}


def _database(image: str) -> tuple[str, int | None]:
    """(the kind of database an image is, its major version when the tag says it)."""
    repo, _, tag = _short(image).partition(":")
    if re.search(r"backup|exporter|admin", repo):
        return "", None
    kind = "postgres" if re.search("pgvector|postgis|timescale", repo) else \
        next((k for k in DATABASES if k in repo.lower()), "")
    m = re.search(r"\bpg(\d+)", tag) or re.match(r"v?(\d+)", tag)
    return kind, int(m[1]) if m else None


def compare(running: dict[str, Any] | None, app: App, found: Derived) -> Update | None:
    """What changes about an app that runs. None: it does not run yet, or nothing of this changes."""
    if not running or running.get("set") != app.set:
        return None
    was, now = dict(running.get("images") or {}), images_of(found)
    for k, image in was.items():  # a record from before variables were filled in: a/web:${VERSION}
        ref = parse_ref(now.get(k, ""))
        if "$" in image and ref and ref.name not in app.images:
            was[k] = now[k]
    images = [(k.rpartition("/")[2], was.get(k, ""), now.get(k, "")) for k in dict.fromkeys([*was, *now])
              if was.get(k) != now.get(k)]
    if not images and running.get("version") == app.version:
        return None
    jumps = []
    for service, a, b in images:
        (kind, old), (other, new) = _database(a), _database(b)
        if kind and kind == other and old is not None and new is not None and old != new:
            jumps.append(f"{service}: {DATABASES[kind]} {old} -> {new}")
    return Update(str(running.get("version") or ""), images, jumps)


def jump_error(update: Update) -> str:
    return (f"the database would change its major version ({'; '.join(update.jumps)}). Its data does not move by "
            "itself, so Proxer does not start it. Stay on the version that runs, or move the data by hand")


def record(app: App, found: Derived, left: list[Placed] | None = None, done: bool = True) -> dict[str, Any]:
    """``left``: the parts that are switched off and still there (Store.app_leftovers)."""
    return {"set": app.set, "version": app.version, "images": images_of(found), "installed": time.time() if done else 0,
            "parts": parts_of(app, found, left or [])}


def parts_of(app: App, found: Derived, left: list[Placed]) -> dict[str, dict[str, Any]]:
    """What is on the machine once the app's modules have run. The inputs are kept for the `remove` steps."""
    return {p.module.key: {"inputs": p.module.inputs, "off": True} for p in left} | {
        p.module.key: {"inputs": p.module.inputs} for p in found.own if p.machine == app.machine}


def leftovers(app: App, found: Derived, running: dict[str, Any] | None) -> list[Placed]:
    """Modules of the app that were set up on its machine and are switched off now, in the order they were set up."""
    if not running or running.get("set") != app.set or (running.get("removed") and "parts" not in running):
        return []
    now, off = {m.key for m in found.modules}, {p.module.key: p.module for p in found.off}
    # a record from before there were parts: every module of the set was there then
    parts = running.get("parts", {key: {"inputs": m.inputs} for key, m in off.items()})
    return [Placed(app.machine, ModuleSelection(id=base_id(key), instance=key.partition("@")[2] or None,
                                                inputs=p.get("inputs") or {}))
            for key, p in parts.items() if key not in now and (key in off or p.get("off"))]


def switched_off(running: dict[str, Any], left: list[Placed]) -> dict[str, Any]:
    """The record once the app is saved without these parts: they are remembered, whatever its set has later."""
    keys = {p.module.key for p in left}
    return running | {"parts": {k: p | ({"off": True} if k in keys else {}) for k, p in running["parts"].items()}} \
        if "parts" in running else running


def needed_by(left: list[Placed], stay: list[str], mods: dict[str, Module]) -> list[str]:
    """Why these parts cannot go: something that stays on the machine (``stay``, keys) needs them."""
    there = {base_id(k) for k in stay}
    return [f"'{p.module.key}' cannot be switched off: {', '.join(users)} on {p.machine} needs it" for p in left
            if p.module.id not in there
            and (users := [k for k in stay if k in mods and p.module.id in mods[k].requires])]


def same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return same_version(a, b) and ("parts" not in a or "parts" not in b or a["parts"].keys() == b["parts"].keys())


def same_version(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return all(a.get(k) == b.get(k) for k in ("set", "version", "images"))


def replaced(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """The new record, with what ran before in ``earlier`` (oldest first, ``until`` when)."""
    earlier = list(new.get("earlier", old.get("earlier")) or [])
    if old.get("installed") and not same(old, new):
        kept = {k: old[k] for k in ("set", "version", "images", "installed", "parts") if k in old}
        earlier.append(kept | {"until": time.time()})
    return {**new, "earlier": earlier[-EARLIER:]} if earlier else new


def at(running: dict[str, Any], when: float) -> dict[str, Any] | None:
    """The record of what ran at that time, when it is another one than now."""
    was = min((e for e in running.get("earlier") or [] if e["until"] > when), key=lambda e: e["until"], default=None)
    return None if was is None or same(was, running) else {k: v for k, v in was.items() if k != "until"}


def backed_up(running: dict[str, Any], app: App, update: Update) -> dict[str, Any]:
    """The record after the backup for this update."""
    return {**running, "update": {"target": _target(app, update), "backup": time.time()}}


def has_backup(running: dict[str, Any], app: App, update: Update) -> bool:
    """Is the backup for this update there, from an earlier try of today? After a day the app has moved on."""
    was = running.get("update") or {}
    return was.get("target") == _target(app, update) and time.time() - was.get("backup", 0) < BACKUP_AGE


def _target(app: App, update: Update) -> dict[str, Any]:
    return {"version": app.version, "images": [list(i) for i in update.images]}
