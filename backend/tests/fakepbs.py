"""An in-memory Proxmox Backup Server 4 API (one datastore), served through httpx.MockTransport. The answers have
the shape a real 4.2 gives, errors are plain text."""
from __future__ import annotations

from urllib.parse import parse_qs

import httpx

GIB = 1024 ** 3


class FakePBS:
    USER, PASSWORD = "proxer@pbs", "server-password"

    def __init__(self, store: str = "backup"):
        self.store = store
        self.config: dict = {"name": store, "path": f"/mnt/datastore/{store}"}
        self.jobs: dict[str, list[dict]] = {"prune": [], "verify": []}
        self.perms: dict[str, dict] = {f"/datastore/{store}": {"Datastore.Audit": 1, "Datastore.Modify": 1}}
        self.calls: list[tuple[str, str, dict]] = []
        self.refuse: dict[str, tuple[int, str]] = {}  # path -> (status, text)
        self.down = False

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def writes(self) -> list[tuple[str, str]]:
        return [(m, p) for m, p, _ in self.calls if m != "GET" and p != "/access/ticket"]

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused", request=req)
        path = req.url.path.removeprefix("/api2/json")
        form = parse_qs(req.content.decode(), keep_blank_values=True) if req.content else {}
        data = {k: v if k == "delete" else v[0] for k, v in form.items()}
        self.calls.append((req.method, path, data))
        if path == "/access/ticket":
            if (data["username"], data["password"]) != (self.USER, self.PASSWORD):
                return httpx.Response(401, text="permission check failed.")
            return self.ok({"ticket": "PBS:ticket", "CSRFPreventionToken": "csrf", "username": self.USER})
        token = req.headers.get("Authorization") == f"PBSAPIToken={self.USER}!proxer:{self.PASSWORD}"
        cookie = req.headers.get("Cookie") == "PBSAuthCookie=PBS:ticket" and (
            req.method == "GET" or req.headers.get("CSRFPreventionToken") == "csrf")
        if not (token or cookie):
            return httpx.Response(401, text="authentication failed")
        if path in self.refuse:
            status, text = self.refuse[path]
            return httpx.Response(status, text=text)
        return self.route(req.method, path, data, req.url.params.get("verbose"))

    @staticmethod
    def ok(data) -> httpx.Response:
        return httpx.Response(200, json={"data": data})

    def route(self, method: str, path: str, data: dict, req_verbose: str | None) -> httpx.Response:  # noqa: C901 - a router
        st = self.store
        if method == "GET":
            job = {"store": st, "next-run": 1798000000}
            answers = {
                "/version": {"version": "4.2", "release": "16", "repoid": "abc"},
                "/access/permissions": self.perms,
                "/nodes/localhost/status": {"cpu": 0.1, "memory": {"total": 4 * GIB, "used": GIB}, "uptime": 60},
                f"/admin/datastore/{st}/status": {"total": 100 * GIB, "used": 20 * GIB, "avail": 80 * GIB,
                                                  "gc-status": {
                    "disk-bytes": 10 * GIB, "index-data-bytes": 50 * GIB}},
                f"/config/datastore/{st}": self.config,
                "/config/prune": self.jobs["prune"], "/config/verify": self.jobs["verify"],
                "/admin/gc": [{**job, "schedule": self.config.get("gc-schedule")}],
                "/admin/prune": [{**job, **j} for j in self.jobs["prune"]],
                "/admin/verify": [{**job, **j} for j in self.jobs["verify"]]}
            if path.endswith("/status") and "datastore" in path and req_verbose != "true":
                answers[path].pop("gc-status")
            if path in answers:
                return self.ok(answers[path])
        if method == "PUT" and path == f"/config/datastore/{st}":
            self.change(self.config, data)
            return self.ok(None)
        for kind, rows in self.jobs.items():
            if method == "POST" and path == f"/config/{kind}":
                if any(j["id"] == data["id"] for j in rows):
                    return httpx.Response(400, text=f"job '{data['id']}' already exists.")
                rows.append({})
                self.change(rows[-1], data)
                return self.ok(None)
            if method == "PUT" and path.startswith(f"/config/{kind}/"):
                self.change(next(j for j in rows if j["id"] == path.rsplit("/", 1)[1]), data)
                return self.ok(None)
        return httpx.Response(400, text=f"Path '/api2/json{path}' not found.")

    @staticmethod
    def change(row: dict, data: dict) -> None:
        for k in data.pop("delete", []):
            row.pop(k, None)
        for k, v in data.items():
            row[k] = {"true": True, "false": False}.get(v, int(v) if v.isdigit() else v)
