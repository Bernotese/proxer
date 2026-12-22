"""Routes for the NAS side of a connection (/api/integrations/{id}/nas...): the last check with the wanted
datasets and shares, the live overview (pools, disks, alerts, utilisation) and the take-over of what is on
the NAS already. Registered by main.py.

Check and apply are runs (job actions nas-check and nas-apply); the desired state is changed with
PUT /api/integrations/{id} like any other connection config.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from . import auditlog
from .engine.nas import Adopt, NasRunner, desired_nfs
from .engine.service import Engine
from .integrations import IntegrationError, parse_config, provider_class
from .integrations.nas import NasConfig
from .models import Integration
from .store import Change, Store

log = logging.getLogger(__name__)
OVERVIEW_TTL = 10.0  # seconds: several open pages ask the NAS once


class NasAdoptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["dataset", "nfs", "smb"]
    key: str = Field(min_length=1, max_length=1000)  # full name, path or share name, as the check showed it
    id: StrictInt | None = None  # shares: the NAS's id, as the check showed it


def register(app: FastAPI, *, store: Store, engine: Engine, get_integration: Callable[[str], Integration],
             commit: Callable[[Request, str], AbstractContextManager[Change]], actor: Callable[[Request], str],
             error: Callable[[IntegrationError], HTTPException]) -> None:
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
        foreign) and the wanted NFS shares with their machines resolved to addresses (``nfs``)."""
        integ, cfg = _nas(integration_id)
        return {"id": integ.id, "report": store.integration_state(integ.id).get("nas"),
                "nfs": [{"path": w.spec.path, "hosts": w.hosts, "error": w.error}
                        for w in desired_nfs(cfg, store.list_machines(), engine.address)]}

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
        return out

    @app.post("/api/integrations/{integration_id}/nas/adopt")
    def adopt_nas_item(integration_id: str, body: NasAdoptIn, request: Request) -> dict:
        """Take over a dataset, volume or share that Proxer does not own. One that is wanted already (a
        conflict) becomes Proxer's: the next nas-apply changes it to the wanted settings. Any other is
        written into the connection as it is now (one commit). Nothing changes on the NAS here. 409 when it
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
