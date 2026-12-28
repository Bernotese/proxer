"""What depends on each connection (GET /api/integrations?uses=true): the DNS records, proxy hosts and NAS folders
Proxer wants there, the machines they lead to, and the jobs, apps and certificates that name it.

Worked out from the workspace, like whatruns.py: nothing is asked, so it also answers while the service is down.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .integrations import provider_types
from .models import INTEGRATION_ACTIONS, Settings
from .whatruns import KINDS, WhatRuns

if TYPE_CHECKING:
    from .store import Store

# the first part of an action's name -> the capability a connection needs for it (models.INTEGRATION_ACTIONS)
NEEDS = {"dns": "dns", "proxy": "proxy", "nas": "nas", "pbs": "backup"}


def _what(kind: str, e: dict[str, Any]) -> tuple:
    if kind == "dns":
        return e["name"], e["type"], e["value"]
    return tuple(e["domains"]) if kind == "proxy" else (e["path"].rstrip("/"),)


def _own_backup(settings: Settings, endpoint: str) -> bool:
    return bool(settings.own_backup.nfs) and settings.own_backup.nfs.split(":")[0] == urlsplit(endpoint).hostname


def uses(store: Store) -> dict[str, dict[str, Any]]:
    """Per connection: how many ``dns`` records, ``proxy`` hosts and ``nas`` folders are wanted there (none for one
    that is switched off), the ``machines`` they lead to, ``jobs``, ``apps`` and ``certificates`` (id and name each),
    and ``backups``: Proxer copies its own backups there."""
    connections = store.list_integrations()
    settings = store.load_settings()
    out: dict[str, dict[str, Any]] = {
        i.id: {**dict.fromkeys(KINDS, 0), "machines": [], "jobs": [], "apps": [], "certificates": [],
               "backups": _own_backup(settings, i.endpoint)} for i in connections}
    if not connections:
        return out
    there = WhatRuns(store)
    machines: dict[str, set[str]] = {i: set() for i in out}
    found: set[tuple] = set()  # a folder several machines mount stands under each of them and counts once
    for name, row in [*there.rows.items(), ("", there.elsewhere)]:
        for kind in KINDS:
            for e in row[kind]:
                found.add((e["connection"], kind, *_what(kind, e)))
                if name:
                    machines[e["connection"]].add(name)
    for conn, kind, *_ in found:
        out[conn][kind] += 1
    for conn, names in machines.items():
        out[conn]["machines"] = sorted(names)
    types = provider_types()
    able = {i.id: types[i.type].capabilities if i.enabled and i.type in types else frozenset() for i in connections}
    for jd in store.list_jobdefs():
        steps = [s for stage in jd.stages for s in stage.steps if s.action in INTEGRATION_ACTIONS]
        for conn in out:
            if any(s.target == conn or (not s.target and NEEDS[s.action.split("-")[0]] in able[conn]) for s in steps):
                out[conn]["jobs"].append({"id": jd.id, "name": jd.name or jd.id})
    for app in store.list_apps():
        for conn in {app.address.dns, app.address.proxy} & out.keys():
            out[conn]["apps"].append({"id": app.id, "name": there.app_name(app.id)})
    for cert in store.list_certificates():
        if cert.dns in out:
            out[cert.dns]["certificates"].append({"id": cert.id, "name": cert.domains[0]})
    return out
