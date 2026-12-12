"""Read-only view of what is actually running on Proxmox.

The spec in ``vms/*.yaml`` is what *should* exist. This module asks the Proxmox API what
*does* exist (running state, CPU, memory, guest IPs) so the UI can show both side by side.
Nothing here writes to Proxmox; changes still go through Terraform.

Authentication uses the same API token Terraform uses (``PROXMOX_VE_API_TOKEN`` in
``/etc/proxer/secrets.env``, format ``user@realm!tokenid=secret``).
"""

from __future__ import annotations

import ipaddress
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from .models import VM, Settings

TOKEN_VAR = "PROXMOX_VE_API_TOKEN"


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
    ):
        base = endpoint.rstrip("/")
        if not base.endswith("/api2/json"):
            base += "/api2/json"
        self._http = httpx.Client(
            base_url=base,
            verify=not insecure,
            timeout=timeout,
            transport=transport,
            headers={"Authorization": f"PVEAPIToken={token}"},
        )

    def close(self) -> None:
        self._http.close()

    def get(self, path: str, **params: Any) -> Any:
        try:
            r = self._http.get(path, params=params or None)
        except httpx.HTTPError as e:
            raise ProxmoxError(f"cannot reach Proxmox: {e}") from e
        if r.status_code == 401:
            raise ProxmoxError("Proxmox rejected the API token (401)")
        if r.status_code == 403:
            raise ProxmoxError(
                "the API token lacks permission (403); it needs at least VM.Audit"
            )
        if r.status_code >= 400:
            raise ProxmoxError(f"Proxmox answered {r.status_code} for {path}")
        try:
            return r.json().get("data")
        except ValueError as e:
            raise ProxmoxError(f"unexpected answer from Proxmox for {path}") from e

    def version(self) -> dict:
        return self.get("/version") or {}

    def cluster_vms(self) -> list[dict]:
        """All QEMU VMs in the cluster with live usage, in one call."""
        rows = self.get("/cluster/resources", type="vm") or []
        return [r for r in rows if r.get("type") == "qemu" and not r.get("template")]

    def guest_ipv4(self, node: str, vmid: int) -> list[str]:
        """IPv4 addresses reported by the QEMU guest agent. Empty if the agent is not running."""
        try:
            data = (
                self.get(f"/nodes/{node}/qemu/{vmid}/agent/network-get-interfaces")
                or {}
            )
        except ProxmoxError:
            return []
        ips: list[str] = []
        for iface in data.get("result", []):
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


def match_vm(
    vm: VM, known_vmid: int | None, rows: list[dict], default_node: str
) -> dict | None:
    """Find the Proxmox VM for a spec entry: by VM ID if we know it, else by name."""
    vmid = vm.vmid or known_vmid
    if vmid:
        for r in rows:
            if r.get("vmid") == vmid:
                return r
        return (
            None  # the ID is ours; a VM with the same name elsewhere is someone else's
        )
    named = [r for r in rows if r.get("name") == vm.name]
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
        self._ips: dict[tuple[str, int], tuple[float, list[str]]] = {}

    def token(self) -> str | None:
        from .jobs import load_env_file

        return (
            load_env_file(self.secrets_env).get(TOKEN_VAR)
            or os.environ.get(TOKEN_VAR)
            or None
        )

    def client(self, settings: Settings) -> ProxmoxClient:
        token = self.token()
        if not token:
            raise ProxmoxError(
                f"no Proxmox API token: set {TOKEN_VAR} in {self.secrets_env}"
            )
        return ProxmoxClient(
            settings.proxmox_endpoint,
            token,
            settings.proxmox_insecure,
            transport=self.transport,
        )

    def clear(self) -> None:
        with self._lock:
            self._rows = None
            self._ips.clear()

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
            ips = self._guest_ips(c, [(r["node"], r["vmid"]) for _, r in running], now)
            out = {}
            for name, row in matches.items():
                out[name] = (
                    _to_status(row, ips.get((row["node"], row["vmid"]), []))
                    if row
                    else VMStatus(found=False)
                )
            return StatusReport(configured=True, ok=True, checked=now, vms=out)
        except ProxmoxError as e:
            return StatusReport(configured=True, ok=False, error=str(e), checked=now)
        finally:
            c.close()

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
        self, c: ProxmoxClient, keys: list[tuple[str, int]], now: float
    ) -> dict:
        result: dict[tuple[str, int], list[str]] = {}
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
                    todo, pool.map(lambda k: c.guest_ipv4(*k), todo), strict=True
                ):
                    result[k] = ips
            with self._lock:
                for k in todo:
                    self._ips[k] = (now, result[k])
        return result
