"""Runs terraform / ansible as background jobs and keeps their logs for the UI.

One job runs at a time: Terraform state and Ansible runs must not overlap.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

Action = Literal["plan", "apply", "configure", "deploy", "destroy"]
Status = Literal["queued", "running", "succeeded", "failed"]


@dataclass
class Job:
    id: str
    action: Action
    status: Status = "queued"
    created: float = field(default_factory=time.time)
    finished: float | None = None
    lines: list[str] = field(default_factory=list)
    cond: threading.Condition = field(default_factory=threading.Condition, repr=False)

    def log(self, line: str) -> None:
        with self.cond:
            self.lines.append(line.rstrip("\n"))
            self.cond.notify_all()

    def summary(self) -> dict:
        return {"id": self.id, "action": self.action, "status": self.status,
                "created": self.created, "finished": self.finished, "lines": len(self.lines)}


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
    def __init__(self, root: Path, prepare: Callable[[], None], after_apply: Callable[[dict], None],
                 secrets_env: Path):
        self.root = root
        self.prepare = prepare          # re-render IaC from spec
        self.after_apply = after_apply  # store outputs, re-render inventory, commit
        self.secrets_env = secrets_env
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def busy(self) -> bool:
        return any(j.status in ("queued", "running") for j in self.jobs.values())

    def submit(self, action: Action) -> Job:
        with self._lock:
            if self.busy():
                raise RuntimeError("another job is still running")
            job = Job(id=uuid.uuid4().hex[:12], action=action)
            self.jobs[job.id] = job
        threading.Thread(target=self._run, args=(job,), daemon=True).start()
        return job

    # --- execution -----------------------------------------------------------
    def _run(self, job: Job) -> None:
        job.status = "running"
        try:
            self.prepare()
            steps = {
                "plan": [self._tf_init, self._tf_plan],
                "apply": [self._tf_init, self._tf_apply, self._tf_output],
                "configure": [self._ansible],
                "deploy": [self._tf_init, self._tf_apply, self._tf_output, self._ansible],
                "destroy": [self._tf_init, self._tf_destroy],
            }[job.action]
            for step in steps:
                step(job)
            job.status = "succeeded"
            job.log(f"✔ {job.action} finished")
        except JobFailed as e:
            job.status = "failed"
            job.log(f"✘ {e}")
        except Exception as e:  # noqa: BLE001 - surface anything to the UI log
            job.status = "failed"
            job.log(f"✘ internal error: {e!r}")
        finally:
            job.finished = time.time()
            with job.cond:
                job.cond.notify_all()

    def _env(self) -> dict[str, str]:
        env = {**os.environ, **load_env_file(self.secrets_env), "TF_IN_AUTOMATION": "1",
               "ANSIBLE_FORCE_COLOR": "0", "TF_INPUT": "0"}
        return env

    def _exec(self, job: Job, cmd: list[str], cwd: Path, capture: bool = False) -> str:
        if shutil.which(cmd[0]) is None:
            raise JobFailed(f"'{cmd[0]}' is not installed in this container")
        job.log(f"$ {' '.join(cmd)}")
        proc = subprocess.Popen(cmd, cwd=cwd, env=self._env(), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1)
        out = []
        assert proc.stdout
        for line in proc.stdout:
            if capture:
                out.append(line)
            else:
                job.log(line)
        if proc.wait() != 0:
            if capture:
                for line in out:
                    job.log(line)
            raise JobFailed(f"{cmd[0]} exited with code {proc.returncode}")
        return "".join(out)

    def _tf(self) -> Path:
        return self.root / "terraform"

    def _tf_init(self, job: Job) -> None:
        self._exec(job, ["terraform", "init", "-no-color", "-upgrade=false"], self._tf())

    def _tf_plan(self, job: Job) -> None:
        self._exec(job, ["terraform", "plan", "-no-color"], self._tf())

    def _tf_apply(self, job: Job) -> None:
        self._exec(job, ["terraform", "apply", "-no-color", "-auto-approve"], self._tf())

    def _tf_destroy(self, job: Job) -> None:
        self._exec(job, ["terraform", "destroy", "-no-color", "-auto-approve"], self._tf())

    def _tf_output(self, job: Job) -> None:
        raw = self._exec(job, ["terraform", "output", "-json"], self._tf(), capture=True)
        data = json.loads(raw or "{}")
        outputs = (data.get("vms") or {}).get("value") or {}
        job.log(f"Guest addresses: {json.dumps(outputs)}")
        self.after_apply(outputs)

    def _ansible(self, job: Job) -> None:
        an = self.root / "ansible"
        self._exec(job, ["ansible-galaxy", "collection", "install", "-r", "requirements.yml"], an)
        self._exec(job, ["ansible-playbook", "site.yml"], an)
