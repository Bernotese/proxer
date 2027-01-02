"""Background jobs: engine runs with a live log and structured events for the UI. Up to ``parallel_runs`` of them go at
the same time, and only those that cannot get in each other's way (claims.py). A run that cannot start now is refused
(``JobBusy``) or, when the caller asks for it, waits in a queue. No run passes an earlier one it is in conflict with,
except a check of a schedule that still waits (``BACKGROUND``).

A job is either an ad-hoc action (``POST /api/jobs``: plan, deploy, configure, ...) or a run of a
job definition (``action = "pipeline"``, ``job_def`` = its id, see pipelines.py). Finished jobs are
saved to ``.proxer/jobs/`` so their logs survive a restart; files from older versions still load.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import claims
from .access import MACHINE_ACTIONS, AccessDenied, Machines, check_run, run_machines
from .claims import ALONE, Claim
from .engine import EngineError
from .engine.service import Engine
from .engine.steplog import StepLogs
from .engine.steplog import read as read_output
from .engine.vms import ApplyOptions, confirmed_values
from .models import PARTS, JobDef, Settings, check_options
from .proxmox import ProxmoxError

log = logging.getLogger(__name__)

Action = Literal["plan", "apply", "configure", "check", "deploy", "destroy", "drift", "image-build", "power",
                 "updates", "upgrade", "dns-check", "dns-apply", "proxy-check", "proxy-apply", "nas-check", "nas-apply",
                 "pbs-check", "pbs-apply", "vm-backup", "vm-restore", "restore-test", "certificate", "service-check",
                 "space-check", "vm-rename",
                 "module-remove", "app-install", "app-remove", "service-user"]
Status = Literal["queued", "running", "succeeded", "failed", "cancelled"]
# How a run ended, in one word for the pages: ``status`` says whether it worked, and a run that worked may have left
# something out ("notes") or found everything as it should be ("nothing").
Outcome = Literal["succeeded", "notes", "nothing", "cancelled", "failed"]
# Runs that bring something to a machine: one that changed nothing there says so.
BRINGS = {"apply", "deploy", "configure", "app-install"}
DONE = ("succeeded", "failed", "cancelled")
# Of the runs a schedule started that succeeded, this many per schedule (same action, target and job) are kept: a
# check every 15 minutes is 96 runs a day and must not push the last rollout out of the list.
KEEP_ROUTINE = 10
# Checks that look at every machine. Started by their own schedule they go in the background: they take no room, and
# while one waits, later runs may pass it, for this many seconds. Then it has its place in the queue like any run.
# Not with one run at a time.
BACKGROUND = {"drift", "updates"}
BACKGROUND_WAIT = 15 * 60
MAX_OUTPUTS = 512 * 2**20  # what the outputs of all runs may take on disk; the oldest go first
MAX_WAITING = 20  # runs in the queue; one more is refused like any run that does not want to wait


@dataclass
class Job:
    id: str
    action: str  # an Action, or "pipeline" for a run of a job definition
    target: str | None = None
    options: dict[str, Any] = field(default_factory=dict)
    source: str = "ui"  # ui | api | schedule | hook | cli | rerun | resume (an interrupted restore) |
    # certificate (a renewed certificate's deploy job)
    status: Status = "queued"
    created: float = field(default_factory=time.time)
    finished: float | None = None
    lines: list[str] = field(default_factory=list)
    times: list[float | None] = field(default_factory=list)  # when each line was written; None: from an older version
    events: list[dict] = field(default_factory=list)
    job_def: str | None = None
    actor: str | None = None  # who started it: admin, token:<name>, hook, scheduler
    params: dict[str, Any] = field(default_factory=dict)
    rerun_of: str | None = None
    started: float | None = None
    commit: str | None = None  # the workspace commit (full hash) the run started from
    waiting: bool = False  # queued behind other runs, not started yet
    background: bool = field(default=False, repr=False)  # a check of a schedule nobody else asked for (BACKGROUND)
    never_started: bool = False  # it ended while it waited: taken back, or Proxer stopped
    cancel_requested: bool = False
    end_now: bool = False  # "End now": the step that is going is ended as well
    stopped_early: bool = False  # the engine saw the cancel request and skipped work because of it
    outcome: Outcome | None = None  # set when it has ended
    notes: int = 0  # lines of the log that begin with "!": what somebody should look at although nothing failed
    # The machines the run works on, fixed when it starts; None: not (only) about machines it names (see
    # access.run_machines). Who may see only some machines sees a run when all of its machines are among them.
    machines: list[str] | None = None
    renamed: dict[str, str] = field(default_factory=dict)  # a machine's name in this run -> its name now
    # Set for a run that a limited account started: a job definition resolves its hosts again when it runs,
    # and must not reach any other machine then.
    limited_to: set[str] | None = field(default=None, repr=False)
    # What it has for itself while it is going (claims.py), fixed when it starts.
    claim: Claim = field(default=ALONE, repr=False)
    # What a waiting run would claim, and when that was worked out: the pages ask often what it waits for.
    wants: tuple[float, Claim] | None = field(default=None, repr=False)
    pipeline: dict | None = None  # stages -> steps -> status (+ per-host status) of a pipeline run
    # What its steps printed (engine/steplog.py), while it goes; None: nobody keeps it.
    outputs: StepLogs | None = field(default=None, repr=False)
    cond: threading.Condition = field(default_factory=threading.Condition, repr=False)

    def again(self) -> tuple[str | None, dict[str, Any]]:
        """Target and options for the same run once more: on the same machines, whatever they are named now."""
        if self.action not in {*MACHINE_ACTIONS, "vm-rename"} or not self.renamed:
            return self.target, self.options
        now = self.renamed
        options = dict(self.options)
        if options.get("machines"):
            options["machines"] = [now.get(n, n) for n in options["machines"]]
        return now.get(self.target or "", self.target), options

    # Reporter protocol
    def log(self, line: str) -> None:
        with self.cond:
            self.times += [None] * (len(self.lines) - len(self.times))
            self.lines.append(line.rstrip("\n"))
            self.times.append(round(time.time(), 3))
            self.notes += line.startswith("! ") and not line.startswith("! cancel")
            self.cond.notify_all()

    def event(self, etype: str, **data: Any) -> None:
        with self.cond:
            ev = {"type": etype, "t": time.time(), **data}
            self.events.append(ev)
            self._track(ev)
            self.cond.notify_all()

    def cancelled(self) -> bool:
        return self.cancel_requested

    def cut_short(self) -> bool:
        return self.end_now

    def changed_something(self) -> bool:
        with self.cond:
            return any(ev["type"] == "change" and ev.get("status") == "applied"
                       or ev["type"] == "task" and ev.get("status") == "changed" for ev in self.events)

    def ends_as(self, status: str) -> Outcome:
        if status != "succeeded":
            return "cancelled" if status == "cancelled" else "failed"
        if self.notes:
            return "notes"
        return "nothing" if self.action in BRINGS and not self.changed_something() else "succeeded"

    def mark_stopped(self) -> None:
        """Called by the engine where it stops early after a cancel request (engine.cancelled()). Only
        then the run ends as "cancelled": one that finished all its work stays succeeded or failed."""
        self.stopped_early = True

    def _track(self, ev: dict) -> None:
        """Keep the pipeline state current from its events (the UI does the same from the stream)."""
        t = ev["type"]
        if t == "pipeline":
            self.pipeline = {"name": ev.get("name"), "stages": [
                {"name": s["name"], "status": "pending", "steps": [
                    {**copy.deepcopy(st), "status": "pending",
                     "host_status": {h: "pending" for h in st.get("hosts", [])}} for st in s["steps"]]}
                for s in ev.get("stages", [])]}
            return
        if not self.pipeline or t not in ("stage", "step", "step_host"):
            return
        try:
            stage = self.pipeline["stages"][ev["stage"]]
            if t == "stage":
                stage["status"] = ev["status"]
                return
            step = stage["steps"][ev["step"]]
            if t == "step":
                step["status"] = ev["status"]
                for k in ("started", "finished", "allowed_failure"):
                    if k in ev:
                        step[k] = ev[k]
            else:
                step.setdefault("host_status", {})[ev["host"]] = ev["status"]
        except (IndexError, KeyError, TypeError):
            pass

    @property
    def interrupted_in_queue(self) -> bool:
        """Proxer stopped before it was its turn. Saved with the run: what is due again is found after any restart."""
        return self.never_started and self.status == "failed"

    def to_json(self) -> dict:
        with self.cond:  # a snapshot: the job thread adds lines, events and pipeline keys meanwhile
            return {**self.summary(), **({"renamed": self.renamed} if self.renamed else {}),
                    "log": list(self.lines), "log_times": [*self.times, *[None] * (len(self.lines) - len(self.times))],
                    "events": list(self.events),
                    "pipeline": copy.deepcopy(self.pipeline)}

    @classmethod
    def from_json(cls, data: dict) -> Job:
        job = cls(id=data["id"], action=data["action"], target=data.get("target"),
                  options=data.get("options") or {}, source=data.get("source", "ui"), status=data["status"],
                  created=data["created"], finished=data.get("finished"), job_def=data.get("job_def"),
                  actor=data.get("actor"), params=data.get("params") or {}, rerun_of=data.get("rerun_of"),
                  started=data.get("started"), pipeline=data.get("pipeline"), commit=data.get("commit"),
                  waiting=bool(data.get("waiting")), never_started=bool(data.get("never_started")),
                  renamed=data.get("renamed") or {})
        # saved before runs knew their machines: an ad-hoc run names its one, a pipeline counts as unknown
        job.machines = data["machines"] if "machines" in data else run_machines(job.action, job.target)
        job.lines = list(data.get("log") or [])
        times = data.get("log_times") or []
        job.times = times if len(times) == len(job.lines) else [None] * len(job.lines)
        job.events = list(data.get("events") or [])
        job.notes = sum(line.startswith("! ") and not line.startswith("! cancel") for line in job.lines)
        # a run saved before there were outcomes: only what its status says
        job.outcome = data.get("outcome") or (job.status if job.status in DONE else None)  # type: ignore[assignment]
        return job

    def summary(self) -> dict:
        stages = [{"name": s["name"], "status": s["status"]} for s in (self.pipeline or {}).get("stages", [])]
        return {"id": self.id, "action": self.action, "target": self.target, "options": self.options,
                "source": self.source, "status": self.status, "created": self.created,
                "finished": self.finished, "lines": len(self.lines), "job_def": self.job_def,
                "actor": self.actor, "params": self.params, "rerun_of": self.rerun_of, "started": self.started,
                "commit": self.commit, "machines": self.machines, "waiting": self.waiting,
                "never_started": self.never_started,
                "cancel_requested": self.cancel_requested, "end_now": self.end_now, "outcome": self.outcome,
                "stages": stages}


class JobFailed(Exception):
    pass


class JobBusy(RuntimeError):
    """A job cannot start because of one that is running or waiting; ``job`` is that one."""

    def __init__(self, job: Job | None = None):
        super().__init__("another job is still running")
        self.job = job


class JobHeld(JobBusy):
    """No run may start for now although none is in the way: Proxer itself is being updated. Schedules try again."""

    def __init__(self, why: str):
        RuntimeError.__init__(self, why)
        self.job = None


def confirmed_replaces(items: list[dict]) -> dict[int, set[tuple] | None]:
    """options.replace_vms as ApplyOptions.replace. A VM listed twice keeps the stricter entry merged:
    every value set that was confirmed for it."""
    out: dict[int, set[tuple] | None] = {}
    for it in items:
        vmid, changes = int(it["vmid"]), it.get("changes")
        values = confirmed_values(changes) if changes is not None else None
        if vmid in out and out[vmid] is not None and values is not None:
            values |= out[vmid] or set()
        elif vmid in out and values is None:
            values = out[vmid]
        out[vmid] = values
    return out


def skipped_replacements(r: Any, events: list[dict], in_job: bool = False) -> list[str]:
    """VMs whose replacement was skipped (needs allow_replace): the apply did not do what the spec says,
    so it must not count as a success, and a deploy must not configure the old guest (review A-28).
    ``in_job``: inside a job definition, where allow_replace does not exist."""
    names = [str(ev.get("vm")) for ev in events
             if ev.get("type") == "change" and ev.get("kind") == "replace" and ev.get("status") == "skipped"]
    if names and in_job:
        r.log(f"✘ not replaced (a job never replaces VMs; confirm it on the Rollout page): {', '.join(names)}")
    elif names:
        r.log(f"✘ not replaced (needs 'allow replace'): {', '.join(names)}")
    return names


# Marks of the applier that are about the whole run, not about one machine: after them a deploy configures nothing.
APPLY_STOPS = {"replace", "cancelled"}


def left_out(r: Any, failed: list[str], not_replaced: list[str]) -> set[str] | None:
    """After the Proxmox part of a deploy that did not fully work: the machines its software part leaves out, or
    None when it must not run at all (the plan was not the confirmed one, or the run was cancelled). One machine
    that cannot be created does not keep the software from the others; the run still counts as failed."""
    if APPLY_STOPS.intersection(failed):
        r.log("! the Proxmox part did not run to its end: no software is configured in this run")
        return None
    out = {Path(name).stem for name in failed if name != "destroy"} | set(not_replaced)
    if out:
        r.log(f"! not configured in this run, the Proxmox part failed for them: {', '.join(sorted(out))}")
    return out


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:  # removed meanwhile
        return 0.0


def _size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def load_env_file(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if path.exists():
        for raw in path.read_text().splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


class JobRunner:
    def __init__(self, root: Path, engine: Engine, after: Any = None,
                 notify: Callable[[Job, JobDef | None, str], None] | None = None):
        # Called when a run has ended, before the next waiting run starts: what it starts goes first.
        self.idle: Callable[[], None] | None = None
        # Why a run a schedule started is not wanted any more, asked when it has waited (Scheduler.still_due).
        self.still_due: Callable[[Job], str | None] = lambda job: None
        self.root = root
        self.engine = engine
        self.after = after or (lambda job: None)  # called after every job (commit, cache clear)
        self.notify = notify  # called at the end of every run with its final status
        # The machines whoever starts a run is limited to (access.py); None: not limited.
        self.access: Callable[[str | None], Machines] = lambda actor: None
        # Whether an account may (still) start runs: asked again when a run that waited has its turn.
        self.allowed: Callable[[str | None], bool] = lambda actor: True
        # For the audit log: a run was started; it ended with this status.
        self.on_started: Callable[[Job], None] = lambda job: None
        self.on_ended: Callable[[Job, str], None] = lambda job, status: None
        # Why no run may start now (a rename that is not finished), or None.
        self.blocked: Callable[[], str | None] = lambda: None
        # Why no run may start for a few minutes (an update of Proxer), or None. Asked under the lock.
        self.held: Callable[[], str | None] = lambda: None
        self.interrupted: list[Job] = []  # runs that load() marked failed
        self.jobs: dict[str, Job] = {}
        self._queue: list[tuple[Job, JobDef | None]] = []  # the runs that wait, first in, first out
        self._turn: int | None = None  # the thread that calls `idle`: for it, the waiting runs do not count
        self._starts = 0  # how many runs were started so far
        self._handoff = threading.Lock()  # one ended run at a time passes the runner on
        self._lock = threading.RLock()

    @property
    def jobs_dir(self) -> Path:
        return self.root / ".proxer" / "jobs"

    def load(self) -> None:
        """Read saved jobs. A job that was running when Proxer stopped is marked failed."""
        if not self.jobs_dir.exists():
            return
        for p in sorted(self.jobs_dir.glob("*.json")):
            try:
                job = Job.from_json(json.loads(p.read_text()))
            except (ValueError, KeyError, OSError, TypeError) as err:
                log.warning("saved job %s is unreadable and was skipped: %s", p.name, type(err).__name__)
                continue
            if job.status in ("queued", "running"):
                job.status = job.outcome = "failed"
                job.finished = job.finished or p.stat().st_mtime
                job.lines.append("✘ interrupted: Proxer stopped while this run was waiting, it had not started"
                                 if job.waiting else "✘ interrupted: Proxer stopped while this job was running")
                job.never_started, job.waiting = job.waiting, False
                log.warning("job %s (%s %s) was interrupted by a restart: marked failed", job.id, job.action,
                            job.target or "-")
                self._save(job)
                self.interrupted.append(job)
            self.jobs[job.id] = job

    @property
    def outputs_dir(self) -> Path:
        return self.root / ".proxer" / "run-output"

    def _settings(self) -> Settings:
        try:
            return self.engine.store.load_settings()
        except Exception as err:  # noqa: BLE001 - settings somebody is repairing by hand
            log.warning("the settings cannot be read (%s): the defaults count for the runs", type(err).__name__)
            return Settings()

    def output(self, job: Job, n: int) -> dict[str, Any] | None:
        """What step ``n`` of the run did in full, None when it is not kept (any more)."""
        logs = job.outputs
        return logs.read(n) if logs else read_output(self.outputs_dir / f"{job.id}.jsonl", n)

    def _old_outputs(self, days: int) -> None:
        """Outputs go with their run, or before it when they are older than ``days`` or all of them take too much."""
        room = MAX_OUTPUTS
        for p in sorted(self.outputs_dir.glob("*.jsonl"), key=_mtime, reverse=True):
            job = self.jobs.get(p.stem)
            room -= _size(p)
            if job is None or job.status in DONE and (
                    not days or room < 0 or _mtime(p) < time.time() - days * 86400):
                p.unlink(missing_ok=True)

    def _write(self, job_id: str, data: dict) -> None:
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.jobs_dir / f".{job_id}.tmp"
        tmp.write_text(json.dumps(data))
        tmp.replace(self.jobs_dir / f"{job_id}.json")

    def _save(self, job: Job) -> None:
        try:
            self._write(job.id, job.to_json())
            with self._lock:  # other threads iterate snapshots of self.jobs taken under the same lock
                for gone in self._routine():
                    (self.jobs_dir / f"{gone}.json").unlink(missing_ok=True)
                    self.jobs.pop(gone, None)
                s = self._settings()
                old = sorted(self.jobs_dir.glob("*.json"), key=_mtime)[:-s.keep_runs]
                for p in old:
                    if p.stem in self.jobs and self.jobs[p.stem].status not in DONE:
                        continue  # it is running or waits: without its entry nobody could follow or stop it
                    p.unlink(missing_ok=True)
                    self.jobs.pop(p.stem, None)
                self._old_outputs(s.keep_output_days)
        except OSError as err:  # the log is still in memory; never fail a run over this
            log.warning("cannot save job %s to %s: %s", job.id, self.jobs_dir, err)

    def _routine(self) -> list[str]:
        """The runs that go first: what a schedule started and what succeeded, beyond the newest KEEP_ROUTINE of
        the same schedule. A failed or cancelled one stays, and so does every run a person started."""
        same: dict[tuple, list[Job]] = {}
        for j in sorted(self.jobs.values(), key=lambda j: j.created):
            if j.source == "schedule" and j.status == "succeeded":
                same.setdefault((j.action, j.target, j.job_def), []).append(j)
        return [j.id for runs in same.values() for j in runs[:-KEEP_ROUTINE]]

    def all(self) -> list[Job]:
        """A snapshot of the known jobs: safe to iterate while jobs start, end and are pruned."""
        with self._lock:
            return list(self.jobs.values())

    def _going(self) -> list[Job]:
        """The runs that are running, or whose thread is about to start."""
        with self._lock:
            return [j for j in self.jobs.values() if j.status in ("queued", "running") and not j.waiting]

    def limit(self) -> int:
        """How many runs may go at the same time."""
        try:
            return self.engine.store.load_settings().parallel_runs
        except Exception as err:  # noqa: BLE001 - settings somebody is repairing by hand
            log.warning("the settings cannot be read (%s): one run at a time", type(err).__name__)
            return 1

    @property
    def several(self) -> bool:
        return self.limit() > 1

    def busy(self) -> bool:
        """Whether a run is going, or others wait and it is not the turn of whoever asks. With one run at a time
        nothing starts now that does not queue; with several, ``submit`` knows."""
        with self._lock:
            return bool(self._going()) or bool(self._queue) and self._turn != threading.get_ident()

    def _claim(self, job: Job, jobdef: JobDef | None, limit: int) -> Claim:
        """Of a run that is not going yet: worked out each time, the workspace may have changed."""
        return ALONE if limit == 1 else claims.of_run(self.engine.store, job.action, job.target, job.options, jobdef,
                                                      job.params)

    def _ready(self, new: tuple[Job, JobDef | None] | None = None) -> list[tuple[Job, JobDef | None, Claim]]:
        """The waiting runs that may start now, with ``new`` at the end of the queue: there is room, and none is in
        conflict with a run that is going or with an earlier one that still has to wait (`_passable`: except with
        that). With one run at a time, what is started in the turn of ``idle`` does not look at the queue."""
        limit, going = self.limit(), self._going()
        taken = [j.claim for j in going]
        room = limit - sum(limit == 1 or not j.background for j in going)
        ahead: list[Claim] = []
        out = []
        mine = new is not None and limit == 1 and self._turn == threading.get_ident()
        for job, jobdef in [*([] if mine else self._queue), *([new] if new else [])]:
            claim = self._claim(job, jobdef, limit)
            aside = limit > 1 and job.background
            if (aside or room > 0) and not any(claims.conflict(claim, c) for c in (*taken, *ahead)):
                taken.append(claim)
                room -= not aside
                out.append((job, jobdef, claim))
            elif not self._passable(job, limit):
                ahead.append(claim)
        return out

    @staticmethod
    def _passable(job: Job, limit: int) -> bool:
        """Whether later runs may start before this waiting one although they are in conflict with it."""
        return limit > 1 and job.background and time.time() - job.created < BACKGROUND_WAIT

    def _in_the_way(self, job: Job, jobdef: JobDef | None, ahead: list[tuple[Job, JobDef | None]]
                    ) -> tuple[Job | None, str | None]:
        """The run ``job`` waits for and why: the nearest one before it that it is in conflict with. Without a
        conflict it waits for room, not for a certain run."""
        limit, going = self.limit(), self._going()
        last = ahead[-1][0] if ahead else going[-1] if going else None
        if limit == 1:
            return last, None

        def wants(j: Job, jd: JobDef | None) -> Claim:
            now = time.monotonic()
            if j.wants is None or now - j.wants[0] > 5:
                j.wants = now, self._claim(j, jd, limit)
            return j.wants[1]

        claim = wants(job, jobdef)
        for other, theirs in [*((j, wants(j, jd)) for j, jd in reversed(ahead) if not self._passable(j, limit)),
                              *((j, j.claim) for j in reversed(going))]:
            if why := claims.conflict(claim, theirs):
                return other, why
        return None, f"at most {limit} runs go at the same time"

    def waiting(self) -> list[Job]:
        """The runs in the queue, the next one first."""
        with self._lock:
            return [job for job, _ in self._queue]

    def place(self, job: Job) -> tuple[int, Job | None, str | None] | None:
        """Where a waiting run is in the queue (1 = first), the run it waits for (None: just for room) and why (None:
        they go one after the other anyway). None: it does not wait."""
        if not job.waiting:
            return None
        with self._lock:
            n = next((i for i, (j, _) in enumerate(self._queue) if j is job), None)
            if n is None:  # it started just now
                return None
            return n + 1, *self._in_the_way(job, self._queue[n][1], self._queue[:n])

    def _same_waiting(self, action: str, target: str | None, options: dict, params: dict, jobdef: JobDef | None,
                      limit: set[str] | None) -> Job | None:
        """A waiting run that does the same: a second press of the button is not a second run. A different run on
        the same target in between counts: start, shut down, start again are three runs. So does a job definition
        that was changed meanwhile: the waiting run has the old steps."""
        for j, jd in reversed(self._queue):
            if (j.action, j.target, j.options, j.params, jd, j.limited_to) == \
                    (action, target, options, params, jobdef, limit):
                return j
            if target and j.target == target:
                return None
        return None

    @contextmanager
    def quiet(self) -> Iterator[None]:
        """No run is going and none starts inside the block; JobBusy when one is (or waits). Take the store's lock
        first when both are needed."""
        with self._lock:
            if active := next((j for j in self.jobs.values() if j.status not in DONE), None):
                raise JobBusy(active)
            if why := self.held():
                raise JobHeld(why)
            yield

    def renamed(self, old: str, new: str) -> None:
        """The runs of a machine stay with it: who may see them goes by its name. Their targets and logs keep the
        name it had, and ``Job.renamed`` says which machine that is now. Raises when one cannot be written."""
        with self._lock:
            for job in list(self.jobs.values()):
                if old not in (job.machines or []) and not (job.action == "vm-rename" and
                                                            old in (job.target, *job.renamed.values())):
                    continue
                machines = job.machines and [new if m == old else m for m in job.machines]
                names = {k: new if v == old else v for k, v in job.renamed.items()}
                names.setdefault(old, new)
                path = self.jobs_dir / f"{job.id}.json"
                at = _mtime(path)
                self._write(job.id, {**job.to_json(), "machines": machines, "renamed": names})
                job.machines, job.renamed = machines, names  # only now: a second try finds what is left
                if at:
                    os.utime(path, (at, at))  # the oldest runs go first, by this time

    def runs_of(self, job_id: str) -> list[Job]:
        return sorted((j for j in self.all() if j.job_def == job_id), key=lambda j: -j.created)

    def submit(self, action: Action | str, target: str | None = None, options: dict | None = None,
               source: str = "ui", wait: bool = False, actor: str | None = None,
               jobdef: JobDef | None = None, params: dict | None = None, rerun_of: str | None = None,
               queue: bool = False) -> Job:
        """Start a run. ``queue``: when it cannot go now, wait instead of raising JobBusy; the answer may then be a
        run that waits already and does the same."""
        if action != "pipeline":
            options = check_options(action, options)  # ValueError for loose or unknown options
            if action == "pbs-apply" and options:
                raise ValueError("options: the rules of a backup server are set in a step of a job or in the "
                                 "connection, not for one run")
        if why := self.blocked():
            raise ValueError(why)
        machines = run_machines(action, target, jobdef, self.engine.store.list_machines, self._app_machines, options)
        limit = self.access(actor)
        check_run(limit, action, options or {}, machines)  # AccessDenied before anything is touched
        if several := (options or {}).get("machines"):
            if target:
                raise ValueError("options.machines: name one machine as the target, or several here, not both")
            self._all_there(several)
        self._still_there(action, target, options or {})
        reach = None if limit is None else set(machines or [])
        with self._lock:
            if why := self.held():
                raise JobHeld(why)
            job = Job(id=uuid.uuid4().hex[:12], action=action, target=target, options=options or {}, source=source,
                      actor=actor, job_def=jobdef.id if jobdef else None, params=params or {}, rerun_of=rerun_of,
                      machines=machines, limited_to=reach,
                      background=source == "schedule" and action in BACKGROUND)
            now = next((c for j, _, c in self._ready((job, jobdef)) if j is job), None)
            waits = now is None
            if waits:
                same = self._same_waiting(action, target, options or {}, params or {}, jobdef, reach) \
                    if queue else None
                if same is not None:
                    same.background = same.background and job.background  # now somebody waits for it
                    return same
                if not queue or len(self._queue) >= MAX_WAITING:
                    going = self._going()
                    met = self._in_the_way(job, jobdef, self._queue)[0] if self.several else None
                    raise JobBusy(met or (going[0] if going else next(iter(self.waiting()), None)))
            job.waiting, job.claim = waits, now or ALONE
            self.jobs[job.id] = job
            self._starts += not waits
            if waits:  # saved and recorded under the lock: it may start as soon as the lock is free
                self._queue.append((job, jobdef))
                self._save(job)
                self.on_started(job)
                log.info("job %s waits: %s %s (source %s, by %s)", job.id, action, target or "-", source, actor or "-")
        if waits:
            if wait:
                with job.cond:
                    job.cond.wait_for(lambda: job.status in DONE)
            return job
        self._save(job)
        self.on_started(job)
        log.info("job %s started: %s %s (source %s, by %s)", job.id, action, target or "-", source, actor or "-")
        t = threading.Thread(target=self._run, args=(job, jobdef), daemon=True)
        t.start()
        if wait:
            t.join()
        return job

    def _all_there(self, names: list[str]) -> None:
        known = {m.name for m in self.engine.store.list_machines()}
        if gone := [n for n in names if n not in known]:
            raise ValueError(f"no machine named {', '.join(gone)} in the spec")

    def _still_there(self, action: str, target: str | None, options: dict[str, Any]) -> None:
        """A run on one machine that is not in the spec does nothing, and must not end as if it had. Only a rollout
        that may destroy is about such a machine: it takes it off Proxmox. With a file that does not load, the run
        itself says what is wrong with it."""
        store = self.engine.store
        if target and action in MACHINE_ACTIONS and not options.get("allow_destroy") and \
                store.name_taken(target) is None and target not in {m.name for m in store.list_machines()}:
            raise ValueError(f"{target} is not in the spec any more (or never was): there is nothing to do on it")

    def _app_machines(self, app_id: str) -> list[str] | None:
        app = self.engine.store.try_app(app_id)
        return app.machines if app else None

    def submit_pipeline(self, jd: JobDef, source: str = "ui", actor: str | None = None,
                        params: dict | None = None, wait: bool = False, rerun_of: str | None = None,
                        queue: bool = False) -> Job:
        """Start a run of a job definition. ``params`` must already be resolved (pipelines.resolve_params)."""
        return self.submit("pipeline", jd.id, {}, source=source, wait=wait, actor=actor, jobdef=jd,
                           params=params, rerun_of=rerun_of, queue=queue)

    def cancel(self, job_id: str, waiting: bool = False, now: bool = False) -> bool:
        """Cooperative: the run stops before its next step. One that waits never starts.
        ``waiting``: only take it out of the queue; False when it has started meanwhile.
        ``now``: end the step that is going too. What it was doing on the machine may be half done then."""
        job = self.jobs.get(job_id)
        if not job or job.status not in ("queued", "running"):
            return False
        with self._lock:
            if job.waiting:
                self._queue = [(j, jd) for j, jd in self._queue if j is not job]
                job.waiting, job.never_started = False, True
                job.cancel_requested, job.finished = True, time.time()
                job.log("■ cancelled while it was waiting: it had not started")
                self.on_ended(job, "cancelled")
                job.status = job.outcome = "cancelled"
                self._save(job)
                log.info("job %s cancelled while it was waiting", job_id)
                with job.cond:
                    job.cond.notify_all()
                self.look_again()  # what waited only for this one
                return True
            if waiting:
                return False
        first, job.cancel_requested = not job.cancel_requested, True
        if now and not job.end_now:
            job.end_now = True
            log.info("job %s: to end at once", job_id)
            job.log("! cancel requested: the step that is going is ended now. A task on Proxmox is still waited for")
        elif first:
            log.info("job %s: cancel requested", job_id)
            job.log("! cancel requested: stopping after the current step")
        return True

    def look_again(self) -> None:
        """Start waiting runs that may go by now although no run has ended: one was taken out of the queue, or the
        settings allow more. With one run at a time there is nothing to find."""
        if self._queue and self.several:
            self._start_next()

    def _start_next(self) -> None:
        """Start every run of the queue that may go now."""
        with self._lock:
            ready = self._ready() if self._queue else []
            for job, _, claim in ready:
                self._queue = [(j, jd) for j, jd in self._queue if j is not job]
                job.waiting, job.claim = False, claim
                self._starts += 1
                self._save(job)
        for job, jobdef, _ in ready:
            log.info("job %s started after waiting %.0fs: %s %s", job.id, time.time() - job.created, job.action,
                     job.target or "-")
            threading.Thread(target=self._run, args=(job, jobdef, True), daemon=True).start()

    def _check_again(self, job: Job, jobdef: JobDef | None) -> None:
        """What may have changed while a run waited: the account and its rights, the machines the run is about, and
        whether its job still exists. Its machines are what it works on now: who sees the run depends on them."""
        if not self.allowed(job.actor):
            raise JobFailed("not started: the account that asked for this run may not start runs any more")
        machines = run_machines(job.action, job.target, jobdef, self.engine.store.list_machines, self._app_machines,
                                job.options)
        limit = self.access(job.actor)
        try:
            check_run(limit, job.action, job.options, machines)
        except AccessDenied as err:
            raise JobFailed(f"not started: {err}") from err
        try:
            self._all_there(job.options.get("machines") or [])
            self._still_there(job.action, job.target, job.options)
        except ValueError as err:
            raise JobFailed(f"not started: {err}") from err
        job.machines, job.limited_to = machines, None if limit is None else set(machines or [])
        if job.source == "schedule" and (why := self.still_due(job)):
            raise JobFailed(f"not started: {why}")
        if jobdef is not None and self.engine.store.get_jobdef(jobdef.id) is None:
            raise JobFailed(f"not started: the job '{jobdef.id}' was deleted while this run waited")

    def _run(self, job: Job, jobdef: JobDef | None = None, waited: bool = False) -> None:
        job.status = "running"
        job.started = time.time()
        final: Status = "failed"
        job.outputs = StepLogs(self.outputs_dir / f"{job.id}.jsonl", self._settings().keep_output_days > 0)
        e = self.engine
        try:
            job.commit = e.store.head()  # the history page links a run to the state it worked from
        except Exception as err:  # noqa: BLE001 - only a link; never a reason not to run
            log.debug("job %s: the workspace commit is unknown: %s", job.id, type(err).__name__)
        o = job.options
        names = [job.target] if job.target else o.get("machines")  # several machines named: only those
        part = {k: o[k] for k in PARTS if o.get(k)}
        physical = bool(job.target) and job.action != "pipeline" and e.store.try_host(job.target) is not None
        try:
            ok = True
            if waited:
                self._check_again(job, jobdef)
            if physical and job.action in ("apply", "destroy"):
                raise JobFailed(f"{job.target} is a physical host: there is nothing to {job.action} on Proxmox")
            if physical and job.action == "deploy":  # no Proxmox part: only the modules
                ok = not any(r.failed for r in e.configure(job, names, part=part))
            elif job.action == "pipeline":
                from .pipelines import run_pipeline

                if jobdef is None:
                    raise JobFailed(f"job definition '{job.target}' not found")
                ok = run_pipeline(job, e, jobdef, job.params)
            elif job.action == "plan":
                p = e.plan()
                e._report_plan(job, p)
                ok = not p.errors
            elif job.action in ("apply", "deploy"):
                ids = o.get("destroy_vmids")
                seen = o.get("replace_vms")
                disks = o.get("destroy_vms")
                mark = len(job.events)
                failed: list[str] = []
                ok = e.apply(job, ApplyOptions(allow_destroy=bool(o.get("allow_destroy")),
                                               allow_replace=bool(o.get("allow_replace")),
                                               only=set(names) if names else None,
                                               destroy_vmids={int(x) for x in ids} if isinstance(ids, list) else None,
                                               destroy_disks={int(d["vmid"]): set(d.get("loses") or []) for d in disks}
                                               if isinstance(disks, list) else None,
                                               replace=confirmed_replaces(seen) if isinstance(seen, list) else None),
                             failed)
                not_replaced = skipped_replacements(job, job.events[mark:])
                ok = ok and not not_replaced
                if job.action == "deploy":
                    skip = set() if ok else left_out(job, failed, not_replaced)
                    if skip is not None and not (names and skip.issuperset(names)):
                        ok = not any(r.failed for r in e.configure(job, names, skip=skip, part=part)) and ok
            elif job.action in ("configure", "check"):
                ok = not any(r.failed for r in e.configure(job, names, check_only=job.action == "check", part=part))
            elif job.action == "destroy":
                if not names and not o.get("all"):
                    raise JobFailed("destroy needs a target VM (or options.all = true for every VM in the spec)")
                ok = e.destroy(job, names)
            elif job.action == "drift":
                ok = bool(e.drift(job, guests=o.get("guests", True)).get("ok"))
            elif job.action == "image-build":
                if not job.target:
                    raise JobFailed("image-build needs a target image")
                e.build_image(job, job.target)
            elif job.action == "service-user":
                ok = e.service_user(job, names)
            elif job.action == "power":
                if not names:
                    raise JobFailed("power needs a target VM, or options.machines")
                ok = e.power_all(job, names, str(o.get("action", "start")))
            elif job.action == "updates":
                reps = e.updates_check(job, names, vulns=o.get("vulns", True) is not False)
                ok = not any(rep.get("error") for rep in reps)
            elif job.action == "upgrade":
                if not names and not o.get("all"):
                    raise JobFailed("upgrade needs a target VM (or options.machines, or options.all = true for every "
                                    "VM)")
                ok = e.update(job, names, o)
            elif job.action in ("dns-check", "dns-apply"):
                ok = e.dns(job, names, apply=job.action == "dns-apply", delete=o.get("delete", True) is not False)
            elif job.action in ("proxy-check", "proxy-apply"):
                ok = e.proxy(job, names, apply=job.action == "proxy-apply", delete=o.get("delete", True) is not False)
            elif job.action in ("nas-check", "nas-apply"):
                ok = e.nas(job, names, apply=job.action == "nas-apply", delete=o.get("delete", True) is not False)
            elif job.action == "module-remove":
                if not job.target or not o.get("module"):
                    raise JobFailed("module-remove needs a target machine and options.module")
                ok = e.remove_module(job, job.target, str(o["module"]), job.actor)
            elif job.action in ("app-install", "app-remove"):
                if not job.target:
                    raise JobFailed(f"{job.action} needs a target app")
                ok = e.install_app(job, job.target, backup=o.get("backup") is not False,
                                   delete=o.get("delete") is not False) \
                    if job.action == "app-install" else e.remove_app(job, job.target, job.actor)
            elif job.action == "service-check":
                ok = e.services(job, names)
            elif job.action == "space-check":
                ok = e.space(job, names, o)
            elif job.action in ("pbs-check", "pbs-apply"):
                ok = e.pbs(job, names, apply=job.action == "pbs-apply")
            elif job.action == "vm-backup":
                ok = e.vm_backup(job, names, o)
            elif job.action == "vm-rename":
                if not job.target:
                    raise JobFailed("vm-rename needs a target machine")
                ok = e.renamed(job, job.target, str(o.get("old") or ""))
            elif job.action == "vm-restore":
                if not job.target:
                    raise JobFailed("vm-restore needs a target machine")
                ok = e.vm_restore(job, job.target, o)
            elif job.action == "restore-test":
                if not job.target and not o.get("count"):
                    raise JobFailed("restore-test needs a target machine, or options.count for the machines that have "
                                    "waited longest")
                ok = e.restore_tests(job, names, o)
            elif job.action == "certificate":
                ok = e.certificates(job, job.target, force=bool(o.get("force")))
            else:
                raise JobFailed(f"unknown action {job.action}")
            if job.stopped_early:
                final = "cancelled"
                job.log(f"■ {job.action} cancelled")
            elif not ok:
                raise JobFailed(f"{job.action} finished with errors")
            else:
                final = "succeeded"
                job.log(f"✔ {job.action} finished" + {
                    "nothing": ": there was nothing to do", "notes": ", with notes (the lines that begin with !)",
                }.get(job.ends_as(final), ""))
        except (JobFailed, EngineError, ProxmoxError) as err:
            final = "cancelled" if job.stopped_early else "failed"
            job.log(f"✘ {err}")
        except Exception as err:  # surface anything to the UI log
            final = "failed"
            job.log(f"✘ internal error: {err!r}")
            log.exception("job %s (%s %s): internal error", job.id, job.action, job.target or "-")
        finally:
            # The job counts as running until the workspace is committed, the notification is sent and
            # the job is saved, so the next job (and anyone polling) sees the finished state.
            job.finished = time.time()
            try:
                self.after(job)
            except Exception as err:  # the git commit is part of the result (review A-15)
                job.log(f"✘ saving the workspace (git commit) failed: {err!r}")
                log.exception("job %s: saving the workspace (git commit) failed", job.id)
                if final == "succeeded":
                    final = "failed"
            if self.notify is not None:
                try:
                    self.notify(job, jobdef, final)
                except Exception as err:  # a notification never fails a run
                    job.log(f"! notification failed: {type(err).__name__}")
                    log.exception("job %s: notification failed", job.id)
            job.outcome = job.ends_as(final)
            self.on_ended(job, final)
            job.status = final  # type: ignore[assignment]
            job.outputs = None  # from now on they are read from the file
            self._save(job)
            last = job.lines[-1] if job.lines and final == "failed" else ""
            log.log(logging.INFO if final == "succeeded" else logging.WARNING, "job %s %s: %s %s in %.1fs%s",
                    job.id, final, job.action, job.target or "-", job.finished - (job.started or job.created),
                    f" ({last[:200]})" if last else "")
            with job.cond:
                job.cond.notify_all()
            self._pass_on(job)

    def _pass_on(self, job: Job) -> None:
        """``job`` has ended: first what follows from it (idle), then the next waiting runs. With one run at a time, a
        run that was started meanwhile passes the runner on itself when it ends, even when it has ended by now."""
        with self._handoff:
            before = self._starts
            if self.idle is not None:
                self._turn = threading.get_ident()
                try:
                    self.idle()
                except Exception:  # a follow-up that does not start never touches this run
                    log.exception("job %s: follow-up after the run failed", job.id)
                finally:
                    self._turn = None
            if self._starts == before or self.several:
                self._start_next()
