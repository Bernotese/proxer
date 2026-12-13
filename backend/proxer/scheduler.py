"""Runs schedules: entries in schedules.yaml, image `schedule:` fields and the drift interval.

A due entry starts a job. If another job is running, it waits and starts as soon as the
runner is free (up to 30 minutes late); after that the run is recorded as missed.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime

from .engine.cron import Cron, CronError
from .jobs import JobRunner
from .models import Schedule
from .store import Store

LATE_LIMIT = 30 * 60


def all_schedules(store: Store) -> list[Schedule]:
    out = list(store.load_schedules().schedules)
    for img in store.list_images():
        if img.schedule:
            out.append(Schedule(id=f"image:{img.id}", cron=img.schedule, action="image-build", target=img.id))
    s = store.load_settings()
    if s.drift_interval_min:
        m = s.drift_interval_min
        cron = f"*/{m} * * * *" if m < 60 else f"0 */{max(1, m // 60)} * * *"
        out.append(Schedule(id="drift", cron=cron, action="drift"))
    return out


class Scheduler:
    def __init__(self, store: Store, runner: JobRunner, tick: float = 20.0):
        self.store, self.runner, self.tick = store, runner, tick
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.pending: dict[str, float] = {}  # schedule id -> when it became due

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
            rows.append({**sc.model_dump(), "next": nxt.timestamp() if nxt else None, "error": err,
                         "last": state.get(sc.id), "builtin": sc.id == "drift" or sc.id.startswith("image:")})
        return rows

    def run_due(self, now: datetime) -> list[str]:
        state = self.store.load_schedule_state()
        minute = now.replace(second=0, microsecond=0).timestamp()
        started = []
        for sc in all_schedules(self.store):
            if not sc.enabled:
                continue
            try:
                cron = Cron(sc.cron)
            except CronError:
                continue
            last = (state.get(sc.id) or {}).get("due", 0)
            if cron.matches(now) and last < minute and sc.id not in self.pending:
                self.pending[sc.id] = minute
        for sid, due in list(self.pending.items()):
            sc = next((x for x in all_schedules(self.store) if x.id == sid), None)
            if sc is None:
                self.pending.pop(sid)
                continue
            if now.timestamp() - due > LATE_LIMIT:
                state[sid] = {"due": due, "status": "missed", "at": now.timestamp()}
                self.pending.pop(sid)
                continue
            if sc.action == "backup":
                state[sid] = {"due": due, "at": now.timestamp(), **self._backup()}
                self.pending.pop(sid)
                continue
            if self.runner.busy():
                continue
            try:
                opts = {"guests": True, **sc.options}
                if sc.action == "upgrade" and not sc.target:
                    opts["all"] = True
                job = self.runner.submit(sc.action, sc.target, opts, source="schedule")
            except RuntimeError:
                continue
            state[sid] = {"due": due, "status": "started", "job": job.id, "at": now.timestamp()}
            self.pending.pop(sid)
            started.append(sid)
        self.store.save_schedule_state(state)
        return started

    def _backup(self) -> dict:
        from .backup import create_backup, default_dest
        from .config import CONFIG_DIR

        try:
            out = create_backup(self.store.root, CONFIG_DIR, default_dest(self.store.root))
        except OSError as e:
            return {"status": "failed", "error": str(e)}
        return {"status": "succeeded", "file": str(out), "finished": time.time()}
