"""deployz: the apps it deploys from Git, with their state and version. Read only, from deployz 0.2.0.

    GET /api/v1/status/system    version, health {status: ok | degraded, message}
    GET /api/v1/status/apps      {"apps": [...]}, one entry per app and environment (prod, dev)

Both take a token with the role "status", which opens nothing else. Errors are ``{"error": {"code", "message"}}``; an
answer in another form comes from the reverse proxy in front of deployz. Within v1, fields are only added.
"""
from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any, ClassVar

import httpx

from ..models import Integration
from . import IntegrationError, register
from .apps import MAX_APPS, STATUSES, AppsProvider, web_url
from .http import Http

log = logging.getLogger(__name__)
_ID = re.compile(r"^[A-Za-z0-9._:-]{1,120}\Z")


def _text(value: Any, most: int = 200) -> str:
    return " ".join(value.split())[:most] if isinstance(value, str) else ""


def _time(value: Any) -> float | None:
    try:
        at = datetime.fromisoformat(value) if isinstance(value, str) else None
        return (at if at.tzinfo else at.replace(tzinfo=UTC)).timestamp() if at else None
    except (ValueError, OverflowError):
        return None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _detail(resp: httpx.Response) -> str:
    return _text(_dict(_dict(resp.json()).get("error")).get("message"))


def _app(a: dict[str, Any]) -> dict[str, Any]:
    status, last, update = a.get("status"), _dict(a.get("last_deployment")), _dict(a.get("update"))
    return {"id": a["id"], "name": _text(a.get("name"), 80) or a["id"], "group": _text(a.get("group"), 40),
            "description": _text(a.get("description")), "icon": _text(a.get("icon"), 60),
            "url": web_url(a.get("url")), "manage_url": web_url(a.get("manage_url")),
            "status": status if status in STATUSES else "unknown",
            "message": _text(_dict(a.get("health")).get("message"), 500), "version": _text(a.get("version"), 100),
            "update": (_text(update.get("version"), 100) or True) if update.get("available") is True else None,
            "deployment": {"status": _text(last.get("status"), 20), "version": _text(last.get("version"), 100),
                           "started": _time(last.get("started_at")), "finished": _time(last.get("finished_at"))}
            if last else None,
            "host": _text(a.get("host"), 100)}


@register
class Deployz(AppsProvider):
    type = "deployz"
    label = "deployz"
    token = True
    products = ("deployz 0.2.0 or newer. Its apps appear on the dashboard with their state and version. Proxer only "
                "reads and changes nothing there.")
    credentials_help = "A token of deployz with the role status (its dashboard > System). It starts with dz_."
    permissions = "The role status, for all apps. With a token for one app, Proxer sees only that one."
    default_endpoint = "https://deployz.lab.example"
    https_only = True
    hub_modules: ClassVar[tuple[str, ...]] = ("deployz",)

    def __init__(self, integration: Integration, secret: str | None, username: str | None,
                 transport: httpx.BaseTransport | None = None):
        super().__init__(integration, secret, username, transport)
        if not secret:
            raise IntegrationError("the connection has no secret: deployz needs a token with the role status",
                                   kind="config")
        self.http = Http(integration, transport, headers={"Authorization": f"Bearer {secret}"}, redact=[secret],
                         detail=_detail)

    def close(self) -> None:
        self.http.close()

    def _get(self, path: str, what: str) -> dict[str, Any]:
        http = self.http
        resp = http.request("GET", f"/api/v1/status/{path}", what=what, allow=(403, 404, 502, 503, 504))
        if not resp.is_success:
            try:
                own = "error" in _dict(resp.json())
            except ValueError:
                own = False
            if own:
                raise http.error(resp, what)
            # not deployz itself
            code = resp.status_code
            if code == 403:
                raise IntegrationError("the reverse proxy in front of deployz lets Proxer not through (HTTP 403): "
                                       "allow the network of Proxer in the setup of deployz", kind="permission",
                                       status=code)
            raise IntegrationError(f"no status API at {http.origin} (HTTP {code}): does deployz run there, and is it "
                                   "0.2.0 or newer?", kind="not_found" if code == 404 else "http", status=code)
        data = http.json(resp, what)
        if not isinstance(data, dict):
            raise IntegrationError(f"{http.origin} answered {what} in a form Proxer does not know")
        return data

    def look(self) -> dict[str, Any]:
        system, apps = self._get("system", "reading the state"), self._get("apps", "reading the apps").get("apps")
        if not _text(system.get("version")) or not isinstance(apps, list):
            raise IntegrationError(f"{self.http.origin} answers, but not like deployz: is the address right?")
        health = _dict(system.get("health"))
        items: dict[str, dict[str, Any]] = {}
        for a in apps[:MAX_APPS]:
            if isinstance(a, dict) and isinstance(a.get("id"), str) and _ID.match(a["id"]):
                items.setdefault(a["id"], _app(a))
            else:
                log.warning("deployz %s: an app without a usable id is left out", self.integration.id)
        return {"version": _text(system["version"], 40), "items": list(items.values()),
                "message": None if health.get("status") == "ok" else
                _text(health.get("message"), 500) or "deployz says that something is wrong with it"}
