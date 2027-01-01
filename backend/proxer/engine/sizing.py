"""Does a machine have the size its work needs: what it used over the last weeks, and a better size.

Two sources, as neither is enough:

* **Proxmox** keeps the load of every guest for weeks (``rrddata``): the mean and the highest minute of each step, steps
  of 30 minutes on Proxmox VE 9 and of 12 hours on 8. That is all there is to know about the CPU. Its memory of a VM
  counts the file cache of the guest as used, so there it is only an upper limit: a VM that reads files looks full. For
  a container it leaves the cache out.
* **The machine** says what its memory is really needed for (``MemAvailable``). Nobody keeps that, so Proxer asks every
  few minutes (``SizingMonitor``) and keeps the highest value of six hours each, for a month, in
  ``.proxer/sizing.json``::

    {"web": {"checked": ..., "error": null, "oom": {"count": 0, "last": null},
             "points": [[start, highest used, sum of used, answers, total, highest swap used], ...]}}

``advise`` turns both into a proposal. It is careful where a mistake hurts: too little memory ends programs, too few
cores only make them slower. Without enough days, or with a number that cannot be trusted, it proposes nothing.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..statefile import load_json
from .ssh import Connection

MB, GB, DAY = 1 << 20, 1 << 30, 86400
WINDOW = 30 * DAY
SLOT = 6 * 3600  # one point of the history in sizing.json
MIN_DAYS = 7.0  # of a running machine, before it is called too large
GROW_DAYS = 2.0  # before it is called too small
ROOM = 1.3  # memory: this much more than the highest use, and RESERVE
RESERVE = 256 * MB
SMALLER = 0.75  # a proposal above this share of today's size is not worth a restart
LEAST_SAVING = 512  # MB
FULL = 0.9  # of the memory
BUSY = 0.8  # of the cores, in the mean of a step
BUSY_SHARE = 0.1  # of the time
FEWEST_CORES = 2  # unused cores cost next to nothing, so nobody is sent below
FLOOR_VM, FLOOR_CT = 1024, 256  # MB

# In a container /proc/vmstat counts for the whole host, its own cgroup does not. A VM has no such file at the root.
PROBE = """export LC_ALL=C
grep -E '^(MemTotal|MemAvailable|SwapTotal|SwapFree):' /proc/meminfo
if [ -r /sys/fs/cgroup/memory.events ]; then grep '^oom_kill ' /sys/fs/cgroup/memory.events
else grep '^oom_kill ' /proc/vmstat; fi
echo "uptime $(cut -d. -f1 /proc/uptime)"
"""


@dataclass(frozen=True)
class Sample:
    total: int  # bytes
    used: int  # without what the system gives back at once, like the file cache
    swap: int
    oom: int  # programs ended for want of memory since the start
    uptime: int


def parse_probe(text: str) -> Sample | None:
    found = {m[1]: int(m[2]) for m in re.finditer(r"^(\w+):?\s+(\d+)", text, re.M)}
    if not found.get("MemTotal") or "MemAvailable" not in found:
        return None
    return Sample(total=found["MemTotal"] * 1024, used=max(0, found["MemTotal"] - found["MemAvailable"]) * 1024,
                  swap=max(0, found.get("SwapTotal", 0) - found.get("SwapFree", 0)) * 1024,
                  oom=found.get("oom_kill", 0), uptime=found.get("uptime", 0))


def ask(conn: Connection) -> tuple[Sample | None, str | None]:
    """(the memory of a machine now, why it could not be read)."""
    res = conn.run(PROBE, timeout=30)
    if got := parse_probe(res.out):
        return got, None
    return None, "not reachable over SSH" if res.rc in (124, 255) else "it does not say how much memory it uses"


class SizingState:
    _lock = threading.Lock()  # one for all: the store forgets a machine through an object of its own

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict[str, dict[str, Any]]:
        return {n: r for n, r in load_json(self.path, {}).items() if isinstance(r, dict)}

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(self.path)

    def record(self, name: str, sample: Sample | None, error: str | None = None, now: float | None = None) -> None:
        now = now or time.time()
        with self._lock:
            data = self.load()
            row = data.setdefault(name, {})
            row.update(checked=now, error=error)
            if sample:
                oom = row.get("oom") or {}
                before = int(oom.get("count") or 0)
                # the counter begins at 0 with every start of the machine
                new = sample.oom > before or (0 < sample.oom and now - sample.uptime > (row.get("read") or 0))
                if not row.get("read") and sample.uptime > WINDOW:
                    new = False  # the first look: it can be from long ago
                row["oom"] = {"count": sample.oom, "last": now if new else oom.get("last")}
                row["read"] = now
                start = int(now // SLOT * SLOT)
                # after the clock was set back a point may lie ahead: it would be the last one for good
                points = [p for p in row.get("points") or [] if now - WINDOW - SLOT < p[0] <= start]
                if not points or points[-1][0] != start:
                    points.append([start, 0, 0, 0, sample.total, 0])
                p = points[-1]
                points[-1] = [start, max(p[1], sample.used), p[2] + sample.used, p[3] + 1, sample.total,
                              max(p[5], sample.swap)]
                row["points"] = points
            self._save(data)

    def forget(self, name: str) -> None:
        with self._lock:
            data = self.load()
            if data.pop(name, None) is not None:
                self._save(data)

    def rename(self, old: str, new: str) -> None:
        with self._lock:
            data = self.load()
            if old in data:
                data[new] = data.pop(old)
                self._save(data)


@dataclass(frozen=True)
class Load:
    """One step of the history Proxmox keeps, while the machine ran."""
    at: float
    span: float  # seconds
    cores: float  # it had
    cpu: float  # 0..1 of them, in the mean
    peak: float  # 0..1, its highest minute
    memory: int  # bytes, at most in this step
    total: int


def loads(mean: Iterable[dict], highest: Iterable[dict], now: float) -> list[Load]:
    """What ``rrddata`` says, once as AVERAGE and once as MAX. A step without values: the machine was off."""
    top = {r.get("time"): r for r in highest}
    rows = sorted((r for r in mean if r.get("time")), key=lambda r: r["time"])
    out = []
    for n, r in enumerate(rows):
        # installations that came from 8 have long steps first and short ones after
        span = (rows[n + 1]["time"] - r["time"]) if n + 1 < len(rows) else (r["time"] - rows[n - 1]["time"] if n else 0)
        if r.get("cpu") is None or not r.get("maxcpu") or r["time"] < now - WINDOW:
            continue
        m = top.get(r["time"]) or r
        cpu = float(r["cpu"])
        out.append(Load(float(r["time"]), float(span), float(r["maxcpu"]), cpu, max(cpu, float(m.get("cpu") or 0)),
                        int(float(m.get("mem") or r.get("mem") or 0)), int(float(r.get("maxmem") or 0))))
    return out


def quantile(values: list[float], share: float) -> float:
    """The value that this share of them does not exceed."""
    values = sorted(values)
    return values[max(0, math.ceil(share * len(values)) - 1)] if values else 0.0


def round_memory(mb: float) -> int:
    """Up to a size people give a machine."""
    for upto, step in ((1024, 256), (4096, 512), (8192, 1024), (16384, 2048), (32768, 4096)):
        if mb <= upto:
            return math.ceil(mb / step) * step
    return math.ceil(mb / 8192) * 8192


@dataclass
class Floor:
    """What the software on the machine asks for at least, and who says so."""
    cores: int = 0
    cores_by: str = ""
    memory_mb: int = 0
    memory_by: str = ""

    def raise_to(self, by: str, cores: int = 0, memory_mb: int = 0) -> None:
        if cores > self.cores:
            self.cores, self.cores_by = cores, by
        if memory_mb > self.memory_mb:
            self.memory_mb, self.memory_by = memory_mb, by


@dataclass
class Advice:
    state: str = "fits"  # smaller, larger, mixed (one of each), fits, early (too few days), unknown
    cores: int | None = None  # proposed, None: leave it
    memory_mb: int | None = None
    reasons: list[str] = field(default_factory=list)
    days: float = 0.0
    cpu: dict[str, float] | None = None  # cores used: mean, high (the highest minutes); busy
    memory: dict[str, Any] | None = None  # bytes: mean, highest; exact; days
    open: bool = False  # whether it needs less memory is not known: Proxmox counts the file cache, the machine is not
    # asked or not for long enough


def size(mb: float) -> str:
    return f"{mb / 1024:.1f}".removesuffix(".0") + " GB" if mb >= 1024 else f"{round(mb)} MB"


def _cpu(a: Advice, cores: int, rows: list[Load], floor: Floor, most: int) -> None:
    used, tops = [r.cpu * r.cores for r in rows], [r.peak * r.cores for r in rows]
    weight = sum(r.span for r in rows) or 1
    high = quantile(tops, 0.99)
    # only what it did with at least the cores it is meant to have says that those are too few
    full = [r for r in rows if r.cores >= cores]
    busy = sum(r.span for r in full if r.cpu >= BUSY) / (sum(r.span for r in full) or 1)
    a.cpu = {"mean": sum(r.cpu * r.cores * r.span for r in rows) / weight, "high": high, "busy": busy}
    if busy >= BUSY_SHARE and sum(r.span for r in full) >= GROW_DAYS * DAY:
        want = max(cores + 1, math.ceil(cores * 1.5))
        want = min(want, most) if most else want
        if want > cores:
            a.cores = want
            a.reasons.append(f"Its cores are over {BUSY:.0%} busy {busy:.0%} of the time.")
        else:
            a.reasons.append("Its cores are busy for long, and the node has no more.")
        return
    want = max(math.ceil(high / 0.8), math.ceil(quantile(used, 0.95) / 0.5), FEWEST_CORES)
    if a.days < MIN_DAYS or want >= cores:
        return
    if floor.cores > want:
        want = floor.cores
        a.reasons.append(f"{floor.cores_by} asks for at least {floor.cores} CPU.")
    if want < cores:
        a.cores = want
        a.reasons.append(f"Uses {high:.1f} of its {cores} CPU at the most.")


def advise(*, cores: int, memory_mb: int, container: bool, rows: list[Load], own: dict[str, Any] | None = None,
           floor: Floor | None = None, most_cores: int = 0, now: float | None = None) -> Advice:
    """``cores``, ``memory_mb``: the size in the spec. ``rows``: from Proxmox. ``own``: the machine's entry in
    sizing.json. ``most_cores``: of the node."""
    now, floor = now or time.time(), floor or Floor()
    a = Advice(days=sum(r.span for r in rows) / DAY)
    if rows:
        _cpu(a, cores, rows, floor, most_cores)

    points = [p for p in (own or {}).get("points") or [] if p[0] > now - WINDOW and p[3]]
    own_days = len(points) * SLOT / DAY
    oom = ((own or {}).get("oom") or {}).get("last") or 0
    oom = oom if oom > now - WINDOW else 0
    upper = max((r.memory for r in rows), default=0)
    exact = bool(points) and (container or own_days >= MIN_DAYS)
    if points:
        peak = max(p[1] for p in points)
        mean = sum(p[2] for p in points) / sum(p[3] for p in points)
        if container:  # both say the same, and Proxmox looks every few seconds
            peak = max(peak, upper)
        a.memory = {"mean": mean, "high": peak, "exact": True, "days": own_days}
    elif upper:
        peak = upper
        a.memory = {"mean": sum(r.memory * r.span for r in rows) / (sum(r.span for r in rows) or 1), "high": upper,
                    "exact": container, "days": a.days}
        exact = container
    else:
        peak = 0
    need = round_memory((peak * ROOM + RESERVE) / MB)

    # too small: seen on the machine itself, more than once, and with at least the memory it is meant to have
    full = [p for p in points if p[1] >= FULL * p[4] and p[4] >= 0.85 * memory_mb * MB]
    if container:
        full += [r for r in rows if r.total >= 0.99 * memory_mb * MB and r.memory >= FULL * r.total]
    tight = bool(oom) and peak >= 0.8 * memory_mb * MB
    days = max(own_days, a.days if container else 0)
    if (len(full) >= 2 or tight) and days >= (GROW_DAYS if not tight else 0) and need > memory_mb:
        a.memory_mb = need
        a.reasons.append(f"Needed {size(peak / MB)} of its {size(memory_mb)} memory.")
        if oom:
            a.reasons.append("A program was ended because the memory was full.")
    elif peak and a.days >= MIN_DAYS:
        # without enough answers of the machine itself the number of Proxmox counts: it can only be too high
        high = peak if exact else max(peak, upper)
        want = max(round_memory((high * ROOM + RESERVE) / MB), FLOOR_CT if container else FLOOR_VM)

        def worth(mb: int) -> bool:
            return mb <= SMALLER * memory_mb and memory_mb - mb >= LEAST_SAVING

        if worth(want):
            if oom:
                want = memory_mb
                a.reasons.append("A program was ended for want of memory, maybe by the limit of a container. "
                                 "The memory stays as it is.")
            elif floor.memory_mb > want:
                want = floor.memory_mb
                a.reasons.append(f"{floor.memory_by} asks for at least {size(floor.memory_mb)} of memory.")
        if worth(want):
            a.memory_mb = want
            a.reasons.append(f"Needed {size(high / MB)} of its {size(memory_mb)} memory at the most.")

    moves = {(new > old) for new, old in ((a.cores, cores), (a.memory_mb, memory_mb)) if new is not None}
    if moves:
        a.state = "mixed" if len(moves) == 2 else "larger" if True in moves else "smaller"
    elif not rows and not points:
        a.state = "unknown"
    elif a.days < MIN_DAYS:
        a.state = "early"
    if a.memory_mb is None and a.days >= MIN_DAYS and a.memory and not exact \
            and memory_mb - LEAST_SAVING >= max(FLOOR_VM, floor.memory_mb):
        a.open = True
        a.state = "early" if a.state == "fits" and points else a.state
    return a
