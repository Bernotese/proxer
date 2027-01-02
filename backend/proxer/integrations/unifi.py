"""UniFi Network: local DNS records on UniFi gateways (Settings > Policy Engine > DNS).

Two APIs exist, both on the console (UniFi OS) under /proxy/network and both with an API key in the
header ``X-API-KEY`` (Settings > Control Plane > Integrations; Network 9.0.114 or newer):

official, Network 10.1 or newer (OpenAPI spec at developer.ui.com, "DNS Policies"):
    GET    /proxy/network/integration/v1/info                         -> {"applicationVersion": "10.1.84"}
    GET    /proxy/network/integration/v1/sites                        -> data[] {id, internalReference, name}
    GET    /proxy/network/integration/v1/sites/<uuid>/dns/policies    -> {offset, limit, count, totalCount, data[]}
    POST   .../dns/policies   {"type": "A_RECORD", "enabled": true, "domain", "ipv4Address", "ttlSeconds"}
    PUT    .../dns/policies/<id>      DELETE .../dns/policies/<id>

legacy, Network 9.0 to 10.0 (not documented by Ubiquiti; what external-dns and Terraform providers use):
    GET/POST   /proxy/network/v2/api/site/<site>/static-dns           -> bare array of
               {"_id", "key", "record_type", "value", "ttl", "enabled"}
    PUT/DELETE /proxy/network/v2/api/site/<site>/static-dns/<_id>

``api: auto`` asks for the version and takes the official API from 10.1 on. Neither API has a comment
field, so ownership lives in Proxer's own record only. A TTL of 0 is "automatic".
"""
from __future__ import annotations

import re
from typing import Any, Literal

import httpx
from pydantic import Field

from ..models import Integration
from . import IntegrationError, register
from .dns import DnsConfig, DnsProvider, Record, in_zone
from .http import Http

V1 = "/proxy/network/integration/v1"
V2 = "/proxy/network/v2/api/site"
OFFICIAL_FROM = (10, 1)
PAGE = 200
V1_TYPES = {"A": ("A_RECORD", "ipv4Address"), "AAAA": ("AAAA_RECORD", "ipv6Address"),
            "CNAME": ("CNAME_RECORD", "targetDomain")}
V1_BACK = {v[0]: (k, v[1]) for k, v in V1_TYPES.items()}


class UnifiConfig(DnsConfig):
    site: str = Field("default", pattern=r"^[A-Za-z0-9_-]{1,64}$",
                      description="The site's short name (the part of the URL after /site/); 'default' for most.")
    api: Literal["auto", "official", "legacy"] = Field(
        "auto", description="auto: the official DNS policy API from Network 10.1 on, else the older static-dns API.")


def _detail(resp: httpx.Response) -> str:
    data = resp.json()
    return str(data.get("message") or data.get("code") or "") if isinstance(data, dict) else ""


@register
class UniFi(DnsProvider):
    type = "unifi"
    label = "UniFi Network"
    token = True
    products = ("UniFi OS consoles and gateways (UDM, UCG, UXG with a console) with UniFi Network 9.0.114 or newer "
                "(API keys). Network 10.1 or newer: the official Integration API (DNS policies); 9.0 to 10.0: the "
                "undocumented static-dns API. A self-hosted Network Server without UniFi OS is not supported.")
    credentials_help = ("An API key created on the console itself (Settings > Control Plane > Integrations > Create "
                        "API Key). No user name. A key from unifi.ui.com (Site Manager) does not work.")
    permissions = "The key acts as the admin who created it: that admin needs at least Site Admin on the site."
    default_endpoint = "https://192.168.1.1"
    Config = UnifiConfig

    def __init__(self, integration: Integration, secret: str | None, username: str | None,
                 transport: httpx.BaseTransport | None = None):
        super().__init__(integration, secret, username, transport)
        headers = {"X-API-KEY": secret, "Accept": "application/json"} if secret else {}
        self.http = Http(integration, transport, headers=headers, redact=[secret], detail=_detail)
        self._version: str | None = None
        self._official: bool | None = {"official": True, "legacy": False}.get(self.config.api)
        self._site_id: str | None = None

    def close(self) -> None:
        self.http.close()

    def _call(self, method: str, path: str, what: str, allow: tuple[int, ...] = (), **kw: Any) -> Any:
        if not self.secret:
            raise IntegrationError("no API key: pick the secret that holds it", kind="config")
        resp = self.http.request(method, path, what=what, allow=allow, **kw)
        if resp.status_code in allow or not resp.content:
            return None
        return self.http.json(resp, what)

    # --- which API -------------------------------------------------------------------------------
    def version(self) -> str:
        if self._version is None:
            data = self._call("GET", f"{V1}/info", "reading the Network version")
            v = data.get("applicationVersion") if isinstance(data, dict) else None
            if not v:
                raise IntegrationError("the endpoint answers, but not like a UniFi console (Network 9.0 or newer)")
            self._version = str(v)
        return self._version

    def official(self) -> bool:
        if self._official is None:
            m = re.match(r"(\d+)\.(\d+)", self.version())
            self._official = bool(m) and (int(m.group(1)), int(m.group(2))) >= OFFICIAL_FROM  # type: ignore[union-attr]
        return self._official

    def site_id(self) -> str:
        if self._site_id is None:
            want = self.config.site
            data = self._call("GET", f"{V1}/sites", "reading the sites", params={"limit": PAGE})
            sites = list((data or {}).get("data") or [])
            hit = next((s for s in sites if s.get("internalReference") == want), None) or \
                next((s for s in sites if str(s.get("name") or "").lower() == want.lower()), None)
            if not hit:
                raise IntegrationError(f"no site '{want}' on this console (known: "
                                       f"{', '.join(str(s.get('internalReference')) for s in sites) or 'none'})",
                                       kind="not_found")
            self._site_id = str(hit["id"])
        return self._site_id

    def _base(self) -> str:
        if self.official():
            return f"{V1}/sites/{self.site_id()}/dns/policies"
        return f"{V2}/{self.config.site}/static-dns"

    def test(self) -> str:
        v = self.version()
        self._rows()
        return f"UniFi Network {v} reachable ({'DNS policy API' if self.official() else 'static-dns API'})"

    # --- records ---------------------------------------------------------------------------------
    def _rows(self) -> list[dict]:
        what = "reading the DNS records"
        if not self.official():
            data = self._call("GET", self._base(), what)
            if not isinstance(data, list):
                raise IntegrationError("the console did not answer with the list of DNS records")
            return data
        out: list[dict] = []
        while True:
            data = self._call("GET", self._base(), what, params={"offset": len(out), "limit": PAGE}) or {}
            page = list(data.get("data") or [])
            out += page
            if not page or len(out) >= int(data.get("totalCount") or 0):
                return out

    def list_records(self, zone: str) -> list[Record]:
        out = []
        for row in self._rows():
            if self.official():
                rtype, field = V1_BACK.get(str(row.get("type")), (None, ""))
                name, value, ttl, rid = row.get("domain"), row.get(field), row.get("ttlSeconds"), row.get("id")
            else:
                rtype = row.get("record_type") if row.get("record_type") in V1_TYPES else None
                name, value, ttl, rid = row.get("key"), row.get("value"), row.get("ttl"), row.get("_id")
            if rtype and name and value and row.get("enabled", True) and in_zone(str(name), zone):
                out.append(Record(str(name), rtype, str(value), ttl if isinstance(ttl, int) and ttl > 0 else None,
                                  id=str(rid)).normalized())
        return out

    def _body(self, r: Record) -> dict[str, Any]:
        if self.official():
            rtype, field = V1_TYPES[r.type]
            return {"type": rtype, "enabled": True, "domain": r.name, field: r.value, "ttlSeconds": r.ttl or 0}
        return {"record_type": r.type, "enabled": True, "key": r.name, "value": r.value, "ttl": r.ttl or 0}

    def _find(self, record: Record) -> Record | None:
        return next((r for r in self.list_records(record.name) if r == record), None)

    def create(self, record: Record) -> None:
        if self._find(record):
            return  # the console would store the same record twice
        self._call("POST", self._base(), f"adding {record}", json=self._body(record))

    def update(self, old: Record, new: Record) -> None:
        rid = old.id or getattr(self._find(old), "id", None)
        if rid is None:
            return self.create(new)
        self._call("PUT", f"{self._base()}/{rid}", f"changing {old}", json=self._body(new))
        return None

    def delete(self, record: Record) -> None:
        rid = record.id or getattr(self._find(record), "id", None)
        if rid is not None:
            self._call("DELETE", f"{self._base()}/{rid}", f"removing {record}", allow=(404,))
