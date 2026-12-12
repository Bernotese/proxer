"""Runs terraform / ansible as background jobs and keeps their logs for the UI.

One job runs at a time: Terraform state and Ansible runs must not overlap.
Finished jobs are saved to ``.proxer/jobs/`` so their logs survive a restart, and the
Terraform state is copied to ``.proxer/state-backups/`` before every apply or destroy.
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

import yaml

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

    def to_json(self) -> dict:
        return {**self.summary(), "log": self.lines}

    @classmethod
    def from_json(cls, data: dict) -> Job:
        job = cls(id=data["id"], action=data["action"], status=data["status"],
                  created=data["created"], finished=data.get("finished"))
        job.lines = list(data.get("log") or [])
        return job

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


KEEP_JOBS = 100
KEEP_STATE_BACKUPS = 30


class JobRunner:
    def __init__(self, root: Path, prepare: Callable[[], None], after_apply: Callable[[dict], None],
                 secrets_env: Path, after_destroy: Callable[[], None] | None = None):
        self.root = root
        self.prepare = prepare          # re-render IaC from spec
        self.after_apply = after_apply  # store outputs, re-render inventory, commit
        self.after_destroy = after_destroy or (lambda: None)
        self.secrets_env = secrets_env
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    # --- persistence -----------------------------------------------------------
    @property
    def jobs_dir(self) -> Path:
        return self.root / ".proxer" / "jobs"

    @property
    def backups_dir(self) -> Path:
        return self.root / ".proxer" / "state-backups"

    def load(self) -> None:
        """Read the saved jobs. A job that was running when Proxer stopped is marked failed."""
        if not self.jobs_dir.exists():
            return
        for p in sorted(self.jobs_dir.glob("*.json")):
            try:
                job = Job.from_json(json.loads(p.read_text()))
            except (ValueError, KeyError, OSError):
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
        except OSError:
            pass  # the log is still in memory; never fail a run over this

    def busy(self) -> bool:
        return any(j.status in ("queued", "running") for j in self.jobs.values())

    def submit(self, action: Action) -> Job:
        with self._lock:
            if self.busy():
                raise RuntimeError("another job is still running")
            job = Job(id=uuid.uuid4().hex[:12], action=action)
            self.jobs[job.id] = job
        self._save(job)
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
                "destroy": [self._tf_init, self._tf_destroy, self._after_destroy],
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
            self._save(job)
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

    def backup_state(self, job: Job | None = None) -> Path | None:
        """Copy terraform.tfstate aside before Terraform touches it. Keeps the newest few."""
        state = self._tf() / "terraform.tfstate"
        if not state.exists() or state.stat().st_size == 0:
            return None
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        dest = self.backups_dir / f"terraform.tfstate.{stamp}.{uuid.uuid4().hex[:4]}"
        shutil.copy2(state, dest)
        dest.chmod(0o600)
        for old in sorted(self.backups_dir.glob("terraform.tfstate.*"))[:-KEEP_STATE_BACKUPS]:
            old.unlink(missing_ok=True)
        if job:
            job.log(f"Saved a copy of the Terraform state to {dest.relative_to(self.root)}")
        return dest

    def _tf_apply(self, job: Job) -> None:
        self.backup_state(job)
        self._exec(job, ["terraform", "apply", "-no-color", "-auto-approve"], self._tf())

    def _tf_destroy(self, job: Job) -> None:
        self.backup_state(job)
        self._exec(job, ["terraform", "destroy", "-no-color", "-auto-approve"], self._tf())

    def _after_destroy(self, job: Job) -> None:
        job.log("Cleared the recorded guest addresses")
        self.after_destroy()

    def _tf_output(self, job: Job) -> None:
        raw = self._exec(job, ["terraform", "output", "-json"], self._tf(), capture=True)
        data = json.loads(raw or "{}")
        outputs = (data.get("vms") or {}).get("value") or {}
        job.log(f"Guest addresses: {json.dumps(outputs)}")
        self.after_apply(outputs)

    def _ansible(self, job: Job) -> None:
        an = self.root / "ansible"
        missing = hosts_without_address(an / "inventory.yml")
        if missing:
            job.log("! No address known yet for: " + ", ".join(missing) + ". Ansible will try their names "
                    "via DNS. For DHCP VMs the address comes from the QEMU guest agent after a deploy.")
        try:
            self._exec(job, ["ansible-galaxy", "collection", "install", "-r", "requirements.yml"], an)
        except JobFailed:
            # Usually Galaxy is unreachable. The installer pre-installs the collections, so go on.
            job.log("! Could not update the Ansible collections; using the installed ones")
        self._exec(job, ["ansible-playbook", "site.yml"], an)


def hosts_without_address(inventory: Path) -> list[str]:
    try:
        data = yaml.safe_load(inventory.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return []
    hosts = ((data.get("all") or {}).get("hosts")) or {}
    return sorted(name for name, hv in hosts.items() if not (hv or {}).get("ansible_host"))
