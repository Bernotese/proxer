"""Backup jobs in Proxmox (Datacenter > Backup) for the schedules that back up machines.

A job definition whose only step is ``vm-backup`` stays the place where people say what is backed up when. When
Proxer has the rights, ``BackupJobs`` keeps a backup job in Proxmox like it: the same time, machines, storage and mode.
Proxmox then starts the backup itself, as one task with one mail, also while Proxer is down. The scheduled run of Proxer
stays: it follows that task (``VmBackup.proxmox_did``), so the result, the messages and the overview are the same as
before. It does the backup itself when Proxmox does not, or for a machine the job in Proxmox does not hold yet.

Without the rights nothing changes in Proxmox, and Proxer starts the backup as before. The rights are given by one
command on the host (``rights_command``): Sys.Modify on ``/`` alone, not on anything below it, and Datastore.Allocate on
the storage. That is what Proxmox asks for to write a backup job.

Of the jobs in Proxmox only Proxer's own are touched: those it created, known by the state file
``.proxer/backup-jobs.json`` or by their comment. One that only its comment gives away is brought up to date but never
deleted: it may belong to another Proxer. Of these only the fields in ``FIELDS`` are kept as wanted, so who
gets the mail or a bandwidth limit can be set in Proxmox.
"""
from __future__ import annotations

import logging
import shlex
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..models import Host, JobDef, Machine, check_options
from ..proxmox import ProxmoxClient, ProxmoxError
from . import EngineError
from .backups import Scheduled, VmBackup, packed
from .cron import Cron, CronError

if TYPE_CHECKING:
    from ..store import Store
    from .service import Engine

log = logging.getLogger(__name__)
STATE = "backup-jobs.json"
JOBS_ROLE, STORAGE_ROLE = "ProxerBackupJobs", "ProxerBackupStorage"
MARK = "Managed by Proxer"
FIELDS = ("vmid", "storage", "mode", "schedule", "enabled", "remove", "comment")
DEFAULTS = {"enabled": "1", "remove": "1", "mode": "snapshot"}  # what Proxmox means by a field it does not name
AGAIN, AGAIN_OPEN = 3600, 300  # seconds until Proxmox is compared again: all well, something open
LATE = 35  # minutes: a schedule that waited longer than 30 is missed (scheduler.LATE_LIMIT)
DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")


# --- cron -> calendar event ---------------------------------------------------------------------------------
def _part(values: set[int], lo: int, hi: int) -> str:
    """The values of a field in the words of a calendar event: ``*``, ``0/15`` or a list."""
    v = sorted(values)
    if len(v) == hi - lo + 1:
        return "*"
    step = v[1] - v[0] if len(v) > 2 else 0
    if step > 1 and v == list(range(v[0], hi + 1, step)):
        return f"{v[0]}/{step}"
    return ",".join(f"{x:02}" for x in v)


def calendar(expr: str) -> str:
    """A cron expression as Proxmox writes it. Raises ValueError for one it has no words for."""
    c = Cron(expr)
    if not c._day_any and not c._dow_any:
        raise ValueError("a day of the month together with a weekday means either of them, which Proxmox cannot say")
    out = []
    if len(c.dow) < 7:
        week = [d for d in (1, 2, 3, 4, 5, 6, 0) if d in c.dow]
        out.append("mon..fri" if week == [1, 2, 3, 4, 5] else ",".join(DAYS[d] for d in week))
    month, day = _part(c.month, 1, 12), _part(c.day, 1, 31)
    if (month, day) != ("*", "*"):
        out.append(f"{month}-{day}")
    out.append(f"{_part(c.hour, 0, 23)}:{_part(c.minute, 0, 59)}")
    text = " ".join(out)
    if len(text) > 120:
        raise ValueError("this schedule is too long for Proxmox")
    return text


def zone_suffix(now: dict[str, Any]) -> str | None:
    """What a time of Proxer's needs so that Proxmox means the same moment, from ``/nodes/<node>/time``: nothing when
    both clocks show the same, `` UTC`` when Proxer's is UTC, None when Proxmox cannot say it."""
    here = time.localtime()
    if here.tm_zone == "UTC":
        return "" if str(now.get("timezone")) in ("UTC", "Etc/UTC") else " UTC"
    theirs = int(now.get("localtime") or 0) - int(now.get("time") or 0)
    return "" if theirs == here.tm_gmtoff else None


# --- what is wanted -----------------------------------------------------------------------------------------------
@dataclass
class Want:
    id: str
    job: str
    fields: dict[str, str]
    enabled: bool
    vmids: list[int]


@dataclass
class Wanted:
    jobs: list[Want] = field(default_factory=list)
    own: list[dict[str, str]] = field(default_factory=list)  # {job, why}: Proxer starts these itself
    missing: bool = False  # a machine is not on Proxmox yet


def _backup_steps(jd: JobDef) -> list[Any]:
    return [st for stage in jd.stages for st in stage.steps if st.action == "vm-backup"]


def candidates(store: Store) -> list[JobDef]:
    """The job definitions that back up machines on a schedule."""
    return [jd for jd in store.list_jobdefs() if jd.triggers.schedules and _backup_steps(jd)]


def wanted(engine: Engine, rows: dict[str, dict], suffix: str | None) -> Wanted:
    """``rows``: /cluster/resources by VM ID."""
    from ..pipelines import resolve_hosts, resolve_params, substitute

    out, store = Wanted(), engine.store
    machines = store.list_machines()
    known: dict[str, Machine] = {m.name: m for m in machines}
    for jd in candidates(store):
        try:
            if sum(len(s.steps) for s in jd.stages) != 1:
                raise ValueError("it has other steps as well, so Proxer starts it")
            if suffix is None:
                raise ValueError("Proxer and Proxmox are in different time zones")
            step = _backup_steps(jd)[0]
            opts = check_options(step.action, substitute(dict(step.options), resolve_params(jd, {})))
            storage, server = VmBackup(engine).storage(opts)
            vmids = []
            for name in resolve_hosts(step.hosts, machines):
                m = known[name]
                if isinstance(m, Host) or m.name == server:
                    continue
                try:
                    VmBackup.owned(m, rows.get(str(m.vmid)))
                    vmids.append(int(m.vmid or 0))
                except EngineError:
                    out.missing = True
            if not vmids:
                raise ValueError("none of its machines is on Proxmox yet")
            times = [calendar(x) + suffix for x in jd.triggers.schedules]
        except (EngineError, ValueError) as e:  # CronError is a ValueError
            if jd.enabled:
                out.own.append({"job": jd.id, "why": str(e)})
            continue
        for n, text in enumerate(times, 1):
            out.jobs.append(Want(
                id=f"proxer-{jd.id.replace('.', '_')}" + (f"_{n}" if n > 1 else ""), job=jd.id, enabled=jd.enabled,
                vmids=sorted(vmids), fields={
                    "vmid": ",".join(map(str, sorted(vmids))), "storage": storage,
                    "mode": str(opts.get("mode") or "snapshot"), "schedule": text, "enabled": str(int(jd.enabled)),
                    # thinning out is never Proxer's doing (see backups.py)
                    "remove": "0", "comment": f"{MARK} (job {jd.id}): change it there"}))
    return out


def differs(want: dict[str, str], have: dict[str, Any]) -> dict[str, str]:
    """The fields of a job in Proxmox that are not as wanted."""
    def value(k: str) -> str:
        v = str(have.get(k, DEFAULTS.get(k, "")))
        return ",".join(sorted(v.replace(" ", ",").split(","), key=lambda x: (len(x), x))) if k == "vmid" else v

    return {k: want[k] for k in FIELDS if value(k) != want[k]}


# --- rights -------------------------------------------------------------------------------------------------------
def _has(perms: dict[str, dict], path: str, priv: str) -> bool:
    """A privilege on a path: granted there, or above it and handed down (Proxmox says 1 for that, else 0)."""
    if priv in (perms.get(path) or {}):
        return True
    while path != "/":
        path = path.rsplit("/", 1)[0] or "/"
        if (perms.get(path) or {}).get(priv):
            return True
    return False


def may_manage(perms: dict[str, dict], storages: Iterable[str]) -> bool:
    return all(_has(perms, "/", p) for p in ("Sys.Audit", "Sys.Modify")) \
        and all(_has(perms, f"/storage/{s}", "Datastore.Allocate") for s in storages)


def rights_command(token: str | None, storages: Iterable[str]) -> str:
    """Let Proxer's token write backup jobs. On ``/`` without handing it down: nothing on a node, a machine or
    another storage comes with it."""
    user = (token or "proxer@pve!proxer").split("=", 1)[0]
    who = [f"--users {shlex.quote(user.split('!')[0])}", f"--tokens {shlex.quote(user)}"]
    lines = []
    for role, privs in ((JOBS_ROLE, "Sys.Audit,Sys.Modify"), (STORAGE_ROLE, "Datastore.Allocate")):
        lines.append(f"pveum role add {role} --privs {privs} 2>/dev/null || pveum role modify {role} --privs {privs}")
    lines += [f"pveum acl modify / {w} --roles {JOBS_ROLE} --propagate 0" for w in who]
    lines += [f"pveum acl modify {shlex.quote(f'/storage/{s}')} {w} --roles {STORAGE_ROLE}"
              for s in sorted(set(storages)) for w in who]
    return "\n".join(lines)


# --- state --------------------------------------------------------------------------------------------------------
def load(store: Store) -> dict[str, Any]:
    data = store._json(STATE, {})
    return data if isinstance(data, dict) else {}


def scheduled(store: Store, run: Any) -> Scheduled | None:
    """For a run a schedule started: what Proxmox does of it by itself, None when nothing."""
    if getattr(run, "source", None) != "schedule" or not getattr(run, "job_def", None):
        return None
    mine = [j for j in (load(store).get("jobs") or {}).values() if j.get("job") == run.job_def and j.get("enabled")]
    jd = store.get_jobdef(run.job_def)
    if not mine or jd is None:
        return None
    start = datetime.fromtimestamp(run.created).replace(second=0, microsecond=0)
    for back in range(LATE + 1):
        t = start - timedelta(minutes=back)
        for expr in jd.triggers.schedules:
            try:
                if Cron(expr).matches(t):
                    return Scheduled(due=t.timestamp(), vmids={int(i) for j in mine for i in j["vmids"]})
            except CronError:
                continue
    return None


class BackupJobs:
    """Keeps Proxmox's backup jobs like the job definitions; called on every tick of the scheduler."""

    def __init__(self, engine: Engine):
        self.engine, self.store = engine, engine.store
        self._lock = threading.Lock()
        self._seen: tuple[str | None, float] = ("", 0.0)  # (commit, when)

    def tick(self) -> None:
        head, now = self.store.head(), time.time()
        if head == self._seen[0]:
            settled = load(self.store).get("state") in ("ok", "none", "off")
            if now - self._seen[1] < (AGAIN if settled else AGAIN_OPEN):
                return
        if self._lock.locked():
            return
        self._seen = (head, now)
        threading.Thread(target=self._quietly, daemon=True, name="proxer-backup-jobs").start()

    def _quietly(self) -> None:
        try:
            self.sync()
        except Exception:  # it must not take the service down, and comes again
            log.exception("the backup jobs in Proxmox could not be compared")

    def sync(self) -> dict[str, Any]:
        """Compare and write now. ``state``: ok, off (switched off), none (no job backs up machines on a schedule),
        rights (Proxer may not write backup jobs) or error."""
        with self._lock:
            old = load(self.store)
            new: dict[str, Any] = {"checked": time.time(), "state": "ok", "error": None, "own": [],
                                   "jobs": dict(old.get("jobs") or {})}
            on = self.store.load_settings().proxmox_backup_jobs
            if (not on or not candidates(self.store)) and not new["jobs"]:
                new["state"] = "none" if on else "off"
            else:
                try:
                    c = self.engine.client()
                    try:
                        self._sync(c, new, on)
                    finally:
                        c.close()
                except (ProxmoxError, EngineError) as e:
                    new.update(state="error", error=str(e))
                    log.warning("backup jobs in Proxmox: %s", e)
            self.store._save_json(STATE, new)
            return new

    def _sync(self, c: ProxmoxClient, new: dict[str, Any], on: bool) -> None:
        perms = c.get("/access/permissions") or {}
        if not may_manage(perms, []):
            new["state"] = "rights" if on else "error"
            if not on:
                new["error"] = "Proxer may not remove its backup jobs in Proxmox any more"
            return
        want = Wanted()
        if on:
            rows = {str(x.get("vmid")): x for x in c.get("/cluster/resources", type="vm") or []}
            node = next((str(n["node"]) for n in c.get("/nodes") or [] if n.get("status") in (None, "online")), None)
            if node is None:
                raise EngineError("no node of Proxmox is online")
            want = wanted(self.engine, rows, zone_suffix(c.get(f"/nodes/{node}/time") or {}))
            if not may_manage(perms, {w.fields["storage"] for w in want.jobs}):
                new["state"] = "rights"
                return
        new["own"] = want.own
        have = {str(j.get("id")): j for j in c.get("/cluster/backup") or []}
        mine = {i for i, j in have.items() if i in new["jobs"] or str(j.get("comment") or "").startswith(MARK)}
        for i in sorted((set(new["jobs"]) & mine) - {w.id for w in want.jobs}):
            c.delete(f"/cluster/backup/{i}")
            log.info("backup job %s removed from Proxmox", i)
        kept: dict[str, Any] = {}
        errors = []
        for w in want.jobs:
            try:
                if w.id not in have:
                    if not w.enabled:
                        continue
                    c.post("/cluster/backup", id=w.id, **w.fields, **self._packed(c, w.fields["storage"]),
                           **{"notes-template": "{{guestname}}"})
                    log.info("backup job %s created in Proxmox", w.id)
                elif w.id not in mine:
                    raise EngineError(f"there is a backup job {w.id} in Proxmox that is not Proxer's")
                elif change := differs(w.fields, have[w.id]):
                    c.put(f"/cluster/backup/{w.id}", **change)
                    log.info("backup job %s changed in Proxmox: %s", w.id, ", ".join(change))
            except (ProxmoxError, EngineError) as e:
                errors.append(str(e))
                new["own"].append({"job": w.job, "why": str(e)})
                if w.id not in mine:
                    continue
            kept[w.id] = {"job": w.job, "vmids": w.vmids, "storage": w.fields["storage"],
                          "schedule": w.fields["schedule"], "enabled": w.enabled}
        new["jobs"] = kept
        if errors:
            new.update(state="error", error="; ".join(errors))
        elif want.missing:
            self._seen = (self._seen[0], time.time() - AGAIN + AGAIN_OPEN)  # a machine that is being built
        if not on:
            new["state"] = "off"
        elif not candidates(self.store):
            new["state"] = "none"

    @staticmethod
    def _packed(c: ProxmoxClient, storage: str) -> dict[str, str]:
        """In a cluster not every node has every storage: the first one that knows it says what it is."""
        nodes = [str(n["node"]) for n in c.get("/nodes") or [] if n.get("status") in (None, "online")]
        return next((p for n in nodes if (p := packed(c, n, storage))), {})

    def view(self, token: str | None) -> dict[str, Any]:
        """For GET /api/backups: the state with names instead of VM IDs, and the command that gives the rights."""
        st = load(self.store)
        names = {m.vmid: m.name for m in self.store.list_vms() if m.vmid}
        storages = set()
        for jd in candidates(self.store):
            try:
                storages.add(VmBackup(self.engine).storage(_backup_steps(jd)[0].options)[0])
            except EngineError:
                continue
        return {"enabled": self.store.load_settings().proxmox_backup_jobs, "state": st.get("state") or "none",
                "error": st.get("error"), "checked": st.get("checked"), "own": st.get("own") or [],
                "jobs": [{**j, "id": i, "machines": [names.get(v, str(v)) for v in j["vmids"]]}
                         for i, j in sorted((st.get("jobs") or {}).items())],
                "command": rights_command(token, storages) if storages else None}
