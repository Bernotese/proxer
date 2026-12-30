"""VM reconciler: compare the spec with what Proxmox has, plan the changes, apply them.

There is no state file. A VM belongs to Proxer when it carries the ``proxer`` tag; its VM ID
is written back into ``vms/<name>.yaml`` after it is created, so the spec alone finds it.

Every difference becomes a :class:`Change`. The same list is the plan (before apply), the
drift report (on a schedule) and the input for *adopt* (copy what Proxmox has into the spec).

The image a VM was built from is recorded on the VM itself, as the tag ``proxer-from-<image id>``
(set when Proxer clones it, added to older VMs by the next apply). A spec with another image, or
with another ``disk.storage`` than the one the boot disk is on, means *replace*: destroy and build
again, only with ``allow_replace``.

Data disks (``disks``) are the slots ``scsi10`` and up (:func:`data_slot`). A missing one is added, a
smaller one grows; nothing else ever happens to them: a disk the spec no longer lists stays attached,
and a disk on another storage than the spec names is not moved. A VM that was imported
(``imported: true``) was never built by Proxer: it has no recorded image and is never replaced.

LXC containers (``type: container``) go through the same plan and the same rules. What differs for them (their
Proxmox config, system templates instead of images, volumes instead of data disks) is in :mod:`.containers`.
"""
from __future__ import annotations

import logging
import re
import secrets
import threading
import time
from collections.abc import Callable, Container
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from ..models import DATA_DISK_SLOT, MAX_DATA_DISKS, VM, DataDisk, Network, Settings
from ..proxmox import ProxmoxClient, ProxmoxError
from . import EngineError, Reporter, cancelled
from . import containers as ct
from .pveconf import COPY_IDS, NET_MODELS, nic_mac, normalize_ipconfig, parse_kv, size_gb, tags_of

log = logging.getLogger(__name__)

MANAGED_TAG = "proxer"
IMAGE_TAG = "proxer-image"
SOURCE_TAG = "proxer-from-"  # + image id: the image a VM was built from
_TAG_OK = re.compile(r"^[a-z0-9_][a-z0-9_+.-]*\Z")

# Spec field shown to people for each compared Proxmox setting.
SPEC_FIELD = {
    "name": "name", "cores": "cores", "memory": "memory_mb", "disk_gb": "disk.size_gb",
    "ciuser": "user", "sshkeys": "ssh_keys", "tags": "tags", "description": "description",
    "onboot": "on_boot", "started": "started", "swap": "container.swap_mb", "nesting": "container.nesting",
}
NIC_KEY = re.compile(r"^(net|ipconfig)(\d+)$")
DATA_DISK_KEY = re.compile(r"^disk(\d+)_gb$")  # disk1_gb = disks[0], on Proxmox scsi10
REBOOT_FIELDS = {"cores", "memory", "ciuser", "sshkeys"}  # plus every ipconfig<i>
CLOUDINIT_FIELDS = {"ciuser", "sshkeys"}  # plus every ipconfig<i>
DISK_KEYS = re.compile(r"^(scsi|virtio|sata|ide)\d+$")


@dataclass
class Change:
    vm: str
    kind: str  # create | update | resize | start | stop | replace | destroy | unmanaged | error
    field: str | None = None
    current: Any = None
    desired: Any = None
    note: str = ""
    destructive: bool = False
    vmid: int | None = None
    # replace and destroy: the disks of the VM as it is now, all of which go with it (lost_disks())
    loses: list[str] | None = None
    # replace and destroy, unless settings.replace_backup is "off": the newest backup of the VM (last_backup())
    backup: dict | None = None
    machine: str = "vm"  # vm | container

    def to_dict(self) -> dict:
        d = asdict(self)
        d["spec_field"] = spec_field(self.field)
        return d


def spec_field(key: str | None) -> str | None:
    m = NIC_KEY.match(key or "")
    if m:
        return f"networks[{m.group(2)}]"
    i = data_index(key)
    if i is not None:
        return f"disks[{i}].size_gb"
    if (mount := ct.volume_mount(key)) is not None:
        return f"container.volumes[{mount}].size_gb"
    return SPEC_FIELD.get(key or "", key)


def data_index(key: str | None) -> int | None:
    """Index into ``vm.disks`` for a ``disk<n>_gb`` field, else None."""
    m = DATA_DISK_KEY.match(key or "")
    return int(m.group(1)) - 1 if m else None


def data_slot(index: int) -> str:
    """The Proxmox slot of data disk ``index`` (0 = the first one): scsi10, scsi11, ..."""
    return f"scsi{DATA_DISK_SLOT + index}"


def data_volume(disk: DataDisk, s: Settings) -> str:
    """What creates the disk on Proxmox: '<storage>:<size in GB>', with discard passed down to the storage."""
    return f"{disk.storage or s.default_storage}:{disk.size_gb},discard=on"


def nic_index(key: str | None) -> int | None:
    m = NIC_KEY.match(key or "")
    return int(m.group(2)) if m else None


def is_cloudinit(key: str | None) -> bool:
    return key in CLOUDINIT_FIELDS or (key or "").startswith("ipconfig")


@dataclass
class VMPlan:
    vm: VM
    vmid: int | None
    node: str
    exists: bool
    changes: list[Change] = field(default_factory=list)
    source: tuple[int, str] | None = None  # template (vmid, node) for a create
    template: ct.SystemTemplate | None = None  # the same for a container
    actual: dict = field(default_factory=dict)
    config: dict = field(default_factory=dict)  # raw Proxmox config of an existing VM
    status: str | None = None
    resume: bool = False  # a create that was interrupted: the machine is there and only has to be finished
    build: str = ""  # the image it is made from has no template yet: the run builds that first (Engine.apply)

    @property
    def new_cloudinit(self) -> bool:
        """Whether the changes give the guest other cloud-init data. Its name is the host name in them."""
        fields = {c.field for c in self.changes if c.kind == "update"}
        drive = any("cloudinit" in str(v) for k, v in self.config.items() if DISK_KEYS.match(k))
        return not self.vm.is_container and (any(is_cloudinit(f) for f in fields) or "name" in fields and drive)


@dataclass
class Plan:
    vms: list[VMPlan] = field(default_factory=list)
    orphans: list[Change] = field(default_factory=list)
    # vms/*.yaml files that do not load. While there are any, no orphan is destroyed: the VM of a
    # broken file would look like an orphan (security review: a typo must never delete a VM).
    broken: list[Change] = field(default_factory=list)
    # Spec files that claim the same VM (ID or name). Their machines carry these as errors and nothing in
    # this plan is destroyed or replaced while there are any: which file describes the VM is not known.
    conflicts: list[Change] = field(default_factory=list)
    checked: float = field(default_factory=time.time)

    @property
    def changes(self) -> list[Change]:
        return self.broken + [c for p in self.vms for c in p.changes] + self.orphans

    @property
    def errors(self) -> list[Change]:
        return [c for c in self.changes if c.kind == "error"]

    def summary(self, only: Container[str] | None = None) -> dict:
        counts: dict[str, int] = {}
        for c in self.changes:
            if only is None or c.vm in only:
                counts[c.kind] = counts.get(c.kind, 0) + 1
        return counts

    def to_dict(self, only: Container[str] | None = None) -> dict:
        """``only``: just the changes of these machines."""
        return {"checked": self.checked, "summary": self.summary(only),
                "changes": [c.to_dict() for c in self.changes if only is None or c.vm in only]}


# --- desired / actual -----------------------------------------------------------------
def ssh_keys_for(vm: VM, s: Settings, proxer_key: str | None) -> list[str]:
    keys = [k.strip() for k in (vm.ssh_keys or s.default_ssh_keys) if k.strip()]
    if proxer_key and proxer_key.strip() not in keys:
        keys.append(proxer_key.strip())
    return keys


def ipconfig(n: Network) -> str:
    if n.mode == "static" and n.address:
        return f"ip={n.address}" + (f",gw={n.gateway}" if n.gateway else "")
    return "ip=dhcp"


def net_spec(n: Network, s: Settings) -> str:
    """The parts of a net<i> string Proxer manages, e.g. 'bridge=vmbr0,tag=20'."""
    out = f"bridge={n.bridge or s.default_bridge}"
    if n.vlan:
        out += f",tag={n.vlan}"
    if n.firewall is not None:
        out += f",firewall={int(n.firewall)}"
    if n.mac:
        out += f",macaddr={n.mac}"
    return out


def source_tag(image: str) -> str | None:
    """The tag that records the image on a VM; None for a name Proxmox would not take as a tag."""
    tag = f"{SOURCE_TAG}{(image or '').strip().lower()}"
    return tag if image and _TAG_OK.match(tag) else None


def built_from(tags: list[str]) -> str | None:
    """The image id recorded on a VM, None when there is none (or more than one: unknown)."""
    found = [t[len(SOURCE_TAG):] for t in tags if t.startswith(SOURCE_TAG)]
    return found[0] if len(found) == 1 else None


def user_tags(tags: Any) -> list[str]:
    """Tags without the ones Proxer keeps for itself on a VM or container."""
    return [t for t in (tags or []) if t not in (MANAGED_TAG, ct.CONTAINER_TAG) and not t.startswith(SOURCE_TAG)]


def own_tags(vm: VM) -> list[str]:
    src = None if vm.imported else source_tag(vm.image)
    return [MANAGED_TAG, *([ct.CONTAINER_TAG] if vm.is_container else []), *([src] if src else [])]


def is_managed(tags: Any, container: bool) -> bool:
    """Whether Proxer may touch a guest with these tags. A container needs a tag of its own next to
    ``proxer``: the container Proxer itself runs in carries that one too, and must never look like a machine
    Proxer manages (as an orphan it would be offered for destruction)."""
    have = tags_of(tags)
    return MANAGED_TAG in have and (not container or ct.CONTAINER_TAG in have)


def row_managed(row: dict) -> bool:
    return is_managed(row.get("tags"), row.get("type") == "lxc")


def api_of(vm: VM) -> str:
    """The part of the Proxmox API path (and the resource type) that stands for this kind of machine."""
    return "lxc" if vm.is_container else "qemu"


def desired_state(vm: VM, s: Settings, proxer_key: str | None) -> dict[str, Any]:
    nics: dict[str, Any] = {}
    for i, n in enumerate(vm.networks):
        nics[f"net{i}"] = net_spec(n, s)
        if not vm.appliance:
            nics[f"ipconfig{i}"] = ipconfig(n)
    return {
        "name": vm.name,
        "cores": vm.cores,
        "memory": vm.memory_mb,
        "disk_gb": vm.disk.size_gb,
        **{f"disk{i + 1}_gb": d.size_gb for i, d in enumerate(vm.disks or [])},
        **nics,
        # A container has no cloud-init: its login is set up over SSH (containers.ensure_login). An appliance has
        # neither: nothing of Proxer's gets into it. The user of cloud-init is written once, when a VM is made: later
        # it would make cloud-init treat the next boot as the first one, and the login is moved over SSH (service_user).
        **(ct.desired(vm) if vm.is_container else {} if vm.appliance else
           {"sshkeys": ssh_keys_for(vm, s, proxer_key)}),
        "tags": sorted({*own_tags(vm), *vm.tags}),
        "description": vm.description.strip(),
        "onboot": vm.on_boot,
        "started": vm.started,
    }


def boot_disk(config: dict) -> str | None:
    if config.get("rootfs"):
        return "rootfs"  # a container
    order = parse_kv(config.get("boot", "")).get("order", "")
    for key in [*order.split(";"), "scsi0", "virtio0", "sata0", "ide0"]:
        v = config.get(key)
        if key and DISK_KEYS.match(key) and v and "media=cdrom" not in v and "cloudinit" not in v:
            return key
    return None


def lost_disks(config: dict) -> list[str]:
    """Every disk a replace takes with it, readable and in a fixed order: the boot disk, data disks and
    detached ones ('scsi10: 50 GB on local-lvm'). What a person confirms before a replace, and what the
    run compares again before it starts."""
    out = []
    for key in sorted(config):
        v = str(config[key] or "")
        if not v or "media=cdrom" in v or "cloudinit" in v:
            continue
        volume = v.split(",")[0]
        if DISK_KEYS.match(key) or key == "rootfs" or (ct.VOLUME_SLOT.match(key) and not volume.startswith("/")):
            out.append(f"{key}: {size_gb(v)} GB on {volume.split(':', 1)[0]}")
        elif re.match(r"^unused\d+$", key):
            out.append(f"{key}: {volume}")
    return out


def last_backup(client: ProxmoxClient, node: str, vmid: int, max_age_hours: int,
                now: float | None = None) -> dict:
    """The newest finished backup of a VM on the backup storages of its node, as proof that its data
    exists somewhere else before a replace deletes the disks. ``state``: ``current`` (not older than
    ``max_age_hours``), ``stale``, ``missing`` (every backup storage was read, none holds one) or
    ``unknown`` (a storage could not be read, usually a missing privilege: no proof either way).
    A backup whose verification failed is not counted. Read-only: nothing is created or restored."""
    now = time.time() if now is None else now
    try:
        storages = [str(s.get("storage")) for s in (client.get(f"/nodes/{node}/storage") or [])
                    if "backup" in str(s.get("content") or "").split(",") and s.get("storage")
                    and s.get("enabled", 1) not in (0, "0")]
    except ProxmoxError as e:
        log.debug("backup check of VM %s: storages of %s not readable (%s)", vmid, node, type(e).__name__)
        return {"state": "unknown", "time": None, "storage": None, "volid": None,
                "text": "unknown: the backup storages cannot be read (missing privilege?)"}
    best: dict | None = None
    unread: list[str] = []
    for st in sorted(storages):
        try:
            items = client.get(f"/nodes/{node}/storage/{st}/content", content="backup", vmid=vmid) or []
        except ProxmoxError as e:
            log.debug("backup check of VM %s: storage %s not readable (%s)", vmid, st, type(e).__name__)
            unread.append(st)
            continue
        for it in items:
            if it.get("content") not in (None, "backup") or str(it.get("vmid")) != str(vmid) or not it.get("ctime"):
                continue
            if (it.get("verification") or {}).get("state") == "failed":
                continue
            if best is None or float(it["ctime"]) > best["time"]:
                best = {"time": float(it["ctime"]), "storage": st, "volid": str(it.get("volid") or "")}
    if best is None:
        if unread or not storages:
            why = (f"cannot be read: {', '.join(unread)} (missing privilege?)" if unread
                   else "no backup storage is visible")
            return {"state": "unknown", "time": None, "storage": None, "volid": None, "text": f"unknown: {why}"}
        return {"state": "missing", "time": None, "storage": None, "volid": None,
                "text": f"none found on {', '.join(sorted(storages))}"}
    age = max(0.0, now - best["time"])
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(best["time"]))
    old = f"{int(age // 3600)} h old" if age < 72 * 3600 else f"{int(age // 86400)} days old"
    fresh = age <= max_age_hours * 3600
    return {**best, "state": "current" if fresh else "stale",
            "text": f"{when} on {best['storage']} ({old}{'' if fresh else f', older than {max_age_hours} h'})"}


def disk_storage(config: dict) -> str | None:
    """The storage the boot disk is on ('local-lvm:vm-100-disk-0,size=32G' -> 'local-lvm')."""
    key = boot_disk(config)
    volume = str(config.get(key, "")).split(",")[0] if key else ""
    return volume.split(":", 1)[0] if ":" in volume else None


def actual_net(value: str) -> str:
    """net<i> from Proxmox in the same form as :func:`net_spec`, with firewall and MAC always shown."""
    kv = parse_kv(value)
    out = f"bridge={kv.get('bridge', '')}"
    if kv.get("tag"):
        out += f",tag={kv['tag']}"
    if kv.get("firewall") == "1":
        out += ",firewall=1"
    mac = nic_mac(value)
    if mac:
        out += f",macaddr={mac}"
    return out


def net_matches(want: str, have: str | None) -> bool:
    """Bridge and VLAN must match; firewall and MAC only when the spec sets them."""
    if have is None:
        return False
    w, h = parse_kv(want), parse_kv(have)
    if w.get("bridge") != h.get("bridge") or w.get("tag") != h.get("tag"):
        return False
    if "firewall" in w and w["firewall"] != h.get("firewall", "0"):
        return False
    return not ("macaddr" in w and w["macaddr"].upper() != (h.get("macaddr") or "").upper())


def actual_state(config: dict, status: str | None, container: bool = False) -> dict[str, Any]:
    disk_key = boot_disk(config)
    keys = unquote(config.get("sshkeys", "") or "")
    nics: dict[str, Any] = {}
    for i in sorted({int(m.group(2)) for k in config if (m := NIC_KEY.match(k))}):
        if config.get(f"net{i}"):
            nics[f"net{i}"] = actual_net(config[f"net{i}"])
        if container:
            nics[f"ipconfig{i}"] = ct.net_address(config[f"net{i}"])
        elif config.get(f"ipconfig{i}") or i == 0:
            # Proxmox treats a missing ipconfig0 as DHCP; further cards without one get no address.
            nics[f"ipconfig{i}"] = normalize_ipconfig(config.get(f"ipconfig{i}", ""))
    common = {
        "disk_gb": size_gb(config.get(disk_key, "")) if disk_key else 0,
        **nics,
        "tags": tags_of(config.get("tags")),
        "description": str(config.get("description") or "").strip(),
        "onboot": bool(int(config.get("onboot") or 0)),
        "started": status == "running",
    }
    if container:
        return {**ct.actual(config), **common}
    return {
        **common,
        "name": config.get("name"),
        "cores": int(config.get("cores") or 1) * int(config.get("sockets") or 1),
        "memory": int(str(config.get("memory") or 512)),
        **{f"disk{i + 1}_gb": size_gb(config[data_slot(i)]) for i in range(MAX_DATA_DISKS)
           if config.get(data_slot(i)) and data_slot(i) != disk_key},
        "ciuser": config.get("ciuser"),
        "sshkeys": [k.strip() for k in keys.splitlines() if k.strip()],
    }


# --- finding VMs --------------------------------------------------------------------------
def elsewhere(row: dict, s: Settings) -> bool:
    """Whether a machine or template is in a pool of somebody else, for example of another Proxer on the cluster. Its
    tags are then not a word to this one. Only told apart where Proxer has a pool of its own."""
    own, pool = s.proxmox_pool, str(row.get("pool") or "")
    return bool(own and pool and pool != own and not pool.startswith(f"{own}/"))


def _ours(rows: list[dict], s: Settings, vms: list[VM], known_vmids: dict[str, int]) -> list[dict]:
    """The rows a plan is about. What the spec names by its ID counts wherever it is."""
    named = {i for vm in vms if (i := vm.vmid or known_vmids.get(vm.name))} | {t.vmid for t in s.templates.values()}
    return [r for r in rows if r.get("vmid") in named or not elsewhere(r, s)]


def find_row(vm: VM, rows: list[dict], known_vmid: int | None = None) -> dict | None:
    vmid = vm.vmid or known_vmid
    if vmid:
        return next((r for r in rows if r.get("vmid") == vmid), None)
    named = [r for r in rows if r.get("name") == vm.name and r.get("type") == api_of(vm) and row_managed(r)
             and not r.get("template")]
    return named[0] if len(named) == 1 else None


def mapping_conflicts(vms: list[VM], files: list[str], found: list[dict | None]) -> dict[int, str]:
    """Spec files that claim the same VM, as index into ``vms`` -> what is wrong. ``found`` is the row
    find_row() gave each of them. Two files meet on a VM ID (written in the file, remembered from an
    earlier apply, or found by name) or on the machine name; either way one VM would be changed, or
    built, from two descriptions."""
    groups: dict[tuple[str, object], list[int]] = {}
    for i, (vm, row) in enumerate(zip(vms, found, strict=True)):
        vmid = int(row["vmid"]) if row is not None else vm.vmid
        if vmid:
            groups.setdefault(("id", vmid), []).append(i)
        groups.setdefault(("name", vm.name), []).append(i)
    out: dict[int, str] = {}
    for (kind, key), members in groups.items():
        if len(members) < 2:
            continue
        names = ", ".join(sorted(files[i] for i in members))
        what = f"VM {key} is claimed by" if kind == "id" else f"the name '{key}' is used by"
        for i in members:
            out.setdefault(i, f"{what} more than one spec file ({names}); keep one of them. These machines "
                              f"are left alone, and nothing is destroyed or replaced, until that is fixed")
    return out


def template_name(image_id: str) -> str:
    """The name of an image's template on Proxmox: the image ID as a DNS name (``ubuntu-24-04``)."""
    return image_id.replace(".", "-")


def image_templates(rows: list[dict], image_id: str) -> list[dict]:
    """Templates Proxer built for an image, the current one first. There is one per image, named
    ``template_name()``; others exist only while a rebuild swaps them (``<name>-old``), when an old one
    could not be deleted, or from Proxer before 0.11 (``<name>-<YYYYmmdd-HHMM>``, newest first)."""
    tag, current = image_tag(image_id), template_name(image_id)
    found = [r for r in rows if r.get("template") and tag in tags_of(r.get("tags"))]
    return sorted(found, key=lambda r: (r.get("name") == current, str(r.get("name") or ""), r.get("vmid", 0)),
                  reverse=True)


def unsure_template(rows: list[dict], image_id: str) -> dict | None:
    """A template of the image Proxmox says nothing about at the moment: right after a node started, or while it cannot
    be reached, /cluster/resources has only its ID and its tags. It is there, so nothing is built in its place."""
    return next((r for r in rows if r.get("status") == "unknown" and not r.get("template")
                 and {IMAGE_TAG, image_tag(image_id)} <= set(tags_of(r.get("tags")))), None)


def image_tag(image_id: str) -> str:
    return f"img-{image_id}"


def resolve_source(vm: VM, s: Settings, rows: list[dict]) -> tuple[int, str] | str:
    """The template a new VM is cloned from: newest build of its image, else a static template."""
    built = image_templates(rows, vm.image)
    if built:
        return int(built[0]["vmid"]), str(built[0]["node"])
    t = s.templates.get(vm.image)
    if t:
        row = next((r for r in rows if r.get("vmid") == t.vmid), None)
        if row is None:
            return f"template {t.vmid} for '{vm.image}' does not exist on Proxmox"
        if not row.get("template"):
            return f"VM {t.vmid} for '{vm.image}' exists but is not a template"
        return t.vmid, t.node or str(row.get("node"))
    if r := unsure_template(rows, vm.image):
        return (f"Proxmox does not know the state of template {r['vmid']} on {r.get('node')} right now: the node has "
                f"just started or cannot be reached. Try again in a minute")
    return (f"no template for image '{vm.image}' yet: build it under Images "
            f"(or add a static template in Settings)")


# --- planning -------------------------------------------------------------------------------
def plan(client: ProxmoxClient, s: Settings, vms: list[VM], proxer_key: str | None,
         known_vmids: dict[str, int] | None = None, broken: dict[str, str] | None = None,
         files: list[str] | None = None, half_made: dict[str, dict] | None = None,
         images: Container[str] = (), noted: Container[int] = ()) -> Plan:
    """``files``: the spec file of each entry of ``vms`` (same order), for messages. A file's name and
    the name inside it are not tied to each other, so two files can describe the same machine.
    ``half_made``: machines a run began to make and may not have finished (OpenChanges.half_made). ``noted``: the VM
    IDs Proxer remembers of its machines. With a pool of its own, only those and what is in the pool are taken for
    machines that left the spec: the tag alone could be somebody else's."""
    known_vmids = known_vmids or {}
    files = files if files is not None else [f"vms/{vm.name}.yaml" for vm in vms]
    rows = [r for r in (client.get("/cluster/resources", type="vm") or []) if r.get("type") in ("qemu", "lxc")]
    rows = _ours(rows, s, vms, known_vmids)
    qemu = [r for r in rows if r.get("type") == "qemu"]
    out = Plan()
    for path, reason in sorted((broken or {}).items()):
        out.broken.append(Change(path, "error", note=f"does not load ({reason}); fix it first, no VM is "
                                                     f"destroyed while a spec file is broken"))
    claimed: set[int] = set()
    # Every spec is matched to its VM first: a VM that two files claim is found before any change is planned.
    begun = {vm.name: x for vm in vms if (x := _begun(client, vm, rows, (half_made or {}).get(vm.name)))}
    found = [begun[vm.name][0] if vm.name in begun else find_row(vm, rows, known_vmids.get(vm.name)) for vm in vms]
    conflicts = mapping_conflicts(vms, files, found)
    for i, (vm, row) in enumerate(zip(vms, found, strict=True)):
        node = vm.node or s.default_node
        if i in conflicts:
            vmid = int(row["vmid"]) if row is not None else vm.vmid
            if row is not None:
                claimed.add(int(row["vmid"]))  # claimed twice is still claimed: never an orphan
            p = VMPlan(vm=vm, vmid=vmid, node=str(row.get("node")) if row is not None else node,
                       exists=row is not None, status=row.get("status") if row is not None else None)
            p.changes.append(Change(vm.name, "error", vmid=vmid, note=conflicts[i]))
            out.conflicts.extend(p.changes)
            out.vms.append(p)
            continue
        if row is None:
            p = VMPlan(vm=vm, vmid=vm.vmid, node=node, exists=False)
            src = _source(client, vm, s, qemu, node)
            if vm.imported:
                # Never built by Proxer and nothing to build it from: say so instead of cloning some image.
                p.changes.append(Change(vm.name, "error", vmid=vm.vmid,
                                        note="the imported VM no longer exists on Proxmox; remove the machine "
                                             "from the spec, or set an image and remove 'imported' to let "
                                             "Proxer build it"))
            elif isinstance(src, str) and buildable(vm, s, images) and not unsure_template(qemu, vm.image):
                p.build = vm.image
                p.changes.append(Change(vm.name, "create", vmid=vm.vmid,
                                        note=f"builds the image {vm.image} first, then clones it to {node}"))
            elif isinstance(src, str):
                p.changes.append(Change(vm.name, "error", note=src))
            elif isinstance(src, ct.SystemTemplate):
                p.template = src
                p.changes.append(Change(vm.name, "create", vmid=vm.vmid,
                                        note=f"container on {node} from {src.id} {src.version}"
                                             f"{'' if src.volid else ' (downloaded first)'}"))
            else:
                p.source = src
                p.changes.append(Change(vm.name, "create", vmid=vm.vmid,
                                        note=f"clone template {src[0]} on {src[1]} to {node}"))
            out.vms.append(p)
            continue

        vmid = int(row["vmid"])
        claimed.add(vmid)
        if vm.name in begun:
            busy = begun[vm.name][1]
            p = VMPlan(vm=vm, vmid=vmid, node=str(row.get("node")), exists=False, resume=True)
            p.changes.append(Change(vm.name, "error", vmid=vmid, note=f"Proxmox is still making {vmid}. Try again when "
                                    "its task is done; if there is none, unlock and remove it on Proxmox")
                             if busy else
                             Change(vm.name, "create", vmid=vmid, note=f"finishes {vmid}, which an interrupted run "
                                                                       "has begun"))
            out.vms.append(p)
            continue
        p = VMPlan(vm=vm, vmid=vmid, node=str(row.get("node")), exists=True, status=row.get("status"))
        out.vms.append(p)
        if row.get("type") != api_of(vm) or row.get("template"):
            found_type = "container" if row.get("type") == "lxc" else "VM"
            p.changes.append(Change(vm.name, "error", vmid=vmid,
                                    note=f"ID {vmid} is a template" if row.get("template") else
                                    f"ID {vmid} is a {found_type}, the spec says 'type: {vm.type}'. A machine cannot "
                                    f"change between VM and container; make a new one"))
            continue
        if not row_managed(row):
            if vm.imported:
                # Imported and not handed over yet: read-only on purpose, not an error.
                p.changes.append(Change(vm.name, "unmanaged", vmid=vmid,
                                        note=f"not managed: tag missing. VM {vmid} was imported and Proxer does not "
                                             f"touch it until it carries the '{needed_tags(vm)}' tag (machine page: "
                                             f"'Let Proxer manage this {'container' if vm.is_container else 'VM'}')"))
            else:
                p.changes.append(Change(vm.name, "error", vmid=vmid,
                                        note=f"VM {vmid} '{row.get('name')}' exists but is not managed by Proxer "
                                             f"(no '{needed_tags(vm)}' tag). Import it (Machines → Import from "
                                             f"Proxmox) or pick another VM ID."))
            continue
        if p.node != node and vm.imported:
            p.changes.append(Change(vm.name, "error", "node", p.node, node, vmid=vmid,
                                    note="an imported VM cannot be recreated on another node (there is no image to "
                                         "build it from); migrate it in Proxmox or adopt the node"))
            continue
        p.config = client.get(f"/nodes/{p.node}/{api_of(vm)}/{vmid}/config") or {}
        if p.node != node:
            p.changes.append(Change(vm.name, "replace", "node", p.node, node, vmid=vmid, destructive=True,
                                    note=f"it runs on {p.node}, the spec says {node}. If Proxmox moved it, "
                                         f"adopt the node (Rollout > Drift). Rolling this out builds the machine "
                                         f"again on {node}; data on its disk is lost",
                                    loses=lost_disks(p.config), backup=backup_of(client, s, p.node, vmid, vm)))
            continue
        p.actual = actual_state(p.config, p.status, vm.is_container)
        replace = replace_changes(vm, vmid, p.config)
        proof = backup_of(client, s, p.node, vmid, vm) if replace else None
        for ch in replace:
            ch.loses = lost_disks(p.config)
            ch.backup = proof
        if replace:
            src = _source(client, vm, s, qemu, node)
            if isinstance(src, str) and buildable(vm, s, images):
                p.build = vm.image
            elif isinstance(src, str):
                p.changes.append(Change(vm.name, "error", vmid=vmid, note=f"cannot replace: {src}"))
            p.changes.extend(replace)
            continue
        p.changes.extend(diff(vm, vmid, desired_state(vm, s, proxer_key), p.actual))
        tag = None if vm.imported else source_tag(vm.image)
        if tag and built_from(p.actual["tags"]) is None:
            # Built before Proxer recorded images (or the tag was removed by hand): the spec's image is
            # taken as the one it was built from. Only a tag is written.
            p.changes.append(Change(vm.name, "update", "image", None, vm.image, vmid=vmid,
                                    note=f"records the image on the VM (tag '{tag}'); nothing else changes"))

    for p in out.vms:
        for c in p.changes:
            c.machine = p.vm.type
    for r in rows:
        if row_managed(r) and int(r["vmid"]) not in COPY_IDS and IMAGE_TAG not in tags_of(r.get("tags")) \
                and not r.get("template") and int(r["vmid"]) not in claimed \
                and (not s.proxmox_pool or r.get("pool") or int(r["vmid"]) in noted):
            out.orphans.append(Change(str(r.get("name")), "destroy", vmid=int(r["vmid"]), destructive=True,
                                      current=r.get("node"), machine="container" if r.get("type") == "lxc" else "vm",
                                      note="tagged 'proxer' on Proxmox but no longer in the spec"))
    # what a person confirms before a destroy: the disks that go and the newest backup, as for a replace.
    # Each costs requests and every plan asks, so only the first ones: that many at once are rare
    for c in out.orphans[:ORPHANS_DESCRIBED]:
        _what_goes(client, s, c)
    return out


ORPHANS_DESCRIBED = 10


def _what_goes(client: ProxmoxClient, s: Settings, c: Change) -> None:
    """The disks and the newest backup of a machine that is no longer in the spec. What cannot be read stays empty."""
    node, kind = str(c.current or ""), "lxc" if c.machine == "container" else "qemu"
    if not node or c.vmid is None:
        return
    try:
        c.loses = lost_disks(client.get(f"/nodes/{node}/{kind}/{c.vmid}/config") or {})
    except ProxmoxError as e:
        log.debug("plan: config of %s %s not readable (%s)", kind, c.vmid, type(e).__name__)
    c.backup = backup_of(client, s, node, c.vmid)


def _source(client: ProxmoxClient, vm: VM, s: Settings, qemu: list[dict],
            node: str) -> tuple[int, str] | ct.SystemTemplate | str:
    """What the machine is built from, or why it cannot be."""
    return ct.resolve_template(client, vm.image, node) if vm.is_container else resolve_source(vm, s, qemu)


def buildable(vm: VM, s: Settings, images: Container[str]) -> bool:
    """Whether a run can make the missing template itself: the workspace says how (images/<id>.yaml)."""
    return not vm.is_container and vm.image in images and vm.image not in s.templates


def making_mark() -> str:
    """What a machine has in its description until it is finished, so that it can be told from anybody else's."""
    return f"Proxer is making this machine ({secrets.token_hex(8)})"


def is_ours(config: dict, mark: str) -> bool:
    return bool(mark) and mark in str(config.get("description") or "")


def _begun(client: ProxmoxClient, vm: VM, rows: list[dict], note: dict | None) -> tuple[dict, bool] | None:
    """The row of a machine that a run began to make and did not finish, and whether Proxmox still works on it. Only
    with the mark of that run in its description: the VM ID alone may belong to another machine by now."""
    if not note or vm.imported or (vm.vmid and vm.vmid != note.get("vmid")):
        return None
    row = next((r for r in rows if r.get("vmid") == note.get("vmid") and r.get("type") == api_of(vm)
                and not r.get("template")), None)
    if row is None:
        return None
    config = client.get(f"/nodes/{row.get('node')}/{api_of(vm)}/{row['vmid']}/config") or {}
    if config.get("lock") in ("clone", "create"):
        return row, True  # its description comes with the end of the task
    return (row, False) if is_ours(config, str(note.get("mark"))) else None


def needed_tags(vm: VM) -> str:
    return f"{MANAGED_TAG}' and '{ct.CONTAINER_TAG}" if vm.is_container else MANAGED_TAG


def backup_rule(s: Settings, vm: VM | None = None) -> str:
    """off | warn | block: the machine's own rule (VM.replace_backup), else the setting."""
    return (vm.replace_backup if vm else None) or s.replace_backup


def backup_of(client: ProxmoxClient, s: Settings, node: str, vmid: int, vm: VM | None = None) -> dict | None:
    """last_backup() for a VM that would be replaced, with the ``rule`` that holds for it (backup_rule()); None when
    the check is switched off. ``vm``: the machine in the spec, None for one that is no longer in it."""
    rule = backup_rule(s, vm)
    if rule == "off":
        return None
    return {**last_backup(client, node, vmid, s.replace_backup_max_age_hours), "rule": rule}


def replace_changes(vm: VM, vmid: int, config: dict) -> list[Change]:
    """Differences only a rebuild can remove: another image, or the boot disk on another storage than
    the one the spec names. Unknown is never a reason: no recorded image (older and imported VMs) and
    no ``disk.storage`` in the spec (the VM stays where it is, whatever the default storage is now)."""
    if vm.imported:
        return []
    out: list[Change] = []
    lost = f"the {'container' if vm.is_container else 'VM'} is destroyed and built again; data on its disk is lost"
    recorded = built_from(tags_of(config.get("tags")))
    if recorded and source_tag(vm.image) and recorded != vm.image.strip().lower():
        out.append(Change(vm.name, "replace", "image", recorded, vm.image, vmid=vmid, destructive=True,
                          note=f"image {recorded} → {vm.image}: {lost}"))
    actual = disk_storage(config)
    if vm.disk.storage and actual and actual != vm.disk.storage:
        out.append(Change(vm.name, "replace", "storage", actual, vm.disk.storage, vmid=vmid, destructive=True,
                          note=f"storage {actual} → {vm.disk.storage}: {lost}"))
    return out


def diff(vm: VM, vmid: int, want: dict, have: dict) -> list[Change]:
    out: list[Change] = []
    running = have.get("started")
    for key, desired in want.items():
        current = have.get(key)
        if key == "sshkeys":
            if sorted(desired) == sorted(current or []):
                continue
        elif key.startswith("net") and NIC_KEY.match(key):
            if net_matches(desired, current):
                continue
            note = "adds a network card" if current is None else ""
            out.append(Change(vm.name, "update", key, current, desired, vmid=vmid, note=note))
            continue
        elif key == "tags":
            # Proxer's own tags are not the user's: the image record shows up as 'image', never as tag drift.
            desired, current = user_tags(desired), user_tags(current)
            if desired == current:
                continue
        elif desired == current:
            continue
        if data_index(key) is not None and current is None:
            out.append(Change(vm.name, "update", key, None, desired, vmid=vmid,
                              note=f"adds a {desired} GB disk ({data_slot(data_index(key) or 0)})"))
            continue
        if (mount := ct.volume_mount(key)) is not None and current is None:
            out.append(Change(vm.name, "update", key, None, desired, vmid=vmid,
                              note=f"adds a {desired} GB volume at {mount}"))
            continue
        if key == "disk_gb" or data_index(key) is not None or mount is not None:
            if desired < current:
                out.append(Change(vm.name, "error", key, current, desired, vmid=vmid,
                                  note="disks can only grow; set the size back or recreate the VM"))
            else:
                out.append(Change(vm.name, "resize", key, current, desired, vmid=vmid))
            continue
        if key == "started":
            out.append(Change(vm.name, "start" if desired else "stop", key, current, desired, vmid=vmid))
            continue
        reboot = key in ct.REBOOT_FIELDS if vm.is_container else \
            key in REBOOT_FIELDS or key.startswith("ipconfig") or key == "name" and not vm.imported
        note = "takes effect after a reboot" if reboot and running else ""
        out.append(Change(vm.name, "update", key, current, desired, vmid=vmid, note=note))
    # Cards Proxmox has but the spec no longer lists: removed (a change, never a replace).
    for key, current in have.items():
        i = nic_index(key)
        if i is None or key in want or current is None:
            continue
        if vm.appliance and key.startswith("ipconfig"):
            continue
        if key.startswith("ipconfig") and f"net{i}" in have and f"net{i}" not in want:
            continue  # goes together with its card
        out.append(Change(vm.name, "update", key, current, None, vmid=vmid,
                          note="removes the network card" if key.startswith("net") else "removes the address setting"))
    return out


def config_payload(changes: list[Change], config: dict, want: dict) -> dict[str, Any]:
    """Proxmox config fields for the 'update' changes of one VM."""
    data: dict[str, Any] = {}
    delete: list[str] = []
    for c in changes:
        if c.kind != "update" or c.field is None:
            continue
        k = c.field
        if data_index(k) is not None:
            continue  # a new data disk: VMApplier adds it (it needs the storage from the spec)
        i = nic_index(k)
        if i is not None and c.desired is None:
            delete += [k] + ([f"ipconfig{i}"] if k.startswith("net") and config.get(f"ipconfig{i}") else [])
        elif i is not None and k.startswith("net"):
            data[k] = net_value(config.get(k, ""), want[k])
        elif k == "sshkeys":
            data["sshkeys"] = encode_keys(want["sshkeys"])
        elif k in ("tags", "image"):  # 'image': only its record, the proxer-from-<id> tag
            data["tags"] = ";".join(want["tags"])
        elif k == "onboot":
            data["onboot"] = bool(want["onboot"])
        elif k == "description" and not want["description"]:
            delete.append("description")
        elif k == "cores":
            data["cores"] = want["cores"]
            if int(config.get("sockets") or 1) != 1:
                data["sockets"] = 1
        else:
            data[k] = want[k]
    if delete:
        data["delete"] = ",".join(dict.fromkeys(delete))
    return data


def net_value(current: str, spec: str) -> str:
    """The full net<i> string: model, MAC and other options from Proxmox, the managed parts from the spec."""
    want = parse_kv(spec)
    parts = [p for p in str(current or "").split(",") if p]
    model = next((p for p in parts if p.split("=", 1)[0] in NET_MODELS), "virtio")
    if want.get("macaddr"):
        model = f"{model.split('=', 1)[0]}={want['macaddr']}"
    managed = {"bridge", "tag", "macaddr", *(["firewall"] if "firewall" in want else [])}
    keep = [p for p in parts if p.split("=", 1)[0] not in (*NET_MODELS, *managed)]
    out = [model, f"bridge={want['bridge']}"]
    if want.get("tag"):
        out.append(f"tag={want['tag']}")
    if "firewall" in want:
        out.append(f"firewall={want['firewall']}")
    return ",".join(out + keep)


def encode_keys(keys: list[str]) -> str:
    # Proxmox stores sshkeys URL-encoded and expects them that way (spaces as %20).
    return quote("\n".join(keys) + "\n", safe="")


# --- applying ---------------------------------------------------------------------------------
@dataclass
class ApplyOptions:
    allow_destroy: bool = False
    allow_replace: bool = False
    wait_for_ip: bool = True
    ip_timeout: float = 300
    task_timeout: float = 1800
    only: set[str] | None = None  # VM names; None = all
    # With allow_destroy: exactly these orphan VM IDs (what the user saw in the plan). Without the list
    # at most MAX_ORPHAN_DESTROY orphans go, and none when the spec is empty (a wrong or empty workspace
    # must not wipe the cluster; security review #9).
    destroy_vmids: set[int] | None = None
    # The disks a person saw in the plan for a machine that is destroyed, by VM ID. A machine that has another
    # disk when the run gets to it is kept: the confirmation was for what the plan showed.
    destroy_disks: dict[int, set[str]] | None = None
    # With allow_replace: the replacements a person confirmed, VM ID -> the plan values they saw
    # (confirmed_values(); None = the ID alone, as the CLI passes it). The run plans again when it starts,
    # and a replacement that was not confirmed like this stops it before anything is written. Without
    # the dict a replace needs ``only``: one named machine, never "whatever needs it by now".
    replace: dict[int, set[tuple] | None] | None = None


MAX_ORPHAN_DESTROY = 3
# Between asking Proxmox for a free VM ID and the request that takes it: two runs would get the same one.
_NEW_VMID = threading.Lock()


def confirmed_values(changes: list[dict]) -> set[tuple]:
    """The values of replace changes that bind a confirmation: why (field, from, to) and what is lost."""
    return {(str(c.get("field") or ""), str(c.get("current") or ""), str(c.get("desired") or ""),
             tuple(str(x) for x in c.get("loses") or [])) for c in changes}


def unconfirmed_replaces(p: Plan, opts: ApplyOptions) -> list[str]:
    """Replacements in the plan the run is about to apply that nobody confirmed as they are now, one
    line each. Empty: go on. The plan was made again after the confirmation, so it can hold another VM,
    another reason or more disks than the person saw."""
    if not opts.allow_replace:
        return []
    out = []
    for vp in p.vms:
        replace = [c for c in vp.changes if c.kind == "replace"]
        if not replace or (opts.only is not None and vp.vm.name not in opts.only):
            continue
        who = f"{vp.vm.name} (VM {vp.vmid})"
        if opts.replace is None:
            if opts.only is None:
                out.append(f"{who} would be replaced, but the run names no VM: pass the confirmed "
                           f"replacements (options.replace_vms) or name one machine as the target")
            continue
        if vp.vmid not in opts.replace:
            out.append(f"{who} would be replaced, but it was not confirmed")
            continue
        seen = opts.replace[vp.vmid]
        if seen is None:
            continue
        for c in replace:
            now = confirmed_values([c.to_dict()])
            if not now <= seen:
                (fld, cur, new, loses), = now
                out.append(f"{who}: the plan now says {fld} {cur} → {new}, losing "
                           f"{', '.join(loses) or 'no disk'}; that is not what was confirmed")
    return out


class VMApplier:
    def __init__(self, client: ProxmoxClient, s: Settings, proxer_key: str | None, report: Reporter,
                 on_vmid: Callable[[str, int], None], on_address: Callable[[str, int, list[str]], None],
                 opts: ApplyOptions, on_login: Callable[[VM, str], None] | None = None, http: Any = None,
                 on_making: Callable[[str, int, str], None] | None = None,
                 on_made: Callable[[str], None] | None = None):
        """``on_login``: called with a new container and its address, to set up the login on it.
        ``on_making``: called with the VM ID and the mark before Proxmox makes a machine, ``on_made`` once it has
        everything of its spec: in between, a run that is interrupted leaves a machine the next one finishes.
        ``http``: the client a container template is downloaded with (tests)."""
        self.on_login, self.http = on_login, http
        self.c, self.s, self.key, self.r = client, s, proxer_key, report
        self.on_vmid, self.on_address, self.opts = on_vmid, on_address, opts
        self.on_making, self.on_made = on_making or (lambda *_: None), on_made or (lambda *_: None)
        self.failed: list[str] = []
        self.done: list[VMPlan] = []  # the machines that are now as their spec says
        self.blocked = False  # set by run(): the plan has spec files that claim the same VM
        self.destroyed: list[tuple[str, int]] = []  # orphans (no longer in the spec) this run destroyed

    def run(self, p: Plan) -> bool:
        # Spec files that claim the same VM are reported before anything is written, and the run then
        # neither destroys nor replaces: the files disagree about what is in the spec.
        self.blocked = bool(p.conflicts)
        changed = unconfirmed_replaces(p, self.opts)
        if changed:
            # Before the first write, for the whole run: what was confirmed is not what would happen.
            for line in changed:
                self.r.log(f"✘ {line}")
            self.r.log("✘ the plan is not the one that was confirmed: nothing was changed. Look at the plan "
                       "again and confirm the replacements it shows now")
            self.r.event("replace-changed", reasons=changed)
            self.failed.append("replace")
            return False
        reported = {id(c) for c in p.conflicts}
        for c in p.conflicts:
            self.r.log(f"✘ {c.vm}: {c.note}")
            self.r.event("change", **c.to_dict(), status="failed")
            if (self.opts.only is None or c.vm in self.opts.only) and c.vm not in self.failed:
                self.failed.append(c.vm)
        for vp in p.vms:
            if self.opts.only is not None and vp.vm.name not in self.opts.only:
                continue
            if any(id(c) in reported for c in vp.changes):
                continue
            if cancelled(self.r):
                self.r.log("! cancelled: the remaining machines are skipped")
                self.failed.append("cancelled")
                return False
            unmanaged = [c for c in vp.changes if c.kind == "unmanaged"]
            if unmanaged:  # imported, not handed over: left alone, and that is not a failure
                self.r.log(f"– {vp.vm.name}: {unmanaged[0].note}; skipped")
                self.r.event("change", **unmanaged[0].to_dict(), status="skipped")
                continue
            errors = [c for c in vp.changes if c.kind == "error"]
            if errors:
                for c in errors:
                    self.r.log(f"✘ {vp.vm.name}: {c.note}")
                    self.r.event("change", **c.to_dict(), status="failed")
                self.failed.append(vp.vm.name)
                continue
            try:
                self._one(vp)
                left_out = not self.opts.allow_replace and any(c.kind == "replace" for c in vp.changes)
                if vp.vm.name not in self.failed and not left_out:
                    self.done.append(vp)
            except (ProxmoxError, EngineError) as e:
                self.r.log(f"✘ {vp.vm.name}: {e}")
                self.r.event("vm", vm=vp.vm.name, status="failed", error=str(e))
                self.failed.append(vp.vm.name)
        orphans = [c for c in p.orphans if self.opts.only is None or c.vm in self.opts.only]
        for c in p.broken:
            self.r.log(f"✘ {c.vm}: {c.note}")
            self.r.event("change", **c.to_dict(), status="failed")
            # A spec file that does not load was not applied: the run did not do what the spec says.
            if self.opts.only is None or Path(c.vm).stem in self.opts.only:
                self.failed.append(c.vm)
        if p.conflicts and orphans and self.opts.allow_destroy:
            self.r.log(f"✘ refusing to destroy {len(orphans)} VM(s) that are not in the spec while spec files "
                       f"claim the same VM")
            for c in orphans:
                self.r.event("change", **c.to_dict(), status="skipped")
            self.failed.append("destroy")
            return False
        if p.broken and orphans and self.opts.allow_destroy:
            self.r.log(f"✘ refusing to destroy {len(orphans)} VM(s) that are not in the spec while "
                       f"{len(p.broken)} spec file(s) do not load: their VM would look like an orphan")
            for c in orphans:
                self.r.event("change", **c.to_dict(), status="skipped")
            self.failed.append("destroy")
            return False
        bulk_refused = self.opts.allow_destroy and self.opts.destroy_vmids is None and self.opts.only is None and \
            (len(orphans) > MAX_ORPHAN_DESTROY or not p.vms)
        if orphans and bulk_refused:
            self.r.log(f"✘ refusing to destroy {len(orphans)} VM(s) that are not in the spec"
                       f"{' (the spec has no VMs at all)' if not p.vms else ''} without an explicit list: pass "
                       f"options.destroy_vmids = [{', '.join(str(c.vmid) for c in orphans)}] after checking them")
            self.failed.append("destroy")
        stopped = False
        for c in orphans:
            if bulk_refused:
                self.r.event("change", **c.to_dict(), status="skipped")
                continue
            listed = self.opts.destroy_vmids
            if self.opts.allow_destroy and listed is not None and c.vmid not in listed:
                self.r.log(f"! {c.vm} (VM {c.vmid}) is no longer in the spec; skipped (not in destroy_vmids)")
                self.r.event("change", **c.to_dict(), status="skipped")
                continue
            if not self.opts.allow_destroy:
                self.r.log(f"! {c.vm} (VM {c.vmid}) is no longer in the spec; skipped. Destroy it with "
                           f"'allow destroy' or remove the 'proxer' tag in Proxmox to stop managing it.")
                self.r.event("change", **c.to_dict(), status="skipped")
                continue
            # Asked only in front of a destroy that would really happen, and before every one of them: a
            # cancel during the machines above, or during the previous destroy, keeps the rest.
            if stopped or cancelled(self.r):
                if not stopped:
                    self.r.log("! cancelled: the remaining VMs that are not in the spec are kept")
                    self.failed.append("cancelled")
                    stopped = True
                self.r.event("change", **c.to_dict(), status="skipped")
                continue
            more = self._unconfirmed_disks(c)
            if more:
                self.r.log(f"✘ {c.vm} (VM {c.vmid}) is kept: {more}. "
                           f"Look at the plan again and confirm what it shows now")
                self.r.event("change", **c.to_dict(), status="skipped")
                self.failed.append(c.vm)
                continue
            try:
                self.destroy(c.vmid or 0, str(c.current), c.vm, container=c.machine == "container")
                self.destroyed.append((c.vm, c.vmid or 0))
            except ProxmoxError as e:
                self.r.log(f"✘ destroy {c.vm}: {e}")
                self.failed.append(c.vm)
        return not self.failed

    def _unconfirmed_disks(self, c: Change) -> str:
        """Why a machine that is no longer in the spec must not be destroyed with the confirmation it has: a
        disk it has now that was not in the list a person saw. Empty: go on. Read right before the destroy."""
        seen = (self.opts.destroy_disks or {}).get(c.vmid or 0)
        if seen is None:
            return ""
        kind = "lxc" if c.machine == "container" else "qemu"
        try:
            now = lost_disks(self.c.get(f"/nodes/{c.current}/{kind}/{c.vmid}/config") or {})
        except ProxmoxError as e:
            return f"its disks could not be read again ({e})"
        new = [d for d in now if d not in seen]
        return f"it now has {', '.join(new)}, which was not confirmed" if new else ""

    def _one(self, vp: VMPlan) -> None:
        vm = vp.vm
        if not vp.exists:
            if vp.build:  # the build before this has failed or was cancelled, and said why
                raise EngineError(f"not created: the image {vp.build} is not built")
            self.create(vp)
            return
        replace = [c for c in vp.changes if c.kind == "replace"]
        if replace:
            why = "; ".join(c.note for c in replace)
            if not self.opts.allow_replace:
                self.r.log(f"! {vm.name}: {why}; skipped (needs 'allow replace')")
                for c in replace:
                    self.r.event("change", **c.to_dict(), status="skipped")
                return
            if vm.imported:  # the plan never proposes it; a second lock in front of the destroy
                raise EngineError("an imported VM is never replaced")
            if self.blocked:
                raise EngineError("not replacing while spec files claim the same VM; the old VM is kept")
            # Check the replacement can be built before the old VM goes (security review: a missing
            # template must not leave the user with neither VM).
            rows = [r for r in (self.c.get("/cluster/resources", type="vm") or []) if r.get("type") == "qemu"]
            target = vm.node or self.s.default_node
            src = _source(self.c, vm, self.s, rows, target)
            if isinstance(src, str):
                raise EngineError(f"not replacing: {src}; the old VM is kept")
            nodes = {str(n.get("node")) for n in (self.c.get("/nodes") or [])}
            if nodes and target not in nodes:
                raise EngineError(f"not replacing: node {target} does not exist; the old VM is kept")
            # Asked again here, not taken from the plan: the last thing before the VM is stopped.
            proof = backup_of(self.c, self.s, vp.node, vp.vmid or 0, vm)
            if proof and proof["state"] != "current" and proof["rule"] == "block":
                where = "of this machine" if vm.replace_backup else "in Settings"
                raise EngineError(f"not replacing: no current backup of VM {vp.vmid} (last backup: {proof['text']}); "
                                  f"the old VM is kept. Back it up first, or change the rule {where} "
                                  f"(replace_backup)")
            if proof:
                self.r.log(f"{'…' if proof['state'] == 'current' else '!'} {vm.name}: last backup of VM "
                           f"{vp.vmid}: {proof['text']}")
            if isinstance(src, ct.SystemTemplate):  # a download that fails must not cost the old container
                src = ct.fetch_template(self.c, self.s, target, src, self.r, self.http)
            self.r.log(f"… {vm.name}: replacing {'container' if vm.is_container else 'VM'} {vp.vmid} ({why})")
            self.destroy(vp.vmid or 0, vp.node, vm.name, container=vm.is_container)
            # Same VM ID, name and (where the spec fixes them) MAC addresses; its SSH host key is forgotten
            # by on_vmid, so the rebuilt guest is accepted.
            fresh = VMPlan(vm=vm, vmid=vp.vmid, node=target, exists=False)
            if isinstance(src, ct.SystemTemplate):
                fresh.template = src
            else:
                fresh.source = src
            self.create(fresh)
            for c in replace:
                self.r.event("change", **c.to_dict(), status="applied")
            return
        if not vp.changes:
            self.r.log(f"✔ {vm.name}: up to date")
            self.r.event("vm", vm=vm.name, status="unchanged", vmid=vp.vmid)
            return
        want = desired_state(vm, self.s, self.key)
        base = f"/nodes/{vp.node}/{api_of(vm)}/{vp.vmid}"
        data = ct.config_payload(vp.changes, vp.config, want, vm, self.s) if vm.is_container else \
            config_payload(vp.changes, vp.config, want)
        for c in vp.changes:
            i = data_index(c.field)
            if c.kind == "update" and i is not None and i < len(vm.disks or []):
                data[data_slot(i)] = data_volume((vm.disks or [])[i], self.s)
        regen_error = ""
        if data:
            self.r.log(f"… {vm.name}: updating {', '.join(sorted(data))}")
            # Proxmox changes the config of a VM in a task (POST), that of a container at once (PUT only).
            write = self.c.put if vm.is_container else self.c.post
            self.c.wait_task(vp.node, write(f"{base}/config", **data), timeout=self.opts.task_timeout)
            if vp.new_cloudinit:
                try:
                    self.c.put(f"{base}/cloudinit")
                except ProxmoxError as e:
                    regen_error = str(e)
                    log.warning("%s: cloud-init drive of VM %s not regenerated: %s", vm.name, vp.vmid, e)
        for c in vp.changes:
            if c.kind == "resize":
                i = data_index(c.field)
                mount = ct.volume_mount(c.field)
                disk = data_slot(i) if i is not None else \
                    ct.volume_slot(vp.config, mount) if mount else boot_disk(vp.config)
                if not disk:
                    raise EngineError(f"no disk found on Proxmox for {spec_field(c.field)}")
                self.r.log(f"… {vm.name}: growing {disk} to {c.desired} GB")
                self.c.wait_task(vp.node, self.c.put(f"{base}/resize", disk=disk, size=f"{c.desired}G"))
        for c in vp.changes:
            if c.kind == "start":
                self._start(vp.node, vp.vmid or 0, vm)
            elif c.kind == "stop":
                self.r.log(f"… {vm.name}: shutting down")
                self.c.wait_task(vp.node, self.c.post(f"{base}/status/shutdown", timeout=120, forceStop=True),
                                 timeout=300)
        for c in vp.changes:
            self.r.event("change", **c.to_dict(), status="applied")
        notes = sorted({c.note for c in vp.changes if c.note})
        self.r.log(f"✔ {vm.name}: {len(vp.changes)} change(s) applied" + (f" ({'; '.join(notes)})" if notes else ""))
        if regen_error:
            # The config is saved, but the guest never sees the new user, keys or addresses: not a success.
            self.r.log(f"✘ {vm.name}: could not regenerate the cloud-init drive: {regen_error}")
            self.r.event("vm", vm=vm.name, status="failed", vmid=vp.vmid,
                         error=f"could not regenerate the cloud-init drive: {regen_error}")
            self.failed.append(vm.name)
        if vm.started and self.opts.wait_for_ip:
            self._wait_ip(vp.node, vp.vmid or 0, vm, quick=True, mac=nic_mac(vp.config.get("net0", "")))

    def create_container(self, vp: VMPlan) -> None:
        vm, s, node = vp.vm, self.s, vp.node
        want = desired_state(vm, s, self.key)
        if vp.resume:
            vmid = int(vp.vmid or 0)
            self.r.log(f"… {vm.name}: finishing container {vmid} on {node}")
        else:
            assert vp.template
            template = ct.fetch_template(self.c, s, node, vp.template, self.r, self.http)
            with _NEW_VMID:
                vmid = vm.vmid or vp.vmid or int(self.c.get("/cluster/nextid"))
                self.r.log(f"… {vm.name}: creating container {vmid} on {node} from {template.file}")
                mark = making_mark()
                self.on_making(vm.name, vmid, mark)
                task = self.c.post(f"/nodes/{node}/lxc", **{
                    **ct.create_payload(vm, s, vmid, template, want, ssh_keys_for(vm, s, self.key)),
                    "description": mark})
            self.c.wait_task(node, task, timeout=self.opts.task_timeout)
        self.on_vmid(vm.name, vmid)
        # In a call of its own: Proxmox checks the right to set tags on the container itself, not on the pool,
        # so the token gets it once the container is in the pool.
        self.c.put(f"/nodes/{node}/lxc/{vmid}/config", tags=";".join(want["tags"]),
                   **({"description": want["description"]} if want["description"] else {"delete": "description"}))
        self.on_made(vm.name)
        self.r.event("change", vm=vm.name, kind="create", vmid=vmid, status="applied", machine="container",
                     note=f"container {vmid} on {node}")
        if vm.started:
            self._start(node, vmid, vm)
            ips = self._wait_ip(node, vmid, vm, mac=vm.network.mac) if self.opts.wait_for_ip else []
            address = vm.network.address.split("/")[0] if vm.network.address else ips[0] if ips else None
            if address and self.on_login:
                self.on_login(vm, address)
        self.r.log(f"✔ {vm.name}: created as container {vmid}")

    def create(self, vp: VMPlan) -> None:
        vm, s = vp.vm, self.s
        if vm.is_container:
            self.create_container(vp)
            return
        node = vm.node or s.default_node
        storage = vm.disk.storage or s.default_storage
        if vp.resume:
            vmid, node = int(vp.vmid or 0), vp.node
            self.r.log(f"… {vm.name}: finishing VM {vmid} on {node}")
        else:
            assert vp.source
            src_vmid, src_node = vp.source
            with _NEW_VMID:
                vmid = vm.vmid or vp.vmid or int(self.c.get("/cluster/nextid"))
                self.r.log(f"… {vm.name}: cloning template {src_vmid} to VM {vmid} on {node}")
                mark = making_mark()
                self.on_making(vm.name, vmid, mark)
                task = self.c.post(f"/nodes/{src_node}/qemu/{src_vmid}/clone", newid=vmid, name=vm.name, full=True,
                                   target=node, storage=storage, pool=s.proxmox_pool or None, description=mark)
            self.c.wait_task(src_node, task, timeout=self.opts.task_timeout)
        self.on_vmid(vm.name, vmid)
        base = f"/nodes/{node}/qemu/{vmid}"
        want = desired_state(vm, s, self.key)
        # The tag first, in its own call: if the larger config call below fails (unknown bridge, storage
        # without cloud-init, a rejected key), the clone is still a VM Proxer manages and can fix or destroy.
        self.c.wait_task(node, self.c.post(f"{base}/config", tags=";".join(want["tags"])),
                         timeout=self.opts.task_timeout)
        config = self.c.get(f"{base}/config") or {}
        data = {
            "cores": want["cores"], "sockets": 1, "memory": want["memory"], "description": want["description"] or None,
            "tags": ";".join(want["tags"]), "onboot": want["onboot"], "agent": "enabled=1",
        }
        if not vm.appliance:
            data |= {"ciuser": vm.user, "sshkeys": encode_keys(want["sshkeys"])}
        for i in range(len(vm.networks)):
            data[f"net{i}"] = net_value(config.get(f"net{i}", ""), want[f"net{i}"])
            if not vm.appliance:
                data[f"ipconfig{i}"] = want[f"ipconfig{i}"]
        # Cards the template has beyond the spec's.
        extra = sorted(k for k in config if (m := NIC_KEY.match(k)) and int(m.group(2)) >= len(vm.networks))
        delete = list(extra)
        if not want["description"]:
            # The clone inherits the template's build note; without this the next plan shows drift.
            data.pop("description")
            delete.append("description")
        if delete:
            data["delete"] = ",".join(delete)
        if not vm.appliance and not any("cloudinit" in str(v) for k, v in config.items() if DISK_KEYS.match(k)):
            # On virtio-scsi, not IDE: on q35 an IDE drive sits on AHCI, which the Debian 12 cloud kernel lacks.
            data["scsi1"] = f"{storage}:cloudinit"
        for i, d in enumerate(vm.disks or []):
            if not config.get(data_slot(i)):
                data[data_slot(i)] = data_volume(d, s)
        self.c.wait_task(node, self.c.post(f"{base}/config", **data), timeout=self.opts.task_timeout)
        self.on_made(vm.name)
        disk = boot_disk(config) or "scsi0"
        if want["disk_gb"] > size_gb(config.get(disk, "")):
            self.r.log(f"… {vm.name}: growing {disk} to {want['disk_gb']} GB")
            self.c.wait_task(node, self.c.put(f"{base}/resize", disk=disk, size=f"{want['disk_gb']}G"))
        self.r.event("change", vm=vm.name, kind="create", vmid=vmid, status="applied", note=f"VM {vmid} on {node}")
        if vm.started:
            self._start(node, vmid, vm)
            if self.opts.wait_for_ip:
                self._wait_ip(node, vmid, vm, mac=vm.network.mac or nic_mac(config.get("net0", "")))
        self.r.log(f"✔ {vm.name}: created as VM {vmid}")

    def _start(self, node: str, vmid: int, vm: VM) -> None:
        self.r.log(f"… {vm.name}: starting")
        self.c.wait_task(node, self.c.post(f"/nodes/{node}/{api_of(vm)}/{vmid}/status/start"), timeout=300)

    def _wait_ip(self, node: str, vmid: int, vm: VM, quick: bool = False, mac: str | None = None) -> list[str]:
        name = vm.name
        deadline = time.monotonic() + (20 if quick else self.opts.ip_timeout)
        if not quick:
            self.r.log(f"… {name}: waiting for "
                       f"{'an address' if vm.is_container else 'the guest agent to report an address'}")
        while True:
            ips = self.c.guest_ipv4(node, vmid, mac, api=api_of(vm))
            if ips:
                self.on_address(name, vmid, ips)
                self.r.log(f"✔ {name}: address {ips[0]}")
                return ips
            if cancelled(self.r):
                return []
            if time.monotonic() > deadline:
                if not quick:
                    self.r.log(f"! {name}: no address after {int(self.opts.ip_timeout)}s (is there a DHCP server on "
                               f"its network?)" if vm.is_container else
                               f"! {name}: no address from the guest agent after {int(self.opts.ip_timeout)}s "
                               "(is qemu-guest-agent in the image?)")
                return []
            time.sleep(3)

    def destroy(self, vmid: int, node: str, name: str, container: bool = False) -> None:
        base = f"/nodes/{node}/{'lxc' if container else 'qemu'}/{vmid}"
        what = f"{'container' if container else 'VM'} {vmid}"
        cfg = self.c.get(f"{base}/config") or {}
        if not is_managed(cfg.get("tags"), container):
            tag = ct.CONTAINER_TAG if container else MANAGED_TAG
            raise ProxmoxError(f"{what} is not tagged '{tag}'; refusing to destroy it")
        if cfg.get("template"):
            raise ProxmoxError(f"{what} is a template; refusing to destroy it here (Images removes templates)")
        st = (self.c.get(f"{base}/status/current") or {}).get("status")
        if st == "running":
            self.r.log(f"… {name}: stopping {what}")
            self.c.wait_task(node, self.c.post(f"{base}/status/stop"), timeout=300)
        self.r.log(f"… {name}: destroying {what}")
        self.c.wait_task(node, self.c.delete(base, purge=1, **{"destroy-unreferenced-disks": 1}),
                         timeout=self.opts.task_timeout)
        self.r.event("change", vm=name, kind="destroy", vmid=vmid, status="applied")
        self.r.log(f"✔ {name}: {what} destroyed")


# --- adopt ------------------------------------------------------------------------------------
def adopt(vm: VM, change: dict) -> VM:
    """Copy the value Proxmox has for one drifted field into the spec."""
    key, cur = change.get("field"), change.get("current")
    data = vm.model_dump()
    if key == "cores":
        if not cur:
            raise EngineError("the container has no core limit on Proxmox, and the spec needs a number; apply sets it")
        data["cores"] = int(cur)
    elif key == "swap":
        data["container"]["swap_mb"] = int(cur)
    elif key == "nesting":
        data["container"]["nesting"] = bool(cur)
    elif (mount := ct.volume_mount(key)) is not None:
        volume = next((v for v in (data.get("container") or {}).get("volumes") or [] if v["mount"] == mount), None)
        if cur is None or volume is None:
            raise EngineError(f"the volume at {mount} does not exist on Proxmox yet; apply adds it, or take it out "
                              f"of the spec")
        volume["size_gb"] = int(cur)
    elif key == "memory":
        data["memory_mb"] = int(cur)
    elif key == "disk_gb":
        data["disk"]["size_gb"] = int(cur)
    elif data_index(key) is not None:
        i = data_index(key) or 0
        if cur is None or i >= len(data.get("disks") or []):
            raise EngineError(f"'{spec_field(key)}': the disk does not exist on Proxmox yet; apply adds it, or "
                              f"take it out of the spec")
        data["disks"][i]["size_gb"] = int(cur)
    elif key in ("bridge", "vlan"):  # drift reports from before 0.4
        data["networks"][0]["bridge" if key == "bridge" else "vlan"] = cur
    elif key == "tags":
        data["tags"] = user_tags(cur)
    elif key == "image" and cur:  # keep the VM as it is: back to the image it was built from
        data["image"] = str(cur)
    elif key == "storage" and cur:
        data["disk"]["storage"] = str(cur)
    elif key == "node" and cur:
        data["node"] = str(cur)
    elif key == "description":
        data["description"] = cur or ""
    elif key == "onboot":
        data["on_boot"] = bool(cur)
    elif key == "started":
        data["started"] = bool(cur)
    elif key == "ciuser":
        raise EngineError("the user Proxer logs in with is not taken over from Proxmox")
    elif nic_index(key) is not None:
        _adopt_nic(data["networks"], str(key), cur)
    else:
        raise EngineError(f"'{spec_field(key)}' cannot be adopted; change it in the spec")
    return VM(**data)


def _adopt_nic(nets: list[dict], key: str, cur: Any) -> None:
    i = nic_index(key)
    assert i is not None
    if i > len(nets):
        raise EngineError(f"cannot adopt {key}: the spec has only {len(nets)} network card(s)")
    if key.startswith("net") and cur is None:  # the card is gone on Proxmox
        if i == 0:
            raise EngineError("net0 cannot be removed")
        if i < len(nets):
            del nets[i]
        return
    if i == len(nets):
        nets.append(Network().model_dump())
    n = nets[i]
    if key.startswith("net"):
        kv = parse_kv(cur or "")
        n["bridge"] = kv.get("bridge") or None
        n["vlan"] = int(kv["tag"]) if kv.get("tag") else None
        if n.get("firewall") is not None or kv.get("firewall") == "1":
            n["firewall"] = kv.get("firewall") == "1"
        if n.get("mac"):
            n["mac"] = kv.get("macaddr") or n["mac"]
        return
    kv = parse_kv(cur or "")
    if not cur or kv.get("ip", "dhcp") == "dhcp":
        n.update(mode="dhcp", address=None, gateway=None)
    elif "/" not in kv["ip"]:
        raise EngineError(f"{key}: '{kv['ip']}' cannot be written into the spec (DHCP or an address)")
    else:
        n.update(mode="static", address=kv.get("ip"), gateway=kv.get("gw"))
