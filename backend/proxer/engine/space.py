"""How full the disks of the machines and the storages of Proxmox are (the step and run ``space-check``).

A check only reads: ``df`` on a machine, the resource list of Proxmox for the storages. What it found is kept in
``.proxer/space.json``::

    {"machines": {"web": {"checked": ..., "error": null, "disks": [{"name": "/", "type": "ext4", "size": ...,
                          "used": ..., "free": ..., "percent": 91, "limit": 85, "low": true}]}},
     "storages": {"checked": ..., "error": null, "disks": [{"name": "local-lvm", ...}]}}

A problem is ``new`` when the check before did not have it, so a job that looks every hour reports it once. A disk
counts as solved only MARGIN points below the limit it was reported for: one that moves around the limit is not news
every time, nor one that two jobs watch with different limits.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any

from ..models import SPACE_LIMIT
from ..statefile import load_json
from .ssh import Connection

log = logging.getLogger(__name__)

MARGIN = 2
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


class SpaceState:
    _lock = threading.Lock()  # one for all: the store forgets a machine through an object of its own

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict[str, Any]:
        data = load_json(self.path, {})
        return {"machines": data.get("machines") or {}, "storages": data.get("storages") or None}

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(self.path)

    def forget(self, name: str) -> None:
        with self._lock:
            data = self.load()
            if data["machines"].pop(name, None) is not None:
                self._save(data)

    def rename(self, old: str, new: str) -> None:
        with self._lock:
            data = self.load()
            if old in data["machines"]:
                data["machines"][new] = data["machines"].pop(old)
                self._save(data)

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
        return {"error": error, "new_error": bool(error) and not old.get("error"),
                "disks": [{**d, "full": d["percent"] >= limit, "new": d["name"] in new} for d in rows]}
