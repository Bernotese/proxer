"""Preflight checks: is this container ready to create VMs on Proxmox (VE 8.4+/9)?

Used by `proxer doctor` and the Settings page. Each check is read-only.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from pydantic import BaseModel

from .models import Settings
from .proxmox import ProxmoxClient, ProxmoxError, StatusService
from .vault import Vault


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


def vault_check(vault: Vault) -> Check:
    """The secret store opens with its key, and the key is private (0600, not readable by others)."""
    label = "Secret store key"
    key = vault.key_file
    if not key.exists():
        return Check(id="vault", label=label, ok=not vault.path.exists(),
                     detail=f"{key} is missing" + (" but the vault exists" if vault.path.exists() else
                                                   " (created on the next start)"),
                     hint="Restore vault.key from the backup that holds this vault.",
                     warn_only=not vault.path.exists())
    mode = key.stat().st_mode & 0o777
    if mode & 0o077:
        return Check(id="vault", label=label, ok=False, detail=f"{key} has mode {mode:o}",
                     hint=f"chmod 600 {key}")
    problem = vault.check()
    return Check(id="vault", label=label, ok=not problem, detail=problem or f"{key} (0600)",
                 hint="The key does not match the vault: restore both from the same backup." if problem else "")


def backup_check(passphrase_file: Path) -> Check:
    """Backups are encrypted (a passphrase file exists, is private and holds a passphrase)."""
    label = "Backups are encrypted"
    setup = "Run `proxer backup --set-passphrase` in the container and keep the passphrase it prints somewhere else."
    try:
        if not passphrase_file.exists():
            return Check(id="backup", label=label, ok=False, warn_only=True, hint=setup,
                         detail=f"backups are unencrypted and hold every secret in clear (no {passphrase_file})")
        mode = passphrase_file.stat().st_mode & 0o777
        if mode & 0o077:
            return Check(id="backup", label=label, ok=False, warn_only=True,
                         detail=f"{passphrase_file} has mode {mode:o}", hint=f"chmod 600 {passphrase_file}")
        if not (passphrase_file.read_text().splitlines() or [""])[0].strip():
            return Check(id="backup", label=label, ok=False, warn_only=True, hint=setup,
                         detail=f"{passphrase_file} is empty: backups fail until it holds a passphrase")
    except OSError as e:
        return Check(id="backup", label=label, ok=False, warn_only=True,
                     detail=f"{passphrase_file} cannot be read: {e.strerror or e}",
                     hint="The proxer user must be able to read it (owner proxer, mode 600).")
    return Check(id="backup", label=label, ok=True, detail=f"with the passphrase in {passphrase_file} (0600)")


def certificate_checks(store: object) -> list[Check]:
    """Only when certificates are defined: Certbot runs, and no certificate has failed or expired."""
    from .engine import certs

    if not (store.list_certificates() or store.broken_certificates()):  # type: ignore[attr-defined]
        return []
    version = certs.certbot_version()
    bad = certs.problems(store)  # type: ignore[arg-type]
    return [Check(id="certbot", label="Certbot", ok=bool(version), detail=version or "does not start",
                  hint="Certbot is installed with Proxer (backend/requirements.lock): run proxer-update, or set "
                       "PROXER_CERTBOT to a certbot executable.", warn_only=True),
            Check(id="certificates", label="Certificates are current", ok=not bad, detail="; ".join(bad),
                  hint="Open Certificates in the UI: the last run's log says why. `proxer cert issue <id>` tries "
                       "again.", warn_only=True)]


def run_checks(settings: Settings, status: StatusService, ssh_key: Path, password_set: bool,
               workspace: Path, vault: Vault | None = None, backup_passphrase: Path | None = None,
               store: object | None = None) -> list[Check]:
    checks: list[Check] = []
    add = checks.append
    if vault is not None:
        add(vault_check(vault))
    if backup_passphrase is not None:
        add(backup_check(backup_passphrase))

    if store is not None:
        checks.extend(certificate_checks(store))

    ssh = _tool_version(["ssh", "-V"]) or (shutil.which("ssh") and "installed")
    add(Check(id="ssh", label="OpenSSH client", ok=bool(ssh), detail=ssh or "not on PATH",
              hint="apt-get install openssh-client (inside the container)"))
    pub = ssh_key.with_name(ssh_key.name + ".pub")
    add(Check(id="ssh_key", label="Proxer SSH key", ok=ssh_key.exists() and pub.exists(),
              detail=str(ssh_key) if ssh_key.exists() else f"{ssh_key} is missing",
              hint=f"ssh-keygen -t ed25519 -N '' -f {ssh_key} (as the proxer user)"))
    add(Check(id="password", label="Admin password set", ok=password_set,
              hint="Run `proxer passwd` inside the container."))
    mount = Path(settings.storage_mount)
    # Proxer only writes cloud-init snippets; the mount itself stays owned by the host's root.
    snippets = mount / "snippets"
    writable = snippets.is_dir() and os.access(snippets, os.W_OK)
    add(Check(id="mount", label=f"Shared storage mounted at {mount}", ok=writable,
              detail="" if writable else (f"{snippets} is not writable" if snippets.is_dir()
                                          else ("snippets/ is missing" if mount.is_dir() else "missing")),
              hint="Re-run the host installer (it adds the mount; then restart the container), "
                   "or see docs/first-deploy.md.",
              warn_only=True))

    import yaml

    broken = []
    from .models import VM, Host

    for f in [*sorted((workspace / "vms").glob("*.yaml")), *sorted((workspace / "hosts").glob("*.yaml"))]:
        try:
            (Host if f.parent.name == "hosts" else VM)(**(yaml.safe_load(f.read_text()) or {}))
        except Exception as e:  # noqa: BLE001 - any reason a file does not load
            broken.append(f"{f.parent.name}/{f.name}: {str(e).splitlines()[0][:120]}")
    add(Check(id="workspace", label="Workspace files load", ok=not broken, detail="; ".join(broken),
              hint="Fix or remove these files (Code page or git); they are skipped until then."))

    token = status.token()
    add(Check(id="token", label="Proxmox API token", ok=bool(token),
              detail="" if token else f"not set in {status.secrets_env}",
              hint=f"Add PROXMOX_VE_API_TOKEN=user@realm!id=secret to {status.secrets_env}."))
    if not token:
        return checks

    mode = status.tls_mode(settings)
    add(Check(id="tls", label="Proxmox certificate is verified", ok=mode != "off",
              detail={"ca": f"against {status.ca_file()}", "system": "against the system CAs",
                      "off": "TLS verification is off: anyone on the network path can read the API token"}[mode],
              hint="Run `proxer trust` in the container (fetches the Proxmox CA once and asks you to compare "
                   "its fingerprint), or copy /etc/pve/pve-root-ca.pem from the host to "
                   f"{status.secrets_env.with_name('pve-ca.pem')}.", warn_only=True))
    pinned = status.pinned_endpoint()
    add(Check(id="pinned", label="API token bound to the endpoint", ok=bool(pinned), warn_only=True,
              detail=pinned or "not bound yet (Proxer binds it on its next start)"))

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
                      hint="Check the endpoint and 'skip TLS verification' in Settings. Another address for the "
                           "token: `proxer trust --endpoint URL`."))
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

    storages: dict = {}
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

    ps = storages.get(s.proxer_storage)
    content = str((ps or {}).get("content", ""))
    ok = bool(ps) and "snippets" in content and "import" in content
    if ok and "vztmpl" not in content:
        out.append(Check(id="container_templates", label="Container templates", ok=False, warn_only=True,
                         detail=f"the storage '{s.proxer_storage}' does not hold them",
                         hint="Needed for new LXC containers only. Run the host installer (proxer.sh) again, or on "
                              "the host: proxer.sh --fix-permissions <container ID of Proxer>"))
    out.append(Check(id="proxer_storage", label=f"Storage '{s.proxer_storage}' (snippets, import)", ok=ok,
                     detail="" if ok else (f"content is '{content}'" if ps else "not found on this node"),
                     hint="Image builds and cloud-init vendor data need it. The host installer creates it: "
                          f"pvesm add dir {s.proxer_storage} --path /var/lib/proxer-storage "
                          f"--content snippets,import,vztmpl",
                     warn_only=True))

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
        out.append(Check(id=f"template:{key}", label=f"Static template {t.label}", ok=ok, detail=detail,
                         warn_only=True, hint="Change its VM ID in Settings, or build an image under Images."))
    built = sorted({t[4:] for r in rows.values() if r.get("template")
                    for t in str(r.get("tags") or "").split(";") if t.startswith("img-")})
    out.append(Check(id="images", label="Built images", ok=bool(built), warn_only=True,
                     detail=", ".join(built) if built else "none yet",
                     hint="Build one under Images (e.g. ubuntu-24.04) before creating VMs."))
    return out
