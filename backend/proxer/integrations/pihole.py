"""Pi-hole v6: local DNS records (``dns.hosts``) and local CNAME records (``dns.cnameRecords``).

API: the REST API of Pi-hole FTL v6 (OpenAPI spec in pi-hole/FTL, served by every Pi-hole at
/api/docs). Verified against the spec and the FTL source of v6.0 and v6.9:

    POST   /api/auth {"password"}                 -> session.sid, sent as header X-FTL-SID; DELETE logs out
    GET    /api/config/dns/hosts                  -> {"config": {"dns": {"hosts": ["IP NAME [NAME ...]"]}}}
    GET    /api/config/dns/cnameRecords           -> [... "ALIAS[,ALIAS2],TARGET[,TTL]"]
    PUT    /api/config/dns/hosts/<element>        add one element (201; 400 "Item already present")
    DELETE /api/config/dns/hosts/<element>        remove one element (204; 404 when it is not there)
    GET    /api/info/version

There is no update call and no comment field: an update is remove + add, and ownership lives in
Proxer's own record only. Changing a CNAME restarts FTL (Pi-hole does that itself); hosts do not.
"""
from __future__ import annotations

import re
from typing import ClassVar
from urllib.parse import quote

import httpx

from ..models import Integration
from . import IntegrationError, register
from .dns import DnsProvider, Record, in_zone
from .http import Http

HOSTS = "/api/config/dns/hosts"
CNAMES = "/api/config/dns/cnameRecords"


def _detail(resp: httpx.Response) -> str:
    data = resp.json()
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        return " - ".join(str(x) for x in (err.get("message"), err.get("hint")) if x)
    sess = data.get("session") if isinstance(data, dict) else None
    return str(sess.get("message") or "") if isinstance(sess, dict) else ""


@register
class PiHole(DnsProvider):
    type = "pihole"
    label = "Pi-hole"
    products = "Pi-hole v6.0 or newer (FTL v6 REST API; checked against FTL v6.0 to v6.9). Pi-hole v5 is not supported."
    credentials_help = ("The web interface password, or an app password (Settings > Web interface / API > "
                        "Configure app password). No user name. Leave the secret empty when Pi-hole has no password.")
    permissions = ("An app password may only change DNS records when webserver.api.app_sudo is on (Settings > "
                   "All settings > Webserver and API); the web password always may.")
    default_endpoint = "https://pi.hole"
    ttl_types: ClassVar[frozenset[str]] = frozenset({"CNAME"})

    def __init__(self, integration: Integration, secret: str | None, username: str | None,
                 transport: httpx.BaseTransport | None = None):
        super().__init__(integration, secret, username, transport)
        self.http = Http(integration, transport, redact=[secret], detail=_detail)
        self.sid: str | None = None
        self.logged_in = False

    # --- session ---------------------------------------------------------------------------------
    def _login(self) -> None:
        if self.logged_in:
            return
        if self.secret:
            resp = self.http.request("POST", "/api/auth", json={"password": self.secret}, what="logging in",
                                     allow=(401,))
            sess = self.http.json(resp, "to the login").get("session") or {}
            if resp.status_code == 401 or not sess.get("valid"):
                raise IntegrationError("the credentials were refused (HTTP 401): Pi-hole did not accept the "
                                       "password", kind="auth", status=401)
            self.sid = sess.get("sid")
            if self.sid:
                self.http.redact.append(self.sid)
        self.logged_in = True

    def _call(self, method: str, path: str, what: str, allow: tuple[int, ...] = ()) -> httpx.Response:
        self._login()
        headers = {"X-FTL-SID": self.sid} if self.sid else {}
        try:
            return self.http.request(method, path, headers=headers, what=what, allow=allow)
        except IntegrationError as e:
            if e.kind == "auth" and not self.secret:
                raise IntegrationError("Pi-hole asks for a password (HTTP 401): pick the secret that holds it",
                                       kind="auth", status=401) from None
            if e.kind == "permission":
                raise IntegrationError(f"{e}. With an app password, switch on webserver.api.app_sudo in Pi-hole",
                                       kind="permission", status=403) from None
            raise

    def close(self) -> None:
        try:
            if self.sid:
                self.http.request("DELETE", "/api/auth", headers={"X-FTL-SID": self.sid}, allow=(401, 404))
        except IntegrationError:
            pass  # the session ends by itself after its timeout
        finally:
            self.sid, self.logged_in = None, False
            self.http.close()

    def test(self) -> str:
        data = self.http.json(self._call("GET", "/api/info/version", "reading the version"))
        v = data.get("version") or {}
        core = ((v.get("core") or {}).get("local") or {}).get("version")
        ftl = ((v.get("ftl") or {}).get("local") or {}).get("version")
        if not core and not ftl:
            raise IntegrationError("the endpoint answers, but not like a Pi-hole v6 API")
        return f"Pi-hole {core or '?'} reachable" + (f" (FTL {ftl})" if ftl else "")

    # --- records ---------------------------------------------------------------------------------
    def _raw(self, path: str, key: str) -> list[str]:
        data = self.http.json(self._call("GET", path, "reading the local DNS records"))
        items = ((data.get("config") or {}).get("dns") or {}).get(key)
        if not isinstance(items, list):
            raise IntegrationError("the endpoint answers, but not like a Pi-hole v6 API")
        return [str(x) for x in items]

    @staticmethod
    def _host_line(line: str) -> tuple[str, list[str]]:
        parts = re.split(r"[ \t]+", line.split("#", 1)[0].strip())
        return (parts[0], [p.lower().rstrip(".") for p in parts[1:]]) if parts and parts[0] else ("", [])

    @staticmethod
    def _cname_line(line: str) -> tuple[list[str], str, int | None]:
        parts = [p.strip() for p in line.split("#", 1)[0].split(",") if p.strip()]
        ttl = None
        if len(parts) >= 3 and parts[-1].isdigit():
            ttl = int(parts.pop())
        if len(parts) < 2:
            return [], "", None
        return [p.lower().rstrip(".") for p in parts[:-1]], parts[-1].lower().rstrip("."), ttl

    def list_records(self, zone: str) -> list[Record]:
        out: list[Record] = []
        for line in self._raw(HOSTS, "hosts"):
            ip, names = self._host_line(line)
            for n in names:
                if in_zone(n, zone):
                    out.append(Record(n, "AAAA" if ":" in ip else "A", ip, None, id=line).normalized())
        for line in self._raw(CNAMES, "cnameRecords"):
            aliases, target, ttl = self._cname_line(line)
            for a in aliases:
                if in_zone(a, zone):
                    out.append(Record(a, "CNAME", target, ttl, id=line).normalized())
        return out

    @staticmethod
    def _element(r: Record) -> tuple[str, str]:
        if r.type == "CNAME":
            return CNAMES, f"{r.name},{r.value}" + (f",{r.ttl}" if r.ttl else "")
        return HOSTS, f"{r.value} {r.name}"

    def _put(self, path: str, element: str) -> None:
        resp = self._call("PUT", f"{path}/{quote(element, safe='')}", "adding a local DNS record", allow=(400,))
        if resp.status_code == 400:
            detail = _detail(resp)
            if "already present" not in detail.lower():
                raise IntegrationError(f"Pi-hole refused the record {element!r} (HTTP 400): {self.http.clean(detail)}",
                                       status=400)

    def _remove(self, path: str, element: str) -> None:
        self._call("DELETE", f"{path}/{quote(element, safe='')}", "removing a local DNS record", allow=(404,))

    def create(self, record: Record) -> None:
        self._put(*self._element(record))

    def delete(self, record: Record) -> None:
        """Remove the stored element that holds the record. An element with further names (one address,
        several host names) is written back without this name."""
        if record.type == "CNAME":
            for line in self._raw(CNAMES, "cnameRecords"):
                aliases, target, ttl = self._cname_line(line)
                if record.name in aliases and target == record.value:
                    self._remove(CNAMES, line)
                    rest = [a for a in aliases if a != record.name]
                    if rest:
                        self._put(CNAMES, ",".join([*rest, target]) + (f",{ttl}" if ttl else ""))
            return
        for line in self._raw(HOSTS, "hosts"):
            ip, names = self._host_line(line)
            if record.name in names and Record(record.name, record.type, ip).normalized().value == record.value:
                self._remove(HOSTS, line)
                rest = [n for n in names if n != record.name]
                if rest:
                    self._put(HOSTS, f"{ip} {' '.join(rest)}")

    def update(self, old: Record, new: Record) -> None:
        if new.type == "CNAME":  # one CNAME per name: the old one has to go first
            self.delete(old)
            self.create(new)
        else:  # the new address first, so the name resolves the whole time
            self.create(new)
            self.delete(old)
