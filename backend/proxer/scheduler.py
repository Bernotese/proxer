"""Runs schedules: cron triggers of job definitions (jobs/<id>.yaml), image `schedule:` fields and the
drift interval.

A due trigger starts a job. If another one is in the way, it waits in the runner's queue. With one run
at a time it waits here and starts as soon as the runner is free (up to 30 minutes late); after that the
run is recorded as missed. Waiting triggers are kept in
``.proxer/schedules.json`` (status ``pending``), so a restart does not lose them, and the state of a
started trigger is updated with the run's final status once it ends.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from .engine.cron import Cron, CronError
from .jobs import DONE, JobRunner
from .store import Store

LATE_LIMIT = 30 * 60
log = logging.getLogger(__name__)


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


_warned: set[str] = set()  # one warning per distinct problem, not one per tick


def _job_triggers(store: Store) -> list[Trigger]:
    return [Trigger(id=f"job:{jd.id}:{n}", cron=cron, action="pipeline", target=jd.id, enabled=jd.enabled,
                    job_def=jd.id, name=jd.name or jd.id)
            for jd in store.list_jobdefs() for n, cron in enumerate(jd.triggers.schedules)]


def _image_triggers(store: Store) -> list[Trigger]:
    return [Trigger(id=f"image:{img.id}", cron=img.schedule, action="image-build", target=img.id,
                    name=f"Rebuild {img.name}", builtin=True)
            for img in store.list_images() if img.schedule]


def _drift_triggers(store: Store) -> list[Trigger]:
    m = store.load_settings().drift_interval_min
    if not m:
        return []
    if m < 60 and 60 % m == 0:
        cron = f"*/{m} * * * *"
    elif m % 60 == 0 and 24 % (m // 60) == 0:
        cron = f"0 */{m // 60} * * *"
    else:  # 45, 90, ...: a real interval, not a rounded cron (review A-40)
        cron = f"@every {m}m"
    return [Trigger(id="drift", cron=cron, action="drift", name="Drift check", builtin=True)]


def _updates_triggers(store: Store) -> list[Trigger]:
    h = store.load_settings().updates_interval_hours
    if not h:
        return []
    # minute 17: not together with the drift check and the usual top-of-the-hour jobs
    cron = f"17 */{h} * * *" if h < 24 and 24 % h == 0 else "17 4 * * *" if h == 24 else f"@every {h * 60}m"
    return [Trigger(id="updates", cron=cron, action="updates", name="Update and vulnerability check",
                    builtin=True)]


def _certificate_triggers(store: Store) -> list[Trigger]:
    """Once a day (03:43, away from the usual top-of-the-hour jobs) while an enabled certificate exists."""
    if not any(c.enabled for c in store.list_certificates()):
        return []
    return [Trigger(id="certificates", cron="43 3 * * *", action="certificate", name="Certificate renewal",
                    builtin=True)]


def all_schedules(store: Store) -> list[Trigger]:
    """Triggers from every source. A source that cannot be read (a broken proxer.yaml, an unreadable
    folder) is logged and left out; it never takes the schedules of the others down with it."""
    out: list[Trigger] = []
    for what, source in (("job definitions", _job_triggers), ("images", _image_triggers),
                         ("drift interval (proxer.yaml)", _drift_triggers),
                         ("update check interval (proxer.yaml)", _updates_triggers),
                         ("certificates", _certificate_triggers)):
        try:
            out.extend(source(store))
        except Exception as e:  # noqa: BLE001 - whatever a hand-edited workspace file raises
            msg = f"schedules from the {what} are not available: {type(e).__name__}: {str(e).splitlines()[0][:200]}"
            if msg not in _warned:
                _warned.add(msg)
                log.warning("%s", msg)
    return out


class Every:
    """``@every <n>m``: every n minutes, counted from the epoch (so it does not drift across hours)."""

    def __init__(self, expr: str):
        try:
            self.minutes = int(expr.removeprefix("@every").strip().removesuffix("m"))
        except ValueError as e:
            raise CronError("@every needs minutes, e.g. @every 90m") from e
        if self.minutes < 1:
            raise CronError("@every needs at least 1 minute")

    def matches(self, t: datetime) -> bool:
        return int(t.timestamp() // 60) % self.minutes == 0

    def next_after(self, t: datetime) -> datetime:
        m = int(t.timestamp() // 60) + 1
        m += (-m) % self.minutes
        return datetime.fromtimestamp(m * 60)


def parse(expr: str) -> Cron | Every:
    return Every(expr) if expr.strip().startswith("@every") else Cron(expr)


def next_runs(expr: str, now: datetime, n: int = 3) -> list[float]:
    try:
        c = parse(expr)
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
        self._loaded = False
        self._lock = threading.RLock()  # run_due: the tick, and the end of a run while others wait
        # (schedule id, name, action, "missed" | "failed", reason): a due trigger did not become a run
        self.on_missed: Callable[[str, str, str, str, str], None] = lambda *a: None
        self.idle_hooks: list = []  # () -> None, called on every tick (e.g. the deploy job of a renewed certificate)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="proxer-scheduler")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.tick):
            self.beat()

    def beat(self) -> None:
        """One tick. Each part for itself: what fails again and again must not keep the others from their turn."""
        for do in (lambda: self.run_due(datetime.now()), *self.idle_hooks):
            try:
                do()
            except Exception:  # the scheduler must keep going
                log.exception("scheduler tick failed")

    def overview(self, now: datetime | None = None) -> list[dict]:
        now = now or datetime.now()
        state = self.store.load_schedule_state()
        rows = []
        for sc in all_schedules(self.store):
            try:
                nxt = parse(sc.cron).next_after(now)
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

    def still_due(self, job: Any) -> str | None:
        """Why a run that waited in the runner's queue is not started: its schedule was removed or switched off."""
        for sc in all_schedules(self.store):
            if sc.enabled and (sc.job_def == job.job_def if job.job_def else
                               (sc.action, sc.target) == (job.action, job.target)):
                return None
        if any(isinstance(st, dict) and st.get("deploy_job") == job.id
               for st in self.store.load_certificate_state().values()):
            return None  # the deploy job of a certificate joined it
        return "its schedule was removed or disabled while it waited"

    def run_ended(self) -> None:
        """A run has ended and others wait in the runner's queue: a trigger that was due before the first of them
        goes first. Without this the queue would leave no gap for a tick to find, and schedules would be missed."""
        waiting = self.runner.waiting()
        if waiting:
            self.run_due(datetime.now(), before=waiting[0].created)

    def run_due(self, now: datetime, before: float | None = None) -> list[str]:
        """Start what is due. ``before``: only what was due by then."""
        with self._lock:
            return self._run_due(now, before)

    def _run_due(self, now: datetime, before: float | None) -> list[str]:
        state = self.store.load_schedule_state()
        if not self._loaded:  # waiting triggers from before a restart
            self._loaded = True
            for sid, st in state.items():
                if isinstance(st, dict) and st.get("status") == "pending" and st.get("due"):
                    self.pending.setdefault(sid, float(st["due"]))
                elif isinstance(st, dict) and st.get("status") == "started" and st.get("due"):
                    job = getattr(self.runner, "jobs", {}).get(st.get("job"))
                    if job is not None and job.interrupted_in_queue:
                        self.pending.setdefault(sid, float(st["due"]))
                        st["status"] = "pending"
        self._record_results(state)
        minute = now.replace(second=0, microsecond=0).timestamp()
        started = []
        triggers = all_schedules(self.store)
        for sc in triggers:
            if not sc.enabled:
                continue
            try:
                cron = parse(sc.cron)
            except CronError:
                continue
            last = (state.get(sc.id) or {}).get("due", 0)
            if cron.matches(now) and last < minute and sc.id not in self.pending:
                self.pending[sc.id] = minute
                state[sc.id] = {"due": minute, "status": "pending", "at": now.timestamp()}
        by_id = {t.id: t for t in triggers}
        for sid, due in sorted(self.pending.items(), key=lambda p: p[1]):
            if sid not in self.pending:  # started together with another cron line of the same job
                continue
            sc = by_id.get(sid)
            if sc is None or not sc.enabled:  # removed or switched off while it waited (review A-37)
                self.pending.pop(sid)
                if (state.get(sid) or {}).get("status") == "pending":
                    state[sid] = {"due": due, "status": "dropped", "at": now.timestamp(),
                                  "error": "removed or disabled while it waited"}
                    log.info("schedule %s dropped: removed or disabled while it waited", sid)
                continue
            if now.timestamp() - due > LATE_LIMIT:
                state[sid] = {"due": due, "status": "missed", "at": now.timestamp()}
                log.warning("schedule %s missed: another job was running for more than %d min", sid,
                            LATE_LIMIT // 60)
                self.on_missed(sid, sc.name, sc.action, "missed",
                               f"Another run was busy for more than {LATE_LIMIT // 60} min")
                self.pending.pop(sid)
                continue
            # With several runs at once there may never be a moment without one: it queues like any other run.
            queue = getattr(self.runner, "several", False)
            if not queue and self.runner.busy() or before is not None and due > before:
                continue
            try:
                if sc.job_def:
                    jd = self.store.get_jobdef(sc.job_def)
                    if jd is None:
                        self.pending.pop(sid)
                        continue
                    from .pipelines import resolve_params

                    job = self.runner.submit_pipeline(jd, source="schedule", actor="scheduler",
                                                      params=resolve_params(jd, {}), queue=queue)
                else:
                    opts = {"guests": True, **sc.options} if sc.action == "drift" else dict(sc.options)
                    job = self.runner.submit(sc.action, sc.target, opts, source="schedule", actor="scheduler",
                                             queue=queue)
            except RuntimeError:
                continue  # busy after all: try again on the next tick
            except ValueError as e:
                state[sid] = {"due": due, "status": "failed", "at": now.timestamp(), "error": str(e)}
                log.warning("schedule %s could not start: %s", sid, e)
                self.on_missed(sid, sc.name, sc.action, "failed",
                               "The run was refused; the reason is under Checks > Schedules")
                self.pending.pop(sid)
                continue
            state[sid] = {"due": due, "status": "started", "job": job.id, "at": now.timestamp()}
            log.info("schedule %s started job %s", sid, job.id)
            self.pending.pop(sid)
            # Two cron lines of one job that are due in the same minute mean one run, not two.
            for other, other_due in list(self.pending.items()):
                o = by_id.get(other)
                if sc.job_def and o is not None and o.job_def == sc.job_def and other_due == due:
                    state[other] = dict(state[sid])
                    self.pending.pop(other)
            started.append(sid)
        self.store.save_schedule_state(state)
        return started

    def _record_results(self, state: dict) -> None:
        """A started trigger gets the final status of its run (review A-38)."""
        jobs = getattr(self.runner, "jobs", {})
        for st in state.values():
            if isinstance(st, dict) and st.get("status") == "started" and st.get("job") in jobs:
                job = jobs[st["job"]]
                if job.status in DONE:
                    st["status"] = job.status
                    st["finished"] = job.finished
