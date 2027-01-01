"""The page Optimization (GET, POST /api/sizing): the load of every VM and container over the last weeks, a better size
where there is one, and the sizes somebody takes over. What counts as too large or too small is in engine/sizing.py.

``SizingMonitor`` asks the machines how much memory they need, in a thread of its own like the service checks. The
history of Proxmox is asked when the page is opened and kept for some minutes.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError

from . import auditlog
from .access import Machines, need
from .engine import EngineError, sizing
from .engine.modules import base_id
from .engine.service import Engine
from .engine.sizing import GB, Advice, Floor, Load
from .models import VM
from .proxmox import ProxmoxClient, ProxmoxError, match_vm
from .store import Change, Store

log = logging.getLogger(__name__)

TTL = 600.0  # how long the history of a machine counts as new: its steps are half an hour
SLOT = sizing.WINDOW / 60  # seconds per point of the small charts
# A step of a module that looks at the memory before it goes on ("needs 4 GB"): `when: facts.memory_mb < 3500`.
WANTS_RE = re.compile(r"facts\.memory_mb\s*<\s*(\d+)")
AI_CORES, AI_MEMORY = 4, 3072  # of the container with the model (ai/switch.py makes it)


class SizingMonitor:
    """Asks every running VM and container how much memory it needs, every ``sizing_interval_min`` minutes. Not a run:
    it changes nothing, and a machine that a run works on is left alone (``busy``)."""

    def __init__(self, store: Store, engine: Engine, busy: Callable[[str], bool], tick: float = 30.0):
        self.store, self.engine, self.busy, self.tick = store, engine, busy, tick
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._asked: dict[str, float] = {}

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="proxer-sizing")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.tick):
            try:
                self.run_due()
            except Exception as e:
                log.warning("reading the memory of the machines failed: %s", type(e).__name__, exc_info=True)

    def run_due(self, now: float | None = None) -> list[str]:
        """Ask every machine that is due; returns their names."""
        minutes = self.store.load_settings().sizing_interval_min
        if not minutes:
            return []
        now = now or time.time()
        known = self.engine.sizing_state.load()
        due = []
        for vm in self.store.list_vms():
            last = max((known.get(vm.name) or {}).get("checked") or 0, self._asked.get(vm.name, 0))
            if vm.vmid and vm.started and not vm.appliance and not 0 <= now - last < minutes * 60 - self.tick / 2 \
                    and not self.busy(vm.name):
                due.append(vm)
                self._asked[vm.name] = now
        if due:
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="proxer-sizing") as pool:
                list(pool.map(self._one, due))
        return [vm.name for vm in due]

    def _one(self, vm: VM) -> None:
        try:
            conn, left_alone, down = self.engine.reach(vm)
            if left_alone:
                return
            sample, error = sizing.ask(conn) if conn else (None, down)
            now = self.store.try_vm(vm.name)
            if now and now.vmid == vm.vmid:  # not renamed, removed or built anew meanwhile
                self.engine.sizing_state.record(vm.name, sample, error)
        except Exception as e:
            log.warning("%s: its memory could not be read: %s", vm.name, type(e).__name__, exc_info=True)


class Sizing:
    def __init__(self, store: Store, engine: Engine):
        self.store, self.engine = store, engine
        self._lock = threading.Lock()
        self._kept: dict[tuple[str, int], tuple[float, list[Load]]] = {}

    def _loads(self, c: ProxmoxClient, row: dict, now: float) -> list[Load]:
        """The last 30 days of a machine, from Proxmox."""
        key = (str(row["node"]), int(row["vmid"]))
        with self._lock:
            kept = self._kept.get(key)
        if kept and 0 <= now - kept[0] < TTL:
            return kept[1]
        kind = "lxc" if row.get("type") == "lxc" else "qemu"
        mean, highest = (c.get(f"/nodes/{key[0]}/{kind}/{key[1]}/rrddata", timeframe="month", cf=cf) or []
                         for cf in ("AVERAGE", "MAX"))
        rows = sizing.loads(mean, highest, now)
        with self._lock:
            self._kept[key] = (now, rows)
            self._kept = {k: v for k, v in self._kept.items() if now - v[0] < 2 * TTL}
        return rows

    def _floors(self, vms: list[VM]) -> dict[str, Floor]:
        """What the apps and modules on each machine ask for."""
        out = {vm.name: Floor() for vm in vms}
        for app in self.store.list_apps():
            if app.machine in out and (found := self.store.get_set(app.set, app.version)) and found.spec \
                    and (m := found.spec.machine):
                out[app.machine].raise_to(app.name or app.id, m.cores, m.memory_mb)
        mods, baseline = self.store.modules(), self.store.load_baseline()
        for vm in vms:
            for key, _, _ in self.store.selections(vm, baseline):
                if mod := mods.get(base_id(key)):
                    asked = [int(n) for st in mod.steps for n in WANTS_RE.findall(str(st.get("when") or ""))]
                    if asked:  # a machine shows a little less memory than it was given
                        out[vm.name].raise_to(mod.name, memory_mb=sizing.round_memory(max(asked) * 1.05))
        if (name := self.store.load_settings().ai.machine) in out:
            out[name].raise_to("The model of the AI mode", AI_CORES, AI_MEMORY)
        return out

    def report(self, sees: Callable[[str | None], bool]) -> dict[str, Any]:
        now, settings = time.time(), self.store.load_settings()
        vms = [vm for vm in self.store.list_vms() if sees(vm.name)]
        known, floors, outputs = self.engine.sizing_state.load(), self._floors(vms), self.store.load_outputs()
        view = self.engine.status.cluster(settings)
        error = None if view.ok else view.error
        cores_of = {str(r.get("node")): int(r.get("maxcpu") or 0) for r in view.usage if r.get("type") == "node"}
        found = {vm.name: match_vm(vm, (outputs.get(vm.name) or {}).get("vm_id"), view.guests, settings.default_node)
                 for vm in vms}
        rows: dict[str, list[Load]] = {}
        failed: dict[str, str] = {}
        if view.ok and any(found.values()):
            try:
                c = self.engine.client(timeout=15)
            except (ProxmoxError, EngineError) as e:
                error = str(e)
            else:
                def one(name: str) -> None:
                    try:
                        rows[name] = self._loads(c, found[name] or {}, now)
                    except ProxmoxError as e:
                        failed[name] = str(e)
                try:
                    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="proxer-sizing") as pool:
                        list(pool.map(one, [n for n, r in found.items() if r]))
                finally:
                    c.close()
        out = []
        for vm in vms:
            own, guest = known.get(vm.name) or {}, found[vm.name] or {}
            a = sizing.advise(cores=vm.cores, memory_mb=vm.memory_mb, container=vm.is_container,
                              rows=rows.get(vm.name, []), own=own, floor=floors[vm.name],
                              most_cores=cores_of.get(str(guest.get("node")), 0), now=now)
            if view.ok and not guest:
                a = Advice(state="unknown", reasons=["Not on Proxmox yet."])
            out.append({
                "name": vm.name, "type": vm.type, "node": guest.get("node"), "state": a.state, "cores": vm.cores,
                "memory_mb": vm.memory_mb,
                "suggested": {"cores": a.cores, "memory_mb": a.memory_mb} if a.cores or a.memory_mb else None,
                "reasons": a.reasons, "days": round(a.days, 1), "cpu": a.cpu, "memory": a.memory,
                "memory_open": a.open,
                "measured": None if vm.appliance else {"at": own.get("checked"), "error": own.get("error")},
                "problem": failed.get(vm.name), "history": _history(rows.get(vm.name, []), own, vm.is_container, now),
            })
        moved = [(r, r["suggested"]) for r in out if r["suggested"]]
        memory = [(s["memory_mb"] or r["memory_mb"]) - r["memory_mb"] for r, s in moved]
        cores = [(s["cores"] or r["cores"]) - r["cores"] for r, s in moved]
        return {"error": error, "window_days": sizing.WINDOW // sizing.DAY, "min_days": int(sizing.MIN_DAYS),
                "interval_min": settings.sizing_interval_min, "machines": out,
                "free": {"memory_mb": -sum(n for n in memory if n < 0), "cores": -sum(n for n in cores if n < 0)},
                "more": {"memory_mb": sum(n for n in memory if n > 0), "cores": sum(n for n in cores if n > 0)}}


def _history(rows: list[Load], own: dict[str, Any], container: bool, now: float) -> list[list[float | None]]:
    """60 points for the small charts: [start, cores used in the mean, at the most, memory GB at the most].
    None: it was off, or nobody knows. The memory is what the machine needed once it was asked.
    For a container it is what Proxmox saw before that, which is without the file cache."""
    first = now - sizing.WINDOW
    cpu: dict[int, list[Load]] = {}
    mem: dict[int, int] = {}
    asked: dict[int, int] = {}
    for r in rows:
        # a step of Proxmox VE 8 is as long as a point here
        cpu.setdefault(int((r.at - first) // SLOT), []).append(r)
    for n, part in cpu.items():
        mem[n] = max(r.memory for r in part)
    for p in own.get("points") or []:
        n = int((p[0] + sizing.SLOT / 2 - first) // SLOT)
        if 0 <= n < 60 and p[3]:
            asked[n] = max(asked.get(n, 0), p[1])
    out: list[list[float | None]] = []
    for n in range(60):
        part = cpu.get(n) or []
        span = sum(r.span for r in part) or 1
        need = max(asked.get(n, 0), mem.get(n, 0)) if container else asked.get(n)
        mean = sum(r.cpu * r.cores * r.span for r in part) / span
        out.append([round(first + n * SLOT), round(mean, 2) if part else None,
                    round(max(r.peak * r.cores for r in part), 2) if part else None,
                    round(need / GB, 2) if need else None])
    return out


class SizeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cores: StrictInt | None = Field(None, ge=1, le=512)
    memory_mb: StrictInt | None = Field(None, ge=128)


class SizesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    machines: dict[str, SizeIn] = Field(min_length=1, max_length=500)


def register(app: FastAPI, *, store: Store, sizes: Sizing, sees: Callable[[Request], Callable[[str | None], bool]],
             machines: Callable[[Request], Machines], commit: Callable[[Request, str], AbstractContextManager[Change]],
             actor: Callable[[Request], str]) -> None:

    @app.get("/api/sizing")
    def get_sizing(request: Request) -> dict[str, Any]:
        """Do the VMs and containers have the size their work needs? Per machine what it used in the last 30 days and
        ``suggested`` ({cores, memory_mb}, each null = leave it; null = nothing to change) with ``reasons``. ``state``:
        smaller, larger, mixed, fits, early (less than ``min_days`` days of values) or unknown. ``cpu``: cores used,
        ``mean``, ``high`` (the highest minutes) and ``busy`` (share of the time at the limit). ``memory``: bytes
        ``mean`` and ``high``; ``exact`` false = Proxmox counted the file cache too, the machine needs less.
        ``memory_open``: whether it needs less memory cannot be said yet. ``history``: 60 points of 12 hours [start,
        cores used in the mean, at the most, memory GB]. ``free`` and ``more``: what all suggestions together free
        and need.
        Physical hosts are not in it. Changes nothing."""
        return sizes.report(sees(request))

    @app.post("/api/sizing")
    def set_sizes(body: SizesIn, request: Request) -> dict[str, Any]:
        """Give several machines another size in the workspace, in one commit: ``machines`` = {name: {cores,
        memory_mb}}, each left out = as it is. All or none. ``changed``: the machines that are different now. The next
        rollout brings it to Proxmox; a VM needs a restart for it."""
        auditlog.note(", ".join(f"{n} ({', '.join(_words(s))})" for n, s in body.machines.items()))
        need(machines(request), list(body.machines), "run")
        with store.lock:
            found: list[VM] = []
            for name, wanted in body.machines.items():
                if (vm := store.try_vm(name)) is None:
                    raise HTTPException(404, f"no VM or container named {name} (or its file does not load)")
                new = {**vm.model_dump(mode="json", exclude_none=True), **wanted.model_dump(exclude_none=True)}
                if new["cores"] == vm.cores and new["memory_mb"] == vm.memory_mb:
                    continue
                try:
                    found.append(VM(**new))
                except ValidationError as e:
                    raise HTTPException(422, f"{name}: {e.errors()[0]['msg']}") from None
            if found:
                with commit(request, f"proxer: size of {', '.join(vm.name for vm in found)}"[:200]):
                    for vm in found:
                        store.save_vm(vm, actor=actor(request))
        return {"changed": [vm.name for vm in found]}


def _words(s: SizeIn) -> list[str]:
    return [*([f"{s.cores} CPU"] if s.cores else []), *([sizing.size(s.memory_mb)] if s.memory_mb else [])]
