"""Routes for the proxy hosts of a proxy connection (/api/integrations/{id}/proxy...): the last check
with the wanted hosts, what the pickers of the editor offer, the take-over of a conflicting host and the
import of the hosts the proxy holds already. Registered by main.py.

Check and apply are runs (job actions proxy-check and proxy-apply). What is wanted is in
steps ``proxy-host`` of job definitions, new ones go to the job ``proxy-hosts``; hosts from before there were such
steps are in the connection (PUT /api/integrations/{id}).
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from . import auditlog
from .engine.declared import home_job, save_all
from .engine.proxy import (
    HOSTS,
    HOSTS_JOB,
    ProxyImport,
    adopt,
    config_clashes,
    host_step,
    move_to_job,
    owned_hosts,
    wanted_hosts,
)
from .engine.service import Engine
from .integrations import IntegrationError, parse_config, provider_class
from .integrations.proxy import ProxyConfig, ProxyHostSpec, ProxyProvider
from .models import Integration, JobDef
from .store import Change, Store

log = logging.getLogger(__name__)


class ProxyAdoptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host_id: StrictInt  # the proxy's id of the host, as the check showed it
    domains: list[str] = Field(min_length=1, max_length=100)  # the domains the host has now


class ProxyImportPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host_ids: list[StrictInt] = Field(min_length=1, max_length=500)


class ProxyImportIn(ProxyImportPreviewIn):
    confirm: StrictBool = False


def proxy_config(integ: Integration) -> ProxyConfig | None:
    """The proxy config of a connection, or None when it is not a proxy connection (or does not parse)."""
    try:
        cfg = parse_config(provider_class(integ), integ.config)
    except IntegrationError:
        return None
    return cfg if isinstance(cfg, ProxyConfig) else None


def store_certificates(integ: Integration) -> list[str]:
    """The secret-store certificates a connection's proxy hosts refer to."""
    cfg = proxy_config(integ)
    return list(dict.fromkeys(h.store_certificate for h in cfg.proxy_hosts if h.store_certificate)) if cfg else []


def register(app: FastAPI, *, store: Store, engine: Engine, get_integration: Callable[[str], Integration],
             commit: Callable[[Request, str], AbstractContextManager[Change]], actor: Callable[[Request], str],
             error: Callable[[IntegrationError], HTTPException],
             check_rights: Callable[[Request, Integration, Integration | None], None],
             check_job_rights: Callable[[Request, JobDef, JobDef | None], None],
             put_jobdef: Callable[..., Any]) -> None:
    def _proxy(integration_id: str) -> tuple[Integration, ProxyConfig]:
        integ = get_integration(integration_id)
        cfg = proxy_config(integ)
        if cfg is None:
            raise HTTPException(422, f"connection '{integration_id}' is not a proxy connection")
        return integ, cfg

    @app.get("/api/integrations/{integration_id}/proxy")
    def get_proxy(integration_id: str) -> dict:
        """The proxy side of a connection, without asking the proxy: the last check or apply (``report``: items with
        status ok, create, update, conflict, error, delete, foreign; certificates), the wanted hosts with their
        targets resolved (``desired``; ``job``: the job whose step wants it) and what Proxer owns there (``owned``
        hosts, ``certificates`` it uploaded)."""
        integ, cfg = _proxy(integration_id)
        st = store.integration_state(integ.id)
        desired = [{**w.spec.model_dump(mode="json", exclude_none=True), "key": w.key, "address": w.forward_host,
                    "error": w.error, "app": w.app, "job": w.job}
                   for w in wanted_hosts(store, integ.id, cfg, engine.address)]
        return {"id": integ.id, "report": st.get("proxy"), "desired": desired,
                "owned": [{"id": i, "domains": sorted(d)} for i, d in sorted(owned_hosts(st).items())],
                "certificates": st.get("proxy_certs") or {}}

    @app.get("/api/integrations/{integration_id}/proxy/options")
    def proxy_options(integration_id: str, request: Request) -> dict:
        """What the host editor offers, read from the proxy now: its certificates (``npm:<id>`` references;
        ``secret`` is set on those Proxer uploaded from the secret store) and the names of its access
        lists."""
        from .integrations import open_provider

        _proxy(integration_id)
        try:
            provider = open_provider(store, store.vault, integration_id, actor(request))
            try:
                if not isinstance(provider, ProxyProvider):
                    raise HTTPException(422, f"connection '{integration_id}' is not a proxy connection")
                certs = provider.list_certificates()
                try:
                    lists = sorted(set(provider.list_access_lists().values()))
                except IntegrationError as e:
                    if e.kind != "permission":
                        raise
                    lists = []
            finally:
                provider.close()
        except IntegrationError as e:
            raise error(e) from None
        return {"certificates": [{"id": c.id, "name": c.name, "custom": c.custom, "domains": list(c.domains),
                                  "expires": c.expires, "secret": c.secret, "ref": f"npm:{c.id}"}
                                 for c in sorted(certs, key=lambda c: c.name.lower())],
                "access_lists": lists}

    @app.post("/api/integrations/{integration_id}/proxy/hosts")
    def add_proxy_host(integration_id: str, body: ProxyHostSpec, request: Request) -> dict:
        """Want one more proxy host (the options of a step ``proxy-host``): it becomes a step of the job
        ``proxy-hosts``, which is made when there is none. One commit; the proxy changes when the job runs."""
        integ, _ = _proxy(integration_id)
        auditlog.note(f"{integration_id}: {body.key}")
        with store.lock:
            jd = HOSTS.add(home_job(store, HOSTS), host_step(integ.id, body))
            put_jobdef(jd.id, jd, request)
        return get_proxy(integration_id)

    @app.post("/api/integrations/{integration_id}/proxy/to-job")
    def move_proxy_to_job(integration_id: str, request: Request) -> dict:
        """Move the proxy hosts that are in the connection into the job ``proxy-hosts``, one step per host. One
        commit; what is wanted stays the same, so nothing changes on the proxy."""
        auditlog.note(integration_id)
        with commit(request, f"proxer: proxy hosts of {integration_id} move into the job {HOSTS_JOB}"):
            integ, cfg = _proxy(integration_id)
            if clashes := config_clashes(store, integ.id, cfg):
                raise HTTPException(409, "; ".join(clashes) + ": remove one of them first")
            rest, jd, moved = move_to_job(cfg, home_job(store, HOSTS), integ.id)
            if not moved or jd is None:
                raise HTTPException(409, "there is nothing to move: no proxy host is in this connection")
            save_all(store, [jd], integ.model_copy(update={"config": rest.model_dump(
                mode="json", exclude_defaults=True)}), actor(request))
        return {**get_proxy(integration_id), "job": jd.id, "moved": moved}

    @app.post("/api/integrations/{integration_id}/proxy/adopt")
    def adopt_proxy_host(integration_id: str, body: ProxyAdoptIn, request: Request) -> dict:
        """Take over a proxy host Proxer does not own (a conflict): from now on Proxer may change it. The
        host is read again; when it no longer has exactly these ``domains`` the answer is 409. Nothing
        changes on the proxy until the next proxy-apply run. Returns the proxy side with the new check."""
        _proxy(integration_id)
        auditlog.note(f"{integration_id}: {', '.join(d.strip() for d in body.domains)}")
        try:
            adopt(store, engine.address, integration_id, body.host_id, body.domains, actor(request))
        except IntegrationError as e:
            raise error(e) from None
        return get_proxy(integration_id)

    @app.get("/api/integrations/{integration_id}/proxy/import")
    def proxy_import_candidates(integration_id: str, request: Request) -> dict:
        """Every proxy host on the proxy with what an import would do with it (``action``: add = new in the
        desired state, update = mapped again with changes, same, conflict), and ``not_imported``: the
        redirection hosts, 404 hosts and streams, which Proxer does not manage. Read-only."""
        _proxy(integration_id)
        try:
            return ProxyImport(store, engine.address, actor(request)).candidates(integration_id)
        except IntegrationError as e:
            raise error(e) from None

    @app.post("/api/integrations/{integration_id}/proxy/import/preview")
    def proxy_import_preview(integration_id: str, body: ProxyImportPreviewIn, request: Request) -> dict:
        """What an import of these hosts would write, per host: ``host`` (the options of a step ``proxy-host``),
        ``job`` (the job it goes to; null: an entry of the connection that is there already), ``current`` (the entry
        with the same domains that it replaces), ``unmapped`` (settings an entry cannot hold; they stay on the proxy
        as they are) and ``conflicts`` (why it cannot be imported). Read-only."""
        _proxy(integration_id)
        try:
            _, _, entries = ProxyImport(store, engine.address, actor(request)).preview(integration_id, body.host_ids)
        except IntegrationError as e:
            raise error(e) from None
        return {"hosts": entries}

    @app.post("/api/integrations/{integration_id}/proxy/import")
    def proxy_import(integration_id: str, body: ProxyImportIn, request: Request):
        """Write these hosts into the desired state (one commit) and record that Proxer owns them: new ones as steps
        of the job ``proxy-hosts``. Nothing changes on the proxy. An entry with the same domains is replaced where it
        stands, in a job or in the connection, so importing again adds no duplicates. All or nothing: with a conflict
        in any of them, nothing is written (409)."""
        if not body.confirm:
            raise HTTPException(400, "confirm: true is needed (review POST .../proxy/import/preview first)")
        was, _ = _proxy(integration_id)
        imp = ProxyImport(store, engine.address, actor(request))
        try:
            with commit(request, f"proxer: import proxy host(s) of connection {integration_id}") as change:
                integ, cfg, entries = imp.preview(integration_id, body.host_ids)
                bad = [e for e in entries if e["conflicts"]]
                if bad:
                    return JSONResponse({"detail": f"{len(bad)} proxy host(s) cannot be imported; nothing was "
                                                   "written", "hosts": entries}, status_code=409)
                if any(e["job"] == HOSTS_JOB for e in entries):
                    home_job(store, HOSTS)
                new, jobs = imp.merge(integ, cfg, entries)
                check_rights(request, new, was)  # a certificate reference is a use of that secret
                for jd in jobs:
                    check_job_rights(request, jd, store.get_jobdef(jd.id))
                change.message = f"proxer: import {len(entries)} proxy host(s) of connection {integration_id}"
                save_all(store, jobs, new if new != integ else None, actor(request))
                imp.own(integ.id, entries)
        except IntegrationError as e:
            raise error(e) from None
        names = ", ".join(e["key"] for e in entries)
        log.info("proxy import: %s wrote %d proxy host(s) of connection %s: %s", actor(request), len(entries),
                 integration_id, names)
        return {"imported": [e["key"] for e in entries], "hosts": entries}
