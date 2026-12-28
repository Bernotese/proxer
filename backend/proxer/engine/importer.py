"""First import of VMs and containers that exist on Proxmox but not in the spec.

Read-only towards Proxmox: the import lists VMs, maps what a spec can hold and writes ``vms/<name>.yaml``
with ``imported: true`` and the VM ID. It never changes the VM. The engine only touches VMs tagged
``proxer``, so an imported VM stays read-only (the plan shows it as *unmanaged*) until the user adds the
tag in a separate, explicit step (:func:`manage`). An imported VM has no known image and is never replaced.
"""
from __future__ import annotations

import logging
import re
import shlex
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote

from pydantic import ValidationError

from ..models import MAX_NICS, NAME_RE, RESERVED_NAMES, SERVICE_USER, TAG_RE, USER_RE, VM, Settings, Volume
from ..proxmox import ProxmoxClient, ProxmoxError
from . import EngineError
from .containers import CONTAINER_TAG, VOLUME_SLOT
from .containers import actual as container_state
from .pveconf import COPY_TAG, nic_mac, parse_kv, size_gb, tags_of
from .vms import (
    DISK_KEYS,
    IMAGE_TAG,
    MANAGED_TAG,
    NIC_KEY,
    SOURCE_TAG,
    boot_disk,
    disk_storage,
    elsewhere,
    is_managed,
    row_managed,
)

log = logging.getLogger(__name__)

UNKNOWN_IMAGE = "unknown"
# Hardware a spec has no field for. It is left as it is; the preview lists it.
_EXTRA_HW = re.compile(r"^(hostpci|usb|serial|parallel|virtiofs|audio|rng)\d*$|^(efidisk0|tpmstate0|vga)$")


def _rows(client: ProxmoxClient) -> list[dict]:
    return [r for r in (client.get("/cluster/resources", type="vm") or []) if r.get("type") in ("qemu", "lxc")]


def _owners(vms: list[VM], known_vmids: dict[str, int]) -> dict[int, str]:
    """VM ID -> name of the spec that is linked to it."""
    return {int(i): vm.name for vm in vms if (i := vm.vmid or known_vmids.get(vm.name))}


def _own_container(row: dict) -> str:
    """Not empty for the copy of a restore test, and for the container Proxer itself runs in: its installer
    tags it 'proxer' and nothing else. Managed by itself, an apply could stop it in the middle of the run."""
    if COPY_TAG in tags_of(row.get("tags")):
        return "the copy of a restore test, which Proxer deletes again"
    if row.get("type") == "lxc" and MANAGED_TAG in tags_of(row.get("tags")) and not row_managed(row):
        return f"a container with the tag '{MANAGED_TAG}', which marks the one Proxer runs in"
    return ""


def _another_proxers(row: dict, s: Settings) -> str:
    """Its tag would make this Proxer the one that manages it at once, without a hand-over."""
    if row_managed(row) and elsewhere(row, s):
        return f"another Proxer manages it: it has the tag '{MANAGED_TAG}' and is in the pool {row.get('pool')}"
    return ""


def candidates(client: ProxmoxClient, s: Settings, vms: list[VM], known_vmids: dict[str, int]) -> list[dict]:
    """Every VM and container Proxmox shows to Proxer's token (templates left out), and whether it is
    already in the spec (matched by VM ID) or can be imported."""
    owners = _owners(vms, known_vmids)
    out = []
    for r in sorted(_rows(client), key=lambda r: int(r.get("vmid") or 0)):
        tags = tags_of(r.get("tags"))
        # right after a node started Proxmox does not say yet that something is a template; Proxer's own have a tag
        if r.get("template") or IMAGE_TAG in tags:
            continue
        vmid = int(r["vmid"])
        reason = ""
        if vmid in owners:
            reason = f"already in the spec as {owners[vmid]}"
        else:
            reason = _own_container(r) or _another_proxers(r, s)
        out.append({
            "vmid": vmid, "name": r.get("name") or "", "node": r.get("node"), "type": r.get("type"),
            "suggested_name": suggest_name(str(r.get("name") or ""), vmid), "pool": r.get("pool") or None,
            "uptime": int(r.get("uptime") or 0), "disk_gb": int(r.get("maxdisk") or 0) >> 30,
            "status": r.get("status"), "tags": tags, "tagged": row_managed(r),
            "cores": r.get("maxcpu"), "memory_mb": int(r.get("maxmem") or 0) >> 20,
            "managed_by": owners.get(vmid), "importable": not reason, "reason": reason,
        })
    return out


READ_ROLE = "ProxerRead"


def sees_all(client: ProxmoxClient) -> bool | None:
    """Whether Proxmox shows Proxer's token every machine, or only those of its pool. None: it does not say."""
    try:
        perms = client.get("/access/permissions") or {}
    except ProxmoxError as e:
        log.debug("the rights of the token cannot be read: %s", e)
        return None
    return any("VM.Audit" in (perms.get(p) or {}) for p in ("/vms", "/"))


def read_command(token: str | None) -> str:
    """What root on the Proxmox host runs so that Proxer sees every machine: a role that can read their configuration
    and state and do nothing else. What Proxer may change stays with its pool."""
    user = (token or "proxer@pve!proxer").split("=", 1)[0]
    # A privilege-separated token has what both its user and the token itself are granted.
    who = [f"--users {shlex.quote(user.split('!')[0])}", *([f"--tokens {shlex.quote(user)}"] if "!" in user else [])]
    # /pool: without it Proxmox hides whose pool a machine is in, and vms.elsewhere() could not tell
    role = f"{READ_ROLE} --privs VM.Audit,Pool.Audit"
    return "\n".join([f"pveum role add {role} 2>/dev/null || pveum role modify {role}",
                      *(f"pveum acl modify {path} {w} --roles {READ_ROLE}" for path in ("/vms", "/pool") for w in who)])


def as_appliance(vm: dict[str, Any], address: str | None, web: str | None, prefix: int) -> VM:
    """The spec of an import as an appliance: Proxer never logs in to it. ``address``: what a person says it has;
    of a VM that Proxer may only read, Proxmox does not tell. The network of a container is left as Proxmox has it."""
    vm = {**vm, "appliance": True, "web": web, "ssh_keys": []}
    if address and vm.get("type") != "container":
        first, *rest = vm["networks"]
        vm["networks"] = [{**first, "mode": "static", "address": f"{address}/{prefix}", "gateway": None}, *rest]
    return VM(**vm)


def suggest_name(name: str, vmid: int) -> str:
    """A valid machine name close to the Proxmox name ('Web_01.lan' -> 'web-01-lan')."""
    s = re.sub(r"[^a-z0-9-]+", "-", (name or "").lower()).strip("-")[:63].strip("-")
    if not s or not s[0].isalpha():
        s = f"vm-{s}".strip("-")[:63].strip("-") if s else f"vm-{vmid}"
    return s if NAME_RE.match(s) and s not in RESERVED_NAMES else f"vm-{vmid}"


def _memory(config: dict) -> int:
    # "2048", or "current=2048" on newer Proxmox versions
    kv = parse_kv(str(config.get("memory") or 512))
    return int(float(kv.get("current") or kv.get("_0") or 512))


def _user_tags(config: dict, notes: list[str]) -> list[str]:
    tags, dropped = [], []
    for t in tags_of(config.get("tags")):
        if t in (MANAGED_TAG, CONTAINER_TAG) or t.startswith(SOURCE_TAG):
            continue
        (tags if TAG_RE.match(t) else dropped).append(t)
    if dropped:
        notes.append(f"tags the spec does not accept: {', '.join(dropped)} "
                     "(a rollout of the infrastructure would remove them)")
    return tags


def _cards(config: dict, notes: list[str], blocking: list[str], address: Callable[[int], str]) -> list[dict]:
    """The network cards; ``address(i)`` is the string that holds ip= and gw= of card i. The spec lists the
    cards as net0, net1, ... without gaps."""
    idx = sorted({int(m.group(2)) for k in config if (m := NIC_KEY.match(k)) and m.group(1) == "net"})
    networks: list[dict] = []
    if not idx:
        blocking.append("no network card: a machine in the spec has at least one")
    elif idx != list(range(len(idx))):
        blocking.append(f"network cards are not numbered without gaps (net{', net'.join(map(str, idx))}); the spec "
                        f"lists them as net0, net1, ...")
    elif len(idx) > MAX_NICS:
        blocking.append(f"{len(idx)} network cards; the spec holds at most {MAX_NICS}")
    else:
        for i in idx:
            kv = parse_kv(str(config[f"net{i}"]))
            if not kv.get("bridge"):
                blocking.append(f"net{i} has no bridge")
                continue
            n: dict[str, Any] = {"bridge": kv["bridge"],
                                 "vlan": int(kv["tag"]) if kv.get("tag", "").isdigit() else None,
                                 "mac": nic_mac(str(config[f"net{i}"])),
                                 "firewall": True if kv.get("firewall") == "1" else None}
            ip = parse_kv(address(i))
            v4 = ip.get("ip", "dhcp")
            if v4 == "dhcp":
                n["mode"] = "dhcp"
            elif "/" in v4:
                n.update(mode="static", address=v4, gateway=ip.get("gw") or None)
            else:
                n["mode"] = "dhcp"
                notes.append(f"net{i}: address setting 'ip={v4}' cannot be mapped; the spec says DHCP")
            if ip.get("ip6") or ip.get("gw6"):
                notes.append(f"net{i}: the IPv6 setting is not in the spec (left as it is)")
            if kv.get("trunks"):
                notes.append(f"net{i}: VLAN trunks are not in the spec (left as they are)")
            networks.append(n)
    return networks


def map_container(row: dict, config: dict, s: Settings, name: str) -> tuple[dict[str, Any], list[str], list[str]]:
    """Like map_vm for an LXC container."""
    notes: list[str] = []
    blocking: list[str] = []
    state = container_state(config)
    if name != state["name"]:
        notes.append(f"name: the container is called '{state['name']}' on Proxmox; once Proxer manages it, a rollout "
                     f"of the infrastructure renames it to '{name}'")
    gb = size_gb(str(config.get("rootfs", "")))
    if gb < 1:
        blocking.append("no root volume with a size of at least 1 GB found")
    volumes = []
    for k in sorted(k for k in config if VOLUME_SLOT.match(k)):
        v = str(config[k])
        kv = parse_kv(v)
        try:
            if v.startswith("/"):
                raise ValueError("a folder of the host")
            volumes.append(Volume(mount=kv.get("mp", ""), size_gb=max(size_gb(v), 1), storage=v.split(":", 1)[0],
                                  backup=kv.get("backup") == "1").model_dump())
        except ValueError:  # pydantic's ValidationError is one
            notes.append(f"{k}: {v.split(',')[0]} at {kv.get('mp')} is not in the spec (left as it is)")
    for k in sorted(config):
        if k.startswith(("dev", "unused")) or k in ("lxc", "hookscript"):
            notes.append(f"{k} is not in the spec (left as it is)")
    if other := [f for f in parse_kv(config.get("features", "")) if f != "nesting"]:
        notes.append(f"features not in the spec: {', '.join(sorted(other))} (left as they are)")
    if str(config.get("unprivileged") or 0) != "1":
        notes.append("the container is privileged: root in it is root on the host. Proxer leaves that as it is, but "
                     "creates only unprivileged containers")
    cores = state["cores"]
    if not cores:
        cores = int(row.get("maxcpu") or 1)
        notes.append(f"no core limit on Proxmox; the spec needs a number and says {cores}")
    if config.get("ostype") not in ("debian", "ubuntu"):
        notes.append(f"the system is '{config.get('ostype') or 'unknown'}': modules and update checks need Debian or "
                     f"Ubuntu")
    if config.get("lock"):
        notes.append(f"the container is locked on Proxmox ({config['lock']})")
    networks = _cards(config, notes, blocking, lambda i: str(config[f"net{i}"]))
    tags = _user_tags(config, notes)
    notes.append(f"SSH: for modules and update checks Proxer needs an SSH server in the container and its public key "
                 f"in /root/.ssh/authorized_keys there; its first run then sets up the user '{SERVICE_USER}'")
    notes.append("template unknown: Proxer did not build this container, so it is marked 'imported' and is never "
                 "replaced or rebuilt")
    notes.append("baseline modules are switched off for the imported machine; switch them on in the editor when "
                 "Proxer should configure the guest")
    return {
        "name": name, "type": "container", "description": str(config.get("description") or "").strip(),
        "node": str(row.get("node")), "vmid": int(row["vmid"]), "image": UNKNOWN_IMAGE, "cores": cores,
        "memory_mb": state["memory"], "disk": {"size_gb": max(gb, 1), "storage": disk_storage(config)},
        "container": {"swap_mb": state["swap"], "nesting": state["nesting"], "volumes": volumes},
        "networks": networks or [{}], "user": SERVICE_USER, "tags": tags, "started": row.get("status") == "running",
        "on_boot": bool(int(config.get("onboot") or 0)), "modules": [], "baseline": False, "imported": True,
    }, notes, blocking


def map_vm(row: dict, config: dict, s: Settings, name: str) -> tuple[dict[str, Any], list[str], list[str]]:
    """(spec data, notes on what cannot be mapped or is missing, reasons the VM cannot be imported)."""
    notes: list[str] = []
    blocking: list[str] = []
    vmid = int(row["vmid"])
    pve_name = str(config.get("name") or row.get("name") or "")
    if name != pve_name:
        notes.append(f"name: the VM is called '{pve_name}' on Proxmox; once Proxer manages it, a rollout of the "
                     f"infrastructure renames it to '{name}'")

    # disks
    disk_key = boot_disk(config)
    gb = size_gb(str(config.get(disk_key, ""))) if disk_key else 0
    if not disk_key or gb < 1:
        blocking.append("no boot disk with a size found")
    cloudinit = False
    for k in sorted(config):
        v = str(config[k])
        if DISK_KEYS.match(k):
            if "cloudinit" in v:
                cloudinit = True
            elif "media=cdrom" in v:
                if not v.startswith("none"):
                    notes.append(f"{k}: CD/DVD drive with {v.split(',')[0]} is not in the spec (left as it is)")
            elif k != disk_key:
                notes.append(f"{k}: extra disk {v.split(',')[0]} ({size_gb(v)} GB) is not in the spec; Proxer "
                             f"leaves it as it is and only knows the boot disk {disk_key}")
        elif k.startswith("unused"):
            notes.append(f"{k}: unused disk {v} is not in the spec (left as it is)")
        elif _EXTRA_HW.match(k) and k != "vga":
            notes.append(f"{k}: this hardware is not in the spec (left as it is)")
    if not cloudinit:
        notes.append("no cloud-init drive: user, SSH keys and addresses from the spec are stored on Proxmox but "
                     "do not reach the guest")
    if "enabled=1" not in str(config.get("agent", "")) and str(config.get("agent", "")).split(",")[0] != "1":
        notes.append("the QEMU guest agent is not enabled: Proxer cannot learn a DHCP address; give the first "
                     "card a static address or enable the agent")
    if int(config.get("sockets") or 1) > 1:
        notes.append(f"{config.get('sockets')} CPU sockets: the spec holds the total number of cores; the sockets "
                     f"stay until the cores are changed")
    if config.get("balloon") not in (None, "", 0, "0"):
        notes.append("memory ballooning is not in the spec (left as it is)")
    if config.get("lock"):
        notes.append(f"the VM is locked on Proxmox ({config['lock']})")

    networks = _cards(config, notes, blocking, lambda i: str(config.get(f"ipconfig{i}") or ""))

    # access
    user = str(config.get("ciuser") or "")
    if not user:
        user = SERVICE_USER
        notes.append(f"no cloud-init user on the VM: Proxer logs in as '{user}'. If there is no such account yet, run "
                     f"the login script from the machine's page on it")
    elif not USER_RE.match(user):
        notes.append(f"cloud-init user '{user}' is not a name the spec accepts; the spec uses '{SERVICE_USER}'")
        user = SERVICE_USER
    keys = [k.strip() for k in unquote(str(config.get("sshkeys") or "")).splitlines() if k.strip()]
    notes.append("SSH: modules and update checks need Proxer's public key on the guest; once Proxer manages the "
                 "VM, a rollout of the infrastructure adds it to the cloud-init keys"
                 + ("" if cloudinit else " (no cloud-init drive: add the key on the guest by hand)"))

    tags = _user_tags(config, notes)
    notes.append("image unknown: Proxer did not build this VM, so it is marked 'imported' and is never replaced or "
                 "rebuilt from an image")
    notes.append("baseline modules are switched off for the imported machine; switch them on in the editor when "
                 "Proxer should configure the guest")

    data: dict[str, Any] = {
        "name": name, "description": str(config.get("description") or "").strip(), "node": str(row.get("node")),
        "vmid": vmid, "image": UNKNOWN_IMAGE,
        "cores": int(config.get("cores") or 1) * int(config.get("sockets") or 1), "memory_mb": _memory(config),
        "disk": {"size_gb": max(gb, 1), "storage": disk_storage(config)},
        "networks": networks or [{}], "user": user, "ssh_keys": keys, "tags": tags,
        "started": row.get("status") == "running", "on_boot": bool(int(config.get("onboot") or 0)),
        "modules": [], "baseline": False, "imported": True,
    }
    return data, notes, blocking


def preview(client: ProxmoxClient, s: Settings, vms: list[VM], known_vmids: dict[str, int], taken_names: set[str],
            vmids: list[int], names: dict[int, str] | None = None) -> list[dict]:
    """What importing these VM IDs would write. ``names`` overrides the machine name per VM ID.
    ``taken_names``: every name with a file in vms/ (also files that do not load)."""
    names = names or {}
    rows = {int(r["vmid"]): r for r in _rows(client)}
    owners = _owners(vms, known_vmids)
    out: list[dict] = []
    chosen: dict[str, int] = {}
    for vmid in dict.fromkeys(int(v) for v in vmids):
        row = rows.get(vmid)
        entry: dict[str, Any] = {"vmid": vmid, "proxmox_name": (row or {}).get("name") or "",
                                 "node": (row or {}).get("node"), "name": "", "suggested_name": "", "vm": None,
                                 "type": (row or {}).get("type"), "tagged": row_managed(row or {}),
                                 "unmapped": [], "conflicts": []}
        out.append(entry)
        conflicts: list[str] = entry["conflicts"]
        if row is None:
            conflicts.append(f"VM {vmid} does not exist on Proxmox (or Proxer's API token may not see it)")
            continue
        if own := _own_container(row) or (vmid not in owners and _another_proxers(row, s)):
            conflicts.append(own)
            continue
        if row.get("template"):
            conflicts.append("a template, not a VM")
            continue
        if vmid in owners:
            conflicts.append(f"VM ID {vmid} is already in the spec as {owners[vmid]}")
            continue
        pve_name = str(row.get("name") or "")
        entry["suggested_name"] = suggest_name(pve_name, vmid)
        name = (names.get(vmid) or pve_name).strip()
        entry["name"] = name
        if not NAME_RE.match(name) or name in RESERVED_NAMES:
            conflicts.append(f"'{name}' is not a valid machine name (lowercase letters, digits and dashes, starts "
                             f"with a letter); pick another, e.g. {entry['suggested_name']}")
        elif name in taken_names:
            conflicts.append(f"a machine named {name} already exists in the spec")
        elif name in chosen:
            conflicts.append(f"the name {name} is also chosen for VM {chosen[name]}")
        else:
            chosen[name] = vmid
        try:
            config = client.get(f"/nodes/{row.get('node')}/{row.get('type')}/{vmid}/config") or {}
        except ProxmoxError as e:
            conflicts.append(f"the config of VM {vmid} cannot be read: {e}")
            continue
        mapper = map_container if row.get("type") == "lxc" else map_vm
        data, notes, blocking = mapper(row, config, s, name or entry["suggested_name"])
        entry["unmapped"] = notes
        conflicts.extend(blocking)
        try:
            vm = VM(**data)
        except ValidationError as e:
            if not conflicts:  # an invalid name is already said above
                conflicts.extend(f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors())
            continue
        for other in vms:
            clash = {n.mac for n in vm.networks if n.mac} & {n.mac for n in other.networks if n.mac}
            if clash:
                conflicts.append(f"MAC address {sorted(clash)[0]} is already used by {other.name} in the spec")
            static = {n.address.split("/")[0] for n in vm.networks if n.mode == "static" and n.address} & \
                {n.address.split("/")[0] for n in other.networks if n.mode == "static" and n.address}
            if static:
                conflicts.append(f"address {sorted(static)[0]} is already used by {other.name} in the spec")
        if entry["tagged"]:
            entry["unmapped"].insert(0, f"the VM already carries the '{MANAGED_TAG}' tag: Proxer manages it right "
                                        f"after the import (review the plan before the next rollout)")
        entry["vm"] = vm.model_dump(mode="json", exclude_none=True)
    return out


def manage(client: ProxmoxClient, vm: VM, vmid: int) -> list[str]:
    """The explicit hand-over of an imported VM or container: add Proxer's tag(s) on Proxmox (nothing else).
    Returns its tags afterwards."""
    if not vm.imported:
        raise EngineError(f"{vm.name} was not imported; a VM Proxer built carries the tag already")
    if not vm.vmid or vm.vmid != vmid:
        raise EngineError(f"{vm.name} is linked to VM {vm.vmid}, not {vmid}; nothing was changed")
    row = next((r for r in _rows(client) if int(r.get("vmid") or 0) == vmid), None)
    if row is None:
        raise EngineError(f"VM {vmid} does not exist on Proxmox")
    kind = "lxc" if vm.is_container else "qemu"
    if row.get("type") != kind or row.get("template"):
        what = "template" if row.get("template") else "container" if row.get("type") == "lxc" else "VM"
        raise EngineError(f"ID {vmid} is a {what}, not a {'container' if vm.is_container else 'VM'}")
    if own := _own_container(row):
        raise EngineError(f"ID {vmid} is {own}; Proxer does not manage itself")
    node = str(row.get("node"))
    path = f"/nodes/{node}/{kind}/{vmid}/config"
    config = client.get(path) or {}
    tags = tags_of(config.get("tags"))
    if is_managed(config.get("tags"), vm.is_container):
        return tags
    tags = sorted({*tags, MANAGED_TAG, *([CONTAINER_TAG] if vm.is_container else [])})
    write = client.put if vm.is_container else client.post
    client.wait_task(node, write(path, tags=";".join(tags)), timeout=120)
    log.info("import: VM %s (%s) now carries the '%s' tag", vmid, vm.name, MANAGED_TAG)
    return tags
