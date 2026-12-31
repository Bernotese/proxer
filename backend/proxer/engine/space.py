"""How full the disks of the machines and the storages of Proxmox are (the step and run ``space-check``).

A check only reads: ``df`` on a machine, the resource list of Proxmox for the storages. What it found is kept in
``.proxer/space.json``::

    {"machines": {"web": {"checked": ..., "error": null, "disks": [{"name": "/", "type": "ext4", "size": ...,
                          "used": ..., "free": ..., "percent": 91, "limit": 85, "low": true}]}},
     "storages": {"checked": ..., "error": null, "disks": [{"name": "local-lvm", ...}]}}

Beside it ``.proxer/space-history.json`` keeps how much was used, a point every few hours for a month, for ``trends``:
in how many days a disk is full when it goes on like this.

A problem is ``new`` when the check before did not have it, so a job that looks every hour reports it once. A disk
counts as solved only MARGIN points below the limit it was reported for: one that moves around the limit is not news
every time, nor one that two jobs watch with different limits.
"""
from __future__ import annotations

import json
import logging
import re
import statistics
import threading
import time
from pathlib import Path
from typing import Any

from ..models import SPACE_LIMIT
from ..statefile import load_json
from .ssh import Connection

log = logging.getLogger(__name__)

MARGIN = 2
DAY = 86400
POINT_EVERY = 5.5 * 3600  # seconds between two points of the history
KEEP_POINTS = 30 * DAY
WINDOW = 14 * DAY  # what a trend is worked out from
MIN_SPAN, MIN_POINTS = 6 * DAY, 7  # with less there is no trend
STALE = 3 * DAY  # a disk nobody looked at for this long has none either
# Local file systems only: a network share that hangs must not hold up the check. BusyBox knows no -l.
SCRIPT = """export LC_ALL=C
out=$(timeout 20 df -PkTl 2>/dev/null)
[ -n "$out" ] || out=$(timeout 20 df -PkT 2>/dev/null)
printf '%s\\n' "$out"
"""
ROW = re.compile(r"^(\S.*?)\s+(\S+)\s+(\d+)\s+(\d+)\s+(-?\d+)\s+(?:\d+%|-)\s+(/.*)$")
# In memory, read-only by nature (always 100% full), or somebody else's disk.
NOT_A_DISK = re.compile(r"^(tmpfs|devtmpfs|ramfs|overlay|aufs|squashfs|iso9660|udf|erofs|efivarfs|fuse.*|nfs4?|cifs|"
                        r"smb3?|9p|virtiofs|ceph|none|rootfs)$")


def percent(used: int, free: int) -> int:
    """Used of what can be used, as df counts it: blocks reserved for root are neither. Rounded down, so that 85
    means at least 85."""
    return int(used * 100 / (used + free)) if used + free > 0 else 0


def parse_df(text: str) -> list[dict[str, Any]]:
    """The disks in the output of ``df -PkT``, each once: subvolumes and datasets share the space of theirs."""
    found: dict[tuple, dict[str, Any]] = {}
    for line in text.splitlines():
        m = ROW.match(line.rstrip())
        if not m or NOT_A_DISK.match(m[2]) or int(m[3]) == 0:
            continue
        device, kind, size, used, mount = m[1], m[2], int(m[3]) * 1024, int(m[4]) * 1024, m[6]
        free = max(0, int(m[5])) * 1024
        row = {"name": mount, "type": kind, "size": size, "used": used, "free": free, "percent": percent(used, free)}
        key = (device.split("/")[0], free) if kind == "zfs" else (device,)
        row["id"] = f"zfs:{key[0]}:{mount}" if kind == "zfs" else mount
        old = found.get(key)
        if old is None or (used > old["used"] if kind == "zfs" else len(mount) < len(old["name"])):
            found[key] = row
    # Which dataset stands for a pool changes with what they use; the pool is the same disk all the time. A dataset
    # with a quota has free space of its own and stays a disk of its own.
    pools: dict[str, dict[str, Any]] = {}
    for (device, *_), row in found.items():
        if row["type"] == "zfs" and row["free"] >= pools.get(device, row)["free"]:
            pools[device] = row
    for device, row in pools.items():
        row["id"] = f"zfs:{device}"
    return sorted(found.values(), key=lambda d: d["name"])


def ask(conn: Connection) -> tuple[list[dict[str, Any]], str | None]:
    """(the disks of a machine, why they could not be read)."""
    res = conn.run(SCRIPT, timeout=60)
    disks = parse_df(res.out)
    if disks:
        return disks, None
    if res.rc in (124, 255):
        return [], "not reachable over SSH"
    return [], "df shows no disk"


def storages(resources: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """(the storages of every node, those that do not say how full they are). A shared one counts once."""
    rows: dict[str, dict[str, Any]] = {}
    silent: set[str] = set()
    alone = len({r.get("node") for r in resources if r.get("type") == "storage"}) < 2
    for r in resources:
        if r.get("type") != "storage" or not r.get("storage"):
            continue
        name = str(r["storage"]) if r.get("shared") or alone else f"{r.get('node')}/{r['storage']}"
        size, used = int(r.get("maxdisk") or 0), int(r.get("disk") or 0)
        if r.get("status") != "available" or not size:
            silent.add(name)
            continue
        free = max(0, size - used)
        rows[name] = {"name": name, "type": str(r.get("plugintype") or ""), "size": size, "used": used, "free": free,
                      "percent": percent(used, free)}
    return sorted(rows.values(), key=lambda d: d["name"]), sorted(silent - rows.keys())


def _rate(points: list[list[float]]) -> float:
    """Bytes per second, as the median over all pairs: a few odd points do not move it."""
    return statistics.median((b[1] - a[1]) / (b[0] - a[0]) for n, a in enumerate(points) for b in points[n + 1:]
                             if b[0] > a[0])


def days_left(points: list[list[float]], now: float) -> float | None:
    """In how many days the disk is full, None without a clear trend. ``points``: [time, used, what can be used].
    Every third of the time has to show the growth: one big download is no trend, nor is what has stopped since."""
    points = [p for p in points if p[0] > now - WINDOW]
    if not points or now - points[-1][0] > STALE:
        return None
    total = points[-1][2]
    start = next((n + 1 for n in range(len(points) - 1, -1, -1) if abs(points[n][2] - total) > total * 0.01), 0)
    points = points[start:]  # it was resized before
    span = points[-1][0] - points[0][0]
    if len(points) < MIN_POINTS or span < MIN_SPAN:
        return None
    rate = _rate(points)
    if rate <= 0:
        return None
    for n in range(3):
        low, high = points[0][0] + span * n / 3 - 3600, points[0][0] + span * (n + 1) / 3 + 3600
        part = [p for p in points if low <= p[0] <= high]
        if len(part) < 2 or _rate(part) < rate / 4:
            return None
    return max(0.0, total - points[-1][1]) / rate / DAY


class SpaceState:
    _lock = threading.Lock()  # one for all: the store forgets a machine through an object of its own

    def __init__(self, path: Path):
        self.path = path
        self.history = path.with_name("space-history.json")

    def load(self) -> dict[str, Any]:
        data = load_json(self.path, {})
        return {"machines": data.get("machines") or {}, "storages": data.get("storages") or None}

    def _save(self, data: dict[str, Any], path: Path | None = None) -> None:
        path = path or self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)

    def _points(self) -> dict[str, Any]:
        data = load_json(self.history, {})
        return {"machines": data.get("machines") or {}, "storages": data.get("storages") or {}}

    def _remember(self, machine: str | None, disks: list[dict[str, Any]], now: float) -> None:
        """A point per disk, when the last one is old enough. The caller holds the lock."""
        data = self._points()
        rows = data["storages"] if machine is None else data["machines"].setdefault(machine, {})
        changed = False
        for d in disks:
            if "used" not in d or "free" not in d:
                continue
            points = rows.setdefault(d.get("id", d["name"]), [])
            if points and 0 <= now - points[-1][0] < POINT_EVERY:
                continue
            # after the clock was set back a point may lie ahead: it would be the last one for good
            points[:] = [p for p in points if now - KEEP_POINTS < p[0] < now]
            points.append([round(now), d["used"], d["used"] + d["free"]])
            changed = True
        for key in [k for k, p in rows.items() if p and p[-1][0] < now - KEEP_POINTS]:
            del rows[key]
            changed = True
        if changed:
            self._save(data, self.history)

    def sample(self, disks: list[dict[str, Any]], now: float | None = None) -> None:
        """How full the storages of Proxmox are, from somebody who has asked anyway: only for the trend."""
        with self._lock:
            self._remember(None, disks, now or time.time())

    def trends(self, now: float | None = None) -> dict[str | None, dict[str, float]]:
        """machine (None: the storages of Proxmox) -> disk (its ``id``, or the name) -> days until it is full."""
        now, data = now or time.time(), self._points()
        out: dict[str | None, dict[str, float]] = {}
        for machine, rows in ((None, data["storages"]), *data["machines"].items()):
            for key, points in rows.items():
                if (days := days_left(points, now)) is not None:
                    out.setdefault(machine, {})[key] = days
        return out

    def forget(self, name: str) -> None:
        with self._lock:
            data = self.load()
            if data["machines"].pop(name, None) is not None:
                self._save(data)
            points = self._points()
            if points["machines"].pop(name, None) is not None:
                self._save(points, self.history)

    def rename(self, old: str, new: str) -> None:
        with self._lock:
            data = self.load()
            if old in data["machines"]:
                data["machines"][new] = data["machines"].pop(old)
                self._save(data)
            points = self._points()
            if old in points["machines"]:
                points["machines"][new] = points["machines"].pop(old)
                self._save(points, self.history)

    def record(self, machine: str | None, disks: list[dict[str, Any]], error: str | None,
               limit: int = SPACE_LIMIT) -> dict[str, Any]:
        """Keep what a check found (``machine`` None: the storages) and return it, with ``new`` on every problem the
        check before did not have. An error leaves the disks as they were read last."""
        with self._lock:
            data = self.load()
            old = (data["machines"].get(machine) if machine is not None else data["storages"]) or {}
            before = {d.get("id", d["name"]): d for d in old.get("disks") or []}
            rows, new = [], []
            for d in disks:
                was = before.get(d.get("id", d["name"])) or {}
                known, full = bool(was.get("low")), d["percent"] >= limit
                told = int(was.get("limit") or limit)  # the limit it was reported for
                low = full or (known and d["percent"] > told - MARGIN)
                rows.append({**d, "limit": min(told, limit) if known and low else limit, "low": low})
                if full and not known:
                    new.append(d["name"])
            now = time.time()
            entry = {"checked": now, "read": now if error is None else old.get("read"), "error": error,
                     "disks": rows if error is None else list(old.get("disks") or [])}
            if machine is None:
                data["storages"] = entry
            else:
                data["machines"][machine] = entry
            self._save(data)
            if error is None:
                self._remember(machine, disks, now)
        return {"error": error, "new_error": bool(error) and not old.get("error"),
                "disks": [{**d, "full": d["percent"] >= limit, "new": d["name"] in new} for d in rows]}
