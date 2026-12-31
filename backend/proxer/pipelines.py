"""Job definitions (jobs/<id>.yaml) as pipelines: stages of steps, each an engine action on a host set.

A run is an ordinary Job (see jobs.py). It reports its structure first (``pipeline``
event) and then ``stage``, ``step`` and ``step_host`` events with a status each, and a ``section``
event whenever the log switches to another stage/step/host, so the UI can draw the pipeline and
show the log of one box. Stages run in order, steps of a stage one after the other. A failed step
stops the run unless it has ``continue_on_error``; the rest is reported as skipped.

Also here: host scope resolution, the per-job trigger tokens for ``POST /api/hooks/jobs/<id>``
and the rate limiter in front of that endpoint.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from . import claims
from .access import run_machines
from .engine import EngineError, cancelled, freesteps
from .engine.parallel import each
from .engine.service import Engine
from .engine.vms import ApplyOptions
from .models import (
    DECLARING,
    FREE,
    INTEGRATION_ACTIONS,
    PARTS,
    Host,
    HostScope,
    JobDef,
    Machine,
    ModuleSelection,
    PipelineStep,
    check_options,
)
from .proxmox import ProxmoxError
from .statefile import load_json
from .store import JOB_SECRETS

log = logging.getLogger(__name__)

# Actions that run per machine and so draw one box per host.
PER_HOST = {"configure", "check", "updates", "upgrade", "power", "service-check", "space-check", "vm-backup",
            "restore-test", "command"}
ON_PROXMOX = {"power", "vm-backup", "restore-test"}  # not about the guest: one that is off is not left out
# Actions whose host scope matters at all (apply/deploy limit the plan to these machines).
SCOPED = PER_HOST | {"apply", "deploy"}
READS = {"check", "updates", "service-check", "space-check"}  # several machines at once (Settings.parallel_machines)
MAX_PARAM_LEN = 1000


# --- host scope ----------------------------------------------------------------------------------
def resolve_hosts(scope: HostScope, vms: list[Machine]) -> list[str]:
    """Machine names (VMs, then physical hosts) matched by a scope, in spec order:
    all, or by name or tag; minus exclude."""
    tags = set(scope.tags)
    names = set(scope.names)
    out = [v.name for v in vms if scope.all or v.name in names or tags & set(v.tags)]
    return [n for n in out if n not in set(scope.exclude)]


def scope_preview(scope: HostScope, vms: list[Machine]) -> dict:
    """What the editor shows: matched hosts, names that are not in the spec, hosts a run skips."""
    matched = resolve_hosts(scope, vms)
    by_name = {v.name: v for v in vms}
    return {"hosts": matched, "unknown": [n for n in scope.names if n not in by_name],
            "not_started": [n for n in matched if not by_name[n].started]}


# --- params ----------------------------------------------------------------------------------------
def resolve_params(jd: JobDef, given: dict[str, Any] | None) -> dict[str, Any]:
    """Declared params only; values are scalars. Raises ValueError for anything else."""
    given = given or {}
    unknown = sorted(set(given) - set(jd.params))
    if unknown:
        raise ValueError(f"unknown param(s): {', '.join(unknown)}" +
                         (f"; this job takes {', '.join(sorted(jd.params))}" if jd.params else
                          "; this job takes none"))
    out: dict[str, Any] = {}
    for k, spec in jd.params.items():
        v = given.get(k, spec.default)
        if v is not None and not isinstance(v, str | int | float | bool):
            raise ValueError(f"param {k}: a string, number or boolean")
        if isinstance(v, str) and len(v) > MAX_PARAM_LEN:
            raise ValueError(f"param {k}: at most {MAX_PARAM_LEN} characters")
        if k in given and isinstance(v, str) and ("${secret:" in v or v.startswith("vault:")):
            # whoever starts a run must not pick which secret it reads; a default in the job may
            raise ValueError(f"param {k}: a secret reference cannot be passed when starting a run")
        out[k] = v
    return out


def substitute(value: Any, params: dict[str, Any]) -> Any:
    """``${name}`` in strings (module inputs, options) -> the param's value. A string that is exactly
    ``${name}`` takes the value with its type."""
    if not params:
        return value
    if isinstance(value, str):
        for k, v in params.items():
            token = "${" + k + "}"
            if value == token:
                return v
            if token in value:
                value = value.replace(token, "" if v is None else str(v))
        return value
    if isinstance(value, list):
        return [substitute(x, params) for x in value]
    if isinstance(value, dict):
        return {k: substitute(v, params) for k, v in value.items()}
    return value


# --- execution -------------------------------------------------------------------------------------
class StepReporter:
    """Passes log lines through and tags every event with the stage/step/host it belongs to."""

    def __init__(self, job: Any, stage: int, step: int):
        self.job, self.stage, self.step = job, stage, step
        self.host: str | None = None

    @property
    def id(self) -> str:  # vault reads during the step are audited as job:<run id>
        return self.job.id

    def at(self, host: str | None) -> None:
        self.host = host
        self.job.event("section", stage=self.stage, step=self.step, host=host, line=len(self.job.lines))

    def log(self, line: str) -> None:
        self.job.log(line)

    def event(self, etype: str, **data: Any) -> None:
        self.job.event(etype, **data, ctx={"stage": self.stage, "step": self.step, "host": self.host})

    def cancelled(self) -> bool:
        return self.job.cancelled()

    @property
    def outputs(self) -> Any:  # where a step writes down what it printed (engine/steplog.py)
        return getattr(self.job, "outputs", None)

    def cut_short(self) -> bool:
        fn = getattr(self.job, "cut_short", None)
        return bool(callable(fn) and fn())

    def mark_stopped(self) -> None:
        _mark_stopped(self.job)


def _mark_stopped(job: Any) -> None:
    fn = getattr(job, "mark_stopped", None)
    if callable(fn):
        fn()


def _stopped(job: Any) -> bool:
    """True when the run skipped work after a cancel request (not merely: cancel was requested)."""
    return bool(getattr(job, "stopped_early", job.cancelled()))


def _structure(jd: JobDef, vms: list[Machine]) -> list[dict]:
    started = {v.name for v in vms if v.started}
    physical = {v.name for v in vms if isinstance(v, Host)}
    appliances = {v.name for v in vms if v.appliance}
    stages = []
    for stage in jd.stages:
        steps = []
        for st in stage.steps:
            hosts: list[str] = []
            skipped: list[str] = []
            if st.action in SCOPED:
                hosts = resolve_hosts(st.hosts, vms)
                if st.action in ON_PROXMOX:  # nothing for a physical host; one named explicitly fails
                    hosts = [h for h in hosts if h not in physical or h in st.hosts.names]
                if st.action in PER_HOST - (ON_PROXMOX - {"restore-test"}):  # these log in to the machine
                    hosts = [h for h in hosts if h not in appliances or h in st.hosts.names]
                if st.action in PER_HOST and st.action not in ON_PROXMOX:
                    # Machines that are off in the spec are skipped, unless named explicitly.
                    skipped = [h for h in hosts if h not in started and h not in st.hosts.names]
                    hosts = [h for h in hosts if h not in skipped]
                elif st.action == "deploy":
                    # The apply part covers every host (it is what keeps them stopped); the configure
                    # part skips the same machines a configure step would.
                    skipped = [h for h in hosts if h not in started and h not in st.hosts.names]
            elif st.action in ("image-build", "certificate") or st.action in INTEGRATION_ACTIONS:
                hosts = [st.target] if st.target else []
            steps.append({"name": st.name, "action": st.action, "hosts": hosts, "skipped_hosts": skipped,
                          "modules": [m.key for m in st.modules] if st.modules is not None else None,
                          "continue_on_error": st.continue_on_error})
        stages.append({"name": stage.name, "steps": steps})
    return stages


def run_pipeline(job: Any, engine: Engine, jd: JobDef, params: dict[str, Any]) -> bool:
    """Run every stage of a job definition. True if no step failed (allowed failures do not count)."""
    vms = engine.store.list_machines()
    struct = _structure(jd, vms)
    limit = getattr(job, "limited_to", None)
    if limit is not None and any({*st["hosts"], *st["skipped_hosts"]} - limit for s in struct for st in s["steps"]):
        raise EngineError("the machines of this job changed while it was started; start it again")
    claim = getattr(job, "claim", claims.ALONE)  # next to other runs: only what they were compared with
    if not claim.alone and not claim.covers(claims.of_job(engine.store, jd, params, vms)):
        raise EngineError("the machines of this job changed while it was started; start it again")
    # exactly the machines this run works on, before it says anything: who sees it depends on them
    job.machines = run_machines("pipeline", jd.id, jd, lambda: vms)
    job.event("pipeline", job=jd.id, name=jd.name or jd.id, stages=struct, params=params)
    job.log(f"▶ {jd.name or jd.id}: {len(jd.stages)} stage(s)" +
            (f", params {json.dumps(params)}" if params else ""))
    secrets_ = engine.store.job_secrets(jd.id)
    ok, halted = True, False
    for si, stage in enumerate(jd.stages):
        if halted or job.cancelled():
            why = "skipped" if halted else "cancelled"
            if not halted:
                _mark_stopped(job)
            job.event("stage", stage=si, status=why)
            for sj in range(len(stage.steps)):
                job.event("step", stage=si, step=sj, status=why)
            continue
        job.event("stage", stage=si, status="running")
        job.event("section", stage=None, step=None, host=None, line=len(job.lines))  # stage header: run lines
        job.log(f"━━ stage {si + 1}: {stage.name}")
        stage_status = "succeeded"
        for sj, step in enumerate(stage.steps):
            if halted or job.cancelled():
                if not halted:
                    _mark_stopped(job)
                job.event("step", stage=si, step=sj, status="skipped" if halted else "cancelled")
                continue
            rep = StepReporter(job, si, sj)
            rep.at(None)
            info = struct[si]["steps"][sj]
            job.event("step", stage=si, step=sj, status="running", started=time.time())
            job.log(f"── {step.name} ({step.action})")
            for h in info["skipped_hosts"]:
                job.event("step_host", stage=si, step=sj, host=h, status="skipped", note="not started in the spec")
                job.log(f"– {h}: {'not configured' if step.action == 'deploy' else 'skipped'}, "
                        "not started in the spec")
            try:
                step_ok = _free_step(rep, engine, jd, step, info["hosts"], params) if step.action in FREE else \
                    _run_step(rep, engine, step, info["hosts"], params, secrets_, info["skipped_hosts"])
            except (EngineError, ProxmoxError, ValueError) as e:
                job.log(f"✘ {step.name}: {e}")
                step_ok = False
            except Exception as e:  # one broken step must not hide the rest of the report
                job.log(f"✘ {step.name}: internal error: {e!r}")
                log.exception("job %s: internal error in step %s (%s)", getattr(job, "id", "-"), step.name,
                              step.action)
                step_ok = False
            rep.at(None)
            if _stopped(job):  # the step itself stopped early; one that did all its work keeps its result
                status = "cancelled"
            else:
                status = "succeeded" if step_ok else "failed"
            job.event("step", stage=si, step=sj, status=status, finished=time.time(),
                      allowed_failure=not step_ok and step.continue_on_error)
            if not step_ok:
                if step.continue_on_error:
                    job.log(f"! {step.name} failed; continuing (continue_on_error)")
                else:
                    ok, halted = False, True
                    stage_status = "failed"
        if _stopped(job):
            stage_status = "cancelled"
        job.event("stage", stage=si, status=stage_status)
    job.event("section", stage=None, step=None, host=None, line=len(job.lines))  # the run's own lines again
    return ok


def _free_step(rep: StepReporter, engine: Engine, jd: JobDef, step: PipelineStep, hosts: list[str],
               params: dict[str, Any]) -> bool:
    opts = check_options(step.action, step.options)
    filled = freesteps.Filler(engine, rep, jd, step, params)
    if step.action == "http":
        return freesteps.http(rep, opts, filled)
    if step.action == "wait":
        return freesteps.wait(engine, rep, opts, filled)
    if not hosts:
        rep.log("No machine matches the host scope")
        return True
    return _per_host(rep, engine, step.action, hosts, opts, None, {}, step.hosts.names, filled)


def _run_step(rep: StepReporter, engine: Engine, step: PipelineStep, hosts: list[str],
              params: dict[str, Any], job_secrets: dict, skip: list[str] | None = None) -> bool:
    a = step.action
    # a step that says what is wanted has no params; ${host} in one is nginx's, not a param of the same name
    opts = check_options(a, step.options if a in DECLARING else substitute(dict(step.options), params))
    modules = None
    if step.modules is not None:
        modules = [m.model_copy(update={"inputs": substitute(dict(m.inputs), params)}) for m in step.modules]
    if a == "space-check":
        ok = _per_host(rep, engine, a, hosts, opts, None, job_secrets, step.hosts.names)
        rep.at(None)
        if opts.get("storages") is False or cancelled(rep):
            return ok
        return engine.space_storages(rep, opts) and ok
    if a == "vm-backup" and hosts:
        return _vm_backup(rep, engine, step, hosts, opts)
    if a in PER_HOST or a == "deploy":
        if a in PER_HOST and not hosts:
            rep.log("No machine matches the host scope")
            return True
        applied, left = True, set()
        if a == "deploy":
            from .jobs import left_out

            failed: list[str] = []
            applied = _apply(rep, engine, step, hosts, failed)
            if not applied:  # the machines the Proxmox part worked for still get their software
                out = left_out(rep, failed, [])
                if out is None:
                    return False
                left = out
                for h in (h for h in hosts if h in left):
                    rep.job.event("step_host", stage=rep.stage, step=rep.step, host=h, status="failed",
                                  note="the Proxmox part failed")
        rest = [h for h in hosts if h not in (skip or []) and h not in left]
        return _per_host(rep, engine, a, rest, opts, modules, job_secrets, step.hosts.names) and applied
    if a == "apply":
        return _apply(rep, engine, step, hosts)
    if a == "plan":
        p = engine.plan()
        engine._report_plan(rep, p)
        return not p.errors
    if a == "drift":
        return bool(engine.drift(rep, guests=bool(opts.get("guests", True))).get("ok"))
    if a == "image-build":
        images = [step.target] if step.target else [i.id for i in engine.store.list_images()]
        ok = True
        for img in images:
            if cancelled(rep):
                rep.log("! cancelled: the remaining images are skipped")
                return False
            rep.at(img)
            rep.job.event("step_host", stage=rep.stage, step=rep.step, host=img, status="running")
            try:
                engine.build_image(rep, img)
                st = "succeeded"
            except (EngineError, ProxmoxError) as e:
                rep.log(f"✘ {img}: {e}")
                st, ok = "failed", False
            rep.job.event("step_host", stage=rep.stage, step=rep.step, host=img, status=st)
        return ok
    if a == "nas-share":
        return engine.nas_share(rep, str(step.target), opts)
    if a in ("dns-record", "dns-machines"):
        return engine.dns_step(rep, step)
    if a == "proxy-host":
        return engine.proxy_host(rep, step)
    if a in ("pbs-check", "pbs-apply"):
        return engine.pbs(rep, [step.target] if step.target else None, apply=a == "pbs-apply")
    if a in INTEGRATION_ACTIONS:
        run = {"dns": engine.dns, "proxy": engine.proxy, "nas": engine.nas}[a.split("-")[0]]
        return run(rep, [step.target] if step.target else None, apply=a.endswith("-apply"),
                   delete=opts.get("delete", True) is not False)
    if a == "certificate":
        def each(cert_id: str, status: str) -> None:
            rep.at(cert_id)
            rep.job.event("step_host", stage=rep.stage, step=rep.step, host=cert_id, status=status)

        return engine.certificates(rep, step.target, force=bool(opts.get("force")), on_each=each)
    if a == "backup":
        res = run_backup(engine.store.root)
        if res.get("status") == "succeeded":
            rep.log(f"✔ backup written to {res['file']}")
            if res["copy"]:
                rep.log(f"✔ copied to {res['copy']['target']}" + (f" ({res['copy']['copies']} there)"
                                                                  if not res["copy"]["error"] else ""))
                if res["copy"]["error"]:
                    rep.log(f"  ! {res['copy']['error']}")
            return True
        rep.log(f"✘ backup failed: {res.get('error')}")
        return False
    raise EngineError(f"unknown action {a}")


def _apply(rep: StepReporter, engine: Engine, step: PipelineStep, hosts: list[str],
           failed: list[str] | None = None) -> bool:
    """``failed``: filled with what did not work (see Engine.apply), and the machines that were not replaced."""
    if not step.hosts.all and not hosts:
        rep.log("No machine matches the host scope")
        return True
    from .jobs import skipped_replacements

    physical = {h.name for h in engine.store.list_hosts()}
    if hosts and physical.issuperset(hosts):
        rep.log("Only physical hosts in the scope: nothing to apply on Proxmox")
        return True
    mark = len(rep.job.events)
    # A job never destroys or replaces VMs (the model refuses the options; this is the second lock).
    ok = engine.apply(rep, ApplyOptions(
        allow_destroy=False,
        allow_replace=False,
        only=None if step.hosts.all and not step.hosts.exclude else set(hosts)), failed)
    not_replaced = skipped_replacements(rep, rep.job.events[mark:], in_job=True)
    if failed is not None:
        failed.extend(not_replaced)
    return ok and not not_replaced


def _per_host(rep: StepReporter, engine: Engine, a: str, hosts: list[str], opts: dict,
              modules: list[ModuleSelection] | None, job_secrets: dict, picked: list[str],
              filled: freesteps.Filler | None = None) -> bool:
    if a == "upgrade" and opts.get("pilot"):
        return _staged_upgrade(rep, engine, hosts, opts)
    if a == "restore-test":
        from .engine.restoretest import pick

        scope, count = hosts, opts.get("count")
        hosts = pick(engine, scope, count) + ([] if count else [h for h in scope if h in picked])
        hosts = list(dict.fromkeys(hosts))
        for h in scope:
            if h not in hosts:
                rep.job.event("step_host", stage=rep.stage, step=rep.step, host=h, status="skipped",
                              note="not its turn" if count else "nothing to restore")

    def host_event(h: str, status: str) -> None:
        rep.job.event("step_host", stage=rep.stage, step=rep.step, host=h, status=status)

    def one(rep: Any, h: str) -> str:
        status = "succeeded"
        try:
            if a in ("configure", "check", "deploy"):
                res = engine.configure(rep, [h], check_only=a == "check", modules=modules,
                                       secrets=job_secrets if modules is not None else None,
                                       place=JOB_SECRETS + str(rep.job.job_def) if modules is not None else None,
                                       part={k: opts[k] for k in PARTS if opts.get(k)})
                if not res:
                    status = "skipped"
                elif any(r.failed for r in res):
                    status = "failed"
            elif a == "updates":
                res = engine.updates_check(rep, [h], vulns=opts.get("vulns", True) is not False)
                if not res:
                    status = "skipped"
                elif any(x.get("error") for x in res):
                    status = "failed"
            elif a == "upgrade":
                if not engine.update(rep, [h], opts):
                    status = "failed"
            elif a == "service-check":
                if not engine.services(rep, [h]):
                    status = "failed"
            elif a == "space-check":
                if not engine.space(rep, [h], opts):
                    status = "failed"
            elif a == "command" and filled:
                status = freesteps.command(engine, rep, h, opts, filled)
            elif a == "power":
                engine.power(rep, h, str(opts.get("action", "start")))
            elif a == "restore-test":
                if not engine.restore_test(rep, h, opts):
                    status = "failed"
        except (EngineError, ProxmoxError) as e:
            rep.log(f"✘ {h}: {e}")
            status = "failed"
        return status

    # what only reads takes several machines at once; ``begin`` comes from the machine's own thread
    done = each(rep, hosts, engine.at_once() if a in READS else 1, one, begin=lambda h: host_event(h, "running"),
                block=rep.at, end=host_event)
    for h in done.broken:
        host_event(h, "failed")
    for h in done.left:
        host_event(h, "cancelled")
    done.check()
    return not done.left and "failed" not in done.results


def _vm_backup(rep: StepReporter, engine: Engine, step: PipelineStep, hosts: list[str], opts: dict) -> bool:
    """One task of Proxmox for all machines of a node; each machine gets its box and its part of the log."""
    from .engine.backupjobs import scheduled

    def each(host: str, status: str, note: str) -> None:
        rep.at(host if status == "running" else None)
        rep.job.event("step_host", stage=rep.stage, step=rep.step, host=host, status=status,
                      **({"note": note} if note else {}))

    return engine.vm_backup(rep, hosts, opts, picked=step.hosts.names, scheduled=scheduled(engine.store, rep.job),
                            on_host=each)


def _staged_upgrade(rep: StepReporter, engine: Engine, hosts: list[str], opts: dict) -> bool:
    """An upgrade step with ``pilot``: the engine picks the order (the pilot first) and stops at the first
    machine that fails its update or health check; here each machine gets its box and its part of the log."""
    job, done = rep.job, set()

    def each(host: str, status: str, note: str) -> None:
        if status == "running":
            rep.at(host)
        done.add(host)
        job.event("step_host", stage=rep.stage, step=rep.step, host=host, status=status,
                  **({"note": note} if note else {}))

    try:
        return engine.update(rep, hosts, opts, on_host=each)
    except (EngineError, ProxmoxError) as e:
        rep.log(f"✘ {e}")
        for h in hosts:
            if h not in done:
                each(h, "skipped", "not updated")
        return False


def run_backup(workspace: Path) -> dict:
    from .config import BACKUP_PASSPHRASE_FILE, CONFIG_DIR, VAULT_KEY_FILE
    from .nasbackup import back_up

    try:
        out, copy = back_up(workspace, CONFIG_DIR, vault_key=VAULT_KEY_FILE,
                            passphrase_file=BACKUP_PASSPHRASE_FILE)
    except (OSError, ValueError) as e:
        return {"status": "failed", "error": str(e)}
    return {"status": "succeeded", "file": str(out), "copy": copy, "finished": time.time()}


# --- trigger tokens --------------------------------------------------------------------------------
class TriggerTokens:
    """One token per job definition for ``POST /api/hooks/jobs/<id>``. Only a SHA-256 is kept
    (``.proxer/job-tokens.json``, 0600); the token is shown once when it is created or rotated."""

    PREFIX = "pxj_"

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()

    def _load(self) -> dict[str, dict]:
        return load_json(self.path, {})  # a corrupt file is moved aside, never overwritten

    def _save(self, data: dict) -> None:
        from .auth import _write_private

        _write_private(self.path, json.dumps(data, indent=2))

    def info(self, job_id: str) -> dict | None:
        v = self._load().get(job_id)
        return {"created": v.get("created"), "last_used": v.get("last_used")} if v else None

    def rotate(self, job_id: str) -> str:
        token = self.PREFIX + secrets.token_urlsafe(32)
        with self._lock:
            data = self._load()
            data[job_id] = {"sha256": hashlib.sha256(token.encode()).hexdigest(), "created": time.time(),
                            "last_used": None}
            self._save(data)
        return token

    def revoke(self, job_id: str) -> bool:
        with self._lock:
            data = self._load()
            if data.pop(job_id, None) is None:
                return False
            self._save(data)
        return True

    def check(self, job_id: str, token: str | None) -> bool:
        """Constant-time compare against the stored hash (also when there is no token for the job)."""
        digest = hashlib.sha256((token or "").encode()).hexdigest()
        with self._lock:
            data = self._load()
            v = data.get(job_id) or {}
            good = hmac.compare_digest(v.get("sha256", "0" * 64), digest)
            if good and token:
                v["last_used"] = time.time()
                try:
                    self._save(data)
                except OSError as e:
                    log.warning("last use of the trigger token of job %s not recorded: %s", job_id, e)
            return good and bool(token) and bool(v)


class HookLimiter:
    """Per client: at most ``per_minute`` hook calls a minute, and a lock-out after ``max_failures``
    bad tokens in ``window`` seconds."""

    def __init__(self, per_minute: int = 20, max_failures: int = 10, window: float = 15 * 60):
        self.per_minute, self.max_failures, self.window = per_minute, max_failures, window
        self._calls: dict[str, deque[float]] = defaultdict(deque)
        self._fails: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    @staticmethod
    def _trim(q: deque[float], age: float) -> deque[float]:
        cutoff = time.monotonic() - age
        while q and q[0] < cutoff:
            q.popleft()
        return q

    def allow(self, client: str) -> int:
        """0 if the call may go ahead (and counts it), else seconds to wait."""
        with self._lock:
            f = self._trim(self._fails[client], self.window)
            if len(f) >= self.max_failures:
                return max(1, int(f[0] + self.window - time.monotonic()))
            q = self._trim(self._calls[client], 60)
            if len(q) >= self.per_minute:
                return max(1, int(q[0] + 60 - time.monotonic()))
            q.append(time.monotonic())
            return 0

    def failed(self, client: str) -> None:
        with self._lock:
            self._fails[client].append(time.monotonic())


def describe_run(job: Any) -> dict:
    """Failed steps and hosts of a pipeline run (for notifications and the runs table)."""
    failed_steps, failed_hosts = [], []
    for stage in (job.pipeline or {}).get("stages", []):
        for st in stage.get("steps", []):
            if st.get("status") == "failed":
                failed_steps.append(f"{stage['name']} › {st['name']}")
            for h, hs in (st.get("host_status") or {}).items():
                if hs == "failed" and h not in failed_hosts:
                    failed_hosts.append(h)
    return {"failed_steps": failed_steps, "failed_hosts": failed_hosts}
