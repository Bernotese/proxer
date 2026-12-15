"""In-memory fake of Nginx Proxy Manager's REST API behind an httpx.MockTransport.

It answers like the API schema and backend of NPM 2.17 (backend/schema, backend/internal), as far as
proxer/integrations/npm.py uses it: tokens, proxy hosts (incl. enable/disable and the rules NPM applies
to the SSL switches), custom certificates with their file upload, access lists, and the lists of the
other host kinds. Unknown fields are refused like NPM's schema validation does.
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
from email.parser import BytesParser

import httpx
from fakedns import _Fake

HOST_FIELDS = {"domain_names", "forward_scheme", "forward_host", "forward_port", "certificate_id", "ssl_forced",
               "hsts_enabled", "hsts_subdomains", "http2_support", "block_exploits", "caching_enabled",
               "allow_websocket_upgrade", "access_list_id", "advanced_config", "enabled", "meta", "locations"}
HOST_DEFAULTS = {"certificate_id": 0, "ssl_forced": False, "hsts_enabled": False, "hsts_subdomains": False,
                 "http2_support": False, "block_exploits": False, "caching_enabled": False,
                 "allow_websocket_upgrade": False, "access_list_id": 0, "advanced_config": "", "enabled": True,
                 "meta": {}, "locations": []}


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _err(code: int, message: str, **extra) -> httpx.Response:
    return httpx.Response(code, json={"error": {"code": code, "message": message}, **extra})


class FakeNPM(_Fake):
    def __init__(self, identity: str = "proxer@lab.example", password: str = "npm-password-1",
                 version: tuple[int, int, int] = (2, 17, 1)) -> None:
        super().__init__()
        self.identity, self.password, self.version = identity, password, version
        self.two_factor = False
        self.token_ttl = 86400.0
        self.tokens: dict[str, float] = {}
        self.logins = 0
        self.permissions = {"proxy_hosts": "manage", "certificates": "manage", "access_lists": "view"}
        self.hosts: dict[int, dict] = {}
        self.certs: dict[int, dict] = {}
        self.files: dict[int, dict[str, str]] = {}  # what was uploaded per certificate (never served)
        self.access_lists: dict[int, str] = {}
        self.others: dict[str, list[dict]] = {"redirection-hosts": [], "dead-hosts": [], "streams": []}
        self.fail: dict[tuple[str, str], httpx.Response] = {}  # (method, path) -> answer instead
        self.bodies: list[tuple[str, str, bytes]] = []
        self._next = {"host": 1, "cert": 1}

    # --- helpers for tests -------------------------------------------------------------------------
    def add_host(self, domains: list[str], forward_host: str = "10.0.0.9", forward_port: int = 80, **fields) -> dict:
        hid = self._next["host"]
        self._next["host"] += 1
        self.hosts[hid] = {"id": hid, "created_on": _iso(time.time()), "modified_on": _iso(time.time()),
                           "owner_user_id": 1, "domain_names": list(domains), "forward_scheme": "http",
                           "forward_host": forward_host, "forward_port": forward_port,
                           **json.loads(json.dumps(HOST_DEFAULTS)), **fields}
        return self.hosts[hid]

    def add_cert(self, name: str, provider: str = "letsencrypt", domains: list[str] | None = None,
                 expires: float | None = None) -> dict:
        cid = self._next["cert"]
        self._next["cert"] += 1
        self.certs[cid] = {"id": cid, "created_on": _iso(time.time()), "modified_on": _iso(time.time()),
                           "owner_user_id": 1, "provider": provider, "nice_name": name,
                           "domain_names": domains or [], "expires_on": _iso(expires or time.time() + 90 * 86400),
                           "meta": {}}
        return self.certs[cid]

    def host_by_domain(self, domain: str) -> dict | None:
        return next((h for h in self.hosts.values() if domain in h["domain_names"]), None)

    # --- the API -----------------------------------------------------------------------------------
    def handle(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        self.bodies.append((method, path, request.content))
        if (method, path) in self.fail:
            return self.fail[(method, path)]
        if path in ("/api", "/api/") and method == "GET":
            major, minor, revision = self.version
            return httpx.Response(200, json={"status": "OK", "setup": True,
                                             "version": {"major": major, "minor": minor, "revision": revision}})
        if path == "/api/tokens" and method == "POST":
            return self._login(json.loads(request.content))
        if not path.startswith("/api/"):
            return httpx.Response(404, text="<html>not found</html>")
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if self.tokens.get(token, 0) < time.time():
            return _err(401, "Token has expired" if token in self.tokens else "Permission Denied")
        parts = path.removeprefix("/api/nginx/").split("/")
        if parts[0] == "proxy-hosts":
            return self._hosts(method, parts[1:], request)
        if parts[0] == "certificates":
            return self._certs(method, parts[1:], request)
        if parts[0] == "access-lists" and method == "GET":
            if self.permissions["access_lists"] == "hidden":
                return _err(403, "Permission Denied")
            return httpx.Response(200, json=[{"id": i, "name": n, "owner_user_id": 1, "meta": {},
                                              "satisfy_any": True, "pass_auth": False, "proxy_host_count": 0}
                                             for i, n in self.access_lists.items()])
        if parts[0] in self.others and method == "GET":
            return httpx.Response(200, json=self.others[parts[0]])
        return _err(404, "Not Found")

    def _login(self, body: dict) -> httpx.Response:
        self.logins += 1
        if set(body) - {"identity", "secret", "scope"}:
            return _err(400, "data must NOT have additional properties")
        if body.get("identity") != self.identity or body.get("secret") != self.password:
            return _err(401, "Invalid email or password")
        if self.two_factor:
            return httpx.Response(200, json={"requires_2fa": True, "challenge_token": "challenge"})
        token = "jwt-" + uuid.uuid4().hex
        self.tokens[token] = time.time() + self.token_ttl
        return httpx.Response(200, json={"token": token, "expires": _iso(self.tokens[token])})

    @staticmethod
    def _clean_ssl(h: dict) -> None:
        if not h.get("certificate_id"):
            h["ssl_forced"] = h["http2_support"] = False
        if not h.get("ssl_forced"):
            h["hsts_enabled"] = False
        if not h.get("hsts_enabled"):
            h["hsts_subdomains"] = False

    def _taken(self, domains: list[str], but: int | None = None) -> str | None:
        for h in self.hosts.values():
            if h["id"] != but:
                for d in domains:
                    if d in h["domain_names"]:
                        return d
        return None

    def _hosts(self, method: str, rest: list[str], request: httpx.Request) -> httpx.Response:
        manage = self.permissions["proxy_hosts"] == "manage"
        if self.permissions["proxy_hosts"] == "hidden" or (method != "GET" and not manage):
            return _err(403, "Permission Denied")
        if not rest:
            if method == "GET":
                return httpx.Response(200, json=list(self.hosts.values()))
            if method == "POST":
                body = json.loads(request.content)
                missing = {"domain_names", "forward_scheme", "forward_host", "forward_port"} - set(body)
                if set(body) - HOST_FIELDS or missing:
                    return _err(400, "data must NOT have additional properties" if not missing else
                                f"data must have required property '{sorted(missing)[0]}'")
                if d := self._taken(body["domain_names"]):
                    return _err(400, f"{d} is already in use")
                if body.get("certificate_id") and body["certificate_id"] not in self.certs:
                    return _err(404, "Not Found")
                host = self.add_host(body.pop("domain_names"), **body)
                self._clean_ssl(host)
                host["meta"] = {**host["meta"], "nginx_online": True, "nginx_err": None}
                return httpx.Response(201, json=host)
            return _err(404, "Not Found")
        host = self.hosts.get(int(rest[0])) if rest[0].isdigit() else None
        if host is None:
            return _err(404, "Not Found")
        if len(rest) == 2 and method == "POST" and rest[1] in ("enable", "disable"):
            want = rest[1] == "enable"
            if host["enabled"] == want:
                return _err(400, f"Host is already {rest[1]}d")
            host["enabled"] = want
            return httpx.Response(200, json=True)
        if len(rest) != 1:
            return _err(404, "Not Found")
        if method == "PUT":
            body = json.loads(request.content)
            if set(body) - HOST_FIELDS or not body:
                return _err(400, "data must NOT have additional properties")
            if d := self._taken(body.get("domain_names") or [], host["id"]):
                return _err(400, f"{d} is already in use")
            host.update(body)
            self._clean_ssl(host)
            host["modified_on"] = _iso(time.time())
            if host["enabled"]:
                host["meta"] = {**host["meta"], "nginx_online": True, "nginx_err": None}
            return httpx.Response(200, json=host)
        if method == "DELETE":
            del self.hosts[host["id"]]
            return httpx.Response(200, json=True)
        if method == "GET":
            return httpx.Response(200, json=host)
        return _err(404, "Not Found")

    def _certs(self, method: str, rest: list[str], request: httpx.Request) -> httpx.Response:
        manage = self.permissions["certificates"] == "manage"
        if self.permissions["certificates"] == "hidden" or (method != "GET" and not manage):
            return _err(403, "Permission Denied")
        if not rest:
            if method == "GET":
                return httpx.Response(200, json=list(self.certs.values()))
            if method == "POST":
                body = json.loads(request.content)
                if set(body) - {"provider", "nice_name", "domain_names", "meta"} or body.get("provider") != "other":
                    return _err(400, "data/provider must match pattern")
                cert = self.add_cert(body.get("nice_name") or "", provider="other")
                cert["expires_on"] = _iso(0)
                return httpx.Response(201, json=cert)
            return _err(404, "Not Found")
        cert = self.certs.get(int(rest[0])) if rest[0].isdigit() else None
        if cert is None:
            return _err(404, "Not Found")
        if len(rest) == 2 and rest[1] == "upload" and method == "POST":
            files = self._multipart(request)
            if "certificate" not in files or "certificate_key" not in files:
                return _err(400, "Certificate Key file was not provided", debug={"stack": ["at upload"]})
            try:
                from cryptography import x509

                parsed = x509.load_pem_x509_certificate(files["certificate"].encode())
            except ValueError:
                return _err(400, "Certificate is not valid", debug={"stack": ["at validate"]})
            self.files[cert["id"]] = files
            cert["expires_on"] = _iso(parsed.not_valid_after_utc.timestamp())
            cert["meta"] = {"certificate": True, "certificate_key": True}
            return httpx.Response(200, json={k: v for k, v in files.items()})  # NPM echoes the upload
        if len(rest) == 1 and method == "DELETE":
            users = [h for h in self.hosts.values() if h["certificate_id"] == cert["id"]]
            if users:
                return _err(400, f"Certificate is in use by {len(users)} proxy host"
                                 f"{'' if len(users) == 1 else 's'}. Remove it from them before deleting it.")
            del self.certs[cert["id"]]
            return httpx.Response(200, json=True)
        return _err(404, "Not Found")

    @staticmethod
    def _multipart(request: httpx.Request) -> dict[str, str]:
        head = f"Content-Type: {request.headers.get('content-type', '')}\r\n\r\n".encode()
        msg = BytesParser().parsebytes(head + request.content)
        out = {}
        for part in msg.get_payload() if msg.is_multipart() else []:
            name = part.get_param("name", header="content-disposition")
            if name and part.get_filename():
                out[str(name)] = part.get_payload(decode=True).decode()
        return out
