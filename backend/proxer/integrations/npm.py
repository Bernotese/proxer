"""Nginx Proxy Manager: proxy hosts, custom certificates and access lists (capability "proxy").

API: the REST API the admin UI itself uses, under ``/api`` on the admin port (81 by default). Verified
against the API schema and the backend source of 2.17.1 (NginxProxyManager/nginx-proxy-manager,
backend/schema and backend/internal) and compared with 2.9.22, 2.10.4, 2.11.3, 2.12.6 and 2.13.5,
which have the same endpoints and fields for everything used here:

    GET    /api/                                -> {"status": "OK", "version": {"major", "minor", "revision"}}
    POST   /api/tokens   {identity, secret}     -> {"token": "<JWT>", "expires": "<ISO time>"} (valid 1 day);
                                                   {"requires_2fa": true, ...} for an account with 2FA
    GET    /api/nginx/proxy-hosts               -> [{id, domain_names, forward_scheme, forward_host,
                                                    forward_port, certificate_id, access_list_id, ssl_forced,
                                                    http2_support, hsts_enabled, hsts_subdomains, block_exploits,
                                                    caching_enabled, allow_websocket_upgrade, advanced_config,
                                                    enabled, meta, locations}]
    POST   /api/nginx/proxy-hosts               the same fields (no id); 201 with the host
    PUT    /api/nginx/proxy-hosts/<id>          any of the fields; the others stay
    POST   /api/nginx/proxy-hosts/<id>/enable | disable    (a PUT with enabled=false leaves the nginx config)
    DELETE /api/nginx/proxy-hosts/<id>
    GET    /api/nginx/certificates              -> [{id, provider: letsencrypt | other, nice_name, domain_names,
                                                    expires_on}] (never the key)
    POST   /api/nginx/certificates   {provider: "other", nice_name}        -> {id, ...}
    POST   /api/nginx/certificates/<id>/upload  multipart files certificate, certificate_key,
                                                intermediate_certificate
    DELETE /api/nginx/certificates/<id>         400 while a host uses it
    GET    /api/nginx/access-lists              -> [{id, name}]
    GET    /api/nginx/redirection-hosts | dead-hosts | streams     (only counted for the import)

Errors come as ``{"error": {"code", "message"}}`` with the HTTP status. Uploading files to an existing
certificate rewrites its files without reloading nginx, so a renewed certificate is uploaded as a new one
and the hosts are moved to it (saving a host makes NPM write its config and reload nginx).

Only fields that exist since 2.9 are sent: ``trust_forwarded_proto`` (newer than 2.13) and custom locations are
left as they are and reported as not mapped.
"""
from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from ..models import Integration
from . import IntegrationError, register
from .http import Http
from .proxy import FLAGS, MARKER, MARKER_KEY, HostWrite, ProxyCert, ProxyHost, ProxyProvider

log = logging.getLogger(__name__)
# flag in the spec -> field of NPM's proxy host
FLAG_FIELDS = {"ssl_forced": "ssl_forced", "http2": "http2_support", "hsts": "hsts_enabled",
               "hsts_subdomains": "hsts_subdomains", "block_exploits": "block_exploits",
               "websockets": "allow_websocket_upgrade", "caching": "caching_enabled"}
assert tuple(FLAG_FIELDS) == FLAGS
TOKEN_MARGIN = 60  # log in again when the token has less than this many seconds left
OTHER_KINDS = (("redirection", "/api/nginx/redirection-hosts", "redirection host"),
               ("dead", "/api/nginx/dead-hosts", "404 host"), ("stream", "/api/nginx/streams", "stream"))


def _detail(resp: httpx.Response) -> str:
    """NPM's error message. Never the rest of the body: answers of the certificate endpoints can carry
    stack traces and uploaded files."""
    err = resp.json().get("error")
    msg = str(err.get("message") if isinstance(err, dict) else err or "")
    return "" if "-----BEGIN" in msg else msg


def parse_time(value: Any) -> float | None:
    """NPM's times ("2025-10-28T04:17:54.000Z" or "2025-01-07 04:30:17") as epoch seconds (UTC)."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace(" ", "T")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).timestamp()


@register
class NginxProxyManager(ProxyProvider):
    type = "npm"
    label = "Nginx Proxy Manager"
    hub_app_sets = ("nginx-proxy-manager",)
    products = ("Nginx Proxy Manager 2.9 or newer (checked against the API schema of 2.9.22 to 2.17.1). Proxy "
                "hosts, custom certificates and access lists by name; redirection hosts, 404 hosts, streams and "
                "custom locations are not managed.")
    credentials_help = ("The e-mail address of an NPM user as the user name and its password as the secret. "
                        "The user must not have two-factor authentication: use an account of its own for Proxer.")
    permissions = ("An administrator, or a user with item visibility 'All Items', 'Manage' on Proxy Hosts and "
                   "Certificates and at least 'View' on Access Lists. Only administrators may set a proxy host's "
                   "advanced configuration (newer NPM versions enforce this).")
    needs_username = True
    default_endpoint = "http://npm.lab.example:81"

    def __init__(self, integration: Integration, secret: str | None, username: str | None,
                 transport: httpx.BaseTransport | None = None):
        super().__init__(integration, secret, username, transport)
        self.http = Http(integration, transport, redact=[secret], detail=_detail)
        self._token: str | None = None
        self._token_expires = 0.0

    def close(self) -> None:
        self.http.close()

    # --- login -----------------------------------------------------------------------------------
    def _login(self) -> None:
        if not self.secret or not self.username:
            raise IntegrationError("no credentials: give the e-mail address of an NPM user as the user name and "
                                   "pick the secret that holds its password", kind="config")
        resp = self.http.request("POST", "/api/tokens", json={"identity": self.username, "secret": self.secret},
                                 what="logging in", allow=(400, 401))
        if resp.status_code in (400, 401):
            try:
                why = self.http.clean(_detail(resp))
            except (ValueError, AttributeError):
                why = ""
            raise IntegrationError("the credentials were refused: e-mail address or password is wrong"
                                   + (f" ({why})" if why else ""), kind="auth", status=resp.status_code)
        data = self.http.json(resp, "to the login")
        if isinstance(data, dict) and data.get("requires_2fa"):
            raise IntegrationError("this NPM user has two-factor authentication, which Proxer cannot answer: "
                                   "use a user of its own without 2FA", kind="auth")
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise IntegrationError("the endpoint answers, but not like the Nginx Proxy Manager API (no token "
                                   "after the login)")
        self._token = token
        self.http.redact.append(token)
        self._token_expires = parse_time(data.get("expires")) or (time.time() + 3600)

    def _call(self, method: str, path: str, what: str, allow: tuple[int, ...] = (), **kwargs: Any) -> httpx.Response:
        """One authenticated request. The token is renewed before it runs out, and once more when NPM
        refuses it anyway (restarted NPM, changed keys)."""
        if self._token is None or time.time() > self._token_expires - TOKEN_MARGIN:
            self._login()
        for attempt in (0, 1):
            resp = self.http.request(method, path, what=what, allow=(*allow, 401),
                                     headers={"Authorization": f"Bearer {self._token}"}, **kwargs)
            if resp.status_code != 401:
                return resp
            if attempt == 0:
                log.debug("connection %s: token refused, logging in again", self.integration.id)
                self._login()
        raise self.http.error(resp, what)

    def _list(self, path: str, what: str) -> list[dict]:
        data = self.http.json(self._call("GET", path, what), what)
        if not isinstance(data, list):
            raise IntegrationError(f"{what}: the endpoint answers, but not like the Nginx Proxy Manager API")
        return [x for x in data if isinstance(x, dict)]

    def version(self) -> tuple[int, int, int]:
        data = self.http.json(self.http.request("GET", "/api/", what="reading the version"), "to the version check")
        v = data.get("version") if isinstance(data, dict) else None
        if not isinstance(v, dict) or data.get("status") != "OK":
            raise IntegrationError("the endpoint answers, but not like the Nginx Proxy Manager API: use the "
                                   "address of the admin interface (port 81)")
        try:
            return int(v.get("major") or 0), int(v.get("minor") or 0), int(v.get("revision") or 0)
        except (TypeError, ValueError):
            return 0, 0, 0

    def test(self) -> str:
        major, minor, rev = self.version()
        hosts = self._list("/api/nginx/proxy-hosts", "reading the proxy hosts")
        self._list("/api/nginx/certificates", "reading the certificates")
        note = "" if (major, minor) >= (2, 9) else " (older than 2.9: not checked with Proxer)"
        return f"Nginx Proxy Manager {major}.{minor}.{rev} reachable, {len(hosts)} proxy host(s){note}"

    # --- proxy hosts -----------------------------------------------------------------------------
    @staticmethod
    def _host(h: dict) -> ProxyHost:
        meta = h.get("meta") if isinstance(h.get("meta"), dict) else {}
        unmapped = []
        locations = h.get("locations") or []
        if locations:
            paths = ", ".join(str(x.get("path") or "?") for x in locations if isinstance(x, dict))
            unmapped.append(f"custom locations ({paths})")
        if h.get("trust_forwarded_proto"):
            unmapped.append("trust forwarded proto")
        return ProxyHost(
            id=int(h.get("id") or 0), domains=[str(d).lower() for d in h.get("domain_names") or []],
            scheme=str(h.get("forward_scheme") or "http"), forward_host=str(h.get("forward_host") or ""),
            forward_port=int(h.get("forward_port") or 0), certificate_id=int(h.get("certificate_id") or 0),
            access_list_id=int(h.get("access_list_id") or 0),
            flags={flag: bool(h.get(f)) for flag, f in FLAG_FIELDS.items()},
            advanced_config=str(h.get("advanced_config") or ""), enabled=bool(h.get("enabled")),
            marked=meta.get(MARKER_KEY) == MARKER, unmapped=unmapped, meta=dict(meta))

    def list_hosts(self) -> list[ProxyHost]:
        return [self._host(h) for h in self._list("/api/nginx/proxy-hosts", "reading the proxy hosts")]

    @staticmethod
    def _body(host: HostWrite, meta: dict[str, Any]) -> dict[str, Any]:
        return {"domain_names": list(host.domains), "forward_scheme": host.scheme,
                "forward_host": host.forward_host, "forward_port": host.forward_port,
                "certificate_id": host.certificate_id, "access_list_id": host.access_list_id,
                **{FLAG_FIELDS[flag]: bool(host.flags.get(flag)) for flag in FLAGS},
                "advanced_config": host.advanced_config, "meta": {**meta, MARKER_KEY: MARKER}}

    def create_host(self, host: HostWrite) -> ProxyHost:
        what = f"creating the proxy host {host.domains[0]}"
        body = {**self._body(host, {}), "enabled": host.enabled}
        data = self.http.json(self._call("POST", "/api/nginx/proxy-hosts", what, json=body), what)
        if not isinstance(data, dict) or not data.get("id"):
            raise IntegrationError(f"{what}: Nginx Proxy Manager did not return the new host")
        return self._host(data)

    def update_host(self, old: ProxyHost, host: HostWrite) -> None:
        what = f"changing the proxy host {host.domains[0]}"
        self._call("PUT", f"/api/nginx/proxy-hosts/{old.id}", what, json=self._body(host, old.meta))
        if host.enabled != old.enabled:
            # its own call: only this one writes or removes the host's nginx config
            self._call("POST", f"/api/nginx/proxy-hosts/{old.id}/{'enable' if host.enabled else 'disable'}",
                       f"{'enabling' if host.enabled else 'disabling'} the proxy host {host.domains[0]}")

    def delete_host(self, host: ProxyHost) -> None:
        self._call("DELETE", f"/api/nginx/proxy-hosts/{host.id}",
                   f"removing the proxy host {host.domains[0] if host.domains else host.id}", allow=(404,))

    # --- certificates ----------------------------------------------------------------------------
    def list_certificates(self) -> list[ProxyCert]:
        out = []
        for c in self._list("/api/nginx/certificates", "reading the certificates"):
            out.append(ProxyCert(id=int(c.get("id") or 0), name=str(c.get("nice_name") or ""),
                                 custom=c.get("provider") == "other",
                                 domains=tuple(str(d) for d in c.get("domain_names") or []),
                                 expires=parse_time(c.get("expires_on"))))
        return out

    def upload_certificate(self, name: str, certificate: str, key: str, chain: str | None) -> ProxyCert:
        what = f"creating the certificate {name}"
        data = self.http.json(self._call("POST", "/api/nginx/certificates", what,
                                         json={"provider": "other", "nice_name": name}), what)
        if not isinstance(data, dict) or not data.get("id"):
            raise IntegrationError(f"{what}: Nginx Proxy Manager did not return the new certificate")
        cert = ProxyCert(id=int(data["id"]), name=name, custom=True)
        files = {"certificate": ("fullchain.pem", certificate.encode(), "application/x-pem-file"),
                 "certificate_key": ("privkey.pem", key.encode(), "application/x-pem-file")}
        if chain:
            files["intermediate_certificate"] = ("chain.pem", chain.encode(), "application/x-pem-file")
        try:
            # the answer echoes the uploaded files (the key too): it is never read
            self._call("POST", f"/api/nginx/certificates/{cert.id}/upload", f"uploading the certificate {name}",
                       files=files)
        except IntegrationError:
            try:  # do not leave an empty certificate behind
                self.delete_certificate(cert)
            except IntegrationError as e:
                log.warning("connection %s: the empty certificate %s could not be removed: %s",
                            self.integration.id, cert.id, e)
            raise
        return cert

    def delete_certificate(self, cert: ProxyCert) -> bool:
        resp = self._call("DELETE", f"/api/nginx/certificates/{cert.id}", f"removing the certificate {cert.name}",
                          allow=(400, 404))
        if resp.status_code == 400:
            log.info("connection %s: certificate %s stays: %s", self.integration.id, cert.id,
                     self.http.clean(_safe_detail(resp)))
            return False
        return True

    def list_access_lists(self) -> dict[int, str]:
        return {int(a.get("id") or 0): str(a.get("name") or "")
                for a in self._list("/api/nginx/access-lists", "reading the access lists")}

    def other_hosts(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for kind, path, label in OTHER_KINDS:
            try:
                rows = self._list(path, f"reading the {label}s")
            except IntegrationError as e:
                if e.kind not in ("permission", "not_found"):
                    raise
                log.debug("connection %s: %ss not readable: %s", self.integration.id, label, e.kind)
                continue
            for row in rows:
                names = row.get("domain_names") or ([f"port {row.get('incoming_port')}"] if kind == "stream" else [])
                out.append({"kind": label, "id": int(row.get("id") or 0), "domains": [str(n) for n in names]})
        return out


def _safe_detail(resp: httpx.Response) -> str:
    try:
        return _detail(resp)
    except (ValueError, AttributeError):
        return ""
