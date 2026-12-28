"""AdGuard Home: DNS rewrites (Filters > DNS rewrites).

API: the control API (openapi/openapi.yaml in AdguardTeam/AdGuardHome), HTTP Basic auth. Verified
against the spec and the handlers of v0.107.67 and v1.0.2:

    GET  /control/status                       -> {"version": "v0.107.67", ...}
    GET  /control/rewrite/list                 -> [{"domain", "answer"[, "enabled"]}]
    POST /control/rewrite/add     {"domain", "answer"}
    POST /control/rewrite/delete  {"domain", "answer"}
    PUT  /control/rewrite/update  {"target": {...}, "update": {...}}     (since v0.107.30)

A rewrite's answer is an IPv4 address (A), an IPv6 address (AAAA) or a host name (CNAME). There is
no TTL and no comment. ``add`` does not detect duplicates, so create() looks first. Wrong credentials
answer 401; after several failures AdGuard Home blocks the client address for a while and keeps
answering 401.
"""
from __future__ import annotations

import ipaddress

import httpx

from ..models import Integration
from . import IntegrationError, register
from .dns import DnsProvider, Record, in_zone
from .http import Http


def _rtype(answer: str) -> str | None:
    if answer in ("A", "AAAA"):  # "keep the upstream's records": not a record
        return None
    try:
        return "AAAA" if ipaddress.ip_address(answer).version == 6 else "A"
    except ValueError:
        return "CNAME"


@register
class AdGuardHome(DnsProvider):
    type = "adguard"
    label = "AdGuard Home"
    hub_modules = ("adguard-home",)
    products = ("AdGuard Home v0.107.30 or newer, including v1.x (DNS rewrites; checked against v0.107.67 and "
                "v1.0.2). Older 0.107 versions work too: an update is then remove + add.")
    credentials_help = "User name and password of an AdGuard Home user (the web interface login)."
    permissions = "Any AdGuard Home user may change rewrites; there are no finer rights."
    needs_username = True
    default_endpoint = "http://adguard.lab.example:3000"
    ttl_types = frozenset()

    def __init__(self, integration: Integration, secret: str | None, username: str | None,
                 transport: httpx.BaseTransport | None = None):
        super().__init__(integration, secret, username, transport)
        auth = httpx.BasicAuth(username or "", secret) if secret else None
        self.http = Http(integration, transport, auth=auth, redact=[secret], detail=lambda r: r.text)

    def close(self) -> None:
        self.http.close()

    def _call(self, method: str, path: str, what: str, **kw: object) -> httpx.Response:
        try:
            return self.http.request(method, "/control" + path, what=what, **kw)  # type: ignore[arg-type]
        except IntegrationError as e:
            if e.kind == "auth":
                raise IntegrationError("the credentials were refused (HTTP 401): check user name and password. "
                                       "After several failed logins AdGuard Home blocks this address for some "
                                       "minutes and refuses correct credentials too", kind="auth",
                                       status=401) from None
            raise

    def test(self) -> str:
        data = self.http.json(self._call("GET", "/status", "reading the status"))
        if not isinstance(data, dict) or "version" not in data:
            raise IntegrationError("the endpoint answers, but not like an AdGuard Home API")
        self._call("GET", "/rewrite/list", "reading the DNS rewrites")
        return f"AdGuard Home {data['version']} reachable"

    def list_records(self, zone: str) -> list[Record]:
        data = self.http.json(self._call("GET", "/rewrite/list", "reading the DNS rewrites"))
        if not isinstance(data, list):
            raise IntegrationError("the endpoint answers, but not like an AdGuard Home API")
        out = []
        for e in data:
            domain, answer = str(e.get("domain") or ""), str(e.get("answer") or "")
            rtype = _rtype(answer)
            if rtype and domain and in_zone(domain, zone):
                out.append(Record(domain, rtype, answer).normalized())
        return out

    @staticmethod
    def _entry(r: Record) -> dict[str, str]:
        return {"domain": r.name, "answer": r.value}

    def create(self, record: Record) -> None:
        if any(r == record for r in self.list_records(record.name)):
            return  # add would store the same rewrite twice
        self._call("POST", "/rewrite/add", "adding a DNS rewrite", json=self._entry(record))

    def delete(self, record: Record) -> None:
        self._call("POST", "/rewrite/delete", "removing a DNS rewrite", json=self._entry(record))

    def update(self, old: Record, new: Record) -> None:
        resp = self._call("PUT", "/rewrite/update", "changing a DNS rewrite", allow=(400, 404, 405),
                          json={"target": self._entry(old), "update": {**self._entry(new), "enabled": True}})
        if resp.status_code in (404, 405) or (resp.status_code == 400 and "not found" in resp.text.lower()):
            # before v0.107.30, or the old rewrite is gone meanwhile
            self.delete(old)
            self.create(new)
        elif resp.status_code == 400:
            raise IntegrationError(f"AdGuard Home refused the rewrite {new} (HTTP 400): "
                                   f"{self.http.clean(resp.text)}", status=400)
