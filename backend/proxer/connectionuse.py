"""What depends on each connection (GET /api/integrations?uses=true): the DNS records, proxy hosts and NAS folders
Proxer wants there, the machines they lead to, and the jobs, apps and certificates that name it.

Worked out from the workspace, like whatruns.py: nothing is asked, so it also answers while the service is down.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from . import nfs3
from .energy_api import load as load_energy
from .integrations import provider_types
from .models import INTEGRATION_ACTIONS, Settings
from .whatruns import KINDS, WhatRuns

if TYPE_CHECKING:
    from .store import Store

log = logging.getLogger(__name__)

# the first part of an action's name -> the capability a connection needs for it (models.INTEGRATION_ACTIONS)
NEEDS = {"dns": "dns", "proxy": "proxy", "nas": "nas", "pbs": "backup"}


def _what(kind: str, e: dict[str, Any]) -> tuple:
    if kind == "dns":
        return e["name"], e["type"], e["value"]
    return tuple(e["domains"]) if kind == "proxy" else (e["path"].rstrip("/"),)


def _own_backup(settings: Settings, endpoint: str) -> bool:
    """Whether Proxer copies its own backups to this NAS. The share need not be one that Proxer manages there."""
    if not settings.own_backup.nfs:
        return False
    try:
        return nfs3.split(settings.own_backup.nfs)[0].lower() == urlsplit(endpoint).hostname
    except ValueError:
        return False


def uses(store: Store) -> dict[str, dict[str, Any]]:
    """Per connection: how many ``dns`` records, ``proxy`` hosts and ``nas`` folders are wanted there (none for one
    that is switched off), the ``machines`` they lead to, ``jobs``, ``apps`` and ``certificates`` (id and name each),
    ``meters``: how many plugs on the page Energy it reads,
    ``backups``: Proxer copies its own backups there, and ``unread``: why the numbers are not known (its settings do
    not load), else None."""
    connections = store.list_integrations()
    settings = store.load_settings()
    types = provider_types()
    can = {i.id: types[i.type].capabilities if i.type in types else frozenset() for i in connections}
    out: dict[str, dict[str, Any]] = {
        i.id: {**dict.fromkeys(KINDS, 0), "machines": [], "jobs": [], "apps": [], "certificates": [], "meters": 0,
               "backups": "nas" in can[i.id] and _own_backup(settings, i.endpoint), "unread": None}
        for i in connections}
    if not connections:
        return out
    there = WhatRuns(store, connections)
    for u in there.unread:
        if u["id"] in out:
            out[u["id"]]["unread"] = u["error"]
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
    able = {i.id: can[i.id] if i.enabled else frozenset() for i in connections}
    for jd in store.list_jobdefs():
        steps = [s for stage in jd.stages for s in stage.steps if s.action in INTEGRATION_ACTIONS]
        for conn in out:
            if any(s.target == conn or (not s.target and NEEDS[s.action.split("-")[0]] in able[conn]) for s in steps):
                out[conn]["jobs"].append({"id": jd.id, "name": jd.name or jd.id})
    for app in store.list_apps():
        for conn in {app.address.dns, app.address.proxy} & out.keys():
            out[conn]["apps"].append({"id": app.id, "name": there.app_name(app.id)})
    for meter in load_energy(store)[0].meters:
        if meter.connection in out:
            out[meter.connection]["meters"] += 1
    for cert in store.list_certificates():
        if cert.dns in out:
            out[cert.dns]["certificates"].append({"id": cert.id, "name": cert.domains[0]})
    return out


def uses_or_none(store: Store) -> dict[str, dict[str, Any]]:
    """The same for the list of the connections, whose states must be there even when this cannot be worked out."""
    try:
        return uses(store)
    except Exception as e:
        log.warning("what depends on the connections could not be worked out: %s", type(e).__name__, exc_info=True)
        return {}
