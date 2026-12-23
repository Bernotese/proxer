"""Routes for the NAS side of a connection (/api/integrations/{id}/nas...): the last check with the wanted
datasets and shares, the live overview (pools, disks, alerts, utilisation) and the take-over of what is on
the NAS already. Also the NFS shares of every NAS for the machines that mount them (/api/nas-shares) and the
updates of the NAS itself (/api/nas-updates). Registered by main.py.

Check and apply are runs (job actions nas-check and nas-apply). What is wanted is in steps ``nas-share`` of job
definitions; new shares go to the job ``nas-shares``. Volumes, and everything from before there were such steps, are
in the connection (PUT /api/integrations/{id}).
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError, field_validator

from . import auditlog
from .engine.modules import NFS_IN_CONTAINER
from .engine.nas import (
    SHARES_JOB,
    Adopt,
    Look,
    NasRunner,
    Owned,
    ShareError,
    add_step,
    desired_nfs,
    job_shares,
    move_to_job,
    share_source,
    wanted,
    with_share,
)
from .engine.offers import may_mount, nas_shares
from .engine.service import Engine
from .integrations import IntegrationError, parse_config, provider_class
from .integrations.nas import PATH_RE, NasConfig, NasShareOpts
from .models import VM, Integration, JobDef
from .store import Change, Store

log = logging.getLogger(__name__)
OVERVIEW_TTL = 10.0  # seconds: several open pages ask the NAS once
SHARES_TTL = 30.0
UPDATE_TTL = 6 * 3600.0  # how old the answer about TrueNAS updates may get before the NAS is asked again
UPDATE_RETRY = 900.0  # the same after a failed question


class NasAdoptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["dataset", "nfs", "smb"]
    key: str = Field(min_length=1, max_length=1000)  # full name, path or share name, as the check showed it
    id: StrictInt | None = None  # shares: the NAS's id, as the check showed it


class NfsShareIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(max_length=1000, description="the share on the NAS, for example /mnt/tank/media")
    machines: list[str] = Field(min_length=1, max_length=50, description="machines that may mount it")

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if not PATH_RE.match(v) or any(p in (".", "..") or any(c.isspace() for c in p) for p in v.split("/")):
            raise ValueError("a path on the NAS like /mnt/tank/media, without spaces")
        return v


def register(app: FastAPI, *, store: Store, engine: Engine, get_integration: Callable[[str], Integration],
             commit: Callable[[Request, str], AbstractContextManager[Change]], actor: Callable[[Request], str],
             error: Callable[[IntegrationError], HTTPException], put_integration: Callable[..., Any],
             put_jobdef: Callable[..., Any]) -> None:
    looks: dict[str, tuple[float, str, Look]] = {}
    asking = threading.Lock()  # one question about updates at a time: the start page and Updates may ask together
    cache: dict[str, tuple[float, str, dict]] = {}
    cache_lock = threading.Lock()

    def _nas(integration_id: str) -> tuple[Integration, NasConfig]:
        integ = get_integration(integration_id)
        try:
            cfg = parse_config(provider_class(integ), integ.config)
        except IntegrationError as e:
            raise error(e) from None
        if not isinstance(cfg, NasConfig):
            raise HTTPException(422, f"connection '{integration_id}' is not a NAS connection")
        return integ, cfg

    @app.get("/api/integrations/{integration_id}/nas")
    def get_nas(integration_id: str) -> dict:
        """The NAS side of a connection, without asking the NAS: the last check or apply (``report``: items
        of kind dataset, nfs, smb and service with status ok, create, update, conflict, error, delete,
        foreign; ``job``: the job that wants it) and the wanted NFS shares with their machines resolved to
        addresses (``nfs``). ``steps``: the folders the ``nas-share`` steps of the jobs want, with their options."""
        integ, cfg = _nas(integration_id)
        want = wanted(store, integ.id, cfg)
        return {"id": integ.id, "report": store.integration_state(integ.id).get("nas"),
                "steps": [{"job": s.job, "step": s.step, "options": s.opts.model_dump(mode="json", exclude_none=True)}
                          for s in want.steps],
                "nfs": [{"path": w.spec.path, "hosts": w.hosts, "error": w.error}
                        for w in desired_nfs(want.config, store.list_machines(), engine.address)]}

    @app.get("/api/integrations/{integration_id}/nas/overview")
    def nas_overview(integration_id: str, request: Request) -> dict:
        """The state of the NAS, read now (at most ten seconds old): ``system``, ``pools``, ``disks`` with
        temperatures, ``alerts``, ``load`` (CPU, memory, disk throughput of the last minute) and ``update``.
        A part that could not be read is null and explained in ``notes``. Read-only."""
        integ, _ = _nas(integration_id)
        key = integ.model_dump_json()
        with cache_lock:
            hit = cache.get(integ.id)
        if hit and hit[1] == key and time.monotonic() - hit[0] < OVERVIEW_TTL:
            return hit[2]
        try:
            provider = NasRunner(store, engine.address, actor(request)).open(integ)
            try:
                out = {"read": time.time(), **provider.overview()}
            finally:
                provider.close()
        except IntegrationError as e:
            raise error(e) from None
        with cache_lock:
            cache[integ.id] = (time.monotonic(), key, out)
        _note_update(integ, out)
        return out

    # --- updates of the NAS itself ----------------------------------------------------------------
    def _note_update(integ: Integration, overview: dict) -> None:
        update = overview.get("update") or {"available": None, "url": None, "error": "not readable"}
        store.update_integration_state(integ.id, update={
            "endpoint": integ.endpoint, "checked": time.time(), "version": overview.get("version") or "", **update})

    @app.get("/api/nas-updates")
    def nas_updates(request: Request, fresh: bool = False) -> dict:
        """Whether there is an update for the NAS itself, per enabled NAS connection: ``version``, ``available``
        (null = none), ``url`` of the release notes, ``error``, ``checked``. The NAS is asked again when the
        answer is older than six hours, or with ``fresh``. It is installed in TrueNAS, never by Proxer."""
        runner, rows = NasRunner(store, engine.address, actor(request)), []
        with asking:
            for integ in runner.targets(None):
                have = store.integration_state(integ.id).get("update") or {}
                age = time.time() - (have.get("checked") or 0)
                if fresh or have.get("endpoint") != integ.endpoint or not \
                        0 <= age < (UPDATE_RETRY if have.get("error") else UPDATE_TTL):
                    try:
                        provider = runner.open(integ)
                        try:
                            _note_update(integ, provider.update_status())
                        finally:
                            provider.close()
                    except IntegrationError as e:
                        _note_update(integ, {"version": have.get("version"), "update": {
                            "available": None, "url": None, "error": str(e)}})
                    have = store.integration_state(integ.id)["update"]
                rows.append({"id": integ.id, "name": integ.name or integ.id,
                             **{k: have.get(k) for k in ("version", "available", "url", "error", "checked")}})
        return {"nas": rows}

    # --- NFS shares for the machines --------------------------------------------------------------
    def _look(integ: Integration, request: Request) -> Look:
        """The NAS's shares, at most half a minute old; a check or an apply since then makes it ask again."""
        key = f"{integ.model_dump_json()}{(store.integration_state(integ.id).get('nas') or {}).get('checked')}"
        with cache_lock:
            hit = looks.get(integ.id)
        if hit and hit[1] == key and time.monotonic() - hit[0] < SHARES_TTL:
            return hit[2]
        out = NasRunner(store, engine.address, actor(request)).look(integ)
        with cache_lock:
            looks[integ.id] = (time.monotonic(), key, out)
        return out

    @app.get("/api/nas-shares")
    def nas_shares_for(request: Request, machine: str | None = None) -> dict:
        """The NFS shares of every enabled NAS connection, for whoever wants to mount one. ``shares``: ``source``
        (server:/path, as the module nfs wants it), ``state`` (shared, planned = wanted but not on the NAS yet,
        disabled), ``readonly``, ``managed`` (a job or the connection wants it) and, with ``machine``, ``open``: yes,
        pending (after the next nas-apply), no, or unknown (it is not saved, or its address is not
        known). ``nas``: the connections with their pools; ``error`` when one did not answer, its shares are then
        those of the last check. ``problem``: why this machine cannot mount any of them.
        The share with the backups of Proxer itself is left out: it is for Proxer only."""
        own = store.load_settings().own_backup.nfs.rstrip("/")
        m = store.try_machine(machine) if machine else None
        address = engine.address(m) if m is not None else None
        nas, shares = [], []
        for integ in NasRunner(store, engine.address, actor(request)).targets(None):
            row: dict[str, Any] = {"id": integ.id, "name": integ.name or integ.id, "pools": [], "error": None}
            nas.append(row)
            try:
                cfg = parse_config(provider_class(integ), integ.config)
                assert isinstance(cfg, NasConfig)
                cfg = wanted(store, integ.id, cfg).config
            except IntegrationError as e:
                row["error"] = str(e)
                continue
            try:
                look = _look(integ, request)
                row["pools"] = look.pools
                there = [{"path": s.path, "clients": [*s.hosts, *s.networks], "readonly": s.readonly,
                          "enabled": s.enabled} for s in look.nfs]
            except IntegrationError as e:
                row["error"] = str(e)
                there = nas_shares({integ.id: store.integration_state(integ.id)})
            mine = {w.spec.path: w for w in desired_nfs(cfg, store.list_machines(), engine.address)}
            known = {s["path"].rstrip("/") for s in there}
            there += [{"path": p, "clients": None, "readonly": w.spec.readonly, "enabled": w.spec.enabled}
                      for p, w in mine.items() if p not in known]
            for s in there:
                path, w = s["path"].rstrip("/"), mine.get(s["path"].rstrip("/"))
                will = w is not None and w.spec.enabled and (w.spec.everyone or machine in w.spec.machines
                                          or may_mount(address, [*w.hosts, *w.spec.networks, "-"]))
                now = s["clients"] is not None and s["enabled"] and may_mount(address, s["clients"])
                source = share_source(integ, path)
                if source == own:
                    continue
                shares.append({
                    "connection": integ.id, "nas": row["name"], "path": path,
                    "source": source, "readonly": s["readonly"],
                    "state": "disabled" if not s["enabled"] else "planned" if s["clients"] is None else "shared",
                    "managed": w is not None, "comment": w.spec.comment if w else "",
                    "open": None if not machine else "yes" if now else "pending" if will
                    else "no" if address else "unknown"})
        problem = NFS_IN_CONTAINER if isinstance(m, VM) and m.made_unprivileged else None
        return {"nas": nas, "problem": problem, "shares": sorted(shares, key=lambda s: (s["nas"], s["path"]))}

    @app.post("/api/integrations/{integration_id}/nas/share")
    def share_with_machines(integration_id: str, body: NfsShareIn, request: Request) -> dict:
        """Let machines mount an NFS share: a share a job or the connection wants gets them added there, any other
        path becomes a new step of the job ``nas-shares`` (root of these machines stays root on it), with its
        dataset when there is none. One commit; the
        NAS changes with the next nas-apply run. 409: a share that is on the NAS already but not managed by Proxer
        (take it over first), the one with Proxer's own backups, no such pool, or a machine without a known address."""
        integ, _ = _nas(integration_id)
        auditlog.note(f"{integration_id}: {body.path}", f"for {', '.join(body.machines)}")
        if share_source(integ, body.path) == store.load_settings().own_backup.nfs:
            raise HTTPException(409, f"{body.path} holds the backups of Proxer itself and is for Proxer only")
        for name in body.machines:
            m = store.try_machine(name)
            if m is None:
                raise HTTPException(404, f"no machine '{name}' in the workspace: save it first")
            if not engine.address(m):
                raise HTTPException(409, f"{name} has no known address yet: give it a fixed one, or roll it out first")
        try:
            look = NasRunner(store, engine.address, actor(request)).look(integ)
            with store.lock:  # what was saved while the NAS answered stays
                integ, look.config = _nas(integration_id)
                look.jobs = NasRunner(store, engine.address, actor(request)).jobs_of(integ.id)
                _check_job()
                new = with_share(look, integ.id, body.path, machines=list(dict.fromkeys(body.machines)))
                if new.job is not None:
                    put_jobdef(new.job.id, new.job, request)
                else:
                    put_integration(integ.id, integ.model_copy(update={"config": new.config}), request)
        except IntegrationError as e:
            raise error(e) from None
        except ValidationError as e:
            raise HTTPException(422, "; ".join(x["msg"] for x in e.errors())) from None
        except ShareError as e:
            raise HTTPException(409, str(e)) from None
        return get_nas(integration_id)

    def _check_job() -> JobDef | None:
        """The job new shares go to. One that does not load must not be written over."""
        try:
            return store.get_jobdef(SHARES_JOB)
        except ValidationError:
            raise HTTPException(409, f"jobs/{SHARES_JOB}.yaml does not load: repair it first") from None

    @app.post("/api/integrations/{integration_id}/nas/folder")
    def add_folder(integration_id: str, body: NasShareOpts, request: Request) -> dict:
        """Want one more folder on the NAS (the options of a step ``nas-share``): it becomes a step of the job
        ``nas-shares``, which is made when there is none. One commit; the NAS changes when the job runs."""
        integ, _ = _nas(integration_id)
        auditlog.note(f"{integration_id}: {body.path}")
        with store.lock:
            jd = add_step(_check_job(), integ.id, body.model_dump(mode="json", exclude_defaults=True))
            put_jobdef(jd.id, jd, request)
        return get_nas(integration_id)

    @app.post("/api/integrations/{integration_id}/nas/to-job")
    def move_into_job(integration_id: str, request: Request) -> dict:
        """Move the datasets and shares that are in the connection into the job ``nas-shares``, one step per folder.
        One commit; what is wanted stays the same, so nothing changes on the NAS. Volumes stay in the connection."""
        auditlog.note(integration_id)
        with commit(request, f"proxer: datasets and shares of {integration_id} move into the job {SHARES_JOB}"):
            integ, cfg = _nas(integration_id)
            have = {k for s in job_shares(store, integ.id) for k in s.shares}
            twice = sorted(s.key for kind, specs in (("nfs", cfg.nfs), ("smb", cfg.smb)) for s in specs
                           if (kind, s.key) in have)
            if twice:
                raise HTTPException(409, f"{', '.join(twice)}: in a job and in the connection, remove one of "
                                         "them first")
            try:
                rest, jd, moved = move_to_job(cfg, _check_job(), integ.id)
            except ValidationError as e:
                raise HTTPException(422, "; ".join(x["msg"] for x in e.errors())) from None
            if not moved or jd is None:
                raise HTTPException(409, "there is nothing to move: no dataset or share is in this connection")
            # The marks and the job come first: when a write fails, the entries are still in the connection.
            # From now on a job wants them: they stay on the NAS when that job is deleted
            state = store.integration_state(integ.id).get("nas_owned")
            if isinstance(state, dict):
                owned = Owned.load(state={"nas_owned": state}, host=str(state.get("host") or ""))
                owned.note_shares({(k, s.key) for k, specs in (("nfs", cfg.nfs), ("smb", cfg.smb)) for s in specs})
                store.update_integration_state(integ.id, nas_owned=owned.to_json())
            was = store.get_jobdef(jd.id)
            store.save_jobdef(jd, actor=actor(request))
            try:
                store.save_integration(integ.model_copy(update={"config": rest.model_dump(
                    mode="json", exclude_defaults=True)}))
            except OSError:
                if was is not None:
                    store.save_jobdef(was, actor=actor(request))
                else:
                    store.delete_jobdef(jd.id, actor=actor(request))
                raise
        return {**get_nas(integration_id), "job": jd.id, "moved": moved}

    @app.post("/api/integrations/{integration_id}/nas/adopt")
    def adopt_nas_item(integration_id: str, body: NasAdoptIn, request: Request) -> dict:
        """Take over a dataset, volume or share that Proxer does not own. One that is wanted already (a
        conflict) becomes Proxer's: the next nas-apply changes it to the wanted settings. Any other is
        written into the job ``nas-shares`` as it is now, a volume into the connection (one commit). Nothing changes
        on the NAS here. 409 when it
        is not there any more, 422 when it has settings Proxer cannot manage. Returns the NAS side with the
        new check."""
        _nas(integration_id)
        auditlog.note(f"{integration_id}: {body.kind} {body.key}")
        try:
            with commit(request, f"proxer: manage {body.kind} {body.key} on connection {integration_id}"):
                item = Adopt(store, engine.address, integration_id, body.kind, body.key, body.id, actor(request))
                item.save()
            item.check()
        except IntegrationError as e:
            raise error(e) from None
        return get_nas(integration_id)
