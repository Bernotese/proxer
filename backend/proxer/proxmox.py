"""Read-only view of what is actually running on Proxmox.

The spec in ``vms/*.yaml`` is what *should* exist. This module asks the Proxmox API what
*does* exist (running state, CPU, memory, guest IPs) so the UI can show both side by side.
The client below is also what the engine (``proxer.engine``) uses to write.

Authentication uses an API token (``PROXMOX_VE_API_TOKEN`` in
``/etc/proxer/secrets.env``, format ``user@realm!tokenid=secret``).
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from .models import VM, Settings

log = logging.getLogger(__name__)

TOKEN_VAR = "PROXMOX_VE_API_TOKEN"
# The token is bound to this endpoint: Proxer sends it nowhere else, whatever proxer.yaml says
# (security review #1). Written by the installer, `proxer trust`, or pinned once on first start.
ENDPOINT_VAR = "PROXMOX_VE_ENDPOINT"
# PEM file with the CA (or the node certificate itself) that the Proxmox API must present.
CA_VAR = "PROXMOX_VE_CA"
CA_FILE = "pve-ca.pem"
FAILED_TTL = 10.0  # seconds before StatusService.cluster asks a Proxmox again that did not answer


def norm_endpoint(url: str) -> str:
    base = url.strip().rstrip("/")
    if base.endswith("/api2/json"):
        base = base[: -len("/api2/json")]
    return base.lower()


def tls_context(cafile: str | Path) -> ssl.SSLContext:
    """Verify against this CA, or against a pinned node certificate (partial chains are accepted)."""
    ctx = ssl.create_default_context(cafile=str(cafile))
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT  # an old cluster's CA can miss extensions Python 3.13 insists on
    return ctx


class ProxmoxError(Exception):
    pass


class ProxmoxClient:
    def __init__(
        self,
        endpoint: str,
        token: str,
        insecure: bool = False,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
        verify: ssl.SSLContext | bool | None = None,
    ):
        base = endpoint.rstrip("/")
        if not base.endswith("/api2/json"):
            base += "/api2/json"
        self._http = httpx.Client(
            base_url=base,
            verify=verify if verify is not None else not insecure,
            timeout=timeout,
            transport=transport,
            headers={"Authorization": f"PVEAPIToken={token}"},
        )

    def close(self) -> None:
        self._http.close()

    def _req(self, method: str, path: str, params: dict | None = None, data: dict | None = None,
             timeout: float | None = None) -> Any:
        t0 = time.monotonic()
        try:
            r = self._http.request(method, path, params=params or None,
                                   data=_form(data) if data is not None else None,
                                   timeout=timeout or self._http.timeout)
        except httpx.HTTPError as e:
            log.warning("%s %s: cannot reach Proxmox: %s", method, path, e)
            raise ProxmoxError(f"cannot reach Proxmox: {e}") from e
        # Only method, path and status: parameters can carry cloud-init passwords and keys.
        log.log(logging.WARNING if r.status_code >= 400 else logging.DEBUG, "%s %s -> %d in %.0f ms",
                method, path, r.status_code, (time.monotonic() - t0) * 1000)
        if r.status_code == 401:
            raise ProxmoxError("Proxmox rejected the API token (401)")
        if r.status_code == 403:
            need = "at least VM.Audit" if method == "GET" else "the privileges of the Proxer role"
            raise ProxmoxError(f"the API token lacks permission for {method} {path} (403, it needs {need}): "
                               f"{_reason(r)}")
        if r.status_code >= 400:
            raise ProxmoxError(f"Proxmox answered {r.status_code} for {method} {path}: {_reason(r)}")
        try:
            return r.json().get("data")
        except ValueError as e:
            raise ProxmoxError(f"unexpected answer from Proxmox for {path}") from e

    def get(self, path: str, **params: Any) -> Any:
        return self._req("GET", path, params=params)

    def post(self, path: str, **data: Any) -> Any:
        return self._req("POST", path, data=data)

    def put(self, path: str, **data: Any) -> Any:
        return self._req("PUT", path, data=data)

    def delete(self, path: str, **params: Any) -> Any:
        return self._req("DELETE", path, params=params)

    def wait_task(self, node: str, upid: Any, timeout: float = 600, poll: float = 1.0) -> None:
        """Wait for a Proxmox task (the UPID a write call returned). Raises on failure."""
        if not isinstance(upid, str) or not upid.startswith("UPID:"):
            return  # synchronous call, nothing to wait for
        deadline = time.monotonic() + timeout
        while True:
            st = self.get(f"/nodes/{node}/tasks/{upid}/status") or {}
            if st.get("status") == "stopped":
                if st.get("exitstatus") != "OK":
                    tail = self.task_log_tail(node, upid)
                    raise ProxmoxError(f"Proxmox task {st.get('type', '')} failed: {st.get('exitstatus')}"
                                       + (f"\n{tail}" if tail else ""))
                return
            if time.monotonic() > deadline:
                raise ProxmoxError(f"Proxmox task {upid} did not finish within {int(timeout)}s")
            time.sleep(poll)

    def task_log_tail(self, node: str, upid: str, lines: int = 15) -> str:
        try:
            rows = self.get(f"/nodes/{node}/tasks/{upid}/log", limit=500) or []
        except ProxmoxError:
            return ""
        return "\n".join(r.get("t", "") for r in rows[-lines:])

    def version(self) -> dict:
        return self.get("/version") or {}

    def cluster_vms(self) -> list[dict]:
        """All VMs and containers in the cluster with live usage, in one call."""
        rows = self.get("/cluster/resources", type="vm") or []
        return [r for r in rows if r.get("type") in ("qemu", "lxc") and not r.get("template")]

    def cluster(self) -> tuple[list[dict], dict[str, str], list[dict]]:
        """(the same rows, {node: online, offline or unknown}, the rows of the nodes and storages), in one call too."""
        rows = self.get("/cluster/resources") or []
        return ([r for r in rows if r.get("type") in ("qemu", "lxc") and not r.get("template")],
                {str(r["node"]): str(r.get("status") or "unknown") for r in rows
                 if r.get("type") == "node" and r.get("node")},
                [r for r in rows if r.get("type") in ("node", "storage")])

    def guest_ipv4(self, node: str, vmid: int, primary_mac: str | None = None, api: str = "qemu") -> list[str]:
        """IPv4 addresses of a guest: reported by the QEMU guest agent of a VM (empty if it is not
        running), read by Proxmox itself for a container (``api="lxc"``).

        With ``primary_mac`` (net0's MAC) the addresses of that card come first, so a VM with
        several cards is reached on its primary one."""
        try:
            if api == "lxc":
                ifaces = _container_ifaces(self.get(f"/nodes/{node}/lxc/{vmid}/interfaces"))
            else:
                data = self.get(f"/nodes/{node}/qemu/{vmid}/agent/network-get-interfaces") or {}
                ifaces = [i for i in data.get("result", []) if isinstance(i, dict)]
        except ProxmoxError:
            return []
        ips: list[str] = []
        if primary_mac:
            mac = primary_mac.lower()
            ifaces.sort(key=lambda i: str(i.get("hardware-address", "")).lower() != mac)
        for iface in ifaces:
            if iface.get("name") == "lo":
                continue
            for a in iface.get("ip-addresses", []):
                ip = a.get("ip-address", "")
                if a.get("ip-address-type") != "ipv4":
                    continue
                try:
                    addr = ipaddress.ip_address(ip)
                except ValueError:
                    continue
                if not (addr.is_loopback or addr.is_link_local) and ip not in ips:
                    ips.append(ip)
        return ips


def _container_ifaces(rows: Any) -> list[dict]:
    """GET lxc/<id>/interfaces in the form the guest agent uses. Its fields ``hwaddr`` and ``inet``
    ("10.0.0.5/24") are there on every version, the agent-like ones only since Proxmox VE 8.4."""
    out = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict):
            v4 = [a.split("/")[0] for a in str(r.get("inet") or "").split()]
            v4 += [str(a.get("ip-address")) for a in r.get("ip-addresses") or []
                   if isinstance(a, dict) and a.get("ip-address-type") in ("inet", "ipv4")]
            out.append({"name": r.get("name"), "hardware-address": r.get("hwaddr") or r.get("hardware-address") or "",
                        "ip-addresses": [{"ip-address": a, "ip-address-type": "ipv4"} for a in dict.fromkeys(v4)]})
    return out


def _form(data: dict) -> dict:
    """Proxmox wants form fields; booleans as 0/1, None values left out."""
    out = {}
    for k, v in data.items():
        if v is None:
            continue
        out[k] = int(v) if isinstance(v, bool) else v
    return out


def _reason(r: httpx.Response) -> str:
    try:
        body = r.json()
    except ValueError:
        return r.reason_phrase or ""
    errors = body.get("errors") if isinstance(body, dict) else None
    if errors:
        return "; ".join(f"{k}: {v}" for k, v in errors.items())
    return (body.get("message") if isinstance(body, dict) else None) or r.reason_phrase or ""


class VMStatus(BaseModel):
    found: bool
    vmid: int | None = None
    node: str | None = None
    status: str | None = None  # running | stopped | paused | ...
    uptime: int = 0  # seconds
    cpu: float = 0.0  # 0..1 share of the VM's cores
    cpus: int = 0
    mem: int = 0  # bytes
    maxmem: int = 0
    maxdisk: int = 0
    netin: int = 0
    netout: int = 0
    ipv4: list[str] = []
    lock: str | None = None


class StatusReport(BaseModel):
    configured: bool  # a token is present
    ok: bool  # Proxmox answered
    error: str | None = None
    checked: float
    vms: dict[str, VMStatus] = {}


@dataclass(frozen=True)
class ClusterView:
    """The machines and nodes of the cluster as Proxmox lists them. ``last``: the machines of the last answer there was,
    to know where one was while Proxmox does not answer."""
    ok: bool
    error: str | None = None
    guests: list[dict] = field(default_factory=list)
    nodes: dict[str, str] = field(default_factory=dict)
    last: list[dict] = field(default_factory=list)
    usage: list[dict] = field(default_factory=list)  # how full the nodes and the storages are


def _to_status(row: dict, ips: list[str]) -> VMStatus:
    return VMStatus(
        found=True,
        vmid=row.get("vmid"),
        node=row.get("node"),
        status=row.get("status"),
        uptime=int(row.get("uptime") or 0),
        cpu=float(row.get("cpu") or 0),
        cpus=int(row.get("maxcpu") or 0),
        mem=int(row.get("mem") or 0),
        maxmem=int(row.get("maxmem") or 0),
        maxdisk=int(row.get("maxdisk") or 0),
        netin=int(row.get("netin") or 0),
        netout=int(row.get("netout") or 0),
        ipv4=ips,
        lock=row.get("lock"),
    )


def _ip_key(row: dict) -> tuple[str, int, str]:
    return row["node"], row["vmid"], str(row.get("type") or "qemu")


def match_vm(
    vm: VM, known_vmid: int | None, rows: list[dict], default_node: str
) -> dict | None:
    """Find the Proxmox VM or container for a spec entry: by VM ID if we know it, else by name, and then only one with
    Proxer's tag: somebody else's machine can have the same name."""
    rows = [r for r in rows if (r.get("type") == "lxc") == vm.is_container]
    vmid = vm.vmid or known_vmid
    if vmid:
        for r in rows:
            if r.get("vmid") == vmid:
                return r
        return (
            None  # the ID is ours; a VM with the same name elsewhere is someone else's
        )
    named = [r for r in rows if r.get("name") == vm.name
             and "proxer" in re.split(r"[;, ]+", str(r.get("tags") or ""))]
    node = vm.node or default_node
    return next(
        (r for r in named if r.get("node") == node), named[0] if named else None
    )


class StatusService:
    """Caches Proxmox answers briefly so a few open browser tabs polling don't hammer the API."""

    def __init__(self, secrets_env: Path, ttl: float = 3.0, ip_ttl: float = 15.0):
        self.secrets_env = secrets_env
        self.ttl = ttl
        self.ip_ttl = ip_ttl
        self.transport: httpx.BaseTransport | None = None  # tests inject a mock here
        self._lock = threading.Lock()
        self._rows: tuple[float, str, list[dict]] | None = None
        self._ips: dict[tuple[str, int, str], tuple[float, list[str]]] = {}
        self._cluster: tuple[float, str, ClusterView] | None = None

    def token(self) -> str | None:
        from .jobs import load_env_file

        return (
            load_env_file(self.secrets_env).get(TOKEN_VAR)
            or os.environ.get(TOKEN_VAR)
            or None
        )

    def env(self) -> dict[str, str]:
        from .jobs import load_env_file

        return load_env_file(self.secrets_env)

    def pinned_endpoint(self) -> str | None:
        return self.env().get(ENDPOINT_VAR) or os.environ.get(ENDPOINT_VAR) or None

    def ca_file(self) -> Path | None:
        given = self.env().get(CA_VAR) or os.environ.get(CA_VAR)
        p = Path(given) if given else self.secrets_env.with_name(CA_FILE)
        return p if p.is_file() else None

    def tls_mode(self, settings: Settings) -> str:
        """How the Proxmox certificate is checked: ca, system or off."""
        if self.ca_file():
            return "ca"
        return "off" if settings.proxmox_insecure else "system"

    def check_endpoint(self, endpoint: str) -> None:
        pinned = self.pinned_endpoint()
        if pinned and norm_endpoint(pinned) != norm_endpoint(endpoint):
            raise ProxmoxError(
                f"the Proxmox endpoint in Settings ({endpoint}) is not the one the API token is bound to "
                f"({pinned}). Proxer does not send the token anywhere else. To move to another Proxmox, run "
                f"`proxer trust --endpoint URL` in the container."
            )

    def pin(self, endpoint: str | None = None, ca_pem: str | None = None) -> None:
        """Bind the token to ``endpoint`` and/or store the CA, in secrets.env (kept private)."""
        from .auth import _write_private

        lines = self.secrets_env.read_text().splitlines() if self.secrets_env.exists() else []
        if ca_pem is not None:
            ca = self.secrets_env.with_name(CA_FILE)
            _write_private(ca, ca_pem.strip() + "\n")
            lines = [ln for ln in lines if not ln.strip().startswith(CA_VAR + "=")]
        if endpoint is not None:
            lines = [ln for ln in lines if not ln.strip().startswith(ENDPOINT_VAR + "=")]
            lines.append(f"{ENDPOINT_VAR}={endpoint.strip()}")
        _write_private(self.secrets_env, "\n".join(lines) + "\n")

    def client(self, settings: Settings, timeout: float = 5.0) -> ProxmoxClient:
        token = self.token()
        if not token:
            raise ProxmoxError(
                f"no Proxmox API token: set {TOKEN_VAR} in {self.secrets_env}"
            )
        self.check_endpoint(settings.proxmox_endpoint)
        ca = self.ca_file()
        try:
            verify: ssl.SSLContext | bool = tls_context(ca) if ca else not settings.proxmox_insecure
        except (ssl.SSLError, OSError) as e:
            raise ProxmoxError(f"cannot load the Proxmox CA {ca}: {e}") from e
        return ProxmoxClient(
            settings.proxmox_endpoint,
            token,
            timeout=timeout,
            transport=self.transport,
            verify=verify,
        )

    def clear(self) -> None:
        with self._lock:
            self._rows = None
            self._ips.clear()
            if self._cluster:  # asked again, but where the machines were is still known
                self._cluster = (0.0, *self._cluster[1:])

    def version(self, settings: Settings) -> dict:
        c = self.client(settings)
        try:
            return c.version()
        finally:
            c.close()

    def report(
        self, settings: Settings, vms: list[VM], outputs: dict, only: str | None = None
    ) -> StatusReport:
        now = time.time()
        if not self.token():
            return StatusReport(
                configured=False,
                ok=False,
                checked=now,
                error=f"No Proxmox API token yet. Add {TOKEN_VAR} to {self.secrets_env}.",
            )
        try:
            c = self.client(settings)
        except ProxmoxError as e:
            return StatusReport(configured=True, ok=False, error=str(e), checked=now)
        try:
            rows = self._cluster_rows(c, settings.proxmox_endpoint, now)
            targets = [v for v in vms if only is None or v.name == only]
            matches = {
                v.name: match_vm(
                    v,
                    (outputs.get(v.name) or {}).get("vm_id"),
                    rows,
                    settings.default_node,
                )
                for v in targets
            }
            running = [
                (n, r) for n, r in matches.items() if r and r.get("status") == "running"
            ]
            ips = self._guest_ips(c, [_ip_key(r) for _, r in running], now)
            out = {}
            for name, row in matches.items():
                out[name] = (
                    _to_status(row, ips.get(_ip_key(row), []))
                    if row
                    else VMStatus(found=False)
                )
            return StatusReport(configured=True, ok=True, checked=now, vms=out)
        except ProxmoxError as e:
            return StatusReport(configured=True, ok=False, error=str(e), checked=now)
        finally:
            c.close()

    def cluster(self, settings: Settings) -> ClusterView:
        """Machines and nodes without the addresses of the guests. An answer is kept as briefly as for ``report``; that
        there was none, as long as FAILED_TTL, so that a page that asks often does not wait for each timeout."""
        now, endpoint = time.time(), settings.proxmox_endpoint
        with self._lock:
            kept = self._cluster if self._cluster and self._cluster[1] == endpoint else None
        if kept and 0 <= now - kept[0] < (self.ttl if kept[2].ok else FAILED_TTL):
            return kept[2]
        last = kept[2].last if kept else []
        try:
            c = self.client(settings)
            try:
                guests, nodes, usage = c.cluster()
            finally:
                c.close()
            view = ClusterView(True, guests=guests, nodes=nodes, last=guests, usage=usage)
        except ProxmoxError as e:
            view = ClusterView(False, str(e), last=last)
        with self._lock:
            newer = self._cluster
            if not view.ok and newer and newer[0] >= now and newer[1] == endpoint and newer[2].ok:
                return newer[2]  # another request got an answer meanwhile
            self._cluster = (time.time(), endpoint, view)
        return view

    def _cluster_rows(self, c: ProxmoxClient, endpoint: str, now: float) -> list[dict]:
        with self._lock:
            if (
                self._rows
                and self._rows[1] == endpoint
                and now - self._rows[0] < self.ttl
            ):
                return self._rows[2]
        rows = c.cluster_vms()
        with self._lock:
            self._rows = (now, endpoint, rows)
        return rows

    def _guest_ips(
        self, c: ProxmoxClient, keys: list[tuple[str, int, str]], now: float
    ) -> dict:
        result: dict[tuple[str, int, str], list[str]] = {}
        todo = []
        with self._lock:
            for k in keys:
                hit = self._ips.get(k)
                if hit and now - hit[0] < self.ip_ttl:
                    result[k] = hit[1]
                else:
                    todo.append(k)
        if todo:
            with ThreadPoolExecutor(max_workers=min(8, len(todo))) as pool:
                for k, ips in zip(
                    todo, pool.map(lambda k: c.guest_ipv4(k[0], k[1], api=k[2]), todo), strict=True
                ):
                    result[k] = ips
            with self._lock:
                for k in todo:
                    self._ips[k] = (now, result[k])
        return result
