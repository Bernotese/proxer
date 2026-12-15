"""Technitium DNS Server: records of a primary zone, including TXT (capability "txt").

API: the HTTP API (APIDOCS.md in TechnitiumSoftware/DnsServer), with an API token. Verified against
the documentation and the server source of 15.6:

    /api/user/session/get                      -> {"info": {"version": "15.6", ...}, "status": "ok"}
    /api/zones/records/get    domain, zone, listZone=true
    /api/zones/records/add    domain, zone, type, ttl, comments, overwrite=false, ipAddress | cname | text
    /api/zones/records/update domain, zone, type, ttl, comments, ipAddress + newIpAddress | cname
    /api/zones/records/delete domain, zone, type, ipAddress | text

Every call is a POST with form data, so the token is never part of a URL; it is sent as the ``token``
form field (all versions with API tokens, 9.0+) and as ``Authorization: Bearer`` (15.0+). Errors come
as HTTP 200 with ``status: error | invalid-token`` and an ``errorMessage``. Records carry Proxer's
marker in their ``comments``.
"""
from __future__ import annotations

from typing import Any

import httpx

from ..models import Integration
from . import IntegrationError, register
from .dns import MARKER, Record, TxtProvider, in_zone, norm_name
from .http import Http

TXT_TTL = 60
DEFAULT_TTL = 3600


@register
class Technitium(TxtProvider):
    type = "technitium"
    label = "Technitium DNS Server"
    products = ("Technitium DNS Server 9.0 or newer (API tokens and zone permissions; checked against the API of "
                "15.6). Primary zones; the zone must exist.")
    credentials_help = ("An API token (Administration > Sessions > Create Token, best for a user of its own). "
                        "No user name.")
    permissions = "The token's user needs View, Modify and Delete on the zone (Zones > the zone > Permissions)."
    default_endpoint = "http://dns.lab.example:5380"
    has_comments = True

    def __init__(self, integration: Integration, secret: str | None, username: str | None,
                 transport: httpx.BaseTransport | None = None):
        super().__init__(integration, secret, username, transport)
        headers = {"Authorization": f"Bearer {secret}"} if secret else {}
        self.http = Http(integration, transport, headers=headers, redact=[secret],
                         detail=lambda r: str(r.json().get("errorMessage") or ""))

    def close(self) -> None:
        self.http.close()

    def _call(self, path: str, what: str, tolerate: tuple[str, ...] = (), **params: Any) -> dict:
        """POST one API call. A product error whose message contains one of ``tolerate`` is not an error
        (the answer is then {})."""
        if not self.secret:
            raise IntegrationError("no API token: pick the secret that holds it", kind="config")
        form = {k: str(v) for k, v in params.items() if v is not None}
        form["token"] = self.secret
        data = self.http.json(self.http.request("POST", path, data=form, what=what), what)
        if not isinstance(data, dict) or "status" not in data:
            raise IntegrationError("the endpoint answers, but not like a Technitium DNS Server API")
        if data["status"] == "ok":
            return data
        msg = self.http.clean(str(data.get("errorMessage") or data["status"]))
        if any(t in msg.lower() for t in tolerate):
            return {}
        if data["status"] == "invalid-token":
            raise IntegrationError("the credentials were refused: the API token is not valid (or expired)",
                                   kind="auth", status=401)
        if "access was denied" in msg.lower():
            raise IntegrationError(f"the token lacks the permission for {what}: its user needs View, Modify and "
                                   "Delete on the zone", kind="permission", status=403)
        if "no such zone" in msg.lower():
            raise IntegrationError(f"{what}: {msg}. Create the zone as a primary zone first", kind="not_found")
        raise IntegrationError(f"{what} failed: {msg}")

    def test(self) -> str:
        data = self._call("/api/user/session/get", "reading the session")
        version = (data.get("info") or {}).get("version") or "?"
        zone = self.config.zone
        self._call("/api/zones/records/get", f"reading the zone {zone}", domain=zone, zone=zone)
        return f"Technitium DNS Server {version} reachable, zone {zone} found"

    def _records(self, zone: str) -> list[dict]:
        data = self._call("/api/zones/records/get", f"reading the zone {zone}", domain=zone, zone=zone,
                          listZone="true")
        return list((data.get("response") or {}).get("records") or [])

    def list_records(self, zone: str) -> list[Record]:
        out = []
        for r in self._records(zone):
            rtype, rdata = str(r.get("type") or ""), r.get("rData") or {}
            value = rdata.get("ipAddress") if rtype in ("A", "AAAA") else rdata.get("cname") if rtype == "CNAME" \
                else None
            name = str(r.get("name") or "")
            if value and in_zone(name, zone):
                out.append(Record(name, rtype, str(value), r.get("ttl") if isinstance(r.get("ttl"), int) else None,
                                  owned=str(r.get("comments") or "").startswith(MARKER)).normalized())
        return out

    @staticmethod
    def _value(r: Record) -> dict[str, str]:
        return {"cname": r.value} if r.type == "CNAME" else {"ipAddress": r.value}

    def create(self, record: Record) -> None:
        zone = self._own_zone(record.name)
        self._call("/api/zones/records/add", f"adding {record}", tolerate=("record already exists",),
                   domain=record.name, zone=zone, type=record.type, ttl=record.ttl, comments=MARKER,
                   overwrite="false", **self._value(record))

    def update(self, old: Record, new: Record) -> None:
        zone = self._own_zone(new.name)
        value = {"cname": new.value} if new.type == "CNAME" else {"ipAddress": old.value, "newIpAddress": new.value}
        # update resets what is left out: always send the TTL and the comment
        self._call("/api/zones/records/update", f"changing {old}", domain=new.name, zone=zone, type=new.type,
                   ttl=new.ttl or old.ttl or DEFAULT_TTL, comments=MARKER, **value)

    def delete(self, record: Record) -> None:
        zone = self._own_zone(record.name)
        value = {} if record.type == "CNAME" else self._value(record)
        self._call("/api/zones/records/delete", f"removing {record}", tolerate=("no such record",),
                   domain=record.name, zone=zone, type=record.type, **value)

    # --- TXT (ACME DNS-01) -----------------------------------------------------------------------
    def set_txt(self, fqdn: str, value: str) -> None:
        zone = self._own_zone(fqdn)
        # overwrite=false adds to the record set: a second value on the name stays next to the first
        self._call("/api/zones/records/add", f"adding the TXT record {norm_name(fqdn)}",
                   tolerate=("record already exists",), domain=norm_name(fqdn), zone=zone, type="TXT", ttl=TXT_TTL,
                   text=value, comments=MARKER, overwrite="false")

    def delete_txt(self, fqdn: str, value: str) -> None:
        zone = self._own_zone(fqdn)
        self._call("/api/zones/records/delete", f"removing the TXT record {norm_name(fqdn)}",
                   tolerate=("no such record",), domain=norm_name(fqdn), zone=zone, type="TXT", text=value)
