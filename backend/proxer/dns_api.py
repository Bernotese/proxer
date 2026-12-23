"""Routes for the DNS records of a connection (/api/integrations/{id}/dns...): new records, which become steps of the
job ``dns-records``, moving what is written in a connection into that job, and the take-over of a conflicting record.
Registered by main.py.

Check and apply are runs (job actions dns-check and dns-apply). What is wanted is in steps ``dns-record`` and
``dns-machines`` of job definitions; records from before there were such steps are in the connection
(PUT /api/integrations/{id}).
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from . import auditlog
from .engine import dns
from .engine.declared import home_job, save_all
from .engine.service import Engine
from .integrations import IntegrationError, parse_config, provider_class
from .integrations.dns import DnsConfig, DnsMachinesOpts, DnsRecordOpts
from .models import HostScope, Integration, PipelineStep
from .store import Change, Store


class DnsAdoptIn(BaseModel):
    name: str
    type: str = "A"
    expected: str  # the value the record has now, as the check showed it


class DnsMachinesIn(DnsMachinesOpts):
    hosts: HostScope = Field(default_factory=lambda: HostScope(all=True))


def register(app: FastAPI, *, store: Store, engine: Engine, get_integration: Callable[[str], Integration],
             show: Callable[[str], dict], commit: Callable[[Request, str], AbstractContextManager[Change]],
             actor: Callable[[Request], str], error: Callable[[IntegrationError], HTTPException],
             put_jobdef: Callable[..., Any]) -> None:
    def _dns(integration_id: str) -> tuple[Integration, DnsConfig]:
        integ = get_integration(integration_id)
        try:
            cfg = parse_config(provider_class(integ), integ.config)
        except IntegrationError as e:
            raise error(e) from None
        if not isinstance(cfg, DnsConfig):
            raise HTTPException(422, f"connection '{integration_id}' is not a DNS connection")
        return integ, cfg

    def _add(step: PipelineStep, request: Request) -> None:
        with store.lock:
            jd = dns.RECORDS.add(home_job(store, dns.RECORDS), step)
            put_jobdef(jd.id, jd, request)

    @app.post("/api/integrations/{integration_id}/dns/records")
    def add_dns_record(integration_id: str, body: DnsRecordOpts, request: Request) -> dict:
        """Want one more record (the options of a step ``dns-record``): it becomes a step of the job ``dns-records``,
        which is made when there is none. One commit; the DNS server changes when the job runs."""
        integ, _ = _dns(integration_id)
        auditlog.note(f"{integration_id}: {body.name}")
        _add(dns.record_step(integ.id, body), request)
        return show(integration_id)

    @app.post("/api/integrations/{integration_id}/dns/machines")
    def add_dns_machines(integration_id: str, body: DnsMachinesIn, request: Request) -> dict:
        """Want a record for every machine in ``hosts``: a step ``dns-machines`` of the job ``dns-records``. One
        commit; the DNS server changes when the job runs."""
        integ, _ = _dns(integration_id)
        auditlog.note(f"{integration_id}: machines")
        _add(dns.machines_step(integ.id, body.hosts, DnsMachinesOpts(pattern=body.pattern, ttl=body.ttl)), request)
        return show(integration_id)

    @app.post("/api/integrations/{integration_id}/dns/to-job")
    def move_dns_to_job(integration_id: str, request: Request) -> dict:
        """Move the records and the rule for machines that are in the connection into the job ``dns-records``. One
        commit; what is wanted stays the same, so nothing changes on the DNS server."""
        auditlog.note(integration_id)
        with commit(request, f"proxer: DNS records of {integration_id} move into the job {dns.RECORDS_JOB}"):
            integ, cfg = _dns(integration_id)
            if clashes := dns.config_clashes(store, integ.id, cfg):
                raise HTTPException(409, "; ".join(clashes) + ": remove one of them first")
            rest, jd, moved = dns.move_to_job(cfg, home_job(store, dns.RECORDS), integ.id)
            if not moved or jd is None:
                raise HTTPException(409, "there is nothing to move: no record is in this connection")
            save_all(store, [jd], integ.model_copy(update={"config": rest.model_dump(
                mode="json", exclude_defaults=True)}), actor(request))
        return {**show(integration_id), "job": jd.id, "moved": moved}

    @app.post("/api/integrations/{integration_id}/dns/adopt")
    def adopt_dns_record(integration_id: str, body: DnsAdoptIn, request: Request) -> dict:
        """Take over a record Proxer does not own (a conflict): from now on Proxer may change it. The record
        is read again; when it no longer has the ``expected`` value the answer is 409. Nothing changes on the
        DNS server until the next dns-apply run. Returns the connection with the new check."""
        get_integration(integration_id)
        auditlog.note(f"{integration_id}: {body.name} {body.type}")
        try:
            dns.adopt(store, engine.address, integration_id, body.name, body.type, body.expected, actor(request))
        except IntegrationError as e:
            raise error(e) from None
        return show(integration_id)
