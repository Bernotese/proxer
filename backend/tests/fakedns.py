"""In-memory fakes of the DNS products Proxer integrates with, each behind an httpx.MockTransport.

They answer like the documented APIs (paths, auth, status codes, error bodies), as far as the
providers in proxer/integrations use them. ``requests`` records (method, path) of every call.
"""
from __future__ import annotations

import base64
import json
import uuid
from urllib.parse import parse_qs, unquote

import httpx


class _Fake:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self.raise_error: Exception | None = None  # e.g. httpx.ConnectError(...): every call fails with it

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append((request.method, request.url.path))
            if self.raise_error is not None:
                raise self.raise_error
            return self.handle(request)
        return httpx.MockTransport(handler)

    def handle(self, request: httpx.Request) -> httpx.Response:
        raise NotImplementedError

    def writes(self) -> list[tuple[str, str]]:
        return [r for r in self.requests if r[0] not in ("GET",)]


class FakePihole(_Fake):
    """Pi-hole v6: POST /api/auth, X-FTL-SID, /api/config/dns/{hosts,cnameRecords}[/<element>]."""

    def __init__(self, password: str | None = "pw", app_sudo: bool = True) -> None:
        super().__init__()
        self.password, self.app_sudo = password, app_sudo
        self.sessions: set[str] = set()
        self.hosts: list[str] = []
        self.cnames: list[str] = []
        self.logins = 0

    @staticmethod
    def _err(code: int, key: str, message: str, hint: str | None = None) -> httpx.Response:
        return httpx.Response(code, json={"error": {"key": key, "message": message, "hint": hint}, "took": 0.001})

    def handle(self, request: httpx.Request) -> httpx.Response:
        path, method = unquote(request.url.raw_path.decode().split("?")[0]), request.method
        if path == "/api/auth" and method == "POST":
            self.logins += 1
            if json.loads(request.content).get("password") != self.password:
                return httpx.Response(401, json={"session": {"valid": False, "totp": False, "sid": None, "csrf": None,
                                                             "validity": -1, "message": "password incorrect"}})
            sid = base64.b64encode(uuid.uuid4().bytes).decode()
            self.sessions.add(sid)
            return httpx.Response(200, json={"session": {"valid": True, "totp": False, "sid": sid, "csrf": "x",
                                                         "validity": 300, "message": "password correct"}})
        sid = request.headers.get("X-FTL-SID")
        if self.password is not None and sid not in self.sessions:
            return self._err(401, "unauthorized", "Unauthorized")
        if path == "/api/auth" and method == "DELETE":
            self.sessions.discard(sid or "")
            return httpx.Response(204)
        if path == "/api/info/version":
            return httpx.Response(200, json={"version": {"core": {"local": {"version": "v6.6"}},
                                                         "ftl": {"local": {"version": "v6.9"}}}})
        for base, key, store in (("/api/config/dns/hosts", "hosts", self.hosts),
                                 ("/api/config/dns/cnameRecords", "cnameRecords", self.cnames)):
            if path == base and method == "GET":
                return httpx.Response(200, json={"config": {"dns": {key: list(store)}}, "took": 0.001})
            if path.startswith(base + "/"):
                element = path[len(base) + 1:]
                if not self.app_sudo:
                    return self._err(403, "forbidden", "Unable to change configuration (read-only)",
                                     "The current app session is not allowed to modify Pi-hole config settings "
                                     "(webserver.api.app_sudo is false)")
                if method == "PUT":
                    if element in store:
                        return self._err(400, "bad_request", "Item already present", "Uniqueness of items is enforced")
                    store.append(element)
                    return httpx.Response(201, json={"took": 0.001})
                if method == "DELETE":
                    if element not in store:
                        return httpx.Response(404, json={"took": 0.001})
                    store.remove(element)
                    return httpx.Response(204)
        return self._err(404, "not_found", "Not found")


class FakeAdGuard(_Fake):
    """AdGuard Home: Basic auth, /control/status, /control/rewrite/{list,add,delete,update}."""

    def __init__(self, user: str = "admin", password: str = "pw", version: str = "v1.0.2",
                 has_update: bool = True) -> None:
        super().__init__()
        self.user, self.password, self.version, self.has_update = user, password, version, has_update
        self.rewrites: list[dict] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        want = "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
        if request.headers.get("Authorization") != want:
            return httpx.Response(401)
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        if path == "/control/status":
            return httpx.Response(200, json={"version": self.version, "running": True, "dns_port": 53})
        if path == "/control/rewrite/list":
            return httpx.Response(200, json=[dict(r) for r in self.rewrites])
        if path == "/control/rewrite/add" and method == "POST":
            self.rewrites.append({"domain": body["domain"].lower(), "answer": body["answer"], "enabled": True})
            return httpx.Response(200)
        if path == "/control/rewrite/delete" and method == "POST":
            self.rewrites = [r for r in self.rewrites
                             if (r["domain"], r["answer"]) != (body["domain"], body["answer"])]
            return httpx.Response(200)
        if path == "/control/rewrite/update" and method == "PUT" and self.has_update:
            t, u = body["target"], body["update"]
            for r in self.rewrites:
                if (r["domain"], r["answer"]) == (t["domain"], t["answer"]):
                    r.update(domain=u["domain"], answer=u["answer"])
                    return httpx.Response(200)
            return httpx.Response(400, text="target rule not found\n")
        return httpx.Response(404, text="404 page not found\n")


class FakeTechnitium(_Fake):
    """Technitium DNS Server: POST form calls with ``token``; errors are HTTP 200 with status error."""

    def __init__(self, token: str = "tok", zones: tuple[str, ...] = ("lab.example",), version: str = "15.6") -> None:
        super().__init__()
        self.token, self.version = token, version
        self.zones: dict[str, list[dict]] = {z: [] for z in zones}
        self.denied = False  # the token's user has no rights on the zone
        self.forms: list[dict] = []
        self.urls: list[str] = []

    @staticmethod
    def _error(msg: str, status: str = "error") -> httpx.Response:
        return httpx.Response(200, json={"status": status, "errorMessage": msg})

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.urls.append(str(request.url))
        form = {k: v[0] for k, v in parse_qs(request.content.decode(), keep_blank_values=True).items()}
        self.forms.append(form)
        path = request.url.path
        if form.get("token") != self.token:
            return self._error("Invalid token or session expired.", "invalid-token")
        if path == "/api/user/session/get":
            return httpx.Response(200, json={"username": "proxer", "info": {"version": self.version}, "status": "ok"})
        if not path.startswith("/api/zones/records/"):
            return httpx.Response(404, text="not found")
        if self.denied:
            return self._error("Access was denied.")
        zone = form.get("zone", "")
        if zone not in self.zones:
            return self._error(f"No such zone was found for: {form.get('domain')}")
        recs, op = self.zones[zone], path.rsplit("/", 1)[1]
        name, rtype = form.get("domain", ""), form.get("type", "")
        rdata = {"ipAddress": form["ipAddress"]} if "ipAddress" in form else \
            {"cname": form["cname"]} if "cname" in form else {"text": form["text"]} if "text" in form else {}
        same = [r for r in recs if r["name"] == name and r["type"] == rtype]
        if op == "get":
            rows = recs if form.get("listZone") == "true" else [r for r in recs if r["name"] == name]
            out = [{k: v for k, v in r.items() if k != "comments" or v} for r in rows]
            return httpx.Response(200, json={"response": {"zone": {"name": zone, "type": "Primary"}, "records": out},
                                             "status": "ok"})
        if op == "add":
            if rtype == "CNAME" and same:
                return self._error("Record already exists. Use overwrite option if you wish to overwrite existing "
                                   "record.")
            if any(r["rData"] == rdata for r in same):
                return self._error("Cannot add record: record already exists.")
            rec = {"name": name, "type": rtype, "ttl": int(form.get("ttl") or 3600), "disabled": False,
                   "comments": form.get("comments", ""), "rData": rdata}
            recs.append(rec)
            return httpx.Response(200, json={"response": {"addedRecord": rec}, "status": "ok"})
        if op == "update":
            hit = next((r for r in same if rtype == "CNAME" or r["rData"] == {"ipAddress": form.get("ipAddress")}),
                       None)
            if hit is None:
                return self._error("Cannot update record: no such record exists.")
            hit["rData"] = {"cname": form["cname"]} if rtype == "CNAME" else \
                {"ipAddress": form.get("newIpAddress") or form["ipAddress"]}
            hit["ttl"] = int(form.get("ttl") or 3600)
            hit["comments"] = form.get("comments", "")
            return httpx.Response(200, json={"response": {"updatedRecord": hit}, "status": "ok"})
        if op == "delete":
            hit = next((r for r in same if rtype == "CNAME" or r["rData"] == rdata), None)
            if hit is None:
                return self._error("Cannot delete record: no such record exists.")
            recs.remove(hit)
            return httpx.Response(200, json={"response": {}, "status": "ok"})
        return httpx.Response(404, text="not found")


class FakeUnifi(_Fake):
    """A UniFi OS console: X-API-KEY; the official DNS policy API (Network 10.1+) and the v2 static-dns API."""

    SITE_ID = "88f7af54-98f8-306a-a1c7-c9349722b1f6"

    def __init__(self, key: str = "key", version: str = "10.1.84") -> None:
        super().__init__()
        self.key, self.version = key, version
        self.policies: list[dict] = []  # official
        self.static: list[dict] = []  # legacy
        self.forbidden = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("X-API-KEY") != self.key:
            return httpx.Response(401, json={"statusCode": 401, "statusName": "UNAUTHORIZED",
                                             "code": "api.authentication.invalid-credentials",
                                             "message": "Invalid credentials"})
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        v1, v2 = "/proxy/network/integration/v1", "/proxy/network/v2/api/site/default/static-dns"
        if path == f"{v1}/info":
            return httpx.Response(200, json={"applicationVersion": self.version})
        if self.forbidden:
            return httpx.Response(403, json={"statusCode": 403, "code": "api.authorization.forbidden",
                                             "message": "Insufficient permissions"})
        if path == f"{v1}/sites":
            return httpx.Response(200, json={"offset": 0, "limit": 200, "count": 1, "totalCount": 1, "data": [
                {"id": self.SITE_ID, "internalReference": "default", "name": "Default"}]})
        base = f"{v1}/sites/{self.SITE_ID}/dns/policies"
        official = tuple(int(x) for x in self.version.split(".")[:2]) >= (10, 1)
        if path.startswith(base) and official:
            rid = path[len(base) + 1:]
            if not rid and method == "GET":
                off, lim = int(request.url.params.get("offset", 0)), int(request.url.params.get("limit", 25))
                page = self.policies[off:off + lim]
                return httpx.Response(200, json={"offset": off, "limit": lim, "count": len(page),
                                                 "totalCount": len(self.policies), "data": page})
            if not rid and method == "POST":
                rec = {**body, "id": str(uuid.uuid4())}
                self.policies.append(rec)
                return httpx.Response(201, json=rec)
            hit = next((p for p in self.policies if p["id"] == rid), None)
            if hit is None:
                return httpx.Response(404, json={"statusCode": 404, "message": "Not found"})
            if method == "PUT":
                hit.clear()
                hit.update({**body, "id": rid})
                return httpx.Response(200, json=hit)
            if method == "DELETE":
                self.policies.remove(hit)
                return httpx.Response(200)
        if path.startswith(v2):
            rid = path[len(v2) + 1:]
            if not rid and method == "GET":
                return httpx.Response(200, json=list(self.static))
            if not rid and method == "POST":
                rec = {**body, "_id": uuid.uuid4().hex[:24]}
                self.static.append(rec)
                return httpx.Response(200, json=rec)
            hit = next((p for p in self.static if p["_id"] == rid), None)
            if hit is None:
                return httpx.Response(404, json={"code": "api.err.NotFound", "message": "not found"})
            if method == "PUT":
                hit.update(body)
                return httpx.Response(200, json=hit)
            if method == "DELETE":
                self.static.remove(hit)
                return httpx.Response(200)
        return httpx.Response(404, text="<html>404</html>")


class FakeCloudflare(_Fake):
    """Cloudflare API v4: Bearer token, /zones?name=, /zones/<id>/dns_records with pages."""

    ZONE_ID = "023e105f4ecef8ad9ca31a8372d0c353"

    def __init__(self, token: str = "cf-token", zone: str = "example.com") -> None:
        super().__init__()
        self.token, self.zone = token, zone
        self.records: list[dict] = []
        self.can_read_zones = True
        self.can_edit = True
        self.page_size: int | None = None  # force small pages

    @staticmethod
    def _fail(code: int, err: int, message: str) -> httpx.Response:
        return httpx.Response(code, json={"success": False, "errors": [{"code": err, "message": message}],
                                          "messages": [], "result": None})

    @staticmethod
    def _ok(result: object, **extra: object) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "errors": [], "messages": [], "result": result, **extra})

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return self._fail(401, 1000, "Invalid API Token")
        path, method, q = request.url.path, request.method, request.url.params
        body = json.loads(request.content) if request.content else {}
        if path == "/client/v4/zones":
            if not self.can_read_zones:
                return self._fail(403, 10000, "Authentication error")
            hits = [{"id": self.ZONE_ID, "name": self.zone, "status": "active"}] if q.get("name") == self.zone else []
            return self._ok(hits, result_info={"page": 1, "per_page": 20, "count": len(hits), "total_pages": 1})
        base = f"/client/v4/zones/{self.ZONE_ID}/dns_records"
        if not path.startswith(base):
            return self._fail(404, 7003, "No route for the URI")
        rid = path[len(base) + 1:]
        if method != "GET" and not self.can_edit:
            return self._fail(403, 10000, "Authentication error")
        if not rid and method == "GET":
            rows = [r for r in self.records if (not q.get("name") or r["name"] == q["name"])
                    and (not q.get("type") or r["type"] == q["type"])]
            per = self.page_size or int(q.get("per_page", 100))
            page = int(q.get("page", 1))
            return self._ok(rows[(page - 1) * per: page * per],
                            result_info={"page": page, "per_page": per, "total_count": len(rows),
                                         "total_pages": max(1, -(-len(rows) // per))})
        if not rid and method == "POST":
            if any(r["name"] == body["name"] and r["type"] == body["type"] and r["content"] == body["content"]
                   for r in self.records):
                return self._fail(400, 81058, "An identical record already exists.")
            cname = [r for r in self.records if r["name"] == body["name"]
                     and "CNAME" in (r["type"], body["type"]) and "TXT" not in (r["type"], body["type"])]
            if cname:
                return self._fail(400, 81053, "An A, AAAA, or CNAME record with that host already exists.")
            rec = {"id": uuid.uuid4().hex, "proxied": False, "comment": None, **body}
            self.records.append(rec)
            return self._ok(rec)
        hit = next((r for r in self.records if r["id"] == rid), None)
        if hit is None:
            return self._fail(404, 81044, "Record does not exist.")
        if method == "PATCH":
            hit.update(body)
            return self._ok(hit)
        if method == "DELETE":
            self.records.remove(hit)
            return httpx.Response(200, json={"result": {"id": rid}})
        return self._fail(405, 10405, "Method not allowed")
