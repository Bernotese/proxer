"""What the service checks of the modules said, per machine, and the thread that asks them again.

One file per machine, ``.proxer/service-checks/<name>.json``::

    {"checked": 1766350000.0, "error": null,
     "modules": {"/nginx": {"module": "nginx", "source": "", "applied": ..., "checks": [...as rendered...]}},
     "results": {"/nginx/Web page": {"status": "ok", "reason": "HTTP 200", "ms": 12, "checked": ..., "since": ...,
                                     "history": [[bucket start, ok, failed, unknown, mean ms], ...]}}}

``source`` says whose module it is: ``""`` for the machine's own (baseline included), ``job:<id>`` for the module
list of a job. The same module can so be on a machine more than once.

The checks are written by a run that applied the module (Engine.configure), never by a change in the workspace:
what is asked is what runs there, and a changed module does nothing on a machine before somebody rolls it out.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .engine import NullReporter
from .models import NAME_RE

log = logging.getLogger(__name__)

HISTORY = 24 * 3600
BUCKET = 15 * 60
STATES = ("ok", "failed", "unknown")
# Runs that leave the services of a machine alone; any other run makes the periodic check wait.
READ_ONLY = {"plan", "check", "drift", "updates", "service-check", "space-check", "image-build", "restore-test",
             "certificate", "dns-check", "dns-apply", "dns-record", "dns-machines", "proxy-check", "proxy-apply",
             "proxy-host", "nas-check", "nas-apply"}


def _history(old: list[list], now: float, status: str, ms: int | None) -> list[list]:
    """The last 24 hours in steps of 15 minutes. The mean answer time counts successful answers only."""
    start = int(now // BUCKET * BUCKET)
    rows = [r for r in old if isinstance(r, list) and len(r) == 5 and r[0] > now - HISTORY - BUCKET]
    if not rows or rows[-1][0] != start:
        rows.append([start, 0, 0, 0, None])
    row = rows[-1] = list(rows[-1])
    row[1 + STATES.index(status)] += 1
    if status == "ok" and ms is not None:
        row[4] = ms if row[4] is None else round(row[4] + (ms - row[4]) / row[1])
    return rows


class ServiceChecks:
    def __init__(self, folder: Path):
        self.folder = folder
        self._lock = threading.RLock()

    def _path(self, name: str) -> Path:
        if not NAME_RE.match(name):
            raise ValueError(f"not a machine name: {name!r}")
        return self.folder / f"{name}.json"

    def load(self, name: str) -> dict[str, Any]:
        empty: dict[str, Any] = {"checked": None, "error": None, "modules": {}, "results": {}}
        try:
            data = json.loads(self._path(name).read_text())
        except FileNotFoundError:
            return empty
        except (OSError, ValueError) as e:
            log.warning("service checks of %s are unreadable and start again: %s", name, type(e).__name__)
            return empty
        return {**empty, **data} if isinstance(data, dict) else empty

    def _save(self, name: str, data: dict[str, Any]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        p = self._path(name)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(p)

    def forget(self, name: str) -> None:
        with self._lock:
            self._path(name).unlink(missing_ok=True)

    def rename(self, old: str, new: str) -> None:
        with self._lock:
            if self._path(old).exists():
                self._path(old).replace(self._path(new))

    def drop(self, name: str, module: str) -> None:
        """A module of the machine is gone, and so are its checks (those a job set up for it stay)."""
        with self._lock:
            data = self.load(name)
            if data["modules"].pop(f"/{module}", None) is None:
                return
            if not data["modules"]:
                self.forget(name)
                return
            data["results"] = {k: r for k, r in data["results"].items() if not k.startswith(f"/{module}/")}
            self._save(name, data)

    def checks(self, name: str) -> list[tuple[str, str, dict]]:
        """[(key of its result, module, the check)] of a machine."""
        return [(f"{k}/{c['name']}", m["module"], c)
                for k, m in self.load(name)["modules"].items() for c in m["checks"]]

    def applied(self, name: str, source: str, found: dict[str, list[dict]], keep: Iterable[str] = (),
                jobs: dict[str, set[str]] | None = None) -> list[dict]:
        """A run applied these modules: their checks replace the older ones of the same source. ``keep``: modules
        of that run that failed before their checks, so what was known stays. A run of the machine's own
        modules covers all of them: those that are gone lose their checks. ``jobs``: the job definitions there are
        with the modules they name; checks of any other job or module go too. Returns the changes, see ``record``."""
        now = time.time()
        with self._lock:
            data = self.load(name)
            keep = {f"{source}/{m}" for m in keep}
            of_jobs = {f"job:{j}/{m}" for j, mids in (jobs or {}).items() for m in mids}
            mods = {k: m for k, m in data["modules"].items()
                    if (k in of_jobs if m["source"] else source or k in keep)
                    and (m["module"] not in found or m["source"] != source)}
            results: dict[str, dict] = {}
            for mid, checks in found.items():
                if not checks:
                    continue
                specs = [{k: v for k, v in c.items() if k not in ("status", "reason", "ms", "checked")} for c in checks]
                key = f"{source}/{mid}"
                if source and (mods.get(f"/{mid}") or {}).get("checks") == specs:
                    key = f"/{mid}"  # the job ran what the machine has itself: one check, not two
                mods[key] = {"module": mid, "source": key.rpartition("/")[0], "applied": now, "checks": specs}
                results |= {f"{key}/{c['name']}": {k: c[k] for k in ("status", "reason", "ms", "checked")}
                            for c in checks}
            data["modules"] = mods
            if not mods:
                self.forget(name)
                return []
            return self._record(name, data, results, None)

    def add(self, name: str, module: str, check: dict) -> list[dict]:
        """One more check of a module of the machine, with its first answer. Replaces one of the same name."""
        spec = {k: v for k, v in check.items() if k not in ("status", "reason", "ms", "checked")}
        with self._lock:
            data, key = self.load(name), f"/{module}"
            mod = data["modules"].setdefault(key, {"module": module, "source": "", "applied": time.time(),
                                                   "checks": []})
            mod["checks"] = [*(c for c in mod["checks"] if c["name"] != spec["name"]), spec]
            return self._record(name, data, {f"{key}/{spec['name']}": {
                k: check[k] for k in ("status", "reason", "ms", "checked")}}, None)

    def record(self, name: str, results: dict[str, dict], error: str | None = None) -> list[dict]:
        """New answers of a machine. ``error``: why the machine could not be asked at all. Returns what
        changed: [{vm, module, name, status, reason}] and, with module None, the machine itself."""
        with self._lock:
            data = self.load(name)
            return self._record(name, data, results, error) if data["modules"] else []

    def _record(self, name: str, data: dict, results: dict[str, dict], error: str | None) -> list[dict]:
        now = time.time()
        changes = []
        old, new = data["results"], {}
        for mkey, m in data["modules"].items():
            for c in m["checks"]:
                key = f"{mkey}/{c['name']}"
                before = old.get(key) or {}
                got = {"status": "unknown", "reason": error, "ms": None, "checked": now} if error else \
                    results.get(key)
                if got is None:
                    if before:
                        new[key] = before
                    continue
                was, status = before.get("status"), got["status"]
                new[key] = {**got, "since": before.get("since", now) if was == status else now,
                            "history": _history(before.get("history") or [], now, status, got["ms"])}
                # The last definite answer: a machine that was away in between is no news about its services.
                known = before.get("known")
                new[key]["known"] = known if status == "unknown" else status
                if (status == "failed" and known != "failed") or (status == "ok" and known == "failed"):
                    changes.append({"vm": name, "module": m["module"], "name": c["name"], "status": status,
                                    "reason": got["reason"]})
        if bool(error) != bool(data["error"]):
            changes.append({"vm": name, "module": None, "name": None, "status": "failed" if error else "ok",
                            "reason": error or ""})
        data.update(results=new, error=error, checked=now if results or error else data["checked"])
        self._save(name, data)
        return changes

    def view(self, name: str, history: bool = False) -> dict[str, Any]:
        """One machine as the API shows it."""
        data = self.load(name)
        rows = []
        for mkey, m in data["modules"].items():
            for c in m["checks"]:
                r = data["results"].get(f"{mkey}/{c['name']}") or {}
                rows.append({"module": m["module"], "source": m["source"], "name": c["name"], "type": c["type"],
                             "target": c["target"], "status": r.get("status", "unknown"),
                             "reason": r.get("reason") or "", "ms": r.get("ms"), "checked": r.get("checked"),
                             "since": r.get("since")}
                            | ({"history": r.get("history") or []} if history else {}))
        return {"name": name, "checked": data["checked"], "error": data["error"], "checks": rows}


class ServiceMonitor:
    """Asks the checks of every machine again every ``service_check_interval_min`` minutes, in its own thread:
    not a run, so it neither waits for a long one nor fills the list of runs. A machine that a run is
    working on is left alone until the run has ended."""

    def __init__(self, store: Any, engine: Any, runner: Any, tick: float = 20.0):
        self.store, self.engine, self.runner, self.tick = store, engine, runner, tick
        self.on_changes: Callable[[list[dict]], None] = lambda changes: None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._asked: dict[str, float] = {}

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="proxer-service-checks")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.tick):
            try:
                self.run_due()
            except Exception as e:  # noqa: BLE001 - the monitor must keep going
                log.warning("service checks failed: %s", type(e).__name__, exc_info=True)

    def worked_on(self, name: str) -> bool:
        """Whether a run is changing this machine (or may be: a run that names no machines). One that waits is not."""
        return any(j.status in ("queued", "running") and not getattr(j, "waiting", False) and j.action not in READ_ONLY
                   and (j.machines is None or name in j.machines) for j in self.runner.all())

    def run_due(self, now: float | None = None) -> list[str]:
        """Ask every machine that is due; returns their names."""
        minutes = self.store.load_settings().service_check_interval_min
        if not minutes:
            return []
        now = now or time.time()
        due = []
        for vm in self.store.list_machines():
            data = self.engine.service_state.load(vm.name)
            last = max(data["checked"] or 0, self._asked.get(vm.name, 0))
            if data["modules"] and now - last >= minutes * 60 - self.tick / 2 and not self.worked_on(vm.name):
                due.append(vm.name)
                self._asked[vm.name] = now
        if not due:
            return []
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="proxer-check") as pool:
            changes = [c for part in pool.map(self._one, due) for c in part]
        if changes:
            self.on_changes(changes)
        return due

    def _one(self, name: str) -> list[dict]:
        try:
            # Answers a run that started meanwhile may have disturbed are thrown away.
            return self.engine.ask_services(NullReporter(), name, keep=lambda: not self.worked_on(name)) or []
        except Exception as e:  # noqa: BLE001 - one machine must not end the round for the others
            log.warning("service checks of %s failed: %s", name, type(e).__name__, exc_info=True)
            return []
