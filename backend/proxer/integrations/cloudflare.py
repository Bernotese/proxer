"""Cloudflare DNS: records of a public zone, including TXT (capability "txt").

API: Cloudflare API v4 with an API token (``Authorization: Bearer``). Verified against the API
reference at developers.cloudflare.com/api:

    GET    /zones?name=<zone>                      -> result[0].id          (permission Zone > Zone > Read)
    GET    /zones/<id>/dns_records?page=&per_page= -> result[], result_info.total_pages
    POST   /zones/<id>/dns_records  {type, name, content, ttl, proxied, comment}
    PATCH  /zones/<id>/dns_records/<record id>
    DELETE /zones/<id>/dns_records/<record id>

``ttl: 1`` means automatic. Every plan has a ``comment`` per record (up to 100 characters on Free),
which carries Proxer's marker. TXT content is sent in double quotes and compared without them.
"""
from __future__ import annotations

from typing import Any

import httpx
from pydantic import Field

from ..models import Integration
from . import IntegrationError, register
from .dns import MARKER, RECORD_TYPES, DnsConfig, Record, TxtProvider, in_zone, norm_name
from .http import Http

PER_PAGE = 500
MAX_PAGES = 200
TXT_TTL = 60


class CloudflareConfig(DnsConfig):
    zone_id: str | None = Field(None, pattern=r"^[0-9a-f]{32}$",
                                description="The zone's ID (Overview page of the zone). With it the token needs "
                                            "no Zone > Zone > Read permission.")
    proxied: bool = Field(False, description="Create records proxied through Cloudflare (orange cloud). Leave "
                                             "off for addresses of a private network.")


def _detail(resp: httpx.Response) -> str:
    errs = resp.json().get("errors") or []
    return "; ".join(f"{e.get('message')} (code {e.get('code')})" for e in errs if isinstance(e, dict))


def _unquote(content: str) -> str:
    """TXT content as Cloudflare returns it ("a" "b") without the quotes."""
    c = content.strip()
    if len(c) >= 2 and c.startswith('"') and c.endswith('"'):
        return c[1:-1].replace('" "', "")
    return c


@register
class Cloudflare(TxtProvider):
    type = "cloudflare"
    label = "Cloudflare"
    products = "Cloudflare DNS, API v4 (public zones on every plan; checked against the API reference of 2026-12)."
    credentials_help = "An API token (My Profile > API Tokens > Create Token). No user name; not the Global API Key."
    permissions = ("Zone > DNS > Edit and Zone > Zone > Read, limited to the zone (the template \"Edit zone DNS\" "
                   "has both for a token of your user).")
    default_endpoint = "https://api.cloudflare.com/client/v4"
    Config = CloudflareConfig
    has_comments = True

    def __init__(self, integration: Integration, secret: str | None, username: str | None,
                 transport: httpx.BaseTransport | None = None):
        super().__init__(integration, secret, username, transport)
        headers = {"Authorization": f"Bearer {secret}"} if secret else {}
        self.http = Http(integration, transport, headers=headers, redact=[secret], detail=_detail)
        self._zone_id: str | None = self.config.zone_id

    def close(self) -> None:
        self.http.close()

    def _call(self, method: str, path: str, what: str, allow: tuple[int, ...] = (), **kw: Any) -> dict:
        if not self.secret:
            raise IntegrationError("no API token: pick the secret that holds it", kind="config")
        resp = self.http.request(method, path, what=what, allow=allow, **kw)
        if resp.status_code in allow:
            return {"_status": resp.status_code, "_detail": _safe_detail(resp)}
        data = self.http.json(resp, what)
        if not isinstance(data, dict) or data.get("success") is False:
            raise IntegrationError(f"{what} failed: {self.http.clean(_safe_detail(resp)) or 'no reason given'}")
        return data

    def zone_id(self) -> str:
        if self._zone_id is None:
            zone = self.config.zone
            data = self._call("GET", "/zones", f"looking up the zone {zone}", params={"name": zone})
            hits = [z for z in data.get("result") or [] if norm_name(str(z.get("name"))) == zone]
            if not hits:
                raise IntegrationError(f"the token sees no zone {zone}: it needs Zone > Zone > Read for it (or set "
                                       "the zone ID in the connection)", kind="not_found")
            self._zone_id = str(hits[0]["id"])
        return self._zone_id

    def test(self) -> str:
        zid = self.zone_id()
        self._call("GET", f"/zones/{zid}/dns_records", "reading the DNS records", params={"per_page": 1})
        return f"Cloudflare reachable, zone {self.config.zone} found"

    def _list(self, **filters: Any) -> list[dict]:
        zid, out = self.zone_id(), []
        for page in range(1, MAX_PAGES + 1):
            data = self._call("GET", f"/zones/{zid}/dns_records", "reading the DNS records",
                              params={"page": page, "per_page": PER_PAGE, **filters})
            out += list(data.get("result") or [])
            if page >= int((data.get("result_info") or {}).get("total_pages") or 1):
                break
        return out

    def list_records(self, zone: str) -> list[Record]:
        out = []
        for r in self._list():
            if r.get("type") in RECORD_TYPES and in_zone(str(r.get("name") or ""), zone):
                ttl = r.get("ttl")
                out.append(Record(str(r["name"]), str(r["type"]), str(r.get("content") or ""),
                                  ttl if isinstance(ttl, int) and ttl > 1 else None, id=str(r.get("id")),
                                  owned=str(r.get("comment") or "").startswith(MARKER)).normalized())
        return out

    def _body(self, r: Record) -> dict[str, Any]:
        return {"type": r.type, "name": r.name, "content": r.value, "ttl": r.ttl or 1,
                "proxied": bool(self.config.proxied), "comment": MARKER}

    def _post(self, body: dict[str, Any], what: str) -> None:
        self._own_zone(body["name"])
        res = self._call("POST", f"/zones/{self.zone_id()}/dns_records", what, allow=(400, 409), json=body)
        if res.get("_status") and "identical record already exists" not in res["_detail"].lower() \
                and "code 81058" not in res["_detail"]:
            raise IntegrationError(f"{what} failed (HTTP {res['_status']}): "
                                   f"{self.http.clean(res['_detail']) or 'no reason given'}", status=res["_status"])

    def create(self, record: Record) -> None:
        self._post(self._body(record), f"adding {record}")

    def _id(self, record: Record) -> str | None:
        if record.id:
            return record.id
        hit = next((r for r in self._list(name=record.name, type=record.type)
                    if Record(str(r["name"]), str(r["type"]), str(r.get("content") or "")).normalized() == record),
                   None)
        return str(hit["id"]) if hit else None

    def update(self, old: Record, new: Record) -> None:
        rid = self._id(old)
        if rid is None:
            return self.create(new)
        body = {k: v for k, v in self._body(new).items() if k != "proxied"}  # keep the record's proxy setting
        self._call("PATCH", f"/zones/{self.zone_id()}/dns_records/{rid}", f"changing {old}", json=body)
        return None

    def delete(self, record: Record) -> None:
        rid = self._id(record)
        if rid is not None:
            self._call("DELETE", f"/zones/{self.zone_id()}/dns_records/{rid}", f"removing {record}", allow=(404,))

    # --- TXT (ACME DNS-01) -----------------------------------------------------------------------
    def _txt(self, fqdn: str, value: str) -> list[dict]:
        return [r for r in self._list(name=norm_name(fqdn), type="TXT") if _unquote(str(r.get("content") or ""))
                == value]

    def set_txt(self, fqdn: str, value: str) -> None:
        self._own_zone(fqdn)
        if self._txt(fqdn, value):
            return
        self._post({"type": "TXT", "name": norm_name(fqdn), "content": f'"{value}"', "ttl": TXT_TTL,
                    "comment": MARKER}, f"adding the TXT record {norm_name(fqdn)}")

    def delete_txt(self, fqdn: str, value: str) -> None:
        self._own_zone(fqdn)
        for r in self._txt(fqdn, value):
            self._call("DELETE", f"/zones/{self.zone_id()}/dns_records/{r['id']}",
                       f"removing the TXT record {norm_name(fqdn)}", allow=(404,))


def _safe_detail(resp: httpx.Response) -> str:
    try:
        return _detail(resp)
    except (ValueError, AttributeError, TypeError):
        return ""
