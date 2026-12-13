"""Runs schedules: cron triggers of job definitions (jobs/<id>.yaml), image `schedule:` fields and the
drift interval.

A due trigger starts a job. If another job is running, it waits and starts as soon as the runner is
free (up to 30 minutes late); after that the run is recorded as missed.
"""
from __future__ import annotations

import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from .engine.cron import Cron, CronError
from .jobs import JobRunner
from .pipelines import run_backup
from .store import Store

LATE_LIMIT = 30 * 60


@dataclass
class Trigger:
    """One cron entry: either an ad-hoc action (built-in) or a job definition (``job_def``)."""
    id: str
    cron: str
    action: str  # an engine action, or "pipeline"
    target: str | None = None
    enabled: bool = True
    options: dict[str, Any] = field(default_factory=dict)
    job_def: str | None = None
    name: str = ""
    builtin: bool = False


def all_schedules(store: Store) -> list[Trigger]:
    out: list[Trigger] = []
    for jd in store.list_jobdefs():
        for n, cron in enumerate(jd.triggers.schedules):
            out.append(Trigger(id=f"job:{jd.id}:{n}", cron=cron, action="pipeline", target=jd.id,
                               enabled=jd.enabled, job_def=jd.id, name=jd.name or jd.id))
    for img in store.list_images():
        if img.schedule:
            out.append(Trigger(id=f"image:{img.id}", cron=img.schedule, action="image-build", target=img.id,
                               name=f"Rebuild {img.name}", builtin=True))
    s = store.load_settings()
    if s.drift_interval_min:
        m = s.drift_interval_min
        cron = f"*/{m} * * * *" if m < 60 else f"0 */{max(1, m // 60)} * * *"
        out.append(Trigger(id="drift", cron=cron, action="drift", name="Drift check", builtin=True))
    return out


def next_runs(expr: str, now: datetime, n: int = 3) -> list[float]:
    try:
        c = Cron(expr)
    except CronError:
        return []
    out, t = [], now
    for _ in range(n):
        nxt = c.next_after(t)
        if not nxt:
            break
        out.append(nxt.timestamp())
        t = nxt
    return out


class Scheduler:
    def __init__(self, store: Store, runner: JobRunner, tick: float = 20.0):
        self.store, self.runner, self.tick = store, runner, tick
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.pending: dict[str, float] = {}  # trigger id -> when it became due

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="proxer-scheduler")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.tick):
            try:
                self.run_due(datetime.now())
            except Exception:  # noqa: BLE001 - the scheduler must keep going
                pass

    def overview(self, now: datetime | None = None) -> list[dict]:
        now = now or datetime.now()
        state = self.store.load_schedule_state()
        rows = []
        for sc in all_schedules(self.store):
            try:
                nxt = Cron(sc.cron).next_after(now)
                err = None
            except CronError as e:
                nxt, err = None, str(e)
            rows.append({**asdict(sc), "next": nxt.timestamp() if nxt else None, "error": err,
                         "last": state.get(sc.id)})
        return rows

    def next_for(self, job_id: str, now: datetime | None = None) -> float | None:
        """The next cron run of a job definition (None if it has no valid schedule or is disabled)."""
        now = now or datetime.now()
        times = [t for sc in all_schedules(self.store) if sc.job_def == job_id and sc.enabled
                 for t in next_runs(sc.cron, now, 1)]
        return min(times) if times else None

    def run_due(self, now: datetime) -> list[str]:
        state = self.store.load_schedule_state()
        minute = now.replace(second=0, microsecond=0).timestamp()
        started = []
        triggers = all_schedules(self.store)
        for sc in triggers:
            if not sc.enabled:
                continue
            try:
                cron = Cron(sc.cron)
            except CronError:
                continue
            last = (state.get(sc.id) or {}).get("due", 0)
            if cron.matches(now) and last < minute and sc.id not in self.pending:
                self.pending[sc.id] = minute
        by_id = {t.id: t for t in triggers}
        for sid, due in list(self.pending.items()):
            sc = by_id.get(sid)
            if sc is None or not sc.enabled:
                self.pending.pop(sid)
                continue
            if now.timestamp() - due > LATE_LIMIT:
                state[sid] = {"due": due, "status": "missed", "at": now.timestamp()}
                self.pending.pop(sid)
                continue
            if sc.action == "backup":  # only from old state; job definitions run backups as a step
                state[sid] = {"due": due, "at": now.timestamp(), **run_backup(self.store.root)}
                self.pending.pop(sid)
                continue
            if self.runner.busy():
                continue
            try:
                if sc.job_def:
                    jd = self.store.get_jobdef(sc.job_def)
                    if jd is None:
                        self.pending.pop(sid)
                        continue
                    from .pipelines import resolve_params

                    job = self.runner.submit_pipeline(jd, source="schedule", actor="scheduler",
                                                      params=resolve_params(jd, {}))
                else:
                    opts = {"guests": True, **sc.options}
                    job = self.runner.submit(sc.action, sc.target, opts, source="schedule", actor="scheduler")
            except (RuntimeError, ValueError):
                continue
            state[sid] = {"due": due, "status": "started", "job": job.id, "at": now.timestamp()}
            self.pending.pop(sid)
            started.append(sid)
        self.store.save_schedule_state(state)
        return started
