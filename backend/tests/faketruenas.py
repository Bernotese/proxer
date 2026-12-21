"""A fake TrueNAS: the JSON-RPC API of 25.10 over a real WebSocket with TLS on 127.0.0.1, as far as
proxer/integrations/truenas.py uses it. Answers, error shapes and rules were taken from a real 25.10.9."""
from __future__ import annotations

import asyncio
import copy
import json
import ssl
import threading
from http import HTTPStatus

from websockets.asyncio.server import serve

GIB = 1024 ** 3


class RpcError(Exception):
    def __init__(self, reason: str, errname: str = "EINVAL"):
        super().__init__(reason)
        self.errname = errname


def prop(value, source="LOCAL"):
    return {"parsed": value, "rawvalue": str(value), "value": str(value), "source": source}


class FakeTrueNAS:
    KEY = "1-abcdefghijklmnopqrstuvwxyz0123456789"

    def __init__(self, cert_file: str, version: str = "25.10.9"):
        self.version, self.host_id = version, "f" * 64
        self.role = "SHARING_ADMIN"
        self.login_answer = "SUCCESS"
        self.redirect: str | None = None
        self.pools = ["tank"]
        self.datasets: dict[str, dict] = {}
        self.nfs: dict[int, dict] = {}
        self.smb: dict[int, dict] = {}
        self.running = {"nfs": False, "cifs": False}
        self.boot = {"nfs": False, "cifs": False}
        self.jobs: dict[int, dict] = {}
        self.fail: dict[str, RpcError] = {}  # method -> its error
        self.answers: dict[str, object] = {}  # method -> a fixed result
        self.calls: list[tuple[str, list]] = []
        self.paths: list[str] = []
        self.next_id = 1
        self.add("tank")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert_file)
        ready = threading.Event()

        async def main():
            self.stop = asyncio.Event()
            async with serve(self._session, "127.0.0.1", 0, ssl=ctx, process_request=self._request) as server:
                self.port = server.sockets[0].getsockname()[1]
                self.loop = asyncio.get_running_loop()
                ready.set()
                await self.stop.wait()

        self.thread = threading.Thread(target=asyncio.run, args=(main(),), daemon=True)
        self.thread.start()
        assert ready.wait(10)

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.stop.set)
        self.thread.join(10)

    # --- setup and what tests look at -------------------------------------------------------------
    def add(self, name: str, kind: str = "FILESYSTEM", comments: str = "", size: int = 0, quota: int = 0,
            compression: str | None = None) -> None:
        self.datasets[name] = {"type": kind, "comments": comments, "volsize": size, "quota": quota,
                               "compression": compression}

    def changed(self) -> list[str]:
        """The methods that changed something, in order."""
        return [m for m, _ in self.calls if m.rsplit(".", 1)[1] in ("create", "update", "delete", "control")]

    # --- protocol -----------------------------------------------------------------------------------
    def _request(self, connection, request):
        self.paths.append(request.path)
        if self.redirect:
            r = connection.respond(HTTPStatus.FOUND, "")
            r.headers["Location"] = self.redirect
            return r
        if request.path != "/api/current":
            return connection.respond(HTTPStatus.NOT_FOUND, "")
        return None

    async def _session(self, ws) -> None:
        authed = False
        async for raw in ws:
            msg = json.loads(raw)
            method, params = msg["method"], msg["params"]
            out = {"jsonrpc": "2.0", "id": msg["id"]}
            try:
                if method == "auth.login_ex":
                    ok = params[0] == {"mechanism": "API_KEY_PLAIN", "username": "proxer", "api_key": self.KEY}
                    answer = self.login_answer if ok else "AUTH_ERR"
                    if self.fail.get(method):
                        raise self.fail[method]
                    authed = answer == "SUCCESS"
                    out["result"] = {"response_type": answer}
                elif not authed:
                    raise RpcError("[ENOTAUTHENTICATED] Not authenticated", "ENOTAUTHENTICATED")
                else:
                    self.calls.append((method, copy.deepcopy(params)))
                    if method in self.fail:
                        raise self.fail[method]
                    # a notification in between must not confuse the client
                    await ws.send(json.dumps({"jsonrpc": "2.0", "method": "collection_update", "params": {}}))
                    out["result"] = self.answers[method] if method in self.answers else \
                        getattr(self, "do_" + method.replace(".", "_"))(*params)
            except RpcError as e:
                out["error"] = {"code": -32001, "message": "Method call error",
                                "data": {"error": 22, "errname": e.errname, "reason": str(e),
                                         "trace": {"formatted": "Traceback: SECRET-TRACE"}}}
            await ws.send(json.dumps(out))

    # --- methods --------------------------------------------------------------------------------------
    def do_system_version(self):
        return f"TrueNAS-{self.version}"

    def do_system_host_id(self):
        return self.host_id

    def do_system_info(self):
        return {"hostname": "nas", "physmem": 32 * GIB, "model": "CPU", "cores": 8, "loadavg": [0.1, 0.2, 0.3],
                "uptime_seconds": 1000.5, "system_product": "Box", "ecc_memory": True,
                "datetime": {"$date": 1_800_000_000_000}}

    def do_pool_query(self):
        return [{"name": p, "status": "ONLINE", "healthy": True, "warning": False, "status_detail": None,
                 "size": 12 * GIB, "allocated": GIB, "free": 11 * GIB, "fragmentation": "3",
                 "scan": {"function": "SCRUB", "state": "FINISHED", "percentage": 100.0, "errors": 0,
                          "end_time": {"$date": 1_799_000_000_000}}} for p in self.pools]

    def do_disk_query(self, filters, options):
        return [{"name": "sdb", "serial": "S1", "model": "WDC_RED", "size": 4 * GIB, "type": "HDD", "pool": "tank"},
                {"name": "sda", "serial": "S0", "model": None, "size": GIB, "type": "SSD", "pool": None}]

    def do_disk_temperatures(self):
        return {"sdb": 34, "sda": None}

    def do_alert_list(self):
        return [{"level": "WARNING", "formatted": "Pool <b>tank</b> is &gt; 80% full.<br>", "text": "x",
                 "dismissed": False, "datetime": {"$date": 1_799_999_000_000}},
                {"level": "INFO", "formatted": "gone", "text": "gone", "dismissed": True, "datetime": None}]

    def do_update_status(self):
        return {"code": "NORMAL", "error": None, "status": {
            "current_version": {}, "new_version": {"version": "25.10.10", "release_notes_url": "https://example.com/n"}}}

    def do_reporting_netdata_graphs(self):
        return [{"name": "cpu", "identifiers": None}, {"name": "disk", "identifiers": ["sdb | Type: HDD"]}]

    def do_reporting_netdata_get_data(self, graphs, query):
        if query["end"] - query["start"] != 60 or not ("system.info" in self.answers
                                                       or abs(query["end"] - 1_800_000_000) < 60):
            raise RpcError("the window has to follow the clock of the NAS")
        mean = {"cpu": {"cpu": 12.5}, "memory": {"available": 8 * GIB}, "disk": {"reads": 2, "writes": 1}}
        return [{"name": g["name"], "identifier": g.get("identifier"),
                 "aggregations": {"mean": mean[g["name"]]}} for g in graphs]

    def do_pool_dataset_query(self, filters, options):
        assert options["extra"]["flat"] is True
        out = []
        for name, d in self.datasets.items():
            row = {"id": name, "name": name, "type": d["type"], "encrypted": False, "locked": d.get("locked", False),
                   "mountpoint": f"/mnt/{name}" if d["type"] == "FILESYSTEM" else None, "children": [],
                   "used": prop(1000), "available": prop(8 * GIB), "user_properties": {},
                   "compression": prop(d["compression"], "LOCAL") if d["compression"] else prop("LZ4", "INHERITED")}
            row["volsize" if d["type"] == "VOLUME" else "quota"] = prop(d["volsize"] or d["quota"])
            # like 25.10: a comment that comes from the parent is reported as LOCAL too
            note, up = d["comments"], name
            while note is None and "/" in up:
                up = up.rsplit("/", 1)[0]
                note = self.datasets[up]["comments"]
            if note is not None:
                row["user_properties"]["comments"] = prop(note)
            out.append(row)
        return out

    def do_pool_dataset_create(self, data):
        name, parent = data["name"], data["name"].rsplit("/", 1)[0]
        if parent not in self.datasets:
            raise RpcError(f"[EINVAL] pool_dataset_create.name: Parent dataset ({parent}) does not exist")
        comp = data["compression"]
        self.datasets[name] = {"type": data["type"], "comments": data.get("comments"),
                               "volsize": data.get("volsize", 0), "quota": data.get("quota", 0),
                               "compression": None if comp == "INHERIT" else comp}
        return {"id": name}

    def do_pool_dataset_update(self, name, data):
        for k, v in data.items():
            self.datasets[name][k] = None if k == "compression" and v == "INHERIT" else v
        return {"id": name}

    def _share(self, table: dict, data: dict, key: str) -> dict:
        if data["path"].removeprefix("/mnt/") not in self.datasets:
            raise RpcError(f"[ENOENT] Path {data['path']} not found")
        i = self.next_id
        self.next_id += 1
        table[i] = {"id": i, **data}
        return table[i]

    def do_sharing_nfs_query(self):
        return list(self.nfs.values())

    def do_sharing_nfs_create(self, data):
        return self._share(self.nfs, {"security": [], "expose_snapshots": False, **data}, "path")

    def do_sharing_nfs_update(self, i, data):
        self.nfs[i].update(data)
        return self.nfs[i]

    def do_sharing_nfs_delete(self, i):
        if i not in self.nfs:
            raise RpcError(f"[ENOENT] None: SharingNFS {i} does not exist", "ENOENT")
        return bool(self.nfs.pop(i))

    def do_sharing_smb_query(self):
        return list(self.smb.values())

    def do_sharing_smb_create(self, data):
        if any(s["name"].lower() == data["name"].lower() for s in self.smb.values()):
            raise RpcError("[EINVAL] sharingsmb_create.name: Share names are case-insensitive and must be unique")
        return self._share(self.smb, {"options": {}, "audit": {"enable": False}, **data}, "name")

    def do_sharing_smb_update(self, i, data):
        self.smb[i].update(data)
        return self.smb[i]

    def do_sharing_smb_delete(self, i):
        return bool(self.smb.pop(i))

    def do_service_query(self, filters):
        return [{"service": s, "enable": self.boot[s], "state": "RUNNING" if self.running[s] else "STOPPED"}
                for s in self.running]

    def do_service_update(self, name, data):
        self.boot[name] = data["enable"]
        return True

    def do_service_control(self, verb, name, options):
        self.jobs[7] = {"id": 7, "state": "RUNNING", "result": None, "error": None, "polls": 0, "service": name}
        return 7

    def do_core_get_jobs(self, filters):
        job = self.jobs[filters[0][2]]
        job["polls"] += 1
        if job["polls"] > 1:  # a client that does not wait sees the service stopped
            self.running[job["service"]] = True
            job.update(state="SUCCESS", result=True)
        return [job]
