"""Updates of apps: what an app-install would change about one that runs, and what must not change on the way.

``.proxer/apps-running.json`` remembers per app the set, its version and the images its compose file started, written by
the run that set them up (``installed`` 0: that run did not finish yet). It stays when the app is
removed: its data does too.
"""
from __future__ import annotations

import re
import time
from typing import Any, NamedTuple

from ..models import App
from .appsets import Derived, compose_services
from .imageversions import parse_ref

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


def record(app: App, found: Derived, done: bool = True) -> dict[str, Any]:
    return {"set": app.set, "version": app.version, "images": images_of(found), "installed": time.time() if done else 0}


def same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return all(a.get(k) == b.get(k) for k in ("set", "version", "images"))


def replaced(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """The new record, with what ran before in ``earlier`` (oldest first, ``until`` when)."""
    earlier = list(new.get("earlier", old.get("earlier")) or [])
    if old.get("installed") and not same(old, new):
        earlier.append({k: old.get(k) for k in ("set", "version", "images", "installed")} | {"until": time.time()})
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
