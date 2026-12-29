"""The dashboard of the services (GET, PUT /api/dashboard): a tile with a link and a state for everything people open.

The tiles make themselves: Proxmox, the apps, the external services and the proxy hosts that belong to no app. How each
of them is comes from the map (labmap.py), so nothing is asked for it. ``dashboard.yaml`` (models.Dashboard) holds only
what somebody arranged: the title, the order, the groups, other names and links, hidden tiles, and tiles of one's own.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import yaml
from fastapi import FastAPI, HTTPException, Request

from .engine import proxy
from .integrations import IntegrationError, parse_config, provider_class
from .integrations.proxy import ProxyConfig
from .models import Dashboard, DashboardTile
from .store import Change

if TYPE_CHECKING:
    from .store import Store

log = logging.getLogger(__name__)

INFRASTRUCTURE, WEB, APPS, LINKS = "Infrastructure", "Web", "Apps", "Links"  # the groups of tiles nobody arranged
# Where the page for people is, when it is not the address Proxer talks to.
PAGES = {"cloudflare": "https://dash.cloudflare.com/"}
PATHS = {"pihole": "/admin/"}


def _page(kind: str, endpoint: str) -> str:
    """The web page of an external service; empty for a port without one."""
    if kind in PAGES:
        return PAGES[kind]
    return endpoint.rstrip("/") + PATHS[kind] if kind in PATHS else \
        endpoint if endpoint.lower().startswith(("http://", "https://")) else ""


def _proxy_hosts(store: Store, known: set[str]) -> list[dict[str, Any]]:
    """The proxy hosts that are switched on and lead to no app and no page with a tile already: ``known`` names."""
    out: dict[str, dict[str, Any]] = {}
    for integ in store.list_integrations():
        try:
            cfg = parse_config(provider_class(integ), integ.config) if integ.enabled else None
            wanted = proxy.wanted_hosts(store, integ.id, cfg, store.vm_address) if isinstance(cfg, ProxyConfig) else []
        except (IntegrationError, ValueError) as e:
            log.warning("dashboard: without the proxy hosts of %s: %s", integ.id, type(e).__name__)
            continue
        for w in wanted:
            names = [d for d in w.spec.domains if not d.startswith("*")]
            if not names or w.app or not w.spec.enabled or known & {d.lower() for d in names}:
                continue
            out.setdefault(names[0], {
                "id": f"host:{names[0]}", "kind": "host", "name": names[0].partition(".")[0].capitalize(),
                "url": f"{'https' if w.spec.certificate else 'http'}://{names[0]}", "group": WEB})
    return [out[k] for k in sorted(out)]


def found(store: Store, report: dict[str, Any], urls: dict[str, str], limited: bool) -> list[dict[str, Any]]:
    """The tiles Proxer makes, from the parts of the map one account may see. ``urls``: app id -> its address."""
    states, out = report["states"], []
    if not limited:
        up = report["proxmox"]
        out.append({"id": "proxmox", "kind": "proxmox", "name": "Proxmox VE", "group": INFRASTRUCTURE,
                    "url": store.load_settings().proxmox_endpoint,
                    "state": {"state": "ok", "text": "answers"} if up["ok"] else
                    {"state": "bad", "text": "does not answer"}})
    endpoints = {} if limited else {i.id: i for i in store.list_integrations()}
    for p in report["parts"]:
        kind, _, ident = p["id"].partition(":")
        if kind == "app":
            out.append({"id": p["id"], "kind": "app", "name": p["name"], "url": urls.get(ident, ""),
                        "group": str(p["category"] or APPS).capitalize(), "state": states[p["id"]],
                        "set": p["set"], "category": p["category"], "set_icon": p["icon"]})
        elif kind == "service" and ident in endpoints:
            integ = endpoints[ident]
            out.append({"id": p["id"], "kind": "service", "name": p["name"], "url": _page(integ.type, integ.endpoint),
                        "group": INFRASTRUCTURE, "state": states[p["id"]], "capabilities": p["capabilities"],
                        "off": not integ.enabled})
    if not limited:
        known = {(urlsplit(t["url"]).hostname or "").lower() for t in out if t["url"]}
        out += _proxy_hosts(store, known)
    return out


def _tile(base: dict[str, Any] | None, entry: DashboardTile | None) -> dict[str, Any]:
    """A tile as it is shown. ``own``: what Proxer says by itself, for the fields somebody can change."""
    if base is None:
        assert entry is not None
        base = {"id": entry.id, "kind": "link", "group": LINKS}
    own = {"name": base.get("name", ""), "url": base.get("url", ""), "description": "", "icon": "", "color": "",
           "group": base["group"]}
    # what has no page to open is not on the dashboard until somebody puts it there
    away = base["kind"] != "link" and (not own["url"] or bool(base.get("off")))
    out = {**own, "hidden": away}
    if entry:
        out |= {k: v for k in own if (v := getattr(entry, k))} | {"hidden": entry.hidden}
    return {"id": base["id"], "kind": base["kind"], **out, "own": own, "own_hidden": away, "state": base.get("state"),
            **{k: base[k] for k in ("set", "category", "set_icon", "capabilities") if k in base}}


def arrange(conf: Dashboard, tiles: list[dict[str, Any]], limited: bool) -> dict[str, Any]:
    """The tiles in the order and the groups of ``conf``. A limited account gets nothing but what is in ``tiles``: a
    link of somebody else can name what it may not know."""
    by_id = {t["id"]: t for t in tiles}
    listed = [t for t in conf.tiles if t.id in by_id or (t.id.startswith("link:") and not limited)]
    there = {t.id for t in listed}
    out = [_tile(by_id.get(t.id), t) for t in listed]
    out += [_tile(t, None) for t in tiles if t["id"] not in there]
    used = list(dict.fromkeys(t["group"] for t in out))
    groups = [g for g in conf.groups if g in used or not limited]
    # groups nobody ordered: by name, with the one of the infrastructure at the end
    rest = sorted((g for g in used if g not in groups), key=lambda g: (g == INFRASTRUCTURE, g.lower()))
    return {"title": conf.title, "groups": groups + rest, "tiles": out}


def register(app: FastAPI, *, store: Store, look: Callable[[Request], tuple[dict[str, Any], dict[str, str]]],
             limited: Callable[[Request], bool],
             commit: Callable[[Request, str], AbstractContextManager[Change]]) -> Callable[[Request], dict[str, Any]]:
    """``look``: the map for this request, and the address of every app in it. Returns the answer of GET, for the
    lasting link (kiosk.py)."""

    @app.get("/api/dashboard")
    def get_dashboard(request: Request) -> dict[str, Any]:
        """The dashboard of the services: ``title``, ``groups`` in their order and ``tiles`` in theirs. A tile has
        ``id``, ``kind`` (app, service, host = a proxy host, proxmox, link = one of your own), ``name``, ``url``,
        ``description``, ``icon``, ``color``, ``group``, ``hidden``, ``own`` (the same fields without what
        dashboard.yaml changes), ``own_hidden`` (no page or switched off: not shown unless it is listed)
        and ``state`` ({state: ok, busy, warn, bad, off or none, text, and what is known: since,
        checked, ms, detail}; null = Proxer does not watch it). It starts no check. ``config``: dashboard.yaml as it is
        saved, ``error``: why it does not load; then the tiles are the ones nobody arranged. Limited accounts get the
        apps on their machines and no ``config``."""
        few, conf, error = limited(request), Dashboard(), None
        try:
            conf = store.load_dashboard()
        except (yaml.YAMLError, TypeError, ValueError, OSError) as e:
            log.warning("dashboard.yaml does not load: %s", type(e).__name__)
            error = "dashboard.yaml does not load" if few else f"dashboard.yaml does not load: {str(e)[:500]}"
        report, urls = look(request)
        return {"checked": report["checked"], "error": error,
                **arrange(conf, found(store, report, urls, few), few),
                "config": None if few or error else conf.model_dump(mode="json")}

    @app.put("/api/dashboard")
    def put_dashboard(body: Dashboard, request: Request) -> dict[str, Any]:
        """Replace dashboard.yaml: ``title``, ``groups`` (their order) and ``tiles`` (their order, and per tile only
        what differs; ``link:<id>`` = a tile of your own with name and url). A tile Proxer makes cannot be deleted, only
        hidden. One commit; it changes no app, connection or machine."""
        with commit(request, "proxer: update dashboard"):
            try:
                store.save_dashboard(body)
            except OSError as e:
                raise HTTPException(500, f"dashboard.yaml could not be written: {e.strerror}") from None
        return get_dashboard(request)

    return get_dashboard
