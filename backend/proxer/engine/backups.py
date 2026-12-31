"""Backups of the machines: the settings of the backup server's datastore, the backup runs, and what is backed
up when.

Three parts, each of which can stand alone:

- ``PbsRunner`` checks and applies what a backup connection (Proxmox Backup Server, integrations/pbs.py) wants on
  its datastore: retention, garbage collection, verification. Of the server's jobs it changes only its own two
  (``proxer-<datastore>``); a second retention job of somebody else is reported, because it thins out as well.
- ``VmBackup`` starts vzdump through the Proxmox API and follows the task: one task per node for all its machines, so
  Proxmox has one entry in its history and sends one mail. It needs VM.Backup on the machines (Proxer's pool) and the
  right to write to the storage, nothing on the whole host. The machine the backup server itself runs on is left out:
  it would have to store its own frozen disk. When Proxmox runs the schedule itself (backupjobs.py), a scheduled run
  follows the task Proxmox started, and backs up only what that one does not hold.
- ``overview`` reads the backups Proxmox knows of and says per machine how old the newest one is.

Nothing here removes a backup. The backup server thins them out by the retention numbers, and the account Proxmox
logs in with cannot remove any.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
import shlex
import ssl
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..connectionchecks import heard_by_run, target_of
from ..integrations import IntegrationError, open_provider, parse_config, provider_class
from ..integrations.pbs import KEEP, PbsConfig, ProxmoxBackupServer, Settings
from ..models import Host, Integration, JobDef, Machine
from ..proxmox import ProxmoxClient, ProxmoxError
from . import EngineError, Reporter, cancelled
from .ssh import Connection
from .vms import MANAGED_TAG, api_of, row_managed

if TYPE_CHECKING:
    from .service import Engine

log = logging.getLogger(__name__)

SERVER_CERT = "/etc/proxmox-backup/proxy.pem"
TASK_TIMEOUT = 24 * 3600  # one machine; the first backup of a big disk takes hours
PROGRESS_EVERY = 60  # seconds between two progress lines of a run
WARN_HOURS = 48  # without a backup connection that says otherwise
ROLE = "ProxerBackup"
PROGRESS = re.compile(r"^INFO:\s+(\d+% \(.*)$")
RESULT = re.compile(r"^INFO: (backup was done incrementally.*|transferred .*)$")


# --- the backup connections ---------------------------------------------------------------------------
def rules_of(jd: JobDef, connection: str) -> dict[str, Any]:
    """The rules a job sets for a backup server: the options of its first ``pbs-apply`` step that has some."""
    return next((st.options for stage in jd.stages for st in stage.steps
                 if st.action == "pbs-apply" and st.target == connection and st.options), {})


def rules_job(store: Any, connection: str) -> JobDef | None:
    """The job that holds the rules of a backup server."""
    return next((jd for jd in sorted(store.list_jobdefs(), key=lambda j: j.id) if rules_of(jd, connection)), None)


def rule_clashes(store: Any, jd: JobDef) -> list[str]:
    """Rules in two places would undo each other."""
    steps = [st for stage in jd.stages for st in stage.steps if st.action == "pbs-apply" and st.target and st.options]
    out = []
    for conn in sorted({str(st.target) for st in steps}):
        other = next((j.id for j in store.list_jobdefs() if j.id != jd.id and rules_of(j, conn)), None)
        if other or sum(st.target == conn for st in steps) > 1:
            out.append(f"the rules of the backup server {conn} are in "
                       + (f"the job {other}" if other else "another step of this job") + " already")
    return out


def pbs_config(integ: Integration, store: Any = None) -> PbsConfig | None:
    """The settings of a backup connection, None for any other (or a broken) one. With ``store`` the rules of a job
    step ``pbs-apply`` are in it, which win over the connection's own."""
    try:
        cfg = parse_config(provider_class(integ), integ.config)
    except IntegrationError:
        return None
    if not isinstance(cfg, PbsConfig):
        return None
    jd = rules_job(store, integ.id) if store is not None else None
    if jd is not None:
        cfg = PbsConfig.model_validate({**cfg.model_dump(), **rules_of(jd, integ.id)})
    return cfg


def connections(store: Any) -> list[tuple[Integration, PbsConfig]]:
    """Every enabled backup connection."""
    return [(i, c) for i in store.list_integrations() if i.enabled and (c := pbs_config(i, store)) is not None]


def fingerprint(pem: str | None) -> str | None:
    """The SHA-256 fingerprint of the first certificate, as Proxmox writes it."""
    m = re.search(r"-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----", pem or "", re.S)
    if not m:
        return None
    try:
        digest = hashlib.sha256(base64.b64decode("".join(m[1].split()), validate=True)).hexdigest()
    except ValueError:
        return None
    return ":".join(digest[i:i + 2] for i in range(0, 64, 2))


def host_command(integ: Integration, cfg: PbsConfig, token: str | None, pool: str | None) -> str:
    """The one step only root on the Proxmox host can do: add the backup server as a storage, and let Proxer's
    token back up the machines of its pool and write to this storage. It asks for the password, so the command
    itself can be copied and read by anyone. A storage that is there already only learns the certificate: a backup
    server that was built again has a new one."""
    u = urlsplit(integ.endpoint)
    st = shlex.quote(cfg.storage)
    fp = fingerprint(integ.tls.ca)
    add = ["pvesm", "add", "pbs", st, "--server", shlex.quote(u.hostname or ""),
           *(["--port", str(u.port)] if u.port and u.port != 8007 else []),
           "--datastore", shlex.quote(cfg.datastore), "--username", shlex.quote(cfg.storage_user),
           *(["--fingerprint", fp] if fp else []), "--content", "backup", "--password"]
    last = " ".join(add)
    if fp:
        there = shlex.quote(f"pbs: {cfg.storage}")
        last = (f"if grep -qxF {there} /etc/pve/storage.cfg; then pvesm set {st} --fingerprint {fp}; "
                f"else {last}; fi")
    return f"{grant_command(cfg.storage, token, pool)}\n{last}"


def grant_command(storage: str, token: str | None, pool: str | None) -> str:
    """Let Proxer's token back up the machines of its pool and write to this storage. Without a backup server this
    is all the Proxmox host needs."""
    user = (token or "proxer@pve!proxer").split("=", 1)[0]
    # A privilege-separated token has what both its user and the token itself are granted.
    who = [f"--users {shlex.quote(user.split('!')[0])}", f"--tokens {shlex.quote(user)}"]
    machines = f"/pool/{pool}" if pool else "/vms"
    role = f"{ROLE} --privs VM.Backup,Datastore.AllocateSpace,Datastore.Audit"
    return "\n".join([f"pveum role add {role} 2>/dev/null || pveum role modify {role}",
                      *(f"pveum acl modify {shlex.quote(p)} {w} --roles {ROLE}"
                        for p in (machines, f"/storage/{storage}") for w in who)])


# --- settings of the datastore --------------------------------------------------------------------------
def _item(kind: str, key: str, changes: list[dict], *, exists: bool = True, note: str = "") -> dict:
    status = "create" if not exists else "update" if changes else "ok"
    return {"kind": kind, "key": key, "status": status, "changes": changes, "note": note}


def _changes(pairs: Iterable[tuple[str, Any, Any]]) -> list[dict]:
    return [{"field": f, "current": have, "desired": want} for f, have, want in pairs if have != want]


def prune_values(cfg: PbsConfig) -> dict[str, Any]:
    return {"schedule": cfg.prune_schedule, **{f"keep-{k}": getattr(cfg.keep, k) or None for k in KEEP}}


def verify_values(cfg: PbsConfig) -> dict[str, Any]:
    return {"schedule": cfg.verify_schedule, "ignore-verified": True, "outdated-after": cfg.verify_days}


def settings_diff(cfg: PbsConfig, have: Settings, job_id: str) -> list[dict]:
    """What the datastore has against what the connection wants, as report items."""
    items = [_item("datastore", cfg.datastore, _changes((
        ("gc-schedule", have.gc_schedule, cfg.gc_schedule), ("verify-new", have.verify_new, cfg.verify_new))),
        note=f"in maintenance mode: {have.maintenance}" if have.maintenance else "")]
    for kind, rows, want in (("prune", have.prune, prune_values(cfg)), ("verify", have.verify, verify_values(cfg))):
        own = next((j for j in rows if j.get("id") == job_id), None)
        cur = own or {}
        # A default is not stored: "verify what was verified already" is off only when it says so.
        diffs = _changes((k, cur.get(k, True if own and k == "ignore-verified" else None), v)
                         for k, v in {**want, "disable": None}.items())
        items.append(_item(kind, job_id, [] if own is None else diffs, exists=own is not None))
        for other in rows:
            if other is own or other.get("disable"):
                continue
            if kind == "prune":
                items.append({"kind": kind, "key": str(other.get("id")), "status": "conflict", "changes": [],
                              "note": "this retention job is not Proxer's and thins out the same backups: the "
                                      "smaller numbers of the two win. Remove it on the backup server"})
            else:
                items.append({"kind": kind, "key": str(other.get("id")), "status": "foreign", "changes": [],
                              "note": "not Proxer's"})
    return items


STATUSES = ("ok", "create", "update", "conflict", "foreign")
WORDS = {"datastore": "datastore", "prune": "retention job", "verify": "verify job"}


class PbsRunner:
    """Check or apply the settings of backup connections. One broken connection does not stop the others."""

    def __init__(self, engine: Engine, actor: str | None):
        self.engine, self.store, self.actor = engine, engine.store, actor

    def run(self, r: Reporter, ids: list[str] | None, apply: bool) -> bool:
        targets = []
        for i in ids or []:
            integ = self.store.get_integration(i)
            if integ is None or pbs_config(integ) is None:
                r.log(f"✘ '{i}' is not a usable backup connection" if integ else f"✘ no connection '{i}'")
                return False
            targets.append(integ)
        if not ids:
            targets = [i for i, _ in connections(self.store)]
        if not targets:
            r.log("No enabled backup connection")
        return all([self.one(r, integ, apply)["ok"] for integ in targets])

    def open(self, integration_id: str) -> ProxmoxBackupServer:
        p = open_provider(self.store, self.store.vault, integration_id, self.actor)
        if not isinstance(p, ProxmoxBackupServer):
            p.close()
            raise IntegrationError(f"connection '{integration_id}' is not a backup connection", kind="config")
        return p

    def learn_certificate(self, r: Reporter, integ: Integration, cfg: PbsConfig) -> Integration:
        """The server's certificate is self-signed. When the server is a machine of this workspace, it is read from
        there over SSH, whose host key Proxer knows, and pinned in the connection."""
        if not cfg.machine:
            return integ
        vm = self.store.try_machine(cfg.machine)
        if vm and vm.appliance:
            r.log(f"  {cfg.machine} is an appliance: Proxer does not log in to it to read its certificate")
            return integ
        host = self.engine.address(vm, self.engine._client_or_none()) if vm else None
        if vm is None or not host:
            raise IntegrationError(f"the backup server's machine {cfg.machine} "
                                   + ("has no address yet" if vm else "is not in the workspace"), kind="config")
        conn: Connection = self.engine.connect(vm, host)
        res = conn.run(f"cat {SERVER_CERT}", timeout=60)
        if res.rc != 0 or not fingerprint(res.out):
            raise IntegrationError(f"no certificate of a backup server on {cfg.machine}: was the module "
                                   "proxmox-backup-server applied there?", kind="config")
        try:
            pem = ssl.DER_cert_to_PEM_cert(ssl.PEM_cert_to_DER_cert(res.out[res.out.index("-----BEGIN"):].strip()))
        except ValueError:
            raise IntegrationError(f"{SERVER_CERT} on {cfg.machine} is no certificate", kind="config") from None
        if fingerprint(pem) == fingerprint(integ.tls.ca):
            return integ
        new = integ.model_copy(update={"tls": integ.tls.model_copy(update={"ca": pem, "verify": True})})
        self.store.save_integration(new)
        r.log(f"  + certificate of {cfg.machine} pinned in the connection ({fingerprint(pem)})")
        return new

    def one(self, r: Reporter, integ: Integration, apply: bool, save: bool = True) -> dict:
        """Check (and apply) one connection; the report is returned and, with ``save``, kept."""
        report: dict[str, Any] = {"checked": time.time(), "mode": "apply" if apply else "check", "ok": False,
                                  "error": None, "items": [], "counts": dict.fromkeys(STATUSES, 0), "changed": 0}
        failure: Exception | None = None
        target = target_of(self.store, integ)
        r.log(f"── Backup server {integ.id}")
        p: ProxmoxBackupServer | None = None
        try:
            cfg = pbs_config(integ, self.store)
            assert cfg is not None  # checked by run()
            if apply:
                integ = self.learn_certificate(r, integ, cfg)
                target = target_of(self.store, integ)
            p = self.open(integ.id)
            items = settings_diff(cfg, p.settings(), p.job_id)
            if apply:
                for it in items:
                    if it["status"] in ("create", "update"):
                        self._write(p, cfg, it)
                        report["changed"] += 1
                        r.log(f"  {'+' if it['status'] == 'create' else '~'} {WORDS[it['kind']]} {it['key']} "
                              + ("created" if it["status"] == "create" else "changed"))
                items = settings_diff(cfg, p.settings(), p.job_id)
            for it in items:
                report["counts"][it["status"]] += 1
                if it["status"] not in ("ok", "foreign"):
                    r.log(f"  {'!' if it['status'] == 'conflict' else '~'} {WORDS[it['kind']]} {it['key']}: "
                          + (it["note"] or ("missing" if it["status"] == "create" else "differs ("
                             + ", ".join(c["field"] for c in it["changes"]) + ")")))
            c = report["counts"]
            open_ = c["create"] + c["update"]
            r.log(f"  = {c['ok']} as wanted" + (f", {open_} to change" if open_ else ""))
            report.update(items=items, ok=not (apply and open_))
        except (IntegrationError, ProxmoxError, EngineError) as e:
            report["error"], failure = str(e), e
            r.log(f"  ✘ {e}")
        finally:
            if p is not None:
                p.close()
        msg = report["error"] or f"{report['counts']['ok']} as wanted"
        if save:
            self.store.update_integration_state(integ.id, pbs=report, status={
                "ok": report["ok"], "checked": report["checked"], "message": msg})
            if failure is None or isinstance(failure, IntegrationError):
                heard_by_run(self.store, integ, failure, target)
        r.event("pbs", integration=integ.id, mode=report["mode"], ok=report["ok"], error=report["error"],
                counts=report["counts"])
        return report

    @staticmethod
    def _write(p: ProxmoxBackupServer, cfg: PbsConfig, item: dict) -> None:
        if item["kind"] == "datastore":
            p.set_datastore(**{"gc-schedule": cfg.gc_schedule, "verify-new": cfg.verify_new})
        else:
            values = prune_values(cfg) if item["kind"] == "prune" else verify_values(cfg)
            exists = item["status"] == "update"
            if exists:
                values["disable"] = None
            p.save_job(item["kind"], values, exists)


# --- backup runs --------------------------------------------------------------------------------------------
STARTED = re.compile(r"^INFO: Starting Backup of VM (\d+) ")
FINISHED = re.compile(r"^INFO: Finished Backup of VM (\d+) \((\d+):(\d+):(\d+)\)")
FAILED = re.compile(r"^ERROR: Backup of VM (\d+) failed - (.*)$")
MAY_NOT = re.compile(r"/vms/(\d+), VM\.Backup")
COMMAND = re.compile(r"^INFO: starting new backup job: vzdump ((?:\d+ )+)(.*)$")
CANCELLED = "cancelled"
WAIT_FOR_PROXMOX = 180.0  # seconds after the time of the schedule; Proxmox looks once a minute


@dataclass
class Scheduled:
    """A scheduled run of a job whose schedule Proxmox keeps (backupjobs.py): when it was due, and the VM IDs of the
    job there."""
    due: float
    vmids: set[int]


@dataclass
class _Task:
    """What the log of a vzdump task has said so far."""
    verdicts: dict[int, str | None] = field(default_factory=dict)  # VM ID -> None (good) or what went wrong
    current: int | None = None
    errors: list[str] = field(default_factory=list)


class VmBackup:
    def __init__(self, engine: Engine):
        self.engine, self.store = engine, engine.store
        self.poll = 2.0
        self.barred: int | None = None  # the machine whose missing right ended the last task before it began
        # (machine, status, note): a job step draws a box per machine from it
        self.on_host: Callable[[str, str, str], None] = lambda name, status, note: None

    def storage(self, opts: dict[str, Any]) -> tuple[str, str | None]:
        """(storage, the machine the backup server behind it runs on)."""
        conns = connections(self.store)
        name = opts.get("storage")
        if name:
            return name, next((c.machine for _, c in conns if c.storage == name), None)
        names = sorted({c.storage for _, c in conns})
        if len(names) == 1:
            return names[0], conns[0][1].machine
        # for_app: an update of an app picks no storage, so there is no such option to name
        hint = "" if opts.get("for_app") else ", or name one with the option storage"
        way = "back up its machines yourself (page Backups), then update without a backup" if opts.get("for_app") \
            else "name one with the option storage"
        raise EngineError(f"no backup storage: set up backups first (page Backups){hint}" if not names else
                          f"several backup storages ({', '.join(names)}): {way}")

    def run(self, r: Reporter, names: list[str] | None, opts: dict[str, Any], picked: Iterable[str] | None = None,
            scheduled: Scheduled | None = None) -> bool:
        """``picked``: the names that were given one by one (None: all of ``names``); one of them that is not on
        Proxmox yet is an error. ``scheduled``: Proxmox starts this backup itself, follow it."""
        storage, server = self.storage(opts)
        machines = [m for m in self.store.list_machines() if (names is None and not isinstance(m, Host))
                    or (names is not None and m.name in names)]
        if not machines:
            raise EngineError(f"no machine named {', '.join(names)} in the spec" if names else "no machine to back up")
        explicit = set(names or ()) if picked is None else set(picked)
        c = self.engine.client()
        ok = True
        try:
            rows = {str(x.get("vmid")): x for x in c.get("/cluster/resources", type="vm") or []}
            nodes: dict[str, dict[int, str]] = {}
            for m in machines:
                try:
                    if note := self.leave_out(m, server, explicit=m.name in explicit):
                        r.log(f"– {m.name}: skipped, {note}")
                        self._say(r, m.name, "skipped", note=note)
                        continue
                    nodes.setdefault(self.owned(m, rows.get(str(m.vmid))), {})[int(m.vmid or 0)] = m.name
                except EngineError as e:
                    ok = False
                    self._failed(r, m.name, str(e))
            mode = str(opts.get("mode") or "snapshot")
            for node, todo in nodes.items():
                if self._halted(r, todo):
                    ok = False
                    continue
                if scheduled:
                    good, todo = self.proxmox_did(r, c, node, todo, storage, scheduled)
                    ok = good and ok
                if todo:
                    ok = self.together(r, c, node, todo, storage, mode) and ok
        finally:
            c.close()
        return ok

    def _say(self, r: Reporter, name: str, status: str, note: str = "", **data: Any) -> None:
        r.event("vm-backup", vm=name, status=status, **({"note": note} if note else {}), **data)
        self.on_host(name, status, note)

    def _failed(self, r: Reporter, name: str, error: str) -> None:
        r.log(f"✘ {name}: {error}")
        self._say(r, name, "failed", error=error)

    def _lost(self, r: Reporter, name: str, error: str) -> None:
        """No backup of this machine: it failed, or the run was cancelled."""
        if error.startswith(CANCELLED):
            r.log(f"! {name}: {error}")
            self.on_host(name, "cancelled", "")
        else:
            self._failed(r, name, error)

    def _halted(self, r: Reporter, names: dict[int, str]) -> bool:
        if not cancelled(r):
            return False
        r.log(f"! cancelled: {', '.join(names.values())} not backed up")
        for name in names.values():
            self.on_host(name, "cancelled", "")
        return True

    @staticmethod
    def leave_out(m: Machine, server: str | None, explicit: bool) -> str | None:
        if isinstance(m, Host):
            raise EngineError("a physical host has no disk on Proxmox: use a module like restic-backup")
        if m.name == server:
            why = "the backup server cannot store a backup of itself; its data is on the NAS, and Proxer can rebuild it"
            if explicit:  # who names it wants a backup, and may go on only with one
                raise EngineError(why)
            return why
        if not m.vmid:
            if explicit:
                raise EngineError("not on Proxmox yet")
            return "not on Proxmox yet"
        return None

    @staticmethod
    def owned(m: Machine, row: dict | None) -> str:
        """The node a machine of Proxer's is on. Same ownership rule as power(): the VM ID in the spec alone could
        point at any VM on the cluster."""
        kind = "container" if m.is_container else "VM"
        if row is None or row.get("type", "qemu") != api_of(m):
            raise EngineError(f"{kind} {m.vmid} does not exist on Proxmox")
        if row.get("template") or not row_managed(row):
            raise EngineError(f"{kind} {m.vmid} '{row.get('name')}' is not managed by Proxer (no '{MANAGED_TAG}' tag)")
        return str(row.get("node"))

    def one(self, r: Reporter, c: ProxmoxClient, m: Machine, row: dict | None, storage: str, mode: str,
            note: str = "{{guestname}}") -> None:
        """One machine, whose backup something else depends on: raises when there is none."""
        node = self.owned(m, row)
        r.log(f"… backing up {m.name} to {storage}")
        error = self._dump(r, c, node, {int(m.vmid or 0): m.name}, storage, mode, note)[int(m.vmid or 0)]
        if error is not None:
            raise EngineError(error)

    def together(self, r: Reporter, c: ProxmoxClient, node: str, todo: dict[int, str], storage: str,
                 mode: str) -> bool:
        """The machines of a node in one task of Proxmox."""
        r.log(f"… backing up {', '.join(todo.values())} to {storage}")
        ok = True
        while todo:
            self.barred = None
            verdicts = self._dump(r, c, node, todo, storage, mode)
            # A missing right on one machine ends the task before its first backup: the others get a task without it.
            done = [self.barred] if self.barred in todo and len(todo) > 1 else list(todo)
            for i in done:
                if (error := verdicts[i]) is not None:
                    ok = False
                    self._lost(r, todo[i], error)
            todo = {i: n for i, n in todo.items() if i not in done}
        return ok

    def _dump(self, r: Reporter, c: ProxmoxClient, node: str, todo: dict[int, str], storage: str, mode: str,
              note: str = "{{guestname}}") -> dict[int, str | None]:
        """Start one vzdump task and follow it: VM ID -> None (backed up) or what went wrong."""
        # remove=0: thinning out is the backup server's job, vzdump must not do it with other numbers
        try:
            upid = c.post(f"/nodes/{node}/vzdump", vmid=",".join(map(str, todo)), storage=storage, mode=mode, remove=0,
                          **packed(c, node, storage), **{"notes-template": note})
        except ProxmoxError as e:
            if "Permission check failed" in str(e):  # this one is refused before there is a task
                return dict.fromkeys(todo, _explain(f"no right to write to {storage}", ["Permission check failed"]))
            return dict.fromkeys(todo, str(e))
        return self.follow(r, c, node, str(upid), todo)

    # --- a backup Proxmox started by itself ---
    def proxmox_did(self, r: Reporter, c: ProxmoxClient, node: str, todo: dict[int, str], storage: str,
                    sch: Scheduled) -> tuple[bool, dict[int, str]]:
        """Follow the task of the backup job in Proxmox on this node: (were all of its backups good, the machines it
        does not hold)."""
        theirs = {i: n for i, n in todo.items() if i in sch.vmids}
        if not theirs:
            return True, todo
        upid = self._find(r, c, node, storage, sch)
        if upid is None:
            if self._halted(r, todo):
                return False, {}
            r.log("! Proxmox did not start its backup job, so Proxer does it")
            return True, todo
        r.log(f"… Proxmox runs the backup job on {node}: {', '.join(theirs.values())} to {storage}")
        ok = True
        for i, error in self.follow(r, c, node, upid, theirs, own=False).items():
            if error is not None:
                ok = False
                self._lost(r, theirs[i], error)
        rest = {i: n for i, n in todo.items() if i not in theirs}
        if rest and self._halted(r, rest):
            return False, {}
        if rest:
            r.log(f"! not in the backup job of Proxmox yet: {', '.join(rest.values())}")
        return ok, rest

    def _find(self, r: Reporter, c: ProxmoxClient, node: str, storage: str, sch: Scheduled) -> str | None:
        """The task Proxmox started for its job. Its first line names the VM IDs; while another backup runs on the
        node it only says that it waits, and so does this."""
        until = sch.due + WAIT_FOR_PROXMOX
        while True:
            waiting = False
            try:
                rows = c.get(f"/nodes/{node}/tasks", source="all", typefilter="vzdump", since=int(sch.due) - 5,
                             limit=100) or []
                for t in rows:
                    if t.get("user") != "root@pam":  # Proxmox's own scheduler
                        continue
                    first = c.get(f"/nodes/{node}/tasks/{t['upid']}/log", limit=20) or []
                    hit = next((m for x in first if (m := COMMAND.match(str(x.get("t") or "")))), None)
                    if hit is None:
                        waiting = waiting or not t.get("endtime")
                        continue
                    ids = {int(x) for x in hit[1].split()}
                    same = ids == sch.vmids or len(ids & sch.vmids) > 1
                    if same and f"--storage {storage} " in f"{hit[2]} ":
                        return str(t["upid"])
            except ProxmoxError as e:
                log.debug("the tasks of %s could not be read: %s", node, e)
            if cancelled(r) or (time.time() > until and not waiting) or time.time() > until + TASK_TIMEOUT:
                return None
            time.sleep(self.poll)

    def follow(self, r: Reporter, c: ProxmoxClient, node: str, upid: str, names: dict[int, str],
               own: bool = True) -> dict[int, str | None]:
        """Wait for a vzdump task with a progress line now and then: VM ID -> None (backed up) or what went wrong. A
        cancelled run stops the task: a half-made backup leaves nothing behind. One that Proxmox started (``own``
        false) goes on there, Proxer may not stop it."""
        path = f"/nodes/{node}/tasks/{upid}"
        begin = shown = time.monotonic()
        seen, last, misses = 0, "", 0
        t = _Task()
        while True:
            try:
                state = c.get(f"{path}/status") or {}
                rows = c.get(f"{path}/log", start=seen, limit=500) or []
                misses = 0
            except ProxmoxError as e:
                misses += 1  # hours long: one lost answer must not end it
                if misses >= 30:
                    return self._rest(names, t, f"lost sight of the backup, it may still run on Proxmox: {e}")
                time.sleep(self.poll)
                continue
            rows = [x for x in rows if int(x.get("n") or 0) > seen]
            for x in rows:
                seen = max(seen, int(x.get("n") or 0))
                text = str(x.get("t") or "")
                if m := PROGRESS.match(text):
                    last = m[1]
                    continue
                if STARTED.match(text):
                    begin, last = time.monotonic(), ""
                self._line(r, names, t, text)
            if state.get("status") == "stopped" and not rows:
                break
            if last and time.monotonic() - shown >= PROGRESS_EVERY:
                r.log(f"    {last}")
                last, shown = "", time.monotonic()
            if state.get("status") != "stopped":
                if cancelled(r) or time.monotonic() - begin > TASK_TIMEOUT:
                    why = CANCELLED if cancelled(r) else f"stopped after {TASK_TIMEOUT // 3600} hours"
                    if not own:
                        return self._rest(names, t, f"{why}, but Proxmox goes on with its backup job: stop it there")
                    c.delete(path)
                    return self._rest(names, t, f"{why}, the backup was stopped")
                time.sleep(self.poll)
        status = str(state.get("exitstatus") or "")
        if status == "OK" or status.startswith("WARNINGS"):
            if status != "OK":
                r.log(f"! finished with {status.lower()}, see the task on Proxmox")
            for i, name in names.items():
                if i not in t.verdicts:  # a version that words its log differently: the task itself is good
                    r.log(f"✔ {name}: backed up")
                    self._say(r, name, "succeeded")
            return {i: t.verdicts.get(i) for i in names}
        if not t.verdicts and (m := MAY_NOT.search("\n".join([status, *t.errors]))):
            self.barred = int(m[1])
        return self._rest(names, t, _explain(status, t.errors))

    @staticmethod
    def _rest(names: dict[int, str], t: _Task, error: str) -> dict[int, str | None]:
        """The verdicts, with ``error`` for the machines that have none."""
        return {i: t.verdicts.get(i, error) for i in names}

    def _line(self, r: Reporter, names: dict[int, str], t: _Task, text: str) -> None:
        if m := STARTED.match(text):
            t.current = int(m[1])
            if name := names.get(t.current):
                self.on_host(name, "running", "")
                r.log(f"… {name}: backing up")
                r.event("vm-backup", vm=name, status="running")
        elif m := FINISHED.match(text):
            i, seconds = int(m[1]), int(m[2]) * 3600 + int(m[3]) * 60 + int(m[4])
            t.verdicts[i] = None
            if i in names:
                r.log(f"✔ {names[i]}: backed up in {_duration(seconds)}")
                self._say(r, names[i], "succeeded", seconds=seconds)
        elif m := FAILED.match(text):
            t.verdicts[int(m[1])] = _explain("", [text.split("ERROR:", 1)[1].strip()])
        elif m := RESULT.match(text):
            if t.current in names:
                r.log(f"    {m[1]}")
        elif "ERROR:" in text:
            t.errors.append(text.split("ERROR:", 1)[1].strip())


def packed(c: ProxmoxClient, node: str, storage: str) -> dict[str, str]:
    """Proxmox writes archives uncompressed unless it is told otherwise. A backup server packs by itself."""
    try:
        rows = c.get(f"/nodes/{node}/storage") or []
    except ProxmoxError as e:
        log.debug("the type of storage %s is not known: %s", storage, e)
        return {}
    kind = next((s.get("type") for s in rows if s.get("storage") == storage), None)
    return {"compress": "zstd"} if kind and kind != "pbs" else {}


def _explain(status: str, errors: list[str]) -> str:
    text = "\n".join([status, *errors])
    if "VM.Backup" in text:
        return ("Proxer may not back up this machine: run the command of the setup on the Proxmox host (page Backups), "
                "and check that the machine is in Proxer's pool")
    if "Permission check failed" in text:
        return f"Proxmox refused it ({status}): run the command of the setup on the Proxmox host (page Backups)"
    if "is locked (backup)" in text:
        return ("Proxmox holds the machine locked for a backup: another one is running, or one was cut off. In that "
                "case remove the lock on the Proxmox host with qm unlock <VM ID> (a container: pct unlock <ID>)")
    if status == "unexpected status":
        return "the backup was cut off on Proxmox: its process ended without a result (out of memory, or a restart?)"
    return "the backup failed: " + (errors[0] if errors else status or "unknown error")


def _duration(s: float) -> str:
    s = int(s)
    return f"{s} s" if s < 90 else f"{s // 60} min" if s < 5400 else f"{s // 3600} h {s % 3600 // 60} min"


# --- what is backed up when --------------------------------------------------------------------------------
def backup_storages(c: ProxmoxClient) -> list[dict]:
    """The storages Proxer sees that can hold backups, on every node: a shared one once. ``nodes``: where it can be
    used right now."""
    out: dict[str, dict] = {}
    for n in c.get("/nodes") or []:
        node = str(n.get("node"))
        if n.get("status") not in (None, "online"):
            continue
        for s in c.get(f"/nodes/{node}/storage") or []:
            if "backup" not in str(s.get("content") or "").split(","):
                continue
            usable = s.get("enabled", 1) not in (0, "0") and s.get("active", 1) not in (0, "0")
            key = str(s["storage"]) if s.get("shared") else f"{node}/{s['storage']}"
            row = {"storage": str(s["storage"]), "node": node, "type": s.get("type"),
                   "enabled": s.get("enabled", 1) not in (0, "0"), "active": s.get("active", 1) not in (0, "0"),
                   "total": s.get("total") or None, "used": s.get("used"), "error": None,
                   "nodes": [*out[key]["nodes"]] if key in out else []}
            if usable:
                row["nodes"].append(node)
                if key in out:
                    out[key]["nodes"].append(node)
            if key not in out or (row["active"] and not out[key]["active"]):
                out[key] = row
    return list(out.values())


def list_backups(c: ProxmoxClient, storages: list[dict]) -> list[dict]:
    """The backups on these storages, newest first; a storage that cannot be read gets its ``error``."""
    out = []
    for s in storages:
        if not s["enabled"]:
            continue
        try:
            rows = c.get(f"/nodes/{s['node']}/storage/{s['storage']}/content", content="backup") or []
        except ProxmoxError as e:
            s["error"] = str(e)
            continue
        for b in rows:
            if b.get("content") in (None, "backup") and b.get("ctime") and b.get("vmid"):
                v = b.get("verification") or {}
                out.append({"vmid": int(b["vmid"]), "time": float(b["ctime"]), "storage": s["storage"],
                            "volid": str(b.get("volid") or ""), "size": b.get("size"), "verified": v.get("state"),
                            "protected": bool(b.get("protected")), "notes": b.get("notes")})
    return sorted(out, key=lambda b: -b["time"])


def covering_jobs(jobs: Iterable[JobDef], machines: list[Machine]) -> dict[str, list[dict]]:
    """{machine: the jobs that back it up on a schedule}."""
    from ..pipelines import resolve_hosts

    out: dict[str, list[dict]] = {}
    for jd in jobs:
        names = {h for stage in jd.stages for st in stage.steps if st.action == "vm-backup"
                 for h in resolve_hosts(st.hosts, machines)}
        if jd.enabled and jd.triggers.schedules:
            for n in names:
                out.setdefault(n, []).append({"id": jd.id, "name": jd.name or jd.id,
                                              "schedules": jd.triggers.schedules})
    return out


def overview(engine: Engine, may_see: Callable[[str], bool], now: float | None = None) -> dict[str, Any]:
    """Per machine: its newest backups and whether that is good enough. ``state``: ok, overdue, failed (the
    newest one did not pass the verification), missing, unknown (a storage could not be read) or none (nothing
    to back up: not on Proxmox yet, or the backup server itself)."""
    now = time.time() if now is None else now
    store = engine.store
    conns = connections(store)
    limit = min((c.warn_hours for _, c in conns), default=WARN_HOURS)
    servers = {c.machine for _, c in conns if c.machine}
    machines = store.list_machines()
    jobs = covering_jobs(store.list_jobdefs(), machines)
    error, storages, backups, places = None, [], [], {}
    try:
        c = engine.client()
        try:
            storages = backup_storages(c)
            backups = list_backups(c, storages)
            places = {str(x.get("vmid")): str(x["node"]) for x in c.get("/cluster/resources", type="vm") or []
                      if x.get("node")}
        finally:
            c.close()
    except ProxmoxError as e:
        error = str(e)
    unread = error is not None or not storages or any(s["error"] or not s["active"] for s in storages if s["enabled"])
    rows = []
    for m in machines:
        if isinstance(m, Host) or not may_see(m.name):
            continue
        own = [b for b in backups if m.vmid and b["vmid"] == m.vmid]
        last = own[0] if own else None
        if not m.vmid or m.name in servers:
            state = "none"
        elif last is None:
            state = "unknown" if unread else "missing"
        elif last["verified"] == "failed":
            state = "failed"
        else:
            state = "overdue" if now - last["time"] > limit * 3600 else "ok"
        rows.append({"name": m.name, "vmid": m.vmid, "node": places.get(str(m.vmid)), "state": state,
                     "server": m.name in servers, "last": last,
                     "count": len(own), "backups": own[:50], "jobs": jobs.get(m.name, [])})
    return {"checked": now, "error": error, "warn_hours": limit, "machines": rows, "storages": storages,
            "connections": [{"id": i.id, "name": i.name or i.id, "storage": cfg.storage, "datastore": cfg.datastore,
                             "machine": cfg.machine, "endpoint": i.endpoint} for i, cfg in conns]}
