"""Preflight checks: is this container ready to create VMs on Proxmox?

Used by `proxer doctor` and the Settings page. Each check is read-only.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from pydantic import BaseModel

from .models import Settings
from .proxmox import ProxmoxClient, ProxmoxError, StatusService


class Check(BaseModel):
    id: str
    label: str
    ok: bool
    detail: str = ""
    hint: str = ""
    warn_only: bool = False  # not fatal for a deploy


def _tool_version(cmd: list[str]) -> str | None:
    if shutil.which(cmd[0]) is None:
        return None
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return (out.strip().splitlines() or ["installed"])[0]


def run_checks(settings: Settings, status: StatusService, ssh_key: Path, password_set: bool,
               workspace: Path) -> list[Check]:
    checks: list[Check] = []
    add = checks.append

    tf = _tool_version(["terraform", "version"])
    add(Check(id="terraform", label="Terraform installed", ok=bool(tf), detail=tf or "not on PATH",
              hint="Re-run proxer-update inside the container."))
    an = _tool_version(["ansible-playbook", "--version"])
    add(Check(id="ansible", label="Ansible installed", ok=bool(an), detail=an or "not on PATH",
              hint="Re-run proxer-update inside the container."))
    pub = ssh_key.with_name(ssh_key.name + ".pub")
    add(Check(id="ssh_key", label="Ansible SSH key", ok=ssh_key.exists() and pub.exists(),
              detail=str(ssh_key) if ssh_key.exists() else f"{ssh_key} is missing",
              hint=f"ssh-keygen -t ed25519 -N '' -f {ssh_key} (as the proxer user)"))
    add(Check(id="password", label="Admin password set", ok=password_set,
              hint="Run `proxer passwd` inside the container."))
    providers = workspace / "terraform" / ".terraform" / "providers"
    add(Check(id="providers", label="Terraform provider downloaded", ok=providers.exists(),
              detail="" if providers.exists() else "the first run downloads it from registry.terraform.io",
              warn_only=True))

    token = status.token()
    add(Check(id="token", label="Proxmox API token", ok=bool(token),
              detail="" if token else f"not set in {status.secrets_env}",
              hint=f"Add PROXMOX_VE_API_TOKEN=user@realm!id=secret to {status.secrets_env}."))
    if not token:
        return checks

    try:
        client = status.client(settings)
    except ProxmoxError as e:
        add(Check(id="api", label="Proxmox API reachable", ok=False, detail=str(e)))
        return checks
    try:
        try:
            v = client.version()
        except ProxmoxError as e:
            add(Check(id="api", label="Proxmox API reachable", ok=False, detail=str(e),
                      hint="Check the endpoint and 'skip TLS verification' in Settings."))
            return checks
        add(Check(id="api", label="Proxmox API reachable", ok=True,
                  detail=f"{settings.proxmox_endpoint} (Proxmox VE {v.get('version', '?')})"))
        checks.extend(_proxmox_checks(client, settings))
    finally:
        client.close()
    return checks


def _proxmox_checks(c: ProxmoxClient, s: Settings) -> list[Check]:
    out: list[Check] = []
    try:
        nodes = {n.get("node") for n in (c.get("/nodes") or [])}
    except ProxmoxError as e:
        return [Check(id="node", label=f"Node '{s.default_node}'", ok=False, detail=str(e))]
    out.append(Check(id="node", label=f"Default node '{s.default_node}'", ok=s.default_node in nodes,
                     detail="" if s.default_node in nodes else f"nodes found: {', '.join(sorted(nodes)) or 'none'}",
                     hint="Pick an existing node in Settings."))
    if s.default_node not in nodes:
        return out
    node = s.default_node

    try:
        storages = {x.get("storage"): x for x in (c.get(f"/nodes/{node}/storage") or [])}
        st = storages.get(s.default_storage)
        ok = bool(st) and "images" in str(st.get("content", ""))
        detail = "" if ok else (f"'{s.default_storage}' does not hold VM disks" if st else
                                f"storages on {node}: {', '.join(sorted(k for k in storages if k)) or 'none'}")
        out.append(Check(id="storage", label=f"Default storage '{s.default_storage}'", ok=ok, detail=detail,
                         hint="Pick a storage with content 'Disk image' in Settings."))
    except ProxmoxError as e:
        out.append(Check(id="storage", label=f"Default storage '{s.default_storage}'", ok=False, detail=str(e)))

    try:
        bridges = {x.get("iface") for x in (c.get(f"/nodes/{node}/network", type="any_bridge") or [])}
        out.append(Check(id="bridge", label=f"Default bridge '{s.default_bridge}'", ok=s.default_bridge in bridges,
                         detail="" if s.default_bridge in bridges else
                         f"bridges on {node}: {', '.join(sorted(b for b in bridges if b)) or 'none'}",
                         hint="Pick an existing bridge in Settings."))
    except ProxmoxError as e:
        out.append(Check(id="bridge", label=f"Default bridge '{s.default_bridge}'", ok=False, detail=str(e),
                         warn_only=True))

    try:
        rows = {r.get("vmid"): r for r in (c.get("/cluster/resources", type="vm") or [])}
    except ProxmoxError as e:
        rows = {}
        out.append(Check(id="templates", label="Templates", ok=False, detail=str(e)))
    for key, t in s.templates.items():
        r = rows.get(t.vmid)
        if r is None:
            ok, detail = False, f"no VM {t.vmid} on Proxmox"
        elif not r.get("template"):
            ok, detail = False, f"VM {t.vmid} ({r.get('name')}) exists but is not a template"
        else:
            ok, detail = True, f"VM {t.vmid} '{r.get('name')}' on {r.get('node')}"
        out.append(Check(id=f"template:{key}", label=f"Template {t.label}", ok=ok, detail=detail, warn_only=True,
                         hint="Create it on the Proxmox host with install/proxer-template.sh, or change its "
                              "VM ID in Settings. Only needed if a VM uses this template."))
    return out
