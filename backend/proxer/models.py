"""Desired-state models: what the UI edits and what lives in the workspace as YAML.

    vms/<name>.yaml      VM
    images/<id>.yaml     Image
    baseline.yaml        Baseline
    schedules.yaml       Schedules
    proxer.yaml          Settings

Older files written by the Terraform version (``template``, ``apps``, ``vars``) still load.
"""
from __future__ import annotations

import ipaddress
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

NAME_RE = re.compile(r"^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$")
ID_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,40}[a-z0-9])?$")
# names the UI uses as routes (#/vms/new, #/modules/new/...): a machine or module with one is unreachable
RESERVED_NAMES = frozenset({"new", "edit"})
TAG_RE = re.compile(r"^[a-z0-9_][a-z0-9_+.-]*$")
# Proxmox identifiers that end up in API paths and in comma-separated config strings (net0, scsi0):
# never let a value carry a "/", "," or "=" (security review #12).
NODE_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,62})$")
STORAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,99}$")
BRIDGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,14}$")
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")


def _match(rx: re.Pattern, what: str, v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    if not rx.match(v):
        raise ValueError(f"not a valid {what}: {v!r}")
    return v


def _https(v: str | None, field: str) -> str | None:
    if v is None or v == "":
        return v or None
    v = v.strip()
    if not v.lower().startswith("https://") or any(c.isspace() for c in v):
        raise ValueError(f"{field} must be an https:// URL")
    return v


class Disk(BaseModel):
    size_gb: int = Field(32, ge=1, le=65536)
    storage: str | None = None  # falls back to settings.default_storage

    @field_validator("storage")
    @classmethod
    def _storage(cls, v: str | None) -> str | None:
        return _match(STORAGE_RE, "storage id", v) if v else None


class Network(BaseModel):
    bridge: str | None = None  # falls back to settings.default_bridge
    vlan: int | None = Field(None, ge=1, le=4094)
    mode: Literal["dhcp", "static"] = "dhcp"
    address: str | None = None  # CIDR, e.g. 192.168.1.50/24
    gateway: str | None = None

    @field_validator("bridge")
    @classmethod
    def _bridge(cls, v: str | None) -> str | None:
        return _match(BRIDGE_RE, "bridge name", v) if v else None

    @field_validator("address")
    @classmethod
    def _address(cls, v: str | None) -> str | None:
        if not v:
            return None
        v = v.strip()
        if "/" not in v:
            raise ValueError("needs a prefix length, e.g. 192.168.1.50/24")
        try:
            ipaddress.IPv4Interface(v)
        except ValueError as e:
            raise ValueError(f"not an IPv4 address in CIDR form: {v}") from e
        return v

    @field_validator("gateway")
    @classmethod
    def _gateway(cls, v: str | None) -> str | None:
        if not v:
            return None
        try:
            ipaddress.IPv4Address(v.strip())
        except ValueError as e:
            raise ValueError(f"not an IPv4 address: {v}") from e
        return v.strip()


class ModuleSelection(BaseModel):
    """A module on a VM and the values for its inputs."""
    id: str
    inputs: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data: Any) -> Any:
        if isinstance(data, dict) and "vars" in data and "inputs" not in data:
            data = {**data, "inputs": data["vars"]}
            data.pop("vars")
        return data


# Kept for older imports.
AppSelection = ModuleSelection


class VM(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str
    description: str = ""
    node: str | None = None  # falls back to settings.default_node
    vmid: int | None = Field(None, ge=100, le=999999999)  # written back after the first apply
    image: str = "ubuntu-24.04"  # an image id (images/*.yaml) or a static template key
    cores: int = Field(2, ge=1, le=512)
    memory_mb: int = Field(2048, ge=128)
    disk: Disk = Field(default_factory=Disk)
    network: Network = Field(default_factory=Network)
    user: str = "proxer"
    ssh_keys: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    started: bool = True
    on_boot: bool = True
    modules: list[ModuleSelection] = Field(default_factory=list)
    guest_drift: bool = False  # also check modules on the guest during drift runs
    baseline: bool = True  # also run the modules from baseline.yaml (every machine's base configuration)

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data = dict(data)
            if "template" in data and "image" not in data:
                data["image"] = data.pop("template")
            data.pop("template", None)
            if "apps" in data and "modules" not in data:
                data["modules"] = data.pop("apps")
            data.pop("apps", None)
        return data

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError("must start with a letter; lowercase letters, digits and dashes; max 63 chars")
        if v in RESERVED_NAMES:
            raise ValueError(f"'{v}' is reserved, pick another name")
        return v

    @field_validator("node")
    @classmethod
    def _node(cls, v: str | None) -> str | None:
        return _match(NODE_RE, "node name", v) if v else None

    @field_validator("user")
    @classmethod
    def _user(cls, v: str) -> str:
        return _match(USER_RE, "Linux user name", v) or "proxer"

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        out = []
        for t in v:
            t = t.strip().lower()
            if not t:
                continue
            if not TAG_RE.match(t):
                raise ValueError(f"tag '{t}': only a-z, 0-9, _ + . - allowed")
            if t not in out:
                out.append(t)
        return out


class Baseline(BaseModel):
    """Modules every machine gets, before its own (baseline.yaml). A VM opts out with ``baseline: false``.

    When a VM lists one of these modules itself, the VM's entry (and its inputs) wins.
    """
    enabled: bool = True
    modules: list[ModuleSelection] = Field(default_factory=lambda: [ModuleSelection(id="base")])
    exclude: list[str] = Field(default_factory=list)  # VM names that do not get the baseline


class Template(BaseModel):
    """A cloud-init template that already exists on Proxmox (e.g. from install/proxer-template.sh)."""
    label: str
    vmid: int
    node: str | None = None

    @field_validator("node")
    @classmethod
    def _node(cls, v: str | None) -> str | None:
        return _match(NODE_RE, "node name", v) if v else None


class Image(BaseModel):
    """An OS cloud image that Proxer turns into versioned Proxmox templates."""
    id: str
    name: str
    url: str
    checksum_url: str | None = None  # SHA256SUMS / SHA512SUMS next to the image
    checksum: str | None = None  # or a fixed checksum, "sha256:<hex>"
    os: Literal["ubuntu", "debian", "other"] = "other"
    packages: list[str] = Field(default_factory=lambda: ["qemu-guest-agent"])
    upgrade: bool = True
    keep: int = Field(2, ge=1, le=20)
    # The build VM's disk. Cloud images ship nearly full (Ubuntu: 3.5 GiB), so the first upgrade
    # (a new kernel) can fill it and the packages are then not installed. VMs grow it further.
    build_disk_gb: int = Field(6, ge=2, le=1024)
    schedule: str | None = None  # cron, e.g. "0 4 * * 0" for Sunday 04:00
    node: str | None = None
    storage: str | None = None

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError("lowercase letters, digits, dots and dashes")
        return v

    # Proxmox (url) and Proxer (checksum_url) fetch these; plain http or other schemes would let anyone
    # who can edit an image reach internal services (security review #20).
    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        return _https(v, "url") or ""

    @field_validator("checksum_url")
    @classmethod
    def _checksum_url(cls, v: str | None) -> str | None:
        return _https(v, "checksum_url")

    @field_validator("node")
    @classmethod
    def _img_node(cls, v: str | None) -> str | None:
        return _match(NODE_RE, "node name", v) if v else None

    @field_validator("storage")
    @classmethod
    def _img_storage(cls, v: str | None) -> str | None:
        return _match(STORAGE_RE, "storage id", v) if v else None


ScheduleAction = Literal["image-build", "drift", "configure", "apply", "backup", "updates", "upgrade"]


class Schedule(BaseModel):
    id: str
    cron: str
    action: ScheduleAction
    # image id for image-build, VM name for configure, updates and upgrade (empty = all)
    target: str | None = None
    enabled: bool = True
    # Job options, e.g. for upgrade: {apt: true, docker: true, stacks: [...], prune: true, reboot: false}
    options: dict[str, Any] = Field(default_factory=dict)


class Schedules(BaseModel):
    schedules: list[Schedule] = Field(default_factory=list)


class Settings(BaseModel):
    proxmox_endpoint: str = "https://proxmox.local:8006/"
    # Skip TLS verification. Only used while no CA is configured (PROXMOX_VE_CA / pve-ca.pem next to
    # secrets.env, written by the installer or `proxer trust`); the CA always wins.
    proxmox_insecure: bool = False
    default_node: str = "pve"
    default_storage: str = "local-lvm"
    default_bridge: str = "vmbr0"
    ssh_user: str = "proxer"
    default_ssh_keys: list[str] = Field(default_factory=list)
    # Directory storage on the Proxmox host (content: snippets, import), bind-mounted into
    # the container at storage_mount. Needed for image builds and cloud-init vendor data.
    proxer_storage: str = "proxer"
    storage_mount: str = "/mnt/proxer-storage"
    # Proxmox pool for every VM and template Proxer creates. The installer grants the Proxer role on
    # /pool/<pool> only, so Proxer cannot see or touch anything outside it (security review #3).
    proxmox_pool: str | None = None
    template_vmid_min: int = Field(9000, ge=100)
    template_vmid_max: int = Field(9999, ge=100)
    drift_interval_min: int = Field(15, ge=0)  # 0 = off
    # Templates that already exist on Proxmox. A VM's `image` may name one of these.
    templates: dict[str, Template] = Field(default_factory=dict)

    @field_validator("proxmox_endpoint")
    @classmethod
    def _endpoint(cls, v: str) -> str:
        v = v.strip()
        if not v.lower().startswith(("https://", "http://")) or any(c.isspace() for c in v):
            raise ValueError("must be a URL like https://192.168.1.5:8006/")
        return v

    @field_validator("default_node")
    @classmethod
    def _dnode(cls, v: str) -> str:
        return _match(NODE_RE, "node name", v) or v

    @field_validator("default_storage", "proxer_storage")
    @classmethod
    def _dstorage(cls, v: str) -> str:
        return _match(STORAGE_RE, "storage id", v) or v

    @field_validator("default_bridge")
    @classmethod
    def _dbridge(cls, v: str) -> str:
        return _match(BRIDGE_RE, "bridge name", v) or v

    @field_validator("proxmox_pool")
    @classmethod
    def _pool(cls, v: str | None) -> str | None:
        return _match(STORAGE_RE, "pool id", v) if v else None

    @field_validator("ssh_user")
    @classmethod
    def _duser(cls, v: str) -> str:
        return _match(USER_RE, "Linux user name", v) or v

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data: Any) -> Any:
        if isinstance(data, dict) and "ansible_user" in data:
            data = dict(data)
            data.setdefault("ssh_user", data.pop("ansible_user"))
        return data
