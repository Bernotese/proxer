"""TrueNAS: pools, disks and alerts to look at, datasets, volumes, NFS and SMB shares to manage (capability "nas").

API: the versioned JSON-RPC 2.0 API over WebSocket at ``wss://<host>/api/current``. The older REST API is
not used: it is gone in TrueNAS 27. Verified live against 25.10.9 and against the API documentation of
25.10 and 27.0 (api.truenas.com). ``current`` and not a pinned version: 25.10.9 answers
``pool.dataset.create`` on its older versions (/api/v25.10.0) with an internal error.

    auth.login_ex   {mechanism: "API_KEY_PLAIN", username, api_key} -> {response_type: SUCCESS | AUTH_ERR | ...}
    system.version, system.host_id, system.info, alert.list, update.status
    pool.query, disk.query, disk.temperatures, reporting.netdata_graphs, reporting.netdata_get_data
    pool.dataset.query | create | update              (delete is not used, and SHARING_ADMIN may not do it)
    sharing.nfs.query | create | update | delete      sharing.smb.query | create | update | delete
    service.query | update | control                  control is a job: core.get_jobs

TrueNAS revokes an API key that arrives unencrypted, so only https endpoints are accepted and nothing is
sent to any other. That does not protect the key behind a reverse proxy that forwards to TrueNAS over plain
http: TrueNAS sees the unencrypted part, revokes the key at once and answers EXPIRED. Later logins with a
revoked key can be answered with AUTH_ERR instead.

TrueNAS allows 20 logins a minute per address and closes a connection after 60 idle seconds: every
operation here uses one connection for all its calls.

Errors come as ``{"error": {"code", "message", "data": {"errname", "reason", "trace"}}}``. Only ``reason``
is shown; the trace is dropped.
"""
from __future__ import annotations

import asyncio
import html
import itertools
import json
import logging
import re
import socket
import ssl
import time
from collections.abc import Callable, Coroutine
from typing import Any
from urllib.parse import SplitResult, urlsplit

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus, WebSocketException

from ..models import Integration
from . import IntegrationError, register
from .http import MAX_DETAIL, connect_error, origin, tls_verify
from .nas import (
    COMPRESSION,
    GIB,
    Dataset,
    DatasetSpec,
    NasProvider,
    NfsShare,
    NfsWrite,
    Service,
    SmbShare,
    SmbShareSpec,
)

log = logging.getLogger(__name__)
CONNECT_TIMEOUT = 10.0
CALL_TIMEOUT = 60.0
JOB_TIMEOUT = 90.0
READ_TIMEOUT = 25.0  # one part of the overview
MAX_MESSAGE = 32 * 1024 * 1024
MIN_VERSION = (25, 10)
LOAD_WINDOW = 60  # seconds the utilisation is averaged over
MAX_DISKS = 200
SERVICES = {"nfs": "nfs", "smb": "cifs"}
PURPOSES = {"default": "DEFAULT_SHARE", "multiprotocol": "MULTIPROTOCOL_SHARE", "timemachine": "TIMEMACHINE_SHARE"}
PRESETS = {"generic": "GENERIC", "nfs": "NFS", "smb": "SMB", "multiprotocol": "MULTIPROTOCOL"}
DATASET_PROPS = ["used", "available", "quota", "volsize", "compression", "mountpoint"]
_FIELD_PREFIX = re.compile(r"\[E[A-Z]+\]\s*(?:[a-z_]+(?:\.[A-Za-z0-9_]+)+:\s*|None:\s*)?")
_TAG = re.compile(r"<[^>]+>")


def _date(value: Any) -> float | None:
    """TrueNAS' times ({"$date": <milliseconds>}) as epoch seconds."""
    ms = value.get("$date") if isinstance(value, dict) else None
    return ms / 1000 if isinstance(ms, int | float) else None


def _prop(entry: dict, name: str) -> Any:
    """The parsed value of a ZFS property."""
    p = entry.get(name)
    return p.get("parsed") if isinstance(p, dict) else None


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _plain(text: Any) -> str:
    """An alert's HTML as text."""
    return " ".join(html.unescape(_TAG.sub(" ", str(text or ""))).split())[:1000]


class Rpc:
    """One session: connects on creation, calls one method at a time. For one thread at a time, and not from
    inside a running event loop."""

    def __init__(self, integration: Integration, redact: list[str | None]):
        self.origin = origin(integration.endpoint)
        self.redact = [s for s in redact if s and len(s) >= 4]
        self._ids = itertools.count(1)
        u = urlsplit(self.origin)
        verify = tls_verify(integration)
        ctx = verify if isinstance(verify, ssl.SSLContext) else ssl.create_default_context()
        if verify is False:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        # The asyncio client on a loop of its own, never the library's threaded one: that one reads and writes
        # the same TLS socket from two threads, and a server's TLS 1.3 session ticket can then block both.
        self._loop = asyncio.new_event_loop()
        try:
            self._ws = self._run(self._connect(u, ctx), CONNECT_TIMEOUT)
        except InvalidStatus as e:
            code = e.response.status_code
            raise IntegrationError(f"{self.origin} has no TrueNAS API at /api/current (HTTP {code}): is it a TrueNAS "
                                   f"{MIN_VERSION[0]}.{MIN_VERSION[1]} or newer?", kind="not_found",
                                   status=code) from e
        except TimeoutError as e:
            raise IntegrationError(f"{self.origin} did not answer in time (timeout)", kind="timeout") from e
        except (OSError, WebSocketException) as e:
            if isinstance(e, InvalidHandshake) and not isinstance(e.__cause__, OSError):
                raise IntegrationError(f"{self.origin} does not speak the TrueNAS API (no WebSocket)",
                                       kind="api") from e
            raise connect_error(self.origin, e) from e
        except ValueError as e:
            raise IntegrationError(f"{self.origin} answers with a redirect, which Proxer does not follow: enter the "
                                   "address it leads to as the endpoint", kind="redirect") from e
        finally:
            if not hasattr(self, "_ws"):
                self._loop.close()

    async def _connect(self, u: SplitResult, ctx: ssl.SSLContext) -> ClientConnection:
        # An own socket: the library then refuses to follow a redirect (ValueError)
        sock = await asyncio.to_thread(socket.create_connection, (u.hostname or "", u.port or 443), CONNECT_TIMEOUT)
        sock.setblocking(False)
        try:
            return await connect(f"wss://{self.origin.split('://', 1)[1]}/api/current", sock=sock, ssl=ctx,
                                 server_hostname=u.hostname, open_timeout=CONNECT_TIMEOUT, close_timeout=2,
                                 max_size=MAX_MESSAGE, proxy=None, ping_interval=None).__aenter__()
        except BaseException:
            sock.close()
            raise

    def _run(self, what: Coroutine[Any, Any, Any], timeout: float) -> Any:
        return self._loop.run_until_complete(asyncio.wait_for(what, timeout))

    def close(self) -> None:
        if self._loop.is_closed():
            return
        try:
            self._run(self._ws.close(), 5)
        except (OSError, TimeoutError, WebSocketException) as e:
            log.debug("TrueNAS %s: close failed: %s", self.origin, type(e).__name__)
        finally:
            self._loop.run_until_complete(self._loop.shutdown_default_executor())
            self._loop.close()

    def clean(self, text: str) -> str:
        text = " ".join(str(text).split())
        for s in self.redact:
            text = text.replace(s, "***")
        return text[:MAX_DETAIL]

    def call(self, method: str, *params: Any, what: str = "", timeout: float = CALL_TIMEOUT) -> Any:
        """The result of one method. ``what`` names the operation in an error message."""
        call_id = next(self._ids)
        what = what or method
        end = time.monotonic() + timeout
        try:
            self._run(self._ws.send(json.dumps({"jsonrpc": "2.0", "id": call_id, "method": method,
                                                "params": list(params)})), timeout)
            while True:
                msg = json.loads(self._run(self._ws.recv(), max(0.0, end - time.monotonic())))
                # anything else is a notification, or the late answer of a call that timed out
                if isinstance(msg, dict) and msg.get("id") == call_id:
                    break
        except TimeoutError as e:
            raise IntegrationError(f"{what}: {self.origin} did not answer in time (timeout)", kind="timeout") from e
        except ConnectionClosed as e:
            raise IntegrationError(f"{what}: {self.origin} closed the connection", kind="connect") from e
        except ValueError as e:
            raise IntegrationError(f"{what}: {self.origin} answered with something that is not JSON",
                                   kind="api") from e
        except OSError as e:
            raise connect_error(self.origin, e) from e
        if "error" in msg:
            raise self._error(msg["error"], what)
        return msg.get("result")

    def job(self, method: str, *params: Any, what: str = "") -> Any:
        """Run a method that is a job on TrueNAS and wait for its result. (core.job_wait would not wait here:
        it is a job itself, so over the API it only answers with one more job id.)"""
        what = what or method
        job_id = self.call(method, *params, what=what)
        end = time.monotonic() + JOB_TIMEOUT
        while True:
            rows = self.call("core.get_jobs", [["id", "=", job_id]], what=what)
            state = rows[0]["state"] if rows else "gone"
            if state == "SUCCESS":
                return rows[0].get("result")
            if state not in ("RUNNING", "WAITING"):
                reason = _FIELD_PREFIX.sub("", str((rows[0].get("error") if rows else "") or f"the job is {state}"))
                raise IntegrationError(f"{what}: {self.clean(reason)}")
            if time.monotonic() > end:
                raise IntegrationError(f"{what}: not finished after {JOB_TIMEOUT:.0f} seconds; look at it in TrueNAS")
            time.sleep(0.3)

    def _error(self, err: Any, what: str) -> IntegrationError:
        err = err if isinstance(err, dict) else {}
        data = err.get("data") if isinstance(err.get("data"), dict) else {}
        name = str(data.get("errname") or "")
        reason = str(data.get("reason") or err.get("message") or "unknown error")
        if name in ("EACCES", "EPERM") or "Not authorized" in reason:
            return IntegrationError(f"the API key lacks the permission for {what}", kind="permission")
        text = self.clean(_FIELD_PREFIX.sub("", reason))
        if "rate limit" in reason.lower():
            return IntegrationError(f"{self.origin} limits logins right now; try again in a minute", kind="rate")
        gone = name == "ENOENT" or "[ENOENT]" in reason
        return IntegrationError(f"{what}: {text}", kind="not_found" if gone else "api")


@register
class TrueNAS(NasProvider):
    type = "truenas"
    label = "TrueNAS"
    products = ("TrueNAS 25.10 or newer (Community Edition or Enterprise). Shows pools, disks, alerts and "
                "utilisation; manages datasets, volumes, NFS and SMB shares. Creating pools, users and permissions "
                "and deleting datasets stay in the TrueNAS web interface.")
    credentials_help = ("The API key as the secret, and as the user name the TrueNAS user it belongs to (in TrueNAS: "
                        "Credentials > Users, then the user's API keys). A user of its own for Proxer is best. "
                        "Do not connect through a reverse proxy that forwards to TrueNAS over http: TrueNAS then "
                        "revokes the key at the first test.")
    permissions = ("The role Sharing Admin (SHARING_ADMIN) to manage datasets and shares; it cannot delete "
                   "datasets. To only look at the NAS, Readonly Admin (READONLY_ADMIN) is enough.")
    needs_username = True
    default_endpoint = "https://truenas.lab.example"
    https_only = True

    def __init__(self, integration: Integration, secret: str | None, username: str | None,
                 transport: httpx.BaseTransport | None = None):
        super().__init__(integration, secret, username, transport)
        self._rpc: Rpc | None = None
        self.version = ""

    def close(self) -> None:
        if self._rpc is not None:
            self._rpc.close()
            self._rpc = None

    # --- login ------------------------------------------------------------------------------------
    @property
    def rpc(self) -> Rpc:
        """The session, logged in on first use."""
        if self._rpc is None:
            if not self.secret or not self.username:
                raise IntegrationError("TrueNAS needs a user name and that user's API key", kind="config")
            rpc = Rpc(self.integration, [self.secret])
            try:
                self._login(rpc)
            except BaseException:
                rpc.close()
                raise
            self._rpc = rpc
        return self._rpc

    def _login(self, rpc: Rpc) -> None:
        r = rpc.call("auth.login_ex", {"mechanism": "API_KEY_PLAIN", "username": self.username,
                                       "api_key": self.secret}, what="the login")
        answer = str(r.get("response_type") if isinstance(r, dict) else r)
        if answer != "SUCCESS":
            refused = f"TrueNAS refused the API key for the user {self.username}"
            why = {"EXPIRED": "the API key has expired or TrueNAS revoked it. TrueNAS revokes a key that reaches it "
                              "unencrypted, for example through a reverse proxy that forwards over http. First use "
                              "the https address of TrueNAS itself or make the proxy forward over https, then "
                              "create a new key",
                   "AUTH_ERR": f"{refused}: the key must belong to this user and must not be revoked",
                   "DENIED": f"the user {self.username} may not use the API"}.get(answer, refused)
            raise IntegrationError(why, kind="auth")
        self.version = str(rpc.call("system.version", what="reading the version") or "")
        m = re.search(r"(\d+)\.(\d+)", self.version)
        if m and (int(m[1]), int(m[2])) < MIN_VERSION:
            raise IntegrationError(f"{self.version} is too old: Proxer needs TrueNAS {MIN_VERSION[0]}.{MIN_VERSION[1]} "
                                   "or newer", kind="config")

    def test(self) -> str:
        pools = self.list_pools()
        number = self.version.removeprefix("TrueNAS-").removeprefix("SCALE-")
        return f"TrueNAS {number} reachable, " + (f"pool{'s' if len(pools) > 1 else ''} {', '.join(pools)}" if pools
                                                  else "no pool yet")

    def nas_id(self) -> str:
        return str(self.rpc.call("system.host_id", what="reading the system id") or "")

    # --- overview ---------------------------------------------------------------------------------
    def overview(self) -> dict[str, Any]:
        rpc = self.rpc  # a login problem is the whole overview's error, not a note
        out: dict[str, Any] = {"version": self.version, "notes": []}

        def part(name: str, read: Callable[[], Any]) -> None:
            try:
                out[name] = read()
            except IntegrationError as e:
                if e.kind == "connect":
                    raise
                out[name] = None
                out["notes"].append(str(e))
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                # an answer of another shape (a newer version) costs this part, not the page
                log.warning("TrueNAS %s: %s not understood: %s", rpc.origin, name, type(e).__name__)
                out[name] = None
                out["notes"].append(f"{name}: the answer of this TrueNAS version was not understood")

        part("system", self._system)
        part("pools", self._pools)
        part("disks", self._disks)
        part("alerts", self._alerts)
        part("load", lambda: self._load((out.get("system") or {}).get("now")))
        part("update", self._update)
        return out

    def update_status(self) -> dict[str, Any]:
        self.rpc  # noqa: B018 - logs in, which reads the version
        try:
            update = self._update()
        except IntegrationError as e:  # the version is known all the same
            update = {"available": None, "url": None, "error": str(e)}
        return {"version": self.version, "update": update}

    def _read(self, method: str, *params: Any, what: str) -> Any:
        return self.rpc.call(method, *params, what=what, timeout=READ_TIMEOUT)

    def _system(self) -> dict:
        s = self._read("system.info", what="reading the system information")
        return {"hostname": s["hostname"], "model": s.get("system_product"), "cpu": s.get("model"),
                "cores": s.get("cores"), "memory": s.get("physmem"), "ecc": s.get("ecc_memory"),
                "uptime": s.get("uptime_seconds"), "loadavg": list(s.get("loadavg") or []),
                "now": _date(s.get("datetime"))}

    def _pools(self) -> list[dict]:
        roots = {d.name: d for d in self.list_datasets()}
        out = []
        for p in self._read("pool.query", what="reading the pools"):
            scan = p.get("scan") or {}
            root = roots.get(p["name"])
            out.append({
                "name": p["name"], "status": p.get("status"), "healthy": bool(p.get("healthy")),
                "warning": bool(p.get("warning")), "detail": p.get("status_detail"),
                # what can be stored, after parity: the numbers of the root dataset, not the raw ones
                "used": root.used if root else None, "available": root.available if root else None,
                "raw_size": p.get("size"), "raw_allocated": p.get("allocated"),
                "fragmentation": _int(p.get("fragmentation")),
                "scan": {"kind": str(scan["function"]).lower(), "state": str(scan.get("state") or "").lower(),
                         "percentage": scan.get("percentage"), "errors": scan.get("errors"),
                         "ended": _date(scan.get("end_time"))} if scan.get("function") else None})
        return sorted(out, key=lambda p: p["name"])

    def _disks(self) -> list[dict]:
        disks = self._read("disk.query", [], {"extra": {"pools": True}}, what="reading the disks")
        try:
            temps = self._read("disk.temperatures", what="reading the disk temperatures") or {}
        except IntegrationError as e:
            log.info("TrueNAS %s: no disk temperatures: %s", self.rpc.origin, e)
            temps = {}
        out = [{"name": d["name"], "model": (d.get("model") or "").replace("_", " "), "serial": d.get("serial"),
                "size": d.get("size"), "type": d.get("type"), "pool": d.get("pool"),
                "temperature": temps.get(d["name"])} for d in disks]
        return sorted(out, key=lambda d: (d["pool"] or "~", d["name"]))[:MAX_DISKS]

    def alerts(self) -> list[dict[str, Any]]:
        try:
            return self._alerts()
        except (KeyError, TypeError, ValueError, AttributeError) as e:  # an answer of another shape (a newer version)
            raise IntegrationError(f"alerts: the answer of this TrueNAS version was not understood "
                                   f"({type(e).__name__})") from e

    def _alerts(self) -> list[dict]:
        out = [{"id": a.get("uuid"), "level": str(a.get("level") or "").lower(),
                "text": _plain(a.get("formatted") or a.get("text")), "since": _date(a.get("datetime"))}
               for a in self._read("alert.list", what="reading the alerts") if not a.get("dismissed")]
        return sorted(out, key=lambda a: -(a["since"] or 0))[:100]

    def _load(self, now: float | None) -> dict:
        """CPU, memory and disk throughput, averaged over the last minute (the clock is the NAS's)."""
        graphs = {g["name"]: g for g in self._read("reporting.netdata_graphs", what="reading the utilisation")}
        ids = list((graphs.get("disk") or {}).get("identifiers") or [])[:MAX_DISKS]
        end = int(now or time.time()) - 3
        rows = self._read("reporting.netdata_get_data",
                          [{"name": "cpu"}, {"name": "memory"}, *({"name": "disk", "identifier": i} for i in ids)],
                          {"start": end - LOAD_WINDOW, "end": end, "aggregate": True}, what="reading the utilisation")
        cpu = memory = None
        disks: dict[str, dict] = {}
        for r in rows:
            mean = (r.get("aggregations") or {}).get("mean") or {}
            if r["name"] == "cpu":
                cpu = mean.get("cpu")
            elif r["name"] == "memory":
                memory = mean.get("available")
            else:  # "sda | Type: HDD | Model: ... | Serial: ..."; KiB/s
                disks[str(r["identifier"]).split(" | ")[0]] = {
                    "read": round((mean.get("reads") or 0) * 1024), "write": round((mean.get("writes") or 0) * 1024)}
        return {"cpu": cpu, "memory_available": memory, "disks": disks, "seconds": LOAD_WINDOW}

    def _update(self) -> dict:
        u = self._read("update.status", what="looking for updates")
        if u.get("code") != "NORMAL":
            reason = (u.get("error") or {}).get("reason")
            return {"available": None, "url": None, "error": self.rpc.clean(reason or "the update check failed")}
        new = (u.get("status") or {}).get("new_version") or {}
        url = (new.get("release_notes_url") or "") if new else ""
        return {"available": new.get("version"), "url": url if url.startswith("https://") else None, "error": None}

    # --- datasets and volumes ---------------------------------------------------------------------
    def list_pools(self) -> list[str]:
        return sorted(p["name"] for p in self.rpc.call("pool.query", what="reading the pools"))

    def list_datasets(self) -> list[Dataset]:
        rows = self.rpc.call("pool.dataset.query", [], {"extra": {"flat": True, "properties": DATASET_PROPS}},
                             what="reading the datasets")
        out = []
        for d in rows:
            volume = d.get("type") == "VOLUME"
            comp = d.get("compression") or {}
            value = str(comp.get("value") or "").lower()
            note = d.get("comments") or (d.get("user_properties") or {}).get("comments") or {}
            mount = d.get("mountpoint")
            out.append(Dataset(
                name=d["id"], kind="volume" if volume else "filesystem",
                comment=str(note.get("value") or "") if note.get("source") == "LOCAL" else "",
                compression=value if comp.get("source") == "LOCAL" else "inherit",
                quota=_int(_prop(d, "quota")), size=_int(_prop(d, "volsize")), used=_int(_prop(d, "used")),
                available=_int(_prop(d, "available")), mountpoint=mount if isinstance(mount, str) else None,
                encrypted=bool(d.get("encrypted")), locked=bool(d.get("locked"))))
        return sorted(out, key=lambda d: d.name)

    def create_dataset(self, spec: DatasetSpec) -> None:
        # the comment also when it is empty: a dataset without one of its own shows its parent's
        data: dict[str, Any] = {"name": spec.name, "compression": spec.compression.upper(), "comments": spec.comment}
        if spec.kind == "volume":
            data.update(type="VOLUME", volsize=(spec.size_gib or 0) * GIB, sparse=spec.sparse)
        else:
            data.update(type="FILESYSTEM", share_type=PRESETS[spec.preset])
            if spec.quota_gib:
                data["quota"] = spec.quota_gib * GIB
        self.rpc.call("pool.dataset.create", data, what=f"creating {spec.name}")

    def update_dataset(self, spec: DatasetSpec, fields: list[str]) -> None:
        values = {"comment": ("comments", spec.comment),
                  "compression": ("compression", spec.compression.upper()),
                  "quota_gib": ("quota", (spec.quota_gib or 0) * GIB), "size_gib": ("volsize",
                                                                                  (spec.size_gib or 0) * GIB)}
        data = dict(values[f] for f in fields)
        if data:
            self.rpc.call("pool.dataset.update", spec.name, data, what=f"changing {spec.name}")

    # --- shares -----------------------------------------------------------------------------------
    def list_nfs(self) -> list[NfsShare]:
        out = []
        for s in self.rpc.call("sharing.nfs.query", what="reading the NFS shares"):
            unmapped = []
            access, user, group = "squash", None, None
            if s.get("mapall_user") or s.get("mapall_group"):
                access, user, group = "all", s.get("mapall_user"), s.get("mapall_group")
            elif s.get("maproot_user") == "root":
                access = "root"
            elif s.get("maproot_user") or s.get("maproot_group"):
                access = f"root as {s.get('maproot_user') or s.get('maproot_group')}"
            if s.get("security"):
                unmapped.append("security " + ", ".join(s["security"]))
            if s.get("expose_snapshots"):
                unmapped.append("snapshots are visible")
            out.append(NfsShare(id=s["id"], path=s["path"], comment=s.get("comment") or "",
                                hosts=list(s.get("hosts") or []), networks=list(s.get("networks") or []),
                                readonly=bool(s.get("ro")), access=access, map_user=user, map_group=group,
                                enabled=bool(s.get("enabled")), unmapped=unmapped))
        return out

    @staticmethod
    def _nfs(share: NfsWrite) -> dict[str, Any]:
        root = "root" if share.access == "root" else None
        everyone = share.access == "all"
        return {"path": share.path, "comment": share.comment, "hosts": share.hosts, "networks": share.networks,
                "ro": share.readonly, "enabled": share.enabled, "maproot_user": root, "maproot_group": root,
                "mapall_user": share.map_user if everyone else None,
                "mapall_group": share.map_group if everyone else None}

    def create_nfs(self, share: NfsWrite) -> int:
        return int(self.rpc.call("sharing.nfs.create", self._nfs(share),
                                 what=f"creating the NFS share {share.path}")["id"])

    def update_nfs(self, share_id: int, share: NfsWrite) -> None:
        self.rpc.call("sharing.nfs.update", share_id, self._nfs(share), what=f"changing the NFS share {share.path}")

    def list_smb(self) -> list[SmbShare]:
        words = {v: k for k, v in PURPOSES.items()}
        out = []
        for s in self.rpc.call("sharing.smb.query", what="reading the SMB shares"):
            purpose = str(s.get("purpose") or "")
            options = s.get("options") or {}
            unmapped = [f"{label} {', '.join(options[key])}" for key, label in
                        (("hostsallow", "allowed hosts"), ("hostsdeny", "denied hosts")) if options.get(key)]
            if s.get("access_based_share_enumeration"):
                unmapped.append("access based share enumeration")
            if (s.get("audit") or {}).get("enable"):
                unmapped.append("auditing")
            out.append(SmbShare(id=s["id"], name=s["name"], path=s["path"], comment=s.get("comment") or "",
                                readonly=bool(s.get("readonly")), browsable=bool(s.get("browsable", True)),
                                purpose=words.get(purpose, purpose.lower()), enabled=bool(s.get("enabled")),
                                unmapped=unmapped))
        return out

    @staticmethod
    def _smb(share: SmbShareSpec) -> dict[str, Any]:
        return {"name": share.name, "path": share.path, "comment": share.comment, "readonly": share.readonly,
                "browsable": share.browsable, "enabled": share.enabled}

    def create_smb(self, share: SmbShareSpec) -> int:
        return int(self.rpc.call("sharing.smb.create", {**self._smb(share), "purpose": PURPOSES[share.purpose]},
                                 what=f"creating the SMB share {share.name}")["id"])

    def update_smb(self, share_id: int, share: SmbShareSpec) -> None:
        self.rpc.call("sharing.smb.update", share_id, self._smb(share), what=f"changing the SMB share {share.name}")

    def delete_share(self, protocol: str, share_id: int) -> None:
        try:
            self.rpc.call(f"sharing.{protocol}.delete", share_id,
                          what=f"removing the {protocol.upper()} share #{share_id}")
        except IntegrationError as e:
            if e.kind != "not_found":
                raise

    # --- services ---------------------------------------------------------------------------------
    def services(self) -> dict[str, Service]:
        rows = self.rpc.call("service.query", [["service", "in", list(SERVICES.values())]],
                             what="reading the services")
        by_name = {s["service"]: s for s in rows}
        return {p: Service(p, by_name[n].get("state") == "RUNNING", bool(by_name[n].get("enable")))
                for p, n in SERVICES.items() if n in by_name}

    def start_service(self, protocol: str) -> None:
        name, what = SERVICES[protocol], f"starting the {protocol.upper()} service"
        self.rpc.call("service.update", name, {"enable": True}, what=what)
        if self.rpc.job("service.control", "START", name, {}, what=what) is False:
            raise IntegrationError(f"{what}: it does not run afterwards; look at it in TrueNAS", kind="api")


assert set(COMPRESSION) == {"inherit", "off", "lz4", "zstd"}
