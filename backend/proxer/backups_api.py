"""Routes of the machine backups (/api/backups): what is backed up when, the state of the backup server, and the
guided setup. Registered by main.py.

The setup only writes the workspace (secrets, the machine, the backup connection, two jobs) with the same functions
the single routes use, so the same checks and rights hold. What is built stands in the job ``backup-setup``: the
share on the NAS and the retention are options of its steps, not settings somewhere else. That job does the work, and
``GET /api/backups/setup`` looks after every step whether it is done.
"""
from __future__ import annotations

import ipaddress
import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from . import auditlog
from .access import Machines
from .engine.backupjobs import BackupJobs
from .engine.backups import (
    ROLE,
    PbsRunner,
    backup_storages,
    connections,
    covering_jobs,
    grant_command,
    host_command,
    overview,
    pbs_config,
    rule_clashes,
    rules_job,
    rules_of,
)
from .engine.cron import Cron
from .engine.nas import share_clashes, wanted
from .engine.service import Engine
from .integrations import IntegrationError
from .integrations.nas import DATASET_RE, NasConfig, NasShareOpts
from .integrations.pbs import Keep, PbsConfig
from .models import (
    DNS_NAME_RE,
    ID_RE,
    NAME_RE,
    VM,
    Integration,
    JobDef,
)
from .proxmox import ProxmoxError
from .store import Store

log = logging.getLogger(__name__)
TTL = 10.0
MODULE = "proxmox-backup-server"
IMAGE = "debian-13"  # Proxmox Backup Server 4 is made for this one
SETUP_JOB, BACKUP_JOB = "backup-setup", "backup-machines"
ADMIN_USER = "proxer@pbs"
STORAGE_RE = re.compile(r"[A-Za-z][A-Za-z0-9._-]*")


class SetupMachine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = "pbs"
    address: str = Field(description="its fixed address with the prefix length, e.g. 192.168.1.50/24: the NAS lets "
                                     "only this address in")
    gateway: str | None = None
    bridge: str | None = None
    vlan: int | None = None
    node: str | None = None
    storage: str | None = None
    cores: int = Field(2, ge=1, le=64)
    memory_mb: int = Field(4096, ge=1024)
    disk_gb: int = Field(32, ge=10, le=2048)


class SetupIn(BaseModel):
    """Where the backups go is either a dataset on a NAS connection (``nas`` and ``dataset``), which the job creates and
    shares when it runs, or an NFS share that is there already (``nfs``: server:/path)."""
    model_config = ConfigDict(extra="forbid")
    id: str = "pbs"
    machine: SetupMachine
    nas: str | None = None
    dataset: str | None = None
    quota_gib: int | None = Field(None, ge=10)
    nfs: str | None = None
    schedule: str = "0 2 * * *"
    keep: Keep = Field(default_factory=Keep)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v) or not v[0].isalpha():
            raise ValueError("lowercase letters, digits, dots and dashes, starting with a letter")
        return v

    @field_validator("schedule")
    @classmethod
    def _schedule(cls, v: str) -> str:
        Cron(v)
        return v

    @model_validator(mode="after")
    def _target(self) -> SetupIn:
        if bool(self.nas) == bool(self.nfs):
            raise ValueError("either nas with dataset, or nfs")
        if self.nas and not DATASET_RE.match(self.dataset or ""):
            raise ValueError("dataset: pool/name, for example tank/pbs")
        if self.nfs:
            server, _, path = self.nfs.partition(":/")
            if not path or not DNS_NAME_RE.match(server.lower()) or any(c.isspace() or c == "#" for c in path):
                raise ValueError("nfs: server:/path without spaces")
        return self


class ProxmoxJobsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None


def register(app: FastAPI, *, store: Store, engine: Engine, machines: Callable[[Request], Machines],
             actor: Callable[[Request], str], error: Callable[[IntegrationError], HTTPException],
             put_integration: Callable[..., Any], create_vm: Callable[..., Any], put_jobdef: Callable[..., Any],
             install: Callable[[Literal["module", "image"], str, Request], Any],
             new_secret: Callable[[Request, str, str], None], token: Callable[[], str | None],
             jobs: BackupJobs, put_settings: Callable[..., Any]) -> None:
    cache: dict[str, tuple[float, Any]] = {}
    lock = threading.Lock()

    def cached(key: str, read: Callable[[], Any]) -> Any:
        with lock:
            hit = cache.get(key)
        if hit and time.monotonic() - hit[0] < TTL:
            return hit[1]
        value = read()
        with lock:
            now = time.monotonic()
            for old in [k for k, (at, _) in cache.items() if now - at >= TTL]:
                del cache[old]
            cache[key] = (now, value)
        return value

    @app.get("/api/backups")
    def get_backups(request: Request, fresh: bool = False) -> dict:
        """Every machine with its backups (newest first, at most 50) and a verdict: ``state`` ok, overdue (older than
        ``warn_hours``), failed (the newest one did not pass the verification), missing, unknown or none (nothing to
        back up). Also the jobs that back it up on a schedule, the backup storages of Proxmox and the backup
        connections. At most ten seconds old; ``fresh`` reads again. Limited accounts see their machines only.
        ``proxmox_jobs``: the backup jobs Proxer keeps in Proxmox (``state`` ok, off, none, rights or error), which
        schedules it starts itself and why (``own``), and the ``command`` that gives it the rights."""
        limit = machines(request)
        # the spec is part of the answer: a changed job or machine must not wait for the cache
        key = f"overview:{store.head()}"
        if fresh:
            with lock:
                cache.pop(key, None)
        data = cached(key, lambda: overview(engine, lambda _: True))
        if limit is None:
            return {**data, "proxmox_jobs": jobs.view(token())}
        return {**data, "machines": [m for m in data["machines"] if m["name"] in limit], "storages": [],
                "connections": [], "proxmox_jobs": None}

    @app.post("/api/backups/proxmox-jobs")
    def post_proxmox_jobs(body: ProxmoxJobsIn, request: Request) -> dict:
        """Compare the backup jobs in Proxmox with the schedules here now, and write what differs. ``enabled`` switches
        them on or off for good (``proxmox_backup_jobs`` in proxer.yaml): off removes Proxer's jobs from Proxmox, and
        Proxer starts the backups itself. The answer is ``proxmox_jobs`` of GET /api/backups."""
        s = store.load_settings()
        if body.enabled is not None and body.enabled != s.proxmox_backup_jobs:
            s.proxmox_backup_jobs = body.enabled
            put_settings(s, request)
        jobs.sync()
        return jobs.view(token())

    @app.get("/api/backups/servers/{integration_id}")
    def get_server(integration_id: str, request: Request) -> dict:
        """The state of a backup server, read now: version, load, the datastore's space, the last garbage
        collection with what deduplication saves, and the last and next run of its own jobs; plus the last
        settings check (``report``). ``keep`` is how many backups stay, ``rules_job`` the job that says so (null: the
        connection does). ``command`` is what adds it to Proxmox."""
        integ = store.get_integration(integration_id)
        cfg = pbs_config(integ, store) if integ else None
        if integ is None or cfg is None:
            raise HTTPException(404, "no such backup connection")

        def read() -> dict:
            p = PbsRunner(engine, actor(request)).open(integration_id)
            try:
                st = p.status()
                gc = st.get("gc-status") or {}
                disk, data = gc.get("disk-bytes") or 0, gc.get("index-data-bytes") or 0
                return {"read": time.time(), "version": p.version(), "node": p.node(), "runs": p.runs(),
                        "datastore": {"name": cfg.datastore, "total": st.get("total"), "used": st.get("used"),
                                      "available": st.get("avail"), "stored": disk, "data": data,
                                      "dedup": round(data / disk, 2) if disk else None}}
            finally:
                p.close()

        try:
            live = cached(f"server:{integ.model_dump_json()}", read)
        except IntegrationError as e:
            raise error(e) from None
        rules = rules_job(store, integ.id)
        if rules and "keep" not in rules_of(rules, integ.id):
            rules = None  # it sets other rules only
        return {**live, "keep": cfg.keep.model_dump(), "rules_job": rules.id if rules else None,
                "report": store.integration_state(integ.id).get("pbs"),
                "command": host_command(integ, cfg, token(), store.load_settings().proxmox_pool)}

    # --- the guided setup --------------------------------------------------------------------------
    where = {"nas": "NAS", "machine": "Proxmox", "server": "Backup server", "proxmox": "Proxmox", "job": "Proxer",
             "backup": "Proxmox"}

    def step(sid: str, title: str, state: str, note: str = "", **action: Any) -> dict:
        return {"id": sid, "where": where[sid], "title": title, "state": state, "note": note, "action": action or None}

    def check_nas(cfg: PbsConfig) -> dict | None:
        for integ in store.list_integrations():
            if integ.type != "truenas":
                continue
            try:
                want = wanted(store, integ.id, NasConfig.model_validate(integ.config))
            except ValidationError:
                continue  # the connection's own page says what is wrong
            mine = [s for s in want.config.nfs if cfg.machine in s.machines]
            if not mine:
                continue
            path = mine[0].path
            job = want.jobs.get(("nfs", path))
            title = f"Dataset and NFS share on {integ.name or integ.id}"
            items = (store.integration_state(integ.id).get("nas") or {}).get("items") or []
            hit = next((i for i in items if i.get("kind") == "nfs" and i.get("key") == path), None)
            if hit and hit["status"] == "ok":
                return step("nas", title, "done", path)
            bad = hit and hit["status"] in ("conflict", "error")
            note = (hit or {}).get("note") or f"{path} is not shared yet"
            act = {"kind": "job", "job": job} if job else {"kind": "run", "action": "nas-apply", "target": integ.id}
            return step("nas", title, "error" if bad else "todo", note, **act)
        return None

    def check_machine(cfg: PbsConfig) -> dict | None:
        if not cfg.machine:
            return None
        title = f"Machine {cfg.machine}"
        vm = store.try_machine(cfg.machine)
        run = {"kind": "run", "action": "deploy", "target": cfg.machine}
        if vm is None:
            return step("machine", title, "error", "it is not in the workspace any more")
        if isinstance(vm, VM) and not vm.vmid:
            return step("machine", title, "todo", "not on Proxmox yet", **run)
        open_ = engine.open.report({cfg.machine})["machines"]
        if any(c.get("module") == MODULE and c.get("what") == "added" for m in open_ for c in m["changes"]):
            return step("machine", title, "todo", "it exists, but the backup server is not installed on it yet", **run)
        return step("machine", title, "done", engine.address(vm) or "")

    def check_server(integ: Integration, cfg: PbsConfig, who: str) -> dict:
        title = f"Backup server with the datastore {cfg.datastore}"
        run = {"kind": "run", "action": "pbs-apply", "target": integ.id}
        try:
            p = PbsRunner(engine, who).open(integ.id)
            try:
                message = p.test()
            finally:
                p.close()
        except IntegrationError as e:
            fresh = cfg.machine and not integ.tls.ca and e.kind in ("tls", "connect", "timeout")
            return step("server", title, "todo" if fresh else "error",
                        "not set up yet" if fresh else str(e), **run)
        report = store.integration_state(integ.id).get("pbs") or {}
        counts = report.get("counts") or {}
        if not report.get("ok") or counts.get("create") or counts.get("update"):
            return step("server", title, "todo", "retention and verification are not set yet", **run)
        return step("server", title, "done", message)

    def check_proxmox(integ: Integration, cfg: PbsConfig) -> dict:
        title = f"Storage {cfg.storage} in Proxmox"
        pool = store.load_settings().proxmox_pool
        act: dict[str, Any] = {"kind": "command", "command": host_command(integ, cfg, token(), pool),
                               "secret": cfg.storage_secret}
        if cfg.machine and not integ.tls.ca:
            return step("proxmox", title, "waiting", "first the backup server has to run: its certificate is part of "
                                                     "the command")
        try:
            c = engine.client()
            try:
                hit = next((s for s in backup_storages(c) if s["storage"] == cfg.storage), None)
                perms = c.get("/access/permissions") or {}
            finally:
                c.close()
        except ProxmoxError as e:
            return step("proxmox", title, "error", str(e))
        if hit is None:
            return step("proxmox", title, "todo", "run this once as root on the Proxmox host; it asks for the "
                                                  "password of the backup account", **act)
        if not any("VM.Backup" in (v or {}) for k, v in perms.items()
                   if k in ("/", "/vms", f"/pool/{pool}")):
            return step("proxmox", title, "error", f"the storage is there, but Proxer may not back up machines (role "
                                                   f"{ROLE}): run the first lines of the command again", **act)
        if not hit["enabled"] or not hit["active"]:
            return step("proxmox", title, "error", "Proxmox cannot use the backup server right now. If it was built "
                        "again, it has a new certificate: run the command once more, it only changes that"
                        if hit["enabled"] else "the storage is disabled in Proxmox", **act)
        return step("proxmox", title, "done", "reachable, and Proxer may write backups to it")

    def guide(integ: Integration, cfg: PbsConfig, who: str) -> dict:
        jobs = covering_jobs(store.list_jobdefs(), store.list_machines())
        ids = sorted({j["id"] for rows in jobs.values() for j in rows})
        backed = overview(engine, lambda _: True)
        have = [m["name"] for m in backed["machines"] if any(b["storage"] == cfg.storage for b in m["backups"])]
        steps = [s for s in (check_nas(cfg), check_machine(cfg)) if s]
        steps += [check_server(integ, cfg, who), check_proxmox(integ, cfg)]
        steps.append(step("job", "Backups on a schedule", "done", ", ".join(ids)) if ids else
                     step("job", "Backups on a schedule", "todo", "no enabled job backs up machines on a schedule",
                          kind="link", href="#/jobs"))
        ready = all(s["state"] == "done" for s in steps)
        steps.append(step("backup", "First backup", "done", f"{len(have)} machine(s) have one") if have else
                     step("backup", "First backup", "todo" if ready else "waiting", "" if ready else "after the steps "
                          "above", **({"kind": "run", "action": "vm-backup", "target": None} if ready else {})))
        return {"id": integ.id, "name": integ.name or integ.id, "steps": steps,
                "job": SETUP_JOB if store.get_jobdef(SETUP_JOB) else None,
                "done": all(s["state"] == "done" for s in steps)}

    @app.get("/api/backups/setup")
    def get_setup(request: Request, storage: str | None = None) -> dict:
        """The setup of each backup connection, step by step, checked now: ``state`` done, todo, waiting (for an earlier
        step) or error, ``where`` it happens, a note and what to do about it (``action``: a run or a job to start, a
        command for the Proxmox host, or a link). ``nas``: the NAS connections a new setup can use, with their pools.
        ``place``: where a new machine goes when the request does not say, and whether its image is built.
        ``storage_commands``: without a backup connection, for each storage of Proxmox that may hold backups what lets
        Proxer write them there (``vm-backup`` with the option ``storage``). Proxmox does not show Proxer a storage it
        has no right on: name it as ``storage`` to get its command."""
        if storage and not STORAGE_RE.fullmatch(storage):
            raise HTTPException(422, "storage: the ID of a storage in Proxmox")
        s, nas = store.load_settings(), []
        plain = {} if connections(store) else {
            x["storage"]: grant_command(x["storage"], token(), s.proxmox_pool)
            for x in cached(f"overview:{store.head()}", lambda: overview(engine, lambda _: True))["storages"]}
        if storage and not connections(store):
            plain[storage] = grant_command(storage, token(), s.proxmox_pool)
        for i in store.list_integrations():
            if i.enabled and i.type == "truenas":
                items = (store.integration_state(i.id).get("nas") or {}).get("items") or []
                names = [str(x.get("key")) for x in items if x.get("kind") == "dataset"]
                nas.append({"id": i.id, "name": i.name or i.id, "pools": sorted({n.split("/")[0] for n in names})})
        return {"setups": [guide(i, c, actor(request)) for i, c in connections(store)], "nas": nas,
                "storage_commands": plain,
                "place": {"node": s.default_node, "storage": s.default_storage, "bridge": s.default_bridge,
                          "image": IMAGE, "image_ready": has_image()}}

    @app.post("/api/backups/setup", status_code=201)
    def post_setup(body: SetupIn, request: Request) -> dict:
        """Write everything a backup server needs into the workspace: its two passwords (generated), the machine with
        the module proxmox-backup-server, the backup connection, the job ``backup-setup`` that builds it all (its steps
        hold the share on the NAS and the retention) and the job ``backup-machines`` with the schedule. Nothing is
        changed on Proxmox or the NAS until ``backup-setup`` runs (POST /api/job-defs/backup-setup/run)."""
        m = body.machine
        auditlog.note(m.name)
        share, source = None, body.nfs
        # look at everything first: a half-written setup helps nobody
        taken = [w for w, hit in ((f"a connection '{body.id}'", store.get_integration(body.id)),
                                  (f"a machine '{m.name}'", store.name_taken(m.name)),
                                  (f"a job '{SETUP_JOB}'", store.get_jobdef(SETUP_JOB)),
                                  (f"a job '{BACKUP_JOB}'", store.get_jobdef(BACKUP_JOB))) if hit]
        if taken:
            raise HTTPException(409, f"there is already {' and '.join(taken)}: remove or rename it first")
        if not NAME_RE.match(m.name):
            raise HTTPException(422, "machine.name: lowercase letters, digits and dashes")
        secrets = {"password": f"{body.id}/proxer", "storage_password": f"{body.id}/proxmox"}
        if body.nas:
            nas = store.get_integration(body.nas)
            if nas is None or nas.type != "truenas":
                raise HTTPException(422, f"nas: no TrueNAS connection '{body.nas}'")
            path = f"/mnt/{body.dataset}"
            # root on the backup server creates the datastore and hands it to PBS's own account
            share = NasShareOpts(path=path, comment="Proxmox Backup Server", quota_gib=body.quota_gib,
                                 nfs={"machines": [m.name], "access": "root"})
            source = f"{urlsplit(nas.endpoint).hostname}:{path}"
        try:
            address = str(ipaddress.IPv4Interface(m.address).ip)
            vm = VM.model_validate({
                "name": m.name, "description": "Proxmox Backup Server", "node": m.node, "image": IMAGE,
                "cores": m.cores, "memory_mb": m.memory_mb, "disks": [],
                "disk": {"size_gb": m.disk_gb, **({"storage": m.storage} if m.storage else {})},
                "networks": [{"mode": "static", "address": m.address, "gateway": m.gateway, "bridge": m.bridge,
                              "vlan": m.vlan}],
                "modules": [{"id": MODULE, "inputs": {
                    "datastore": "backup", "nfs": source, **{k: f"vault:{v}" for k, v in secrets.items()}}}]})
            conn = Integration.model_validate({
                "id": body.id, "name": "Backup server", "type": "pbs", "endpoint": f"https://{address}:8007",
                "credentials": {"secret": secrets["password"], "username": ADMIN_USER},
                "config": PbsConfig(datastore="backup", storage=body.id, machine=m.name,
                                    storage_secret=secrets["storage_password"]).model_dump(
                                        mode="json", exclude_defaults=True) | {"datastore": "backup",
                                                                               "storage": body.id}})
        except ValidationError as e:
            raise HTTPException(422, "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}"
                                               for x in e.errors())) from None
        except ValueError as e:
            raise HTTPException(422, f"machine.address: {e}") from None
        stages = [{"name": "Image", "steps": [{"name": f"Build {IMAGE}", "action": "image-build", "target": IMAGE}]}] \
            if not has_image() else []
        if share is not None:
            stages.append({"name": "NAS", "steps": [
                {"name": "Dataset and share", "action": "nas-share", "target": body.nas,
                 "options": share.model_dump(mode="json", exclude_defaults=True)}]})
        stages += [
            {"name": "Machine", "steps": [{"name": f"Create {m.name} and install", "action": "deploy",
                                           "hosts": {"names": [m.name]}}]},
            {"name": "Backup server", "steps": [{"name": "Retention and checks", "action": "pbs-apply",
                                                 "target": body.id, "options": {"keep": body.keep.model_dump()}}]}]
        setup = JobDef.model_validate({"id": SETUP_JOB, "name": "Set up the backup server", "stages": stages,
                                       "description": "Written by the backup setup. Can run again at any time."})
        nightly = JobDef.model_validate({
            "id": BACKUP_JOB, "name": "Back up all machines", "triggers": {"schedules": [body.schedule]},
            "stages": [{"name": "Backup", "steps": [{"name": "All machines", "action": "vm-backup",
                                                     "hosts": {"all": True}, "options": {"storage": body.id}}]}]})
        if clashes := [*share_clashes(store, setup), *rule_clashes(store, setup)]:
            raise HTTPException(409, "; ".join(clashes))
        if MODULE not in store.modules():
            install("module", MODULE, request)
        if store.get_image(IMAGE) is None:
            install("image", IMAGE, request)
        for name, what in ((secrets["password"], "Proxmox Backup Server: Proxer's account (proxer@pbs)"),
                           (secrets["storage_password"], "Proxmox Backup Server: the account Proxmox uses (pve@pbs)")):
            new_secret(request, name, what)
            auditlog.changed()
        create_vm(vm, request)
        put_integration(conn.id, conn, request)
        put_jobdef(setup.id, setup, request)
        put_jobdef(nightly.id, nightly, request)
        return {"id": conn.id, "machine": vm.name, "job": SETUP_JOB, "schedule_job": BACKUP_JOB}

    def has_image() -> bool:
        try:
            return bool(engine.image_versions().get(IMAGE))
        except ProxmoxError as e:
            log.debug("versions of %s unknown: %s", IMAGE, type(e).__name__)
            return False
