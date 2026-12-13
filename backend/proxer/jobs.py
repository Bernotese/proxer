"""Background jobs: one engine run at a time, with a live log and structured events for the UI.

Finished jobs are saved to ``.proxer/jobs/`` so their logs survive a restart.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from .engine import EngineError
from .engine.service import Engine
from .engine.vms import ApplyOptions
from .proxmox import ProxmoxError

Action = Literal["plan", "apply", "configure", "check", "deploy", "destroy", "drift", "image-build", "power",
                 "updates", "upgrade"]
Status = Literal["queued", "running", "succeeded", "failed"]
KEEP_JOBS = 200


@dataclass
class Job:
    id: str
    action: Action
    target: str | None = None
    options: dict[str, Any] = field(default_factory=dict)
    source: str = "ui"  # ui | api | schedule | cli
    status: Status = "queued"
    created: float = field(default_factory=time.time)
    finished: float | None = None
    lines: list[str] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    cond: threading.Condition = field(default_factory=threading.Condition, repr=False)

    # Reporter protocol
    def log(self, line: str) -> None:
        with self.cond:
            self.lines.append(line.rstrip("\n"))
            self.cond.notify_all()

    def event(self, etype: str, **data: Any) -> None:
        with self.cond:
            self.events.append({"type": etype, "t": time.time(), **data})
            self.cond.notify_all()

    def to_json(self) -> dict:
        return {**self.summary(), "log": self.lines, "events": self.events}

    @classmethod
    def from_json(cls, data: dict) -> Job:
        job = cls(id=data["id"], action=data["action"], target=data.get("target"),
                  options=data.get("options") or {}, source=data.get("source", "ui"), status=data["status"],
                  created=data["created"], finished=data.get("finished"))
        job.lines = list(data.get("log") or [])
        job.events = list(data.get("events") or [])
        return job

    def summary(self) -> dict:
        return {"id": self.id, "action": self.action, "target": self.target, "options": self.options,
                "source": self.source, "status": self.status, "created": self.created,
                "finished": self.finished, "lines": len(self.lines)}


class JobFailed(Exception):
    pass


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
    def __init__(self, root: Path, engine: Engine, after: Any = None):
        self.root = root
        self.engine = engine
        self.after = after or (lambda job: None)  # called after every job (commit, cache clear)
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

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
            except (ValueError, KeyError, OSError, TypeError):
                continue
            if job.status in ("queued", "running"):
                job.status = "failed"
                job.finished = job.finished or p.stat().st_mtime
                job.lines.append("✘ interrupted: Proxer stopped while this job was running")
                self._save(job)
            self.jobs[job.id] = job

    def _save(self, job: Job) -> None:
        try:
            self.jobs_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.jobs_dir / f".{job.id}.tmp"
            tmp.write_text(json.dumps(job.to_json()))
            tmp.replace(self.jobs_dir / f"{job.id}.json")
            old = sorted(self.jobs_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)[:-KEEP_JOBS]
            for p in old:
                p.unlink(missing_ok=True)
                self.jobs.pop(p.stem, None)
        except OSError:
            pass  # the log is still in memory; never fail a run over this

    def busy(self) -> bool:
        return any(j.status in ("queued", "running") for j in self.jobs.values())

    def submit(self, action: Action, target: str | None = None, options: dict | None = None,
               source: str = "ui", wait: bool = False) -> Job:
        with self._lock:
            if self.busy():
                raise RuntimeError("another job is still running")
            job = Job(id=uuid.uuid4().hex[:12], action=action, target=target, options=options or {}, source=source)
            self.jobs[job.id] = job
        self._save(job)
        t = threading.Thread(target=self._run, args=(job,), daemon=True)
        t.start()
        if wait:
            t.join()
        return job

    def _run(self, job: Job) -> None:
        job.status = "running"
        final: Status = "failed"
        e = self.engine
        o = job.options
        names = [job.target] if job.target else None
        try:
            ok = True
            if job.action == "plan":
                e._report_plan(job, e.plan())
            elif job.action in ("apply", "deploy"):
                ids = o.get("destroy_vmids")
                ok = e.apply(job, ApplyOptions(allow_destroy=bool(o.get("allow_destroy")),
                                               allow_replace=bool(o.get("allow_replace")),
                                               only=set(names) if names else None,
                                               destroy_vmids={int(x) for x in ids} if isinstance(ids, list) else None))
                if job.action == "deploy" and ok:
                    ok = not any(r.failed for r in e.configure(job, names))
            elif job.action in ("configure", "check"):
                ok = not any(r.failed for r in e.configure(job, names, check_only=job.action == "check"))
            elif job.action == "destroy":
                if not names and not o.get("all"):
                    raise JobFailed("destroy needs a target VM (or options.all = true for every VM in the spec)")
                ok = e.destroy(job, names)
            elif job.action == "drift":
                e.drift(job, guests=o.get("guests", True))
            elif job.action == "image-build":
                if not job.target:
                    raise JobFailed("image-build needs a target image")
                e.build_image(job, job.target)
            elif job.action == "power":
                if not job.target:
                    raise JobFailed("power needs a target VM")
                e.power(job, job.target, str(o.get("action", "start")))
            elif job.action == "updates":
                ok = not any(rep.get("error") for rep in e.updates_check(job, names))
            elif job.action == "upgrade":
                if not job.target and not o.get("all"):
                    raise JobFailed("upgrade needs a target VM (or options.all = true for every VM)")
                ok = e.update(job, names, o)
            else:
                raise JobFailed(f"unknown action {job.action}")
            if not ok:
                raise JobFailed(f"{job.action} finished with errors")
            final = "succeeded"
            job.log(f"✔ {job.action} finished")
        except (JobFailed, EngineError, ProxmoxError) as err:
            final = "failed"
            job.log(f"✘ {err}")
        except Exception as err:  # noqa: BLE001 - surface anything to the UI log
            final = "failed"
            job.log(f"✘ internal error: {err!r}")
        finally:
            # The job counts as running until the workspace is committed and the job is saved, so the
            # next job (and anyone polling) sees the finished state.
            job.finished = time.time()
            try:
                self.after(job)
            except Exception as err:  # noqa: BLE001
                job.log(f"! after-job hook failed: {err!r}")
            job.status = final  # type: ignore[assignment]
            self._save(job)
            with job.cond:
                job.cond.notify_all()
