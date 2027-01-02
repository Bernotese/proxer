"""Desired-state models: what the UI edits and what lives in the workspace as YAML.

    vms/<name>.yaml      VM (a virtual machine or, with type: container, an LXC container)
    hosts/<name>.yaml    Host (a physical or otherwise existing Linux machine, reached over SSH only)
    images/<id>.yaml     Image
    baseline.yaml        Baseline
    energy.yaml          EnergyConfig (the price of electricity, and which plug measures what)
    dashboard.yaml       Dashboard (what somebody arranged on the dashboard of the services)
    jobs/<id>.yaml       JobDef (pipelines: stages, steps, triggers, notifications)
    integrations/<id>.yaml  Integration (a connection to an external application, e.g. a DNS server)
    certificates/<id>.yaml  Certificate (Let's Encrypt over DNS-01, stored in the secret store)
    subnets/<id>.yaml    Subnet (a network and the address ranges Proxer assigns from)
    proxer.yaml          Settings
"""
from __future__ import annotations

import ipaddress
import re
from typing import Annotated, Any, ClassVar, Literal, NamedTuple

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)

NAME_RE = re.compile(r"^[a-z]([a-z0-9-]{0,61}[a-z0-9])?\Z")
ID_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,40}[a-z0-9])?\Z")
# names the UI uses as routes (#/vms/new, #/modules/new/...): a machine or module with one is unreachable
RESERVED_NAMES = frozenset({"new", "edit"})
MODULE_KEY_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,40}[a-z0-9])?(@[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?)?\Z")
INSTANCE_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?\Z")
TAG_RE = re.compile(r"^[a-z0-9_][a-z0-9_+.-]*\Z")
# Proxmox identifiers that end up in API paths and in comma-separated config strings (net0, scsi0):
# never let a value carry a "/", "," or "=" (security review #12).
NODE_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,62})\Z")
STORAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,99}\Z")
BRIDGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,14}\Z")
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}\Z")
MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}\Z")
MAX_NICS = 8
# A host name: labels of letters, digits, - and _ (as in _acme-challenge), optionally a leading "*." label.
DNS_NAME_RE = re.compile(r"^(\*\.)?([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)*\Z")


def _match(rx: re.Pattern, what: str, v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    if not rx.match(v):
        raise ValueError(f"not a valid {what}: {v!r}")
    return v


def _clean_tags(v: list[str]) -> list[str]:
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


def _clean_dns_names(v: list[str]) -> list[str]:
    out: list[str] = []
    for n in v:
        n = n.strip().lower().rstrip(".")
        if not n:
            continue
        if not DNS_NAME_RE.match(n) or len(n) > 253:
            raise ValueError(f"not a DNS name: {n!r}")
        if n not in out:
            out.append(n)
    return out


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


MAX_DATA_DISKS = 8
MAX_PARTITIONS = 8
# Proxmox slot of the first data disk. scsi0 is the boot disk and scsi1 (or ide2) the cloud-init drive; the
# data disks Proxer manages start well above, so a disk somebody attached by hand is never taken for one.
DATA_DISK_SLOT = 10
MOUNT_RE = re.compile(r"^(/[A-Za-z0-9._+-]+)+\Z")
MOUNT_OPT_RE = re.compile(r"^[A-Za-z0-9_.=:+-]+(,[A-Za-z0-9_.=:+-]+)*\Z")
FS_LABEL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,12}\Z")
# Where a data disk must not be mounted: the image's own file system holds these, and the machine needs
# them before any further disk is there.
SYSTEM_MOUNTS = ("/boot", "/dev", "/proc", "/sys", "/run", "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/root")


class Partition(BaseModel):
    """One partition of a data disk with its file system and mount point (or swap)."""
    model_config = ConfigDict(extra="forbid")
    mount: str | None = None  # absolute path, e.g. /var/lib/docker; none for swap
    fs: Literal["ext4", "xfs", "swap"] = "ext4"
    size_gb: int | None = Field(None, ge=1, le=65536)  # None = the rest of the disk (the last partition only)
    options: str = "defaults"  # mount options (fstab)
    label: str | None = None  # file system label

    @field_validator("mount")
    @classmethod
    def _mount(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if not v:
            return None
        v = v.rstrip("/") or "/"
        if v == "/":
            raise ValueError("/ is the boot disk (its size is disk.size_gb); a data disk needs another mount point")
        if not MOUNT_RE.match(v) or len(v) > 255 or any(p in (".", "..") for p in v.split("/")):
            raise ValueError("an absolute path of letters, digits and . _ + -, e.g. /var/lib/docker")
        if any(v == m or v.startswith(m + "/") for m in SYSTEM_MOUNTS):
            raise ValueError(f"{v} belongs to the system (it is needed before a data disk is there); use a place "
                             f"like /var, /var/lib/docker, /home, /srv or /data")
        return v

    @field_validator("options")
    @classmethod
    def _options(cls, v: str) -> str:
        v = (v or "").strip() or "defaults"
        if not MOUNT_OPT_RE.match(v) or len(v) > 200:
            raise ValueError("mount options as in fstab, e.g. defaults,noatime")
        return v

    @field_validator("label")
    @classmethod
    def _label(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if v and not FS_LABEL_RE.match(v):
            raise ValueError("up to 12 letters, digits and . _ -")
        return v or None

    @model_validator(mode="after")
    def _kind(self) -> Partition:
        if self.fs == "swap":
            if self.mount:
                raise ValueError("swap has no mount point")
            self.options = "sw" if self.options == "defaults" else self.options
        elif not self.mount:
            raise ValueError("a mount point is needed (or fs: swap)")
        return self


class DataDisk(BaseModel):
    """A further disk of a VM (after the boot disk) and how it is partitioned. It only grows, and Proxer
    never formats a partition that holds a file system already."""
    model_config = ConfigDict(extra="forbid")
    size_gb: int = Field(ge=1, le=65536)
    storage: str | None = None  # where a new disk is created; falls back to settings.default_storage
    partitions: list[Partition] = Field(default_factory=list, max_length=MAX_PARTITIONS)

    @field_validator("storage")
    @classmethod
    def _storage(cls, v: str | None) -> str | None:
        return _match(STORAGE_RE, "storage id", v) if v else None

    @model_validator(mode="after")
    def _sizes(self) -> DataDisk:
        parts = self.partitions
        for n, p in enumerate(parts, 1):
            if p.size_gb is None and n != len(parts):
                raise ValueError(f"partition {n}: only the last partition can take the rest of the disk (give "
                                 f"it a size)")
        fixed = sum(p.size_gb or 0 for p in parts)
        rest = bool(parts) and parts[-1].size_gb is None
        if fixed > self.size_gb or (rest and fixed >= self.size_gb):
            raise ValueError(f"the partitions need {fixed} GB{' plus the rest' if rest else ''}, the disk has "
                             f"{self.size_gb} GB")
        return self


def check_layout(disks: list[DataDisk]) -> list[DataDisk]:
    """What one disk cannot see: a mount point used twice, more than one swap is fine."""
    seen: dict[str, int] = {}
    for n, d in enumerate(disks, 1):
        for p in d.partitions:
            if p.mount and p.mount in seen:
                raise ValueError(f"{p.mount} is mounted twice (disk {seen[p.mount]} and disk {n})"
                                 if seen[p.mount] != n else f"{p.mount} is mounted twice on disk {n}")
            if p.mount:
                seen[p.mount] = n
    return disks


class DiskLayout(BaseModel):
    """The layout a new machine starts with (settings.default_layout): the size of the boot disk and the
    data disks with their partitions. A machine that names its own keeps its own."""
    model_config = ConfigDict(extra="forbid")
    root_gb: int = Field(32, ge=1, le=65536)
    disks: list[DataDisk] = Field(default_factory=list, max_length=MAX_DATA_DISKS)

    @field_validator("disks")
    @classmethod
    def _disks(cls, v: list[DataDisk]) -> list[DataDisk]:
        return check_layout(v)


MAX_VOLUMES = 16


class Volume(BaseModel):
    """A further volume of a container, mounted at ``mount`` (mp<i> on Proxmox). It is known by its mount
    point. Like a data disk it only grows, and one taken out of the list stays on Proxmox."""
    model_config = ConfigDict(extra="forbid")
    mount: str  # absolute path in the container, e.g. /var/lib/postgresql
    size_gb: int = Field(ge=1, le=65536)
    storage: str | None = None  # where a new volume is created; falls back to settings.default_storage
    backup: bool = True  # part of the container's backups (Proxmox leaves volumes out unless told so)

    @field_validator("mount")
    @classmethod
    def _mount(cls, v: str) -> str:
        path = Partition._mount(v)
        if not path:
            raise ValueError("a mount point is needed, e.g. /srv/data")
        return path

    @field_validator("storage")
    @classmethod
    def _storage(cls, v: str | None) -> str | None:
        return _match(STORAGE_RE, "storage id", v) if v else None


class ContainerOptions(BaseModel):
    """What only an LXC container has. Proxer creates unprivileged containers and no others."""
    model_config = ConfigDict(extra="forbid")
    swap_mb: int = Field(512, ge=0, le=1048576)
    # systemd of Debian 13 and Ubuntu 24.04 needs it, and so does Docker. Proxmox lets an API token set no
    # other feature (keyctl, fuse, ...).
    nesting: bool = True
    volumes: list[Volume] = Field(default_factory=list, max_length=MAX_VOLUMES)

    @field_validator("volumes")
    @classmethod
    def _volumes(cls, v: list[Volume]) -> list[Volume]:
        mounts = [x.mount for x in v]
        if twice := sorted({m for m in mounts if mounts.count(m) > 1}):
            raise ValueError(f"{twice[0]} is mounted twice")
        return v


class Network(BaseModel):
    """One network card: net<i> and ipconfig<i> on Proxmox. Cloud-init configures the address of a VM,
    Proxmox itself that of a container."""
    bridge: str | None = None  # falls back to settings.default_bridge
    vlan: int | None = Field(None, ge=1, le=4094)
    mode: Literal["dhcp", "static"] = "dhcp"
    address: str | None = None  # CIDR, e.g. 192.168.1.50/24
    gateway: str | None = None  # usually only on the first card (the default route)
    mac: str | None = None  # fixed MAC address; empty = the one Proxmox generated (kept)
    firewall: bool | None = None  # Proxmox firewall flag on the card; None = leave it as it is
    # Never in a file: the save turns it into address, gateway, bridge and vlan (ipam.py).
    subnet: str | None = Field(None, description="Only in API requests: the id of a subnet (subnets/<id>.yaml). "
                                                 "Without an address the card gets the next free one of its ranges; "
                                                 "gateway, bridge and VLAN come from the subnet.")

    @field_validator("subnet")
    @classmethod
    def _subnet(cls, v: str | None) -> str | None:
        return _match(ID_RE, "subnet id", v) if v else None

    @field_validator("mac")
    @classmethod
    def _mac(cls, v: str | None) -> str | None:
        return (_match(MAC_RE, "MAC address", v) or "").upper() or None if v else None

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

    def gateway_problem(self) -> str | None:
        """Why this gateway leads nowhere, or None. Not a validator: a file that has it must stay readable, so that
        it can be corrected. A gateway outside of the network is left alone, some providers want it that way."""
        if self.mode != "static" or not self.address or not self.gateway:
            return None
        own, gateway = ipaddress.IPv4Interface(self.address), ipaddress.IPv4Address(self.gateway)
        if gateway == own.ip:
            what = "the machine's own address"
        elif own.network.prefixlen < 31 and gateway in (own.network.network_address, own.network.broadcast_address):
            what = f"not the address of a device in {own.network}"
        else:
            return None
        return (f"gateway {gateway} is {what}, so the machine would not reach the internet over IPv4. Enter the "
                f"address of your router")


class AddressRange(NamedTuple):
    """First and last address of a range, written ``192.168.1.50-192.168.1.99``; one address is a range too."""
    first: ipaddress.IPv4Address
    last: ipaddress.IPv4Address

    @classmethod
    def parse(cls, text: str) -> AddressRange:
        """Also reads the short form ``192.168.1.50-99``."""
        a, dash, b = (x.strip() for x in str(text).partition("-"))
        if dash and b.isdigit():
            b = f"{a.rpartition('.')[0]}.{b}"
        try:
            r = cls(ipaddress.IPv4Address(a), ipaddress.IPv4Address(b if dash else a))
        except ValueError:
            raise ValueError(f"not an address range like 192.168.1.50-192.168.1.99: {text!r}") from None
        if r.last < r.first:
            raise ValueError(f"{text}: the range ends before it starts")
        return r

    def __str__(self) -> str:
        return str(self.first) if self.first == self.last else f"{self.first}-{self.last}"

    def __contains__(self, address: object) -> bool:
        return isinstance(address, ipaddress.IPv4Address) and self.first <= address <= self.last

    def overlaps(self, other: AddressRange) -> bool:
        return self.first <= other.last and other.first <= self.last


class Reservation(BaseModel):
    """An address (or range) that is taken by something Proxer does not manage."""
    model_config = ConfigDict(extra="forbid")
    address: str
    note: str = Field("", max_length=200)

    @field_validator("address")
    @classmethod
    def _address(cls, v: str) -> str:
        return str(AddressRange.parse(v))


class Subnet(BaseModel):
    """A network of the homelab (subnets/<id>.yaml) and the ranges Proxer assigns static addresses from.
    Which address a machine has stands in its own file only; what is free is worked out from there."""
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str = Field("", max_length=80)
    description: str = Field("", max_length=500)
    cidr: str = Field(description="The network, e.g. 192.168.1.0/24.")
    gateway: str | None = Field(None, description="Default gateway of a machine's first card.")
    bridge: str | None = Field(None, description="Proxmox bridge of this network; empty = settings.default_bridge.")
    vlan: int | None = Field(None, ge=1, le=4094)
    ranges: list[str] = Field(default_factory=list, max_length=20, description=(
        "Where Proxer takes free addresses from, in this order: 192.168.1.50-192.168.1.99 (or 192.168.1.50-99)."))
    dhcp: list[str] = Field(default_factory=list, max_length=20, description=(
        "What a DHCP server in this network hands out. Proxer never assigns from here."))
    reserved: list[Reservation] = Field(default_factory=list, max_length=500, description=(
        "Addresses of devices Proxer does not manage. Never assigned."))

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if v in RESERVED_NAMES:
            raise ValueError(f"'{v}' is reserved, pick another id")
        return _match(ID_RE, "subnet id", v) or v

    @field_validator("cidr")
    @classmethod
    def _cidr(cls, v: str) -> str:
        try:
            net = ipaddress.IPv4Network(v.strip(), strict=False)
        except ValueError:
            raise ValueError(f"not an IPv4 network like 192.168.1.0/24: {v}") from None
        if "/" not in v or not 8 <= net.prefixlen <= 30:
            raise ValueError("needs a prefix length between /8 and /30, e.g. 192.168.1.0/24")
        return str(net)

    @field_validator("gateway")
    @classmethod
    def _gateway(cls, v: str | None) -> str | None:
        return Network._gateway(v)

    @field_validator("bridge")
    @classmethod
    def _bridge(cls, v: str | None) -> str | None:
        return _match(BRIDGE_RE, "bridge name", v) if v else None

    @field_validator("ranges", "dhcp")
    @classmethod
    def _ranges(cls, v: list[str]) -> list[str]:
        return [str(AddressRange.parse(x)) for x in v if x.strip()]

    @model_validator(mode="after")
    def _inside(self) -> Subnet:
        net = self.network
        if self.gateway and not self.is_host(ipaddress.IPv4Address(self.gateway)):
            raise ValueError(f"gateway: {self.gateway} is not an address of {net}")
        for what, texts in (("ranges", self.ranges), ("dhcp", self.dhcp),
                            ("reserved", [r.address for r in self.reserved])):
            parsed = [AddressRange.parse(t) for t in texts]
            for i, r in enumerate(parsed):
                if r.first not in net or r.last not in net:
                    raise ValueError(f"{what}: {r} is not inside {net}")
                if clash := next((o for o in parsed[:i] if o.overlaps(r)), None):
                    raise ValueError(f"{what}: {clash} and {r} overlap")
        for r in map(AddressRange.parse, self.ranges):
            if clash := next((d for d in map(AddressRange.parse, self.dhcp) if d.overlaps(r)), None):
                raise ValueError(f"ranges: {r} overlaps the DHCP range {clash}: the DHCP server could give the same "
                                 f"address to another device")
        return self

    @property
    def network(self) -> ipaddress.IPv4Network:
        return ipaddress.IPv4Network(self.cidr)

    def is_host(self, address: ipaddress.IPv4Address) -> bool:
        """An address a machine can have: inside, and neither the network's own nor the broadcast address."""
        net = self.network
        return address in net and address not in (net.network_address, net.broadcast_address)


# The default of settings.default_image: none. Images are added from the hub (docs/hub.md).
DEFAULT_IMAGE = ""
# The system template of a container that names none, and the size of its root volume.
DEFAULT_CONTAINER_TEMPLATE = "debian-13-standard"
DEFAULT_CONTAINER_GB = 8
# The image every machine without `image` had up to 0.7, and the default of settings.default_image up to 0.12.
# Only the migrations of older workspaces use it.
LEGACY_DEFAULT_IMAGE = "ubuntu-24.04"


class ModuleSelection(BaseModel):
    """A module on a VM and the values for its inputs."""
    id: str
    # Which copy this is, for a module that can be on a machine several times (`instances` in module.yaml)
    instance: str | None = Field(None, description="Name of this copy when the module is on the machine more than "
                                                   "once: lowercase letters, digits and dashes.")
    inputs: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _key(cls, data: Any) -> Any:
        """``id: compose-app@paperless`` is the short form of id + instance."""
        if isinstance(data, dict) and isinstance(data.get("id"), str) and "@" in data["id"]:
            mid, _, name = data["id"].partition("@")
            if data.get("instance") not in (None, "", name):
                raise ValueError(f"id: {data['id']} names another copy than instance: {data['instance']}")
            return {**data, "id": mid, "instance": name}
        return data

    @field_validator("instance")
    @classmethod
    def _instance(cls, v: str | None) -> str | None:
        return _match(INSTANCE_RE, "name of a copy", v) if v else None

    @property
    def key(self) -> str:
        """What tells the modules of one machine apart: the id, or ``<id>@<instance>`` for a named copy."""
        return f"{self.id}@{self.instance}" if self.instance else self.id


DatabaseEngine = Literal["postgresql", "mariadb", "mysql"]


class DatabaseChoice(BaseModel):
    """Where the database of an app is. Fixed once the app is saved: Proxer does not move data."""
    model_config = ConfigDict(extra="forbid")
    use: Literal["bundled", "existing", "new"] = Field(description="bundled: a container of the app. existing: a "
                                                       "server Proxer has found (GET /api/survey). new: a server "
                                                       "set up on `machine`.")
    machine: str = Field("", description="existing, new: the machine of the server; new without one: the app's.")
    container: str = Field("", max_length=128, description="existing: the container of the server, if it is in one.")
    engine: DatabaseEngine | None = Field(None, description="Left out: the first one the app works with.")
    port: int | None = Field(None, ge=1, le=65535, description="Filled in when the app is saved.")

    @field_validator("machine")
    @classmethod
    def _machine(cls, v: str) -> str:
        return _match(NAME_RE, "machine name", v) or "" if v else ""

    @field_validator("container")
    @classmethod
    def _container(cls, v: str) -> str:
        if v and not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*\Z", v):
            raise ValueError("not a container name")
        return v

    @model_validator(mode="after")
    def _check(self) -> DatabaseChoice:
        if self.use == "existing" and not self.machine:
            raise ValueError("an existing database needs its machine")
        if self.use == "bundled" and (self.machine or self.container):
            raise ValueError("a bundled database is on the app's machine: leave machine and container out")
        if self.use == "new" and self.container:
            raise ValueError("container belongs to an existing database")
        return self


class AppNeeds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    database: DatabaseChoice | None = None


NEW_CERTIFICATE = "new"


class AppAddress(BaseModel):
    """Where people reach the app. Without a name: at the address and port of its machine."""
    model_config = ConfigDict(extra="forbid")
    name: str = Field("", description="Full DNS name, e.g. docs.example.com.")
    dns: str = Field("", description="DNS connection that gets the record for the name. Empty: Proxer makes none.")
    proxy: str = Field("", description="Proxy connection that gets a host for the name. Empty: the name leads to the "
                                       "machine itself.")
    target: str = Field("", description="Where the DNS record points (an address or a name). Empty: to the proxy, or "
                                        "to the machine when there is none.")
    certificate: str = Field("", max_length=300, description="For HTTPS on the proxy: a certificate of the secret "
                             "store, npm:<id or name> for one the proxy has, or `new` to have one issued. Empty: HTTP.")
    access_list: str | None = Field(None, max_length=120, description="Access list of the proxy, by its name.")

    @field_validator("name", "target")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip().lower().rstrip(".")
        if v and (not DNS_NAME_RE.match(v) or len(v) > 253) and not re.match(r"^[0-9a-f:]*:[0-9a-f:.]*\Z", v):
            raise ValueError("a DNS name like docs.example.com")
        return v

    @field_validator("dns", "proxy")
    @classmethod
    def _connection(cls, v: str) -> str:
        return (_match(ID_RE, "connection id", v) or v) if v else ""

    @field_validator("certificate")
    @classmethod
    def _certificate(cls, v: str) -> str:
        v = v.strip()
        if v and not v.startswith("npm:") and not VAULT_NAME_RE.match(v):
            raise ValueError("a certificate of the secret store, npm:<id or name>, or new")
        return v

    @model_validator(mode="after")
    def _check(self) -> AppAddress:
        if self.name and ("." not in self.name or self.name.startswith("*") or ":" in self.name
                          or re.match(r"^[\d.]+\Z", self.name)):
            raise ValueError("name: a full DNS name like docs.example.com")
        if not self.name and (self.dns or self.proxy):
            raise ValueError("name: a DNS record and a proxy host need the name of the app")
        if self.target and not self.dns:
            raise ValueError("target: it is where the DNS record points, so it needs `dns`")
        if (self.certificate or self.access_list) and not self.proxy:
            raise ValueError("certificate and access_list belong to a proxy host: they need `proxy`")
        return self


IMAGE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*(:\d{1,5}(?=/))?(/[a-z0-9._-]+)*\Z")  # without a tag
IMAGE_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}\Z")


class App(BaseModel):
    """One installation of an app set on a machine (apps/<id>.yaml). Its modules come from the set and the answers
    each time they are needed (engine/appsets.py); nothing of them is written into the machine's file."""
    model_config = ConfigDict(extra="forbid")
    id: str = Field(description="Also the name of the app's module copies, e.g. compose-app@<id>.")
    name: str = Field("", max_length=80, description="Shown name; empty = the name of what it was made from.")
    set: str = Field(description="What it is made from: sets/<set>/<version>/.")
    version: str = Field("", description="The version of that. Left out in an API request: the newest one here.")
    machine: str = Field(description="VM, container or physical host the app runs on. Fixed once it is saved.")
    values: dict[str, Any] = Field(default_factory=dict, description="Answers to its questions (`ask` in set.yaml). A "
                                   "secret one goes to the secret store, or names an entry there (vault:<name>).")
    needs: AppNeeds = Field(default_factory=AppNeeds, description="What the app uses of what is there already, when "
                            "its set asks for it (`needs`). Left out: the set's default.")
    images: dict[str, str] = Field(default_factory=dict, max_length=50, description="Newer image versions than those "
                                   "it comes with, {image without its tag: tag}. An entry counts only while it is "
                                   "newer than what the app comes with.")
    address: AppAddress = Field(default_factory=AppAddress, description="The app's DNS name, proxy host and "
                                "certificate. For a set that says what to publish (`publish`).")

    @field_validator("images")
    @classmethod
    def _images(cls, v: dict[str, str]) -> dict[str, str]:
        for image, tag in v.items():
            if len(image) > 255 or not IMAGE_NAME_RE.match(image) or not IMAGE_TAG_RE.match(tag):
                raise ValueError("an image without its tag, and the tag: {ghcr.io/owner/app: v1.2.3}")
        return v

    @property
    def machines(self) -> list[str]:
        """Every machine the app has modules on: its own first, then the one of its database."""
        db = self.needs.database
        return list(dict.fromkeys([self.machine, *([db.machine] if db and db.machine else [])]))

    @field_validator("id", "set")
    @classmethod
    def _id(cls, v: str) -> str:
        if not INSTANCE_RE.match(v) or v in RESERVED_NAMES:
            raise ValueError("up to 32 lowercase letters, digits and dashes")
        return v

    @field_validator("machine")
    @classmethod
    def _machine(cls, v: str) -> str:
        return _match(NAME_RE, "machine name", v) or v


SERVICE_USER = "proxer"  # the account Proxer works with on a machine; nobody else's
SSH_KEY_RE = re.compile(r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com|"
                        r"sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/]+={0,3}( [^\r\n]*)?\Z")


class LoginUser(BaseModel):
    """An account of a person or a program on a machine: made, changed and removed by a rollout of the software,
    without a restart. Proxer's own login is another one and cannot be listed."""
    model_config = ConfigDict(extra="forbid")

    name: str
    ssh_keys: list[str] = Field(default_factory=list, max_length=50, description=(
        "Public keys that may log in. One taken out is taken off the machine; keys Proxer never had are left alone."))
    sudo: bool = Field(False, description="May use sudo, without a password.")

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if v in ("root", SERVICE_USER):
            why = ": Proxer itself logs in with it" if v == SERVICE_USER else ""
            raise ValueError(f"'{v}' cannot be listed here{why}")
        return _match(USER_RE, "Linux user name", v) or v

    @field_validator("ssh_keys")
    @classmethod
    def _keys(cls, v: list[str]) -> list[str]:
        out = list(dict.fromkeys(" ".join(k.split()) for k in v if k.strip()))
        if bad := next((k for k in out if not SSH_KEY_RE.match(k)), None):
            raise ValueError(f"'{bad[:40]}' is not a public SSH key (a line such as 'ssh-ed25519 AAAA... name@laptop')")
        return out


def _check_users(v: list[LoginUser] | None) -> list[LoginUser] | None:
    names = [u.name for u in v or []]
    if twice := next((n for n in names if names.count(n) > 1), None):
        raise ValueError(f"'{twice}' is listed twice")
    return v


# None: nobody has used the area here. An empty list: the accounts that were on it are to go.
Users = Annotated[list[LoginUser] | None, Field(max_length=100), AfterValidator(_check_users)]


class VM(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str
    # vm: a virtual machine, cloned from an image. container: an LXC container, made from a system template
    # of Proxmox. Fixed once the machine exists.
    type: Literal["vm", "container"] = "vm"
    description: str = ""
    node: str | None = None  # falls back to settings.default_node
    vmid: int | None = Field(None, ge=100, le=999999999)  # written back after the first apply
    # An image id (images/*.yaml) or a static template key. Left out (or empty) in a file or an API request
    # = settings.default_image: the store and the API fill it in (see uses_default_image). The default here
    # only serves code that builds a VM itself. A container names a system template of Proxmox instead
    # (debian-13-standard, GET /api/container-templates); left out = DEFAULT_CONTAINER_TEMPLATE.
    image: str = Field(DEFAULT_IMAGE, description="Image id or static template key. Left out: the default "
                                                   "image from the settings (default_image). Container: a system "
                                                   "template such as debian-13-standard.")
    cores: int = Field(2, ge=1, le=512)
    memory_mb: int = Field(2048, ge=128)
    # The boot disk: the image's own partitions, its root file system grows with the disk. Left out in a
    # file or an API request = settings.default_layout.root_gb.
    disk: Disk = Field(default_factory=Disk)
    # Further disks with their partitions, file systems and mount points (the module `disks` sets them up
    # on the guest). Left out (null) = settings.default_layout.disks, filled in by the store and the API;
    # an empty list = none. Disks only grow, and a disk taken out of the list stays on Proxmox.
    # Not for a container: that has container.volumes.
    disks: list[DataDisk] | None = Field(None, max_length=MAX_DATA_DISKS)
    # Swap, nesting and volumes; only with type: container (filled with the defaults there).
    container: ContainerOptions | None = None
    # net0, net1, ...: the first card carries the default gateway and is the one Proxer reaches the VM on.
    networks: list[Network] = Field(default_factory=lambda: [Network()], min_length=1, max_length=MAX_NICS)
    # The account Proxer logs in with: always `proxer` on a new machine. An older one may have another name here until
    # it is moved over (the run `service-user`).
    user: str = SERVICE_USER
    users: Users = None  # accounts of people, next to those of the baseline; the same name here wins
    ssh_port: int = Field(22, ge=1, le=65535)  # the port Proxer connects to (see the ssh module)
    ssh_keys: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    started: bool = True
    on_boot: bool = True
    modules: list[ModuleSelection] = Field(default_factory=list)
    guest_drift: bool = False  # also check modules on the guest during drift runs
    baseline: bool = True  # also run the modules from baseline.yaml (every machine's base configuration)
    # Taken over from Proxmox (Import from Proxmox), not built by Proxer: `image` is not used, the VM is
    # never replaced, and Proxer leaves it alone until the VM carries the `proxer` tag.
    imported: bool = False
    # A finished system Proxer runs but does not configure (Home Assistant OS): no cloud-init, no login, no
    # modules, no updates. The image decides (Image.appliance) and the store fills it in; an imported VM has no
    # image, there it is set by hand (a container can only be one when it was imported). Left out = false.
    appliance: bool | None = None
    # Where this machine has its web interface, e.g. "http://{address}:8123" or "https://cloud.lab.example"; its page
    # and the list link there. Left out = what its image says (Image.web).
    web: str | None = Field(None, max_length=300)
    # The rule "backup before a replace" for this machine alone, instead of Settings.replace_backup: block (never
    # replaced without a current backup), warn, off. Left out = the setting.
    replace_backup: Literal["off", "warn", "block"] | None = None
    # Further DNS names of this machine, next to the one a DNS connection builds from its pattern
    # (integrations/*.yaml, config.machines). A single label ("git") gets the connection's zone; a full
    # name ("git.lab.example") is used by the connection whose zone it lies in.
    dns_names: list[str] = Field(default_factory=list)

    @field_validator("dns_names")
    @classmethod
    def _dns_names(cls, v: list[str]) -> list[str]:
        return _clean_dns_names(v)

    @field_validator("web")
    @classmethod
    def _web(cls, v: str | None) -> str | None:
        return _match(MACHINE_WEB_RE, "web interface (like http://{address}:8123 or https://cloud.lab.example)",
                      v.strip()) if v and v.strip() else None

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data = dict(data)
            if "network" in data:  # files and clients from before 0.4 have one card: it becomes net0
                legacy = data.pop("network")
                rest = list(data.get("networks") or [])[1:]
                data["networks"] = [legacy if legacy is not None else {}, *rest]
        return data

    @field_validator("disks")
    @classmethod
    def _disks(cls, v: list[DataDisk] | None) -> list[DataDisk] | None:
        return check_layout(v) if v is not None else None

    @model_validator(mode="after")
    def _container_or_vm(self) -> VM:
        # Assigned through __dict__: model_fields_set keeps telling what the file or request named.
        if self.type == "container":
            if self.disks:
                raise ValueError("a container has no data disks; use container.volumes")
            self.__dict__["disks"] = []
            if self.container is None:
                self.__dict__["container"] = ContainerOptions()
            if "disk" not in self.model_fields_set and not self.imported:
                self.__dict__["disk"] = Disk(size_gb=DEFAULT_CONTAINER_GB)
            if not self.image:
                self.__dict__["image"] = DEFAULT_CONTAINER_TEMPLATE
        elif self.container is not None:
            raise ValueError("container: only with type: container")
        self.__dict__["appliance"] = True if self.appliance and (self.imported or not self.is_container) else None
        return self

    @property
    def is_container(self) -> bool:
        return self.type == "container"

    @property
    def made_unprivileged(self) -> bool:
        """A container made by Proxer. An imported one may have been set up with more rights."""
        return self.is_container and not self.imported

    @property
    def uses_default_layout(self) -> tuple[bool, bool]:
        """(boot disk size, data disks): True where the file or request this VM was read from named none."""
        if self.is_container:
            return False, False
        return "disk" not in self.model_fields_set, self.disks is None

    def with_layout(self, layout: DiskLayout) -> VM:
        """This VM with the default layout filled in where it names none (in place; returns self)."""
        root, data = self.uses_default_layout
        if root and not self.imported:
            self.disk = Disk(size_gb=layout.root_gb)
        if data:
            self.disks = [] if self.imported or self.appliance else [d.model_copy(deep=True) for d in layout.disks]
        return self

    @property
    def uses_default_image(self) -> bool:
        """True when the file or request this VM was read from named no image."""
        return not self.is_container and (not self.image or "image" not in self.model_fields_set)

    @property
    def network(self) -> Network:
        """The first card (net0). Kept for code and modules written for one card."""
        return self.networks[0]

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
        return _clean_tags(v)


class Host(BaseModel):
    """A Linux machine that Proxer did not build and Proxmox does not know: a Raspberry Pi, a thin client,
    an existing server (hosts/<name>.yaml). It is reached over SSH only. Modules, updates and
    vulnerability checks work like on a VM; everything about the hardware (create, resize, power,
    destroy) does not exist here. Runs leave a host alone until its first successful connection check."""
    model_config = ConfigDict(extra="forbid")

    name: str  # shares one namespace with the VMs: job scopes, secrets and DNS names go by it
    description: str = ""
    address: str = Field(description="IP address or DNS name Proxer connects to.")
    ssh_port: int = Field(22, ge=1, le=65535)
    user: str = SERVICE_USER  # the login the bootstrap package sets up (passwordless sudo, Proxer's key only)
    users: Users = None  # like VM.users
    tags: list[str] = Field(default_factory=list)
    enabled: bool = True  # false: runs leave the host out
    modules: list[ModuleSelection] = Field(default_factory=list)
    guest_drift: bool = False  # also check its modules during drift runs
    # Off by default, unlike a VM: the machine existed before and the baseline (SSH hardening, automatic
    # updates, ...) would change it without being asked.
    baseline: bool = False
    dns_names: list[str] = Field(default_factory=list)  # like VM.dns_names

    # What code written for a VM reads. A host has no VM ID, no node and no cards known to Proxmox.
    vmid: ClassVar[None] = None
    node: ClassVar[None] = None
    imported: ClassVar[bool] = False
    appliance: ClassVar[None] = None

    @property
    def started(self) -> bool:
        return self.enabled

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return VM._name(v)

    @field_validator("user")
    @classmethod
    def _user(cls, v: str) -> str:
        return _match(USER_RE, "Linux user name", v) or "proxer"

    @field_validator("address")
    @classmethod
    def _address(cls, v: str) -> str:
        v = v.strip().lower().rstrip(".")
        try:
            return str(ipaddress.ip_address(v))
        except ValueError:
            pass
        if not DNS_NAME_RE.match(v) or v.startswith(("*", "-")) or len(v) > 253 or re.fullmatch(r"[0-9.]+", v):
            raise ValueError("an IP address or a DNS name (no port, no prefix length)")
        return v

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        return _clean_tags(v)

    @field_validator("dns_names")
    @classmethod
    def _dns_names(cls, v: list[str]) -> list[str]:
        return _clean_dns_names(v)

    @property
    def endpoint(self) -> str:
        """What a connection check was made against: a change here needs a new check."""
        return f"{self.user}@{self.address}:{self.ssh_port}"


Machine = VM | Host  # everything modules, updates and job scopes work on


# The baseline of a new workspace: empty. Modules are installed from the hub (docs/hub.md); its set `base` is
# the base setup of a machine.
BASELINE_MODULES: tuple[str, ...] = ()
# The baseline a workspace had by default up to 0.12, one module per concern (up to 0.11 the single module
# `base`). Only the migrations of older workspaces use it.
LEGACY_BASELINE_MODULES = ("disks", "qemu-guest-agent", "timezone", "apt", "unattended-upgrades", "ssh-hardening",
                           "journald")


class Baseline(BaseModel):
    """Modules every machine gets, before its own (baseline.yaml). A VM opts out with ``baseline: false``.

    When a VM lists one of these modules itself, the VM's entry (and its inputs) wins.
    """
    enabled: bool = True
    modules: list[ModuleSelection] = Field(
        default_factory=lambda: [ModuleSelection(id=i) for i in BASELINE_MODULES])
    exclude: list[str] = Field(default_factory=list)  # VM names that do not get the baseline
    users: Users = None  # accounts on every machine that gets the baseline


TILE_SOURCES = ("app", "service", "deployed", "host", "proxmox", "link")
TILE_COLORS = ("blue", "teal", "amber", "purple", "green", "red", "gray", "pink", "coral")
# How the whole dashboard looks (frontend/src/dashboard.css has one part per theme).
DASHBOARD_THEMES = ("proxer", "aurora", "blocks", "rack", "blueprint", "terminal", "eink")
# What stands on the dashboard next to the tiles. All but the first two show something of Proxer (widgets.py).
WIDGET_KINDS = ("clock", "note", "attention", "runs", "drift", "changes", "updates", "backups", "certificates",
                "services", "machines", "nodes", "space", "checks", "energy")
BOARD_COLUMNS = 12  # of the dashboard on a wide screen; a narrower one arranges the same things anew
LOGO_RE = re.compile(r"^logo:[a-z0-9][a-z0-9.-]{0,70}\Z")


def _tile_color(v: str) -> str:
    if v and v not in TILE_COLORS:
        raise ValueError(f"one of {', '.join(TILE_COLORS)}, or empty")
    return v


class DashboardTile(BaseModel):
    """One tile of the dashboard. Proxer makes those of what it knows itself (``app:<id>``, ``service:<connection>``,
    ``deployed:<connection>:<id>`` = an app of another system, ``host:<domain of a proxy host>``, ``proxmox``): an entry
    only changes how such a tile looks, an empty field keeps what Proxer says. ``link:<id>`` is a tile
    of one's own and needs ``name`` and ``url``."""
    model_config = ConfigDict(extra="forbid")
    id: str = Field(max_length=300)
    name: str = Field("", max_length=80)
    url: str = Field("", max_length=2000)
    description: str = Field("", max_length=200)
    icon: str = Field("", max_length=80)  # an icon of the UI or logo:<name>; empty = the logo found by itself
    color: str = ""  # one of TILE_COLORS; empty = by what it is
    group: str = Field("", max_length=60)
    hidden: bool = False
    signed_in_only: bool = False  # not behind the lasting link

    @field_validator("name", "url", "description", "icon", "group")
    @classmethod
    def _text(cls, v: str) -> str:
        return v.strip()

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        kind, sep, ident = v.partition(":")
        if kind not in TILE_SOURCES or (kind == "proxmox") == bool(sep) or (sep and not ident) or \
                any(c.isspace() for c in v):
            raise ValueError("app:<id>, service:<connection>, deployed:<connection>:<id>, host:<domain>, proxmox or "
                             "link:<id>")
        if kind == "link" and not ID_RE.match(ident):
            raise ValueError("link:<id>, the id with lowercase letters, digits, dots and dashes")
        return v

    @field_validator("icon")
    @classmethod
    def _icon(cls, v: str) -> str:
        if v.startswith("logo:") and not LOGO_RE.match(v):
            raise ValueError("logo:<name>, the name as GET /api/dashboard/logos lists it")
        return v

    @field_validator("color")
    @classmethod
    def _color(cls, v: str) -> str:
        return _tile_color(v)

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        """It becomes a link people click, so nothing but a web address: no javascript:, no password in it."""
        from urllib.parse import urlsplit

        if not v:
            return v
        try:
            u = urlsplit(v)
            _ = u.port
        except ValueError as e:
            raise ValueError("not a valid URL") from e
        if u.scheme.lower() not in ("http", "https") or not u.hostname or any(c.isspace() for c in v):
            raise ValueError("must be an http:// or https:// URL like https://photos.lab.example")
        if u.username is not None or u.password is not None:
            raise ValueError("no user name or password in the URL: everybody who sees the dashboard could read it")
        return v

    @model_validator(mode="after")
    def _own(self) -> DashboardTile:
        if self.id.startswith("link:") and not (self.name and self.url):
            raise ValueError(f"{self.id}: a tile of your own needs a name and a url")
        return self


class DashboardWidget(BaseModel):
    """Something on the dashboard that is no service: the time, a note, or how Proxer itself is. ``title``: empty = what
    the widget is called by itself. ``text``: only of a note."""
    model_config = ConfigDict(extra="forbid")
    id: str = Field(max_length=80)  # widget:<id>
    kind: str
    title: str = Field("", max_length=80)
    text: str = Field("", max_length=2000)
    signed_in_only: bool = False  # not behind the lasting link

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        kind, _, ident = v.partition(":")
        if kind != "widget" or not ID_RE.match(ident):
            raise ValueError("widget:<id>, the id with lowercase letters, digits, dots and dashes")
        return v

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        if v not in WIDGET_KINDS:
            raise ValueError(f"one of {', '.join(WIDGET_KINDS)}")
        return v

    @field_validator("title", "text")
    @classmethod
    def _text(cls, v: str) -> str:
        return v.strip()


class DashboardPlace(BaseModel):
    """Where something stands on the board: ``x`` and ``y`` count from 0 at the top left, in columns and rows."""
    model_config = ConfigDict(extra="forbid")
    id: str = Field(max_length=300)  # of a tile or a widget, or group:<name> for the heading of a group
    x: int = Field(ge=0, lt=BOARD_COLUMNS)
    y: int = Field(ge=0, le=2000)
    w: int = Field(ge=1, le=BOARD_COLUMNS)
    h: int = Field(ge=1, le=24)

    @model_validator(mode="after")
    def _inside(self) -> DashboardPlace:
        if self.x + self.w > BOARD_COLUMNS:
            raise ValueError(f"{self.id}: x + w is more than {BOARD_COLUMNS} columns")
        return self


class Dashboard(BaseModel):
    """The dashboard of the services (dashboard.yaml): its title, its look, the order of the groups and of the tiles,
    and what is different from what Proxer shows by itself. A tile that is not listed stands after the listed ones of
    its group. ``layout``: where everything stands; empty = one group after the other. What it does not name finds a
    place of its own."""
    model_config = ConfigDict(extra="forbid")
    title: str = Field("", max_length=80)
    theme: str = "proxer"
    accent: str = ""  # one of TILE_COLORS; empty = the colour of the theme
    logos: bool = True  # find the logos of the services on the internet and on their own pages
    widgets: list[DashboardWidget] = Field(default_factory=list, max_length=60)
    layout: list[DashboardPlace] = Field(default_factory=list, max_length=700)
    groups: list[str] = Field(default_factory=list, max_length=100)
    tiles: list[DashboardTile] = Field(default_factory=list, max_length=500)

    @field_validator("groups")
    @classmethod
    def _groups(cls, v: list[str]) -> list[str]:
        v = [g.strip() for g in v]
        if any(not g or len(g) > 60 for g in v) or len(v) != len(set(v)):
            raise ValueError("each group once, with a name of up to 60 characters")
        return v

    @field_validator("theme")
    @classmethod
    def _theme(cls, v: str) -> str:
        if v not in DASHBOARD_THEMES:
            raise ValueError(f"one of {', '.join(DASHBOARD_THEMES)}")
        return v

    @field_validator("accent")
    @classmethod
    def _accent(cls, v: str) -> str:
        return _tile_color(v)

    @field_validator("tiles", "widgets", "layout")
    @classmethod
    def _once(cls, v: list[Any]) -> list[Any]:
        ids = [t.id for t in v]
        if twice := sorted({i for i in ids if ids.count(i) > 1}):
            raise ValueError(f"{twice[0]} is there twice")
        return v


ENTITY_RE = re.compile(r"^sensor\.[a-z0-9_]{1,200}\Z")


class Measured(BaseModel):
    """What stands behind a plug: a Proxmox ``node``, the device of a ``connection`` (a NAS), a ``machine`` of the
    workspace (a physical host), or something ``other`` that only has a name."""
    model_config = ConfigDict(extra="forbid")
    kind: Literal["node", "connection", "machine", "other"]
    id: str = Field("", max_length=63)

    @model_validator(mode="after")
    def _known(self) -> Measured:
        rx = {"node": NODE_RE, "connection": ID_RE, "machine": NAME_RE}.get(self.kind)
        if rx is None and self.id:
            raise ValueError("id: only for a node, a connection or a machine; something else has a name")
        if rx is not None and not rx.match(self.id):
            raise ValueError(f"id: the {self.kind} this plug measures")
        return self


class EnergyMeter(BaseModel):
    """One smart plug and the one device behind it. ``power``: its sensor for watts, for what is used now. ``energy``:
    its counter for kWh; without one the energy is worked out from the hourly means of ``power``."""
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str = Field("", max_length=80)  # empty = the name of what it measures
    connection: str  # id of a connection that can read sensors (Home Assistant)
    power: str | None = None
    energy: str | None = None
    measures: Measured

    @field_validator("id", "connection")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError("lowercase letters, digits, dots and dashes")
        return v

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return " ".join(v.split())

    @field_validator("power", "energy")
    @classmethod
    def _entity(cls, v: str | None) -> str | None:
        return _match(ENTITY_RE, "sensor (sensor.server_power)", v or None)

    @model_validator(mode="after")
    def _enough(self) -> EnergyMeter:
        if not self.power and not self.energy:
            raise ValueError("a sensor for the power or for the energy, or both")
        if self.power == self.energy:
            raise ValueError("power and energy are two different sensors")
        if self.measures.kind == "other" and not self.name:
            raise ValueError("name: what this plug measures")
        return self


class EnergyConfig(BaseModel):
    """energy.yaml: what electricity costs and which plug measures what. What they measured is not kept here."""
    model_config = ConfigDict(extra="forbid")
    price: float | None = Field(None, ge=0, le=100, allow_inf_nan=False)  # per kWh; empty = no costs are shown
    currency: str = Field("EUR", pattern="^[A-Z]{3}$")  # ISO 4217
    meters: list[EnergyMeter] = Field(default_factory=list, max_length=100)

    @field_validator("meters")
    @classmethod
    def _once(cls, v: list[EnergyMeter]) -> list[EnergyMeter]:
        ids = [m.id for m in v]
        if twice := sorted({i for i in ids if ids.count(i) > 1}):
            raise ValueError(f"{twice[0]} is there twice")
        used = [(m.connection, e) for m in v for e in (m.power, m.energy) if e]
        if double := sorted({e for e in used if used.count(e) > 1}):  # it would be counted twice
            raise ValueError(f"{double[0][1]} belongs to two devices: every plug measures one")
        return v


class Template(BaseModel):
    """A cloud-init template that already exists on Proxmox (e.g. from install/proxer-template.sh)."""
    label: str
    vmid: int
    node: str | None = None

    @field_validator("node")
    @classmethod
    def _node(cls, v: str | None) -> str | None:
        return _match(NODE_RE, "node name", v) if v else None


CPU_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}\Z")
TZ_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+/-]{0,63}\Z")
LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(_[A-Z]{2})?(\.[A-Za-z0-9-]+)?(@[a-z]+)?\Z")
PKG_RE = re.compile(r"^[a-z0-9][a-z0-9+.:=~-]{0,127}\Z")
# cloud-config keys Proxer writes itself for a build; extra cloud_config cannot replace them.
IMAGE_OWN_KEYS = {"power_state", "package_update", "package_upgrade"}


class ImageFile(BaseModel):
    """A file written into the image during the build (cloud-init write_files)."""
    path: str
    content: str = ""
    mode: str = "0644"
    owner: str = "root:root"

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        v = v.strip()
        if not v.startswith("/") or ".." in v.split("/") or any(c.isspace() for c in v) or len(v) > 255:
            raise ValueError("an absolute path without spaces or '..'")
        return v

    @field_validator("mode")
    @classmethod
    def _mode(cls, v: str) -> str:
        if not re.fullmatch(r"0?[0-7]{3,4}", v.strip()):
            raise ValueError("an octal mode like 0644")
        return v.strip()

    @field_validator("owner")
    @classmethod
    def _owner(cls, v: str) -> str:
        if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}(:[a-z_][a-z0-9_-]{0,31})?", v.strip()):
            raise ValueError("user or user:group")
        return v.strip()


# the same for one machine, which can also have a name of its own; no login, query or fragment
MACHINE_WEB_RE = re.compile(r"^https?://(\{address\}|[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?)(:[0-9]{1,5})?"
                            r"(/[A-Za-z0-9._~/-]*)?\Z")
WEB_RE = re.compile(r"^https?://\{address\}(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?\Z")


class ImageVMDefaults(BaseModel):
    """What a new machine from this image starts with in the editor (each one can still change it)."""
    cores: int | None = Field(None, ge=1, le=512)
    memory_mb: int | None = Field(None, ge=128)
    disk_gb: int | None = Field(None, ge=1, le=65536)
    modules: list[str] = Field(default_factory=list)


class Image(BaseModel):
    """An OS cloud image that Proxer turns into a Proxmox template (one per image, replaced by a rebuild)."""
    id: str
    name: str
    description: str = ""
    url: str
    checksum_url: str | None = None  # SHA256SUMS / SHA512SUMS next to the image
    checksum: str | None = None  # or a fixed checksum, "sha256:<hex>"
    os: Literal["ubuntu", "debian", "other"] = "other"
    # A finished system that is not set up from outside (Home Assistant OS): the disk becomes the template as it
    # is, without a first boot, and Proxer only creates, starts, stops, backs up and deletes its machines.
    appliance: bool = False
    # Where its machines have their web interface, e.g. "http://{address}:8123"; the machine page links there.
    web: str | None = None
    packages: list[str] = Field(default_factory=lambda: ["qemu-guest-agent"])
    upgrade: bool = True
    # The build VM's disk. Cloud images ship nearly full (Ubuntu: 3.5 GiB), so the first upgrade
    # (a new kernel) can fill it and the packages are then not installed. VMs grow it further.
    build_disk_gb: int = Field(6, ge=2, le=1024)
    schedule: str | None = None  # cron, e.g. "0 4 * * 0" for Sunday 04:00
    node: str | None = None
    storage: str | None = None
    # The build VM. Clones keep machine type and firmware (ovmf adds an EFI disk to the template).
    cores: int = Field(2, ge=1, le=64)
    memory_mb: int = Field(2048, ge=512, le=65536)
    cpu: str = "x86-64-v2-AES"
    machine: Literal["q35", "pc"] = "q35"
    bios: Literal["seabios", "ovmf"] = "seabios"
    # Customising what goes into the template, in this order: timezone/locale, packages, files,
    # commands (as root, one shell line each), then clean-up. cloud_config: further cloud-config keys
    # (e.g. apt sources, users); runcmd/packages/write_files there are added to Proxer's own.
    timezone: str | None = None
    locale: str | None = None
    remove_packages: list[str] = Field(default_factory=list)
    files: list[ImageFile] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    cloud_config: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)  # extra Proxmox tags on the template
    vm_defaults: ImageVMDefaults = Field(default_factory=ImageVMDefaults)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError("lowercase letters, digits, dots and dashes")
        return v

    @field_validator("cpu")
    @classmethod
    def _cpu(cls, v: str) -> str:
        return _match(CPU_RE, "CPU type", v) or "x86-64-v2-AES"

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str | None) -> str | None:
        return _match(TZ_RE, "timezone (e.g. Europe/Berlin)", v) if v else None

    @field_validator("locale")
    @classmethod
    def _locale(cls, v: str | None) -> str | None:
        return _match(LOCALE_RE, "locale (e.g. de_DE.UTF-8)", v) if v else None

    @field_validator("packages", "remove_packages")
    @classmethod
    def _pkgs(cls, v: list[str]) -> list[str]:
        out = [p.strip() for p in v if p.strip()]
        for p in out:
            if not PKG_RE.match(p):
                raise ValueError(f"not a package name: {p!r}")
        return out

    @field_validator("commands")
    @classmethod
    def _commands(cls, v: list[str]) -> list[str]:
        out = [c.strip() for c in v if c.strip()]
        if any("\n" in c for c in out):
            raise ValueError("one shell line per command")
        return out

    @field_validator("cloud_config")
    @classmethod
    def _cloud_config(cls, v: dict[str, Any]) -> dict[str, Any]:
        own = sorted(IMAGE_OWN_KEYS & set(v))
        if own:
            raise ValueError(f"Proxer sets {', '.join(own)} itself (use upgrade and packages)")
        return v

    @field_validator("tags")
    @classmethod
    def _img_tags(cls, v: list[str]) -> list[str]:
        tags = _clean_tags(v)
        if {"proxer", "proxer-image"} & set(tags) or any(t.startswith("img-") for t in tags):
            raise ValueError("proxer, proxer-image and img-* are set by Proxer")
        return tags

    @field_validator("web")
    @classmethod
    def _web(cls, v: str | None) -> str | None:
        return _match(WEB_RE, "web interface (like http://{address}:8123)", v) if v else None

    @model_validator(mode="after")
    def _finished(self) -> Image:
        if self.appliance:
            for key in ("timezone", "locale", "remove_packages", "files", "commands", "cloud_config"):
                if getattr(self, key):
                    raise ValueError(f"{key}: an appliance is taken as it is, nothing is set up in it")
            if self.vm_defaults.modules:
                raise ValueError("vm_defaults.modules: an appliance runs no modules")
            self.__dict__.update(packages=[], upgrade=False)
        return self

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


# --- job options -----------------------------------------------------------------------------------
# Per action, strict: "false" (a string) is not a boolean and unknown keys are refused, so a typo or a
# string from a form can never switch on a destructive flag (review A-04).
class _Opts(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReplaceValues(_Opts):
    """One replace change of the reviewed plan: why the VM is rebuilt and which disks go with it."""
    field: str = Field(max_length=40)
    current: str | None = Field(None, max_length=200)
    desired: str | None = Field(None, max_length=200)
    loses: list[Annotated[str, Field(max_length=200)]] = Field(default_factory=list, max_length=64)


class ReplaceConfirm(_Opts):
    """A replacement a person confirmed. ``changes``: the plan's replace changes for this VM as they were
    shown; without them the confirmation holds for the VM ID alone."""
    vmid: StrictInt
    changes: list[ReplaceValues] | None = Field(None, max_length=8)


class DestroyConfirm(_Opts):
    """A destroy a person confirmed: the machine that is no longer in the spec, and the disks the plan showed
    for it (``loses`` of its destroy change)."""
    vmid: StrictInt
    loses: list[Annotated[str, Field(max_length=200)]] = Field(default_factory=list, max_length=64)


class _Several(_Opts):
    machines: list[StrictStr] | None = Field(None, min_length=1, max_length=500, description=(
        "Several machines, instead of a target. Not in the steps of a job: there the host scope picks them."))

    @field_validator("machines")
    @classmethod
    def _machines(cls, v: list[str] | None) -> list[str] | None:
        return list(dict.fromkeys(_match(NAME_RE, "machine name", n) or "" for n in v)) if v is not None else None


class ApplyOpts(_Several):
    allow_destroy: StrictBool = False
    allow_replace: StrictBool = False
    destroy_vmids: list[StrictInt] | None = None  # the VM IDs from the reviewed plan
    # The disks the reviewed plan showed for those machines. One that has another disk by the time the run
    # gets to it is kept, and the run fails. A machine without an entry is destroyed by its VM ID alone.
    destroy_vms: list[DestroyConfirm] | None = Field(None, max_length=500)
    # With allow_replace: the replacements from the reviewed plan. The run stops before it changes
    # anything when the plan it makes at the start replaces another VM, or one of these for another
    # reason or with other disks. Without the list a replace needs a target machine.
    replace_vms: list[ReplaceConfirm] | None = Field(None, max_length=500)


PARTS = ("part", "only", "app")


class PartOpts(_Several):
    """Which of each machine's modules a run is about; without any of these all of them. At most one is given."""
    part: Literal["baseline", "own"] | None = Field(None, description=(
        "baseline: only what the baseline puts on the machine. own: everything else, with its apps."))
    only: list[StrictStr] | None = Field(None, min_length=1, max_length=100, description=(
        "Only these modules (ids), where a machine has them, with the values it has, and what they need."))
    app: StrictStr | None = Field(None, description="Only the modules of this app, by its id.")

    @field_validator("only")
    @classmethod
    def _only(cls, v: list[str] | None) -> list[str] | None:
        return list(dict.fromkeys(_match(MODULE_KEY_RE, "module", m) or "" for m in v)) if v is not None else None

    @field_validator("app")
    @classmethod
    def _app(cls, v: str | None) -> str | None:
        return _match(ID_RE, "app", v)

    @model_validator(mode="after")
    def _one(self) -> PartOpts:
        if sum(x is not None for x in (self.part, self.only, self.app)) > 1:
            raise ValueError("part, only and app: give one of them")
        return self


class DeployOpts(ApplyOpts, PartOpts):
    pass


class DestroyOpts(_Opts):
    all: StrictBool = False


class DriftOpts(_Opts):
    guests: StrictBool = True


class ConfigureOpts(PartOpts):
    pass


class RenameOpts(_Opts):
    old: StrictStr = Field(max_length=63)  # the name it had: its DNS record goes

    @field_validator("old")
    @classmethod
    def _old(cls, v: str) -> str:
        return _match(NAME_RE, "machine name", v) or ""


class ServiceUserOpts(_Several):
    pass


class PowerOpts(_Several):
    action: Literal["start", "stop", "shutdown", "reboot", "reset"] = "start"


class UpdatesOpts(_Several):
    vulns: StrictBool = True  # also scan for known vulnerabilities (OSV.dev)


APT_PKG_RE = re.compile(r"^[a-z0-9][a-z0-9+.:-]{0,127}\Z")


class UpgradeOpts(_Several):
    all: StrictBool = False
    apt: StrictBool = True
    packages: list[StrictStr] | None = None  # only these apt packages (apt-get install --only-upgrade)
    docker: StrictBool = True
    stacks: list[StrictStr] | None = None  # None = every compose stack
    prune: StrictBool = True
    reboot: StrictBool = False  # when the machine asks for it
    force_reboot: StrictBool = Field(False, description=(
        "Reboot also when the machine does not ask for it. Only for one machine, named as the target."))
    # Staged update: this machine first, then its health check, and only then the other machines one by
    # one. The first machine that fails its update or its health check stops the run.
    pilot: StrictStr | None = None
    health_timeout: StrictInt = Field(default=120, ge=10, le=1800)  # seconds, per machine

    @field_validator("pilot")
    @classmethod
    def _pilot(cls, v: str | None) -> str | None:
        if v is not None and not NAME_RE.match(v):
            raise ValueError(f"not a machine name: {v!r}")
        return v

    @model_validator(mode="after")
    def _staged(self) -> UpgradeOpts:
        if "health_timeout" in self.model_fields_set and not self.pilot:
            raise ValueError("health_timeout: only with pilot (the health check belongs to a staged update)")
        if self.all and self.machines:
            raise ValueError("all and machines: give one of them")
        if self.force_reboot:
            if self.all or self.machines or self.pilot:
                raise ValueError("force_reboot: only for one machine, named as the target (not with all, machines or "
                                 "pilot); reboot restarts those that ask for it")
            if "reboot" in self.model_fields_set and not self.reboot:
                raise ValueError("force_reboot and reboot: false contradict each other")
        return self

    @field_validator("packages")
    @classmethod
    def _pkgs(cls, v: list[str] | None) -> list[str] | None:
        for p in v or []:
            if not APT_PKG_RE.match(p):
                raise ValueError(f"not a package name: {p!r}")
        return v


class NoOpts(_Opts):
    pass


class DnsApplyOpts(_Opts):
    delete: StrictBool = True  # also remove records Proxer created earlier that are no longer wanted


class ProxyApplyOpts(_Opts):
    # also remove proxy hosts Proxer owns that are no longer wanted, and superseded certificate uploads
    delete: StrictBool = True


class NasApplyOpts(_Opts):
    delete: StrictBool = True  # also remove shares Proxer owns that are no longer wanted (their files stay)


class PbsApplyOpts(_Opts):
    """The rules of the backup server, in the job that sets them. One given here wins over the connection's own."""
    # how many backups of each machine stay: last, daily, weekly, monthly, yearly
    keep: dict[Literal["last", "daily", "weekly", "monthly", "yearly"], StrictInt] | None = None
    # calendar events of Proxmox, "04:30" or "sat 05:30"
    prune_schedule: StrictStr | None = None
    gc_schedule: StrictStr | None = None
    verify_schedule: StrictStr | None = None
    verify_days: StrictInt | None = None
    verify_new: StrictBool | None = None

    @model_validator(mode="after")
    def _rules(self) -> PbsApplyOpts:
        from .integrations.pbs import PbsConfig  # it imports this module

        if empty := sorted(k for k in self.model_fields_set if getattr(self, k) is None):
            raise ValueError(f"{', '.join(empty)}: null is no rule, leave it out to use the connection's")
        try:
            PbsConfig.model_validate(self.model_dump(exclude_none=True))
        except ValidationError as e:
            raise ValueError("; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())) from None
        return self


class VmBackupOpts(_Opts):
    # the storage in Proxmox VE the backup goes to; left out = the one of the backup connection
    storage: StrictStr | None = None
    mode: Literal["snapshot", "suspend", "stop"] = "snapshot"

    @field_validator("storage")
    @classmethod
    def _storage(cls, v: str | None) -> str | None:
        return _match(STORAGE_RE, "storage name", v) if v else None


SPACE_LIMIT = 85  # percent


class SpaceCheckOpts(_Opts):
    # a disk or storage that is this full (percent) fails the check
    max_used: StrictInt = Field(SPACE_LIMIT, ge=1, le=99)
    # also look at the storages of Proxmox, not only at the machines
    storages: StrictBool = True


# --- free steps (engine/freesteps.py) ---
STEP_ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
HEADER_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,100}\Z")
# Behind the host anything goes; the host itself is written out, so that no param decides where a secret is sent.
STEP_URL_RE = re.compile(r"^https?://[^\s/?#@$\\]+([/?#][^\s]*)?\Z")
SECRET_URL_RE = re.compile(r"^\$\{secret:[^}\s]+\}([/?#][^\s]*)?\Z")
StatusCode = StrictInt | Literal["1xx", "2xx", "3xx", "4xx", "5xx"]


def _references(what: str, *texts: str) -> None:
    """The ${secret:...} references of a step have to be well-formed. Raises ValueError."""
    from .engine.modules import check_secret_refs

    if errors := [e for t in texts for e in check_secret_refs(t)]:
        raise ValueError(f"{what}: {'; '.join(errors)}")


def _statuses(v: list[Any] | None) -> list[Any] | None:
    if any(isinstance(c, int) and not 100 <= c <= 599 for c in v or []):
        raise ValueError("a status code is 100 to 599")
    return v


class CommandOpts(_Opts):
    """Commands on every machine of the step, run by bash as root. The first one that fails ends them."""
    # the params of the job are environment variables in it: "$name"
    run: StrictStr = Field(min_length=1, max_length=20_000)
    # more variables; values may hold ${secret:name} and ${param}
    env: dict[str, StrictStr] = Field(default_factory=dict, max_length=50)
    timeout: StrictInt = Field(300, ge=1, le=7200)  # seconds per machine

    @field_validator("run")
    @classmethod
    def _run(cls, v: str) -> str:
        if not v.strip() or "\x00" in v:
            raise ValueError("the commands are missing")
        if "${secret:" in v:
            raise ValueError("a secret comes in as a variable: put ${secret:...} into env and use \"$NAME\" here")
        return v

    @field_validator("env")
    @classmethod
    def _env(cls, v: dict[str, str]) -> dict[str, str]:
        for k, text in v.items():
            if not STEP_ENV_RE.match(k):
                raise ValueError(f"'{k}': letters, digits and _, not starting with a digit")
            if len(text) > 4000 or "\x00" in text:
                raise ValueError(f"{k}: at most 4000 characters")
            _references(k, text)
        return v


class HttpOpts(_Opts):
    """One request, sent by Proxer. ${param} works behind the host, ${secret:name} in url, headers and body."""
    url: StrictStr = Field(max_length=2000)
    method: Literal["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    headers: dict[str, StrictStr] = Field(default_factory=dict, max_length=30)
    body: StrictStr | None = Field(None, max_length=50_000)
    expect: list[StatusCode] | None = Field(None, max_length=20)  # which answers are good; left out = 2xx
    contains: StrictStr | None = Field(None, min_length=1, max_length=500)  # text the answer has to hold
    verify: StrictBool = True  # check the certificate
    timeout: StrictInt = Field(30, ge=1, le=300)

    _codes = field_validator("expect")(_statuses)

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        if not STEP_URL_RE.match(v) and not SECRET_URL_RE.match(v):
            raise ValueError("a URL like https://example.com/path, without a login and with the host written out, or "
                             "one from the secret store: ${secret:name}, or ${secret:name}/path")
        _references("url", v)
        return v

    @field_validator("headers")
    @classmethod
    def _headers(cls, v: dict[str, str]) -> dict[str, str]:
        for k, text in v.items():
            if not HEADER_RE.match(k) or k.lower() in ("host", "content-length", "transfer-encoding", "connection"):
                raise ValueError(f"'{k}' is not a header that can be set")
            if len(text) > 4000 or re.search(r"[\r\n\x00]", text):
                raise ValueError(f"{k}: one line, at most 4000 characters")
            _references(k, text)
        return v

    @field_validator("body")
    @classmethod
    def _body(cls, v: str | None) -> str | None:
        _references("body", v or "")
        return v


class WaitOpts(_Opts):
    """Wait until something answers: a URL, or a TCP port. Asked by Proxer."""
    url: StrictStr | None = Field(None, max_length=2000)
    host: StrictStr | None = Field(None, max_length=253)  # a machine by name, a host name or an address
    port: StrictInt | None = Field(None, ge=1, le=65535)
    expect: list[StatusCode] | None = Field(None, max_length=20)  # for a URL; left out = 2xx and 3xx
    verify: StrictBool = True
    timeout: StrictInt = Field(300, ge=1, le=7200)  # give up after that many seconds
    interval: StrictInt = Field(5, ge=1, le=300)

    _codes = field_validator("expect")(_statuses)

    @model_validator(mode="after")
    def _one(self) -> WaitOpts:
        if bool(self.url) == bool(self.host):
            raise ValueError("either a url, or a host and a port")
        if self.host and not self.port:
            raise ValueError("port: which one of this host")
        if self.url and self.port:
            raise ValueError("port: it is part of the url")
        if self.url and ("${secret:" in self.url or not STEP_URL_RE.match(self.url)):
            raise ValueError("url: like https://example.com/path, without a login or a secret, the host written out")
        if self.host and not re.match(r"^(\$\{[a-z_][a-z0-9_]*\}|[A-Za-z0-9._:-])+\Z", self.host):
            raise ValueError("host: a machine, a host name or an address")
        return self


class CertificateOpts(_Opts):
    force: StrictBool = False  # renew although the certificate is not due yet


class ModuleRemoveOpts(_Opts):
    module: str  # the module on the target machine: its id, or <id>@<instance> for one of several copies

    @field_validator("module")
    @classmethod
    def _module(cls, v: str) -> str:
        return ModuleSelection(id=v).key


class AppInstallOpts(_Opts):
    # An update of an app that runs backs up its machines first. False: go without, e.g. on a physical host.
    backup: StrictBool = True
    # False: what the app's answers have switched off stays on the machine (and in its `switched_off`).
    delete: StrictBool = True


BACKUP_ID = r"^[A-Za-z0-9._-]+:[^\s,]+$"  # a volume ID like pbs:backup/vm/100/2026-01-31T03:00:00Z


class VmRestoreOpts(_Opts):
    # the backup to restore (its volume ID); required, so that nobody gets another one than the one looked at
    backup: StrictStr = Field(max_length=300, pattern=BACKUP_ID)
    # back up the current state before it is overwritten
    save: StrictBool = True
    # the storage of the disks; left out = where they were
    storage: StrictStr | None = None
    # required: the machine as it is now is overwritten
    allow_overwrite: StrictBool

    @field_validator("allow_overwrite")
    @classmethod
    def _asked(cls, v: bool) -> bool:
        if not v:
            raise ValueError("a restore overwrites the machine: it needs allow_overwrite: true")
        return v

    @field_validator("storage")
    @classmethod
    def _storage(cls, v: str | None) -> str | None:
        return _match(STORAGE_RE, "storage name", v) if v else None


class RestoreTestOpts(_Opts):
    # the backup to restore (its volume ID); left out = the newest one
    backup: StrictStr | None = Field(None, max_length=300, pattern=BACKUP_ID)
    # the storage of the copy; left out = the default storage
    storage: StrictStr | None = None
    # memory of the copy; left out = as much as the machine has
    memory_mb: StrictInt | None = Field(None, ge=128, le=1 << 20)
    # how long the copy gets until somebody can log in to it
    boot_min: StrictInt = Field(10, ge=1, le=120)
    # keep the copy this long after the test for a look at it; never in a job definition
    hold_min: StrictInt = Field(0, ge=0, le=60)
    # test only this many machines of the scope, those that have waited longest first; without a target
    count: StrictInt | None = Field(None, ge=1, le=50)

    @field_validator("storage")
    @classmethod
    def _storage(cls, v: str | None) -> str | None:
        return _match(STORAGE_RE, "storage name", v) if v else None


OPTION_MODELS: dict[str, type[_Opts]] = {"restore-test": RestoreTestOpts,
                                         "vm-restore": VmRestoreOpts,
                                         "dns-apply": DnsApplyOpts, "proxy-apply": ProxyApplyOpts,
                                         "nas-apply": NasApplyOpts, "pbs-apply": PbsApplyOpts,
                                         "vm-backup": VmBackupOpts, "space-check": SpaceCheckOpts,
                                         "command": CommandOpts, "http": HttpOpts, "wait": WaitOpts,
                                         "certificate": CertificateOpts,
                                         "apply": ApplyOpts, "deploy": DeployOpts, "destroy": DestroyOpts,
                                         "drift": DriftOpts, "power": PowerOpts, "upgrade": UpgradeOpts,
                                         "updates": UpdatesOpts, "configure": ConfigureOpts, "check": ConfigureOpts,
                                         "vm-rename": RenameOpts, "service-user": ServiceUserOpts,
                                         "module-remove": ModuleRemoveOpts, "app-install": AppInstallOpts}


def check_options(action: str, options: dict[str, Any] | None) -> dict[str, Any]:
    """The options of an action, validated strictly; only the keys that were given come back.
    Raises ValueError with a readable message."""
    model: type[BaseModel] = OPTION_MODELS.get(action, NoOpts)
    # those modules import this one
    if action == "nas-share":
        from .integrations.nas import NasShareOpts as model
    elif action == "dns-record":
        from .integrations.dns import DnsRecordOpts as model
    elif action == "dns-machines":
        from .integrations.dns import DnsMachinesOpts as model
    elif action == "proxy-host":
        from .integrations.proxy import ProxyHostSpec as model
    try:
        return model.model_validate(options or {}).model_dump(exclude_unset=True)
    except ValidationError as e:
        msgs = [f"{'.'.join(map(str, err['loc'])) or 'options'}: {err['msg']}" for err in e.errors()]
        raise ValueError(f"options for {action}: " + "; ".join(msgs)) from None


# --- job definitions (pipelines) -----------------------------------------------------------------
JobDefAction = Literal["configure", "check", "apply", "deploy", "plan", "drift", "updates", "upgrade",
                       "image-build", "power", "backup", "dns-check", "dns-apply", "dns-record", "dns-machines",
                       "proxy-check", "proxy-apply", "proxy-host", "nas-check", "nas-apply", "nas-share", "pbs-check",
                       "pbs-apply", "vm-backup", "restore-test", "certificate", "service-check",
                       "space-check", "command", "http", "wait"]
# Actions whose `target` names a connection (integrations/<id>.yaml); empty = every enabled connection
# with that capability (DNS for dns-*, proxy for proxy-*, nas for nas-*, backup for pbs-*).
INTEGRATION_ACTIONS = ("dns-check", "dns-apply", "dns-record", "dns-machines", "proxy-check", "proxy-apply",
                       "proxy-host", "nas-check", "nas-apply", "nas-share", "pbs-check", "pbs-apply")
# Steps whose options are the desired state itself, read without a run: no ${param} in them.
DECLARING = ("dns-record", "dns-machines", "proxy-host", "nas-share", "pbs-apply")
# Steps for what no other action does. They fill in their params and secrets themselves (engine/freesteps.py).
FREE = ("command", "http", "wait")
# Names in the secret store (proxer/vault.py)
VAULT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}\Z")
PARAM_RE = re.compile(r"^[a-z_][a-z0-9_]{0,39}\Z")
MENTION_RE = re.compile(r"^(@here|@everyone|<@!?\d{5,25}>|<@&\d{5,25}>)\Z")


class HostScope(BaseModel):
    """Which machines a step runs on: everything, or names and tags, minus ``exclude``."""
    all: bool = False
    names: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)

    @field_validator("names", "exclude")
    @classmethod
    def _names(cls, v: list[str]) -> list[str]:
        out = []
        for n in (x.strip() for x in v):
            if n and not NAME_RE.match(n):
                raise ValueError(f"not a VM name: {n!r}")
            if n and n not in out:
                out.append(n)
        return out

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        return _clean_tags(v)

    @property
    def empty(self) -> bool:
        return not (self.all or self.names or self.tags)


class PipelineStep(BaseModel):
    """One step of a stage: an engine action on a set of hosts.

    ``modules`` (configure/check/deploy): null runs each VM's own modules incl. the baseline; a list
    runs exactly these modules with these inputs on every host (like a playbook against the inventory).
    ``target``: the image id for image-build (empty = every image), the connection id for dns-check,
    dns-apply, proxy-check, proxy-apply, nas-check, nas-apply, pbs-check and pbs-apply (empty = every enabled DNS,
    proxy, NAS or backup connection) and for dns-record, dns-machines, proxy-host and nas-share (required), the
    certificate id for certificate (empty = every enabled certificate that is due).
    """
    name: str = Field(min_length=1, max_length=80)
    action: JobDefAction
    hosts: HostScope = Field(default_factory=lambda: HostScope(all=True))
    modules: list[ModuleSelection] | None = None
    target: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)
    continue_on_error: bool = False

    @field_validator("target")
    @classmethod
    def _target(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if v and not ID_RE.match(v):
            raise ValueError("an image, connection or certificate id: lowercase letters, digits, dots and dashes")
        return v or None

    @model_validator(mode="after")
    def _options(self) -> PipelineStep:
        if self.action in DECLARING:
            # nginx has variables of its own: ${host} in a proxy host's extra configuration is one of those
            if "${" in repr({k: v for k, v in self.options.items() if k != "advanced_config"}):
                raise ValueError(f"options: {self.action} describes what is wanted, so its values cannot come from a "
                                 "param")
            if not self.target and (self.action != "pbs-apply" or self.options):
                raise ValueError(f"target: {self.action} needs the connection it is about")
        # Values with a ${param} are checked again at run time, once the param is filled in.
        fixed = {k: v for k, v in self.options.items()
                 if self.action in (*DECLARING, *FREE) or not (isinstance(v, str) and "${" in v)}
        if self.action == "upgrade" and "pilot" in self.options and "pilot" not in fixed:
            fixed["pilot"] = "param"  # the pilot comes from a ${param}: the other staged options still count
        check_options(self.action, fixed)
        if "allow_destroy" in self.options or "destroy_vmids" in self.options or "destroy_vms" in self.options:
            raise ValueError("options: a job never destroys VMs (allow_destroy, destroy_vmids); destroy from "
                             "the Rollout page or with an ad-hoc run")
        if "allow_replace" in self.options:
            raise ValueError("options: a job never replaces VMs (allow_replace): a replace deletes the VM and its "
                             "disk; remove the option and confirm the replacement on the Rollout page")
        if self.action == "restore-test" and {"hold_min", "backup"} & set(self.options):
            raise ValueError("options: hold_min and backup are for a restore test started by hand")
        if self.modules is not None and {"part", "only", "app"} & set(self.options):
            raise ValueError("options: part, only and app pick from each machine's own modules; this step has a list")
        if "force_reboot" in self.options:
            raise ValueError("options: a job reboots a machine only when it asks for it (reboot); force_reboot is for "
                             "a run of its own. The action power reboots in any case")
        if self.action in ("power", "updates", "upgrade", "configure", "check", "deploy", "apply") \
                and "machines" in self.options:
            raise ValueError("options.machines: the host scope picks the machines of a step")
        if self.action == "upgrade" and "all" in self.options:
            raise ValueError("options.all: the host scope picks the machines of a step")
        if self.target and self.action not in ("image-build", "certificate", *INTEGRATION_ACTIONS):
            raise ValueError("target is only for image-build (the image id), the dns-*, proxy-*, nas-* and "
                             "pbs-* actions (the connection id) and certificate (the certificate id)")
        return self


class Stage(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    steps: list[PipelineStep] = Field(min_length=1)


class Triggers(BaseModel):
    schedules: list[str] = Field(default_factory=list)  # cron expressions
    api: bool = False  # POST /api/hooks/jobs/<id> with the job's trigger token


# Up to 0.23 a Discord webhook could be named outside of the channels. A file may still have these fields: it loads,
# they are not read, and the log says so at every start (Store.warn_old_discord). The API refuses a value in them.
GONE_JOB_FIELDS = {
    "notify.discord": "add a Discord channel on the page Notifications and name it in the job's notify.channels"}
GONE_SETTINGS = {
    "alerts.discord_webhook_secret": "add a Discord channel with the event vulns on the page Notifications",
    "alerts.mention": "set the mention of the Discord channel on the page Notifications"}


def gone_fields(raw: Any, gone: dict[str, str]) -> list[str]:
    """One sentence per field of ``gone`` that still has a value in ``raw``. The value is never part of it."""
    out = []
    for path, instead in gone.items():
        value = raw
        for key in path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if value:
            out.append(f"{path} is no longer used: {instead}")
    return out


MAX_CHANNELS = 20


class ChannelNotify(BaseModel):
    """The end of a run on one of the global channels (Settings.notifications), whatever its type."""
    channel: str = Field(min_length=1, max_length=40)  # its name
    on: list[Literal["failure", "success", "always"]] = Field(default_factory=lambda: ["failure"])


class Notify(BaseModel):
    channels: list[ChannelNotify] = Field(default_factory=list, max_length=MAX_CHANNELS)

    @field_validator("channels")
    @classmethod
    def _channels(cls, v: list[ChannelNotify]) -> list[ChannelNotify]:
        if len({c.channel for c in v}) != len(v):
            raise ValueError("a channel can be in the list only once")
        return v


class JobParam(BaseModel):
    """A variable a run may set (API, hook, UI). Used as ``${name}`` in module inputs and step options."""
    description: str = ""
    default: str | int | bool | None = None


class JobDef(BaseModel):
    """A job definition (jobs/<id>.yaml): stages of steps, run in order, one step after the other."""
    id: str
    name: str = ""
    description: str = ""
    enabled: bool = True
    stages: list[Stage] = Field(min_length=1)
    triggers: Triggers = Field(default_factory=Triggers)
    notify: Notify = Field(default_factory=Notify)
    params: dict[str, JobParam] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError("lowercase letters, digits, dots and dashes")
        return v

    @field_validator("params")
    @classmethod
    def _params(cls, v: dict[str, JobParam]) -> dict[str, JobParam]:
        for k in v:
            if not PARAM_RE.match(k):
                raise ValueError(f"param '{k}': lowercase letters, digits and _")
        return v


# --- certificates ------------------------------------------------------------------------------
# One DNS name of a certificate: lowercase labels, optionally a leading "*." (a wildcard needs DNS-01 anyway).
DOMAIN_RE = re.compile(r"^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?\Z")
EMAIL_RE = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+\Z")
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}\Z")


class Certificate(BaseModel):
    """A Let's Encrypt certificate (certificates/<id>.yaml): Certbot issues and renews it over DNS-01
    through one of Proxer's DNS connections; certificate, private key and chain are kept together in
    one entry of the secret store (kind ``certificate``, fields ``private_key`` and ``chain``)."""
    model_config = ConfigDict(extra="forbid")
    id: str
    description: str = ""
    domains: list[str] = Field(min_length=1, max_length=100)  # the first one is the common name
    email: str | None = None  # ACME account contact; empty = settings.acme_email (may be empty too)
    dns: str  # id of a DNS connection (integrations/<id>.yaml) whose provider can set TXT records
    secret: str = ""  # vault entry that receives the result; empty = certs/<id>
    secret_env: str = "default"  # environment a new entry is created in (jobs must be allowed there)
    key_type: Literal["ecdsa", "rsa"] = "ecdsa"  # ecdsa: P-256; rsa: 2048 bit
    staging: bool = False  # Let's Encrypt's staging environment: untrusted certificates, generous limits
    profile: str | None = None  # ACME profile to prefer (classic, tlsserver, shortlived); empty = the CA's default
    # Another ACME CA (step-ca, ZeroSSL, Buypass, a test server): its directory URL. Empty = Let's Encrypt.
    server: str | None = None
    server_ca: str | None = None  # PEM of the CA that signed the ACME server's own TLS certificate (private CAs)
    renew_days_before: int = Field(30, ge=1, le=365)  # at most half the certificate's lifetime is used
    propagation_seconds: int = Field(10, ge=0, le=3600)  # wait at least this long after the TXT record is set
    # true: then ask the zone's name servers until all have the record. false: only wait (zones whose
    # name servers answer differently from where Proxer runs, e.g. split-horizon DNS).
    propagation_check: bool = True
    enabled: bool = True  # false: the daily renewal skips it ("issue now" still works)
    deploy: str | None = None  # job definition to start after a certificate was issued or renewed

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v) or v in RESERVED_NAMES:
            raise ValueError("lowercase letters, digits, dots and dashes (not 'new' or 'edit')")
        return v

    @field_validator("domains")
    @classmethod
    def _domains(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for d in (x.strip().lower().rstrip(".") for x in v):
            if not d:
                continue
            if not DOMAIN_RE.match(d) or len(d) > 253:
                raise ValueError(f"not a DNS name: {d!r} (e.g. example.org or *.example.org)")
            if d not in out:
                out.append(d)
        if not out:
            raise ValueError("at least one domain")
        return out

    @field_validator("email")
    @classmethod
    def _email(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if v and not EMAIL_RE.match(v):
            raise ValueError("not an e-mail address")
        return v or None

    @field_validator("dns")
    @classmethod
    def _dns(cls, v: str) -> str:
        return _match(ID_RE, "DNS connection id", v) or v

    @field_validator("secret")
    @classmethod
    def _secret(cls, v: str) -> str:
        v = v.strip()
        if v and (not VAULT_NAME_RE.match(v) or v.startswith("inputs/") or ".." in v or "//" in v
                  or v.endswith("/")):
            raise ValueError("a secret name: lowercase letters, digits and . _ / - (not under inputs/)")
        return v

    @field_validator("secret_env")
    @classmethod
    def _env(cls, v: str) -> str:
        v = v.strip() or "default"
        if not re.match(r"^[a-z0-9][a-z0-9-]{0,31}\Z", v) or v == "modules":
            raise ValueError("a secret environment id (not 'modules')")
        return v

    @field_validator("profile")
    @classmethod
    def _profile(cls, v: str | None) -> str | None:
        return _match(PROFILE_RE, "ACME profile name", v) if v and v.strip() else None

    @field_validator("deploy")
    @classmethod
    def _deploy(cls, v: str | None) -> str | None:
        return _match(ID_RE, "job id", v) if v and v.strip() else None

    @field_validator("server")
    @classmethod
    def _server(cls, v: str | None) -> str | None:
        from urllib.parse import urlsplit

        v = (v or "").strip()
        if not v:
            return None
        try:
            u = urlsplit(v)
            _ = u.port
        except ValueError as e:
            raise ValueError("not a valid URL") from e
        if u.scheme != "https" or not u.hostname or len(v) > 500 or any(c.isspace() or ord(c) < 32 for c in v):
            raise ValueError("the https:// URL of an ACME directory, e.g. https://ca.lab.example/acme/acme/directory")
        if u.username or u.password or u.fragment:
            raise ValueError("no credentials or fragment in the URL")
        return v

    @field_validator("server_ca")
    @classmethod
    def _server_ca(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if not v:
            return None
        if "-----BEGIN CERTIFICATE-----" not in v or "PRIVATE KEY" in v or len(v) > 65536:
            raise ValueError("a PEM certificate (-----BEGIN CERTIFICATE-----), never a private key")
        return v + "\n"

    @model_validator(mode="after")
    def _one_ca(self) -> Certificate:
        if self.server and self.staging:
            raise ValueError("staging is Let's Encrypt's test environment: switch it off when `server` names "
                             "another ACME server")
        if self.server_ca and not self.server:
            raise ValueError("server_ca is only for a certificate with its own `server`")
        return self

    @property
    def secret_name(self) -> str:
        return self.secret or f"certs/{self.id}"


# --- integrations (connections to external applications) -----------------------------------------
class IntegrationCredentials(BaseModel):
    """Where the credentials of a connection are: an entry of the secret store, never the value."""
    secret: str | None = None  # name of the secret-store entry (API token, API key or password)
    username: str | None = Field(None, max_length=128)  # for products that log in with a user name

    @field_validator("secret")
    @classmethod
    def _secret(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        return (_match(VAULT_NAME_RE, "secret name", v) or v) if v else None

    @field_validator("username")
    @classmethod
    def _username(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if any(c.isspace() or ord(c) < 32 for c in v):
            raise ValueError("a user name without spaces")
        return v or None


class IntegrationTLS(BaseModel):
    verify: bool = True  # false: accept any certificate (self-signed consoles); prefer `ca`
    ca: str | None = None  # PEM certificate(s) the endpoint's certificate must chain to

    @field_validator("ca")
    @classmethod
    def _ca(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if not v:
            return None
        if "-----BEGIN CERTIFICATE-----" not in v or "PRIVATE KEY" in v or len(v) > 65536:
            raise ValueError("a PEM certificate (-----BEGIN CERTIFICATE-----), never a private key")
        return v + "\n"


class Integration(BaseModel):
    """A connection to one external application Proxer talks to over its API (integrations/<id>.yaml).
    ``type`` names the provider (GET /api/integrations/types); ``config`` is provider-specific and is
    checked by the provider's own model when the connection is saved."""
    id: str
    name: str = Field("", max_length=80)
    type: str
    endpoint: str
    credentials: IntegrationCredentials = Field(default_factory=IntegrationCredentials)
    tls: IntegrationTLS = Field(default_factory=IntegrationTLS)
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError("lowercase letters, digits, dots and dashes")
        if v in RESERVED_NAMES or v in ("types", "test"):
            raise ValueError(f"'{v}' is reserved, pick another id")
        return v

    @field_validator("type")
    @classmethod
    def _type(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError("a provider id (see /api/integrations/types)")
        return v

    @field_validator("endpoint")
    @classmethod
    def _endpoint(cls, v: str) -> str:
        from urllib.parse import urlsplit

        v = v.strip().rstrip("/")
        try:
            u = urlsplit(v)
            _ = u.port
        except ValueError as e:
            raise ValueError("not a valid URL") from e
        if u.scheme.lower() == "tcp":  # only the provider "web" takes one (integrations/web.py)
            if not u.hostname or not u.port or u.path or u.query or u.fragment or u.username is not None or \
                    any(c.isspace() for c in v):
                raise ValueError("a TCP port is written tcp://nas.lab.example:2049")
            return v
        if u.scheme.lower() not in ("http", "https") or not u.hostname or any(c.isspace() for c in v):
            raise ValueError("must be an http:// or https:// URL like https://dns.lab.example:8443")
        if u.username or u.password:
            raise ValueError("no credentials in the URL: they belong into the secret store")
        if u.query or u.fragment:
            raise ValueError("no query string or fragment")
        return v

    @field_validator("endpoint", mode="wrap")
    @classmethod
    def _page(cls, v: Any, check: ValidatorFunctionWrapHandler, info: ValidationInfo) -> str:
        """A watched web address is a page and not the base of an API: /health/ is not /health."""
        out = check(v)
        path = out.partition("://")[2].partition("/")[2]
        return v.strip() if info.data.get("type") == "web" and path and out.lower().startswith("http") else out


# A private git repository over SSH: ssh://[user@]host[:port]/path or the scp form user@host:path. Strict on
# purpose: the value ends up as an argument of git and ssh, so nothing that could be read as an option
# (leading "-"), no whitespace, and no other transport (ext::, file://, https://, a local path).
_GIT_HOST = r"(?:[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?|\[[0-9A-Fa-f:]{2,45}\])"
_GIT_USER = r"[A-Za-z0-9_][A-Za-z0-9._-]{0,63}"
_GIT_PATH = r"[A-Za-z0-9._~][A-Za-z0-9._~/-]{0,254}"
GIT_SSH_URL_RE = re.compile(rf"^ssh://(?:(?P<user>{_GIT_USER})@)?(?P<host>{_GIT_HOST})(?::(?P<port>[0-9]{{1,5}}))?"
                            rf"/(?P<path>{_GIT_PATH})\Z")
GIT_SCP_URL_RE = re.compile(rf"^(?P<user>{_GIT_USER})@(?P<host>{_GIT_HOST}):(?P<path>/?{_GIT_PATH})\Z")
GIT_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}\Z")


def git_remote_host(url: str) -> str | None:
    """The host of a remote address as OpenSSH writes it into known_hosts (``[host]:port`` for another
    port than 22); None when the address is not one Proxer accepts."""
    m = GIT_SSH_URL_RE.match(url) or GIT_SCP_URL_RE.match(url)
    if not m:
        return None
    host = m["host"].strip("[]").lower()
    port = m.groupdict().get("port")
    return f"[{host}]:{int(port)}" if port and int(port) != 22 else host


def git_url(v: str | None) -> str | None:
    v = (v or "").strip()
    if not v:
        return None
    m = GIT_SSH_URL_RE.match(v) or GIT_SCP_URL_RE.match(v)
    if not m or ".." in m["path"] or "//" in m["path"]:
        raise ValueError("must be an SSH address like git@github.com:owner/repo.git or "
                         "ssh://git@git.example:2222/owner/repo.git (HTTPS and local paths are not supported)")
    port = m.groupdict().get("port")
    if port and not 0 < int(port) < 65536:
        raise ValueError("the port must be between 1 and 65535")
    return v


def git_branch(v: str) -> str:
    v = (v or "").strip() or "main"
    if not GIT_BRANCH_RE.match(v) or ".." in v or "//" in v or v.endswith(("/", ".", ".lock")) or "/." in v:
        raise ValueError("not a valid branch name")
    return v


class GitRemote(BaseModel):
    """proxer.yaml ``git_remote``: a private git repository that mirrors the workspace. Proxer pushes
    every commit there over SSH with its own key (see gitsync.py); it never pulls and never forces."""
    model_config = ConfigDict(extra="forbid")

    url: str | None = None  # git@host:owner/repo.git or ssh://git@host:2222/owner/repo.git; unset = off
    branch: str = "main"  # the branch on the remote that receives the workspace's history

    @field_validator("url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        return git_url(v)

    @field_validator("branch")
    @classmethod
    def _branch(cls, v: str) -> str:
        return git_branch(v)


class Alerts(BaseModel):
    """From which severity on new vulnerabilities are told to the channels with the event ``vulns``
    (proxer.yaml ``alerts``)."""
    min_severity: Literal["critical", "high", "medium", "low"] = "high"


class EventInfo(NamedTuple):
    label: str
    hint: str
    default: bool = True  # part of a new channel: problems are, news is not


# What a notification channel can subscribe to. A new event is one entry here plus one call of
# Notifier.emit (or a line in notifications.run_events); the UI reads this list from the API.
NOTIFY_EVENTS: dict[str, EventInfo] = {
    "run_failed": EventInfo("Any run failed", "Started by hand, by a schedule, by the API or as a job. A drift or "
                            "update check that keeps failing on its schedule is reported once."),
    "image_failed": EventInfo("Image build failed", "Also inside a job that allows the step to fail"),
    "certificate_failed": EventInfo("Certificate renewal failed", "Also the first issue"),
    "backup_failed": EventInfo("Backup failed", "Backups of machines and Proxer's own nightly backup"),
    "restore_failed": EventInfo("Restore test failed", "Also one that could not be carried out"),
    "schedule_missed": EventInfo("Schedule missed", "A scheduled job that waited too long for another run, or could "
                                 "not start"),
    "git_failed": EventInfo("Git mirror failed", "The first push that fails, until one works again"),
    "onepassword_failed": EventInfo("1Password not in step", "The first time the secrets cannot be fetched from or "
                                    "written to 1Password, until it works again"),
    "documentation_failed": EventInfo("Documentation not written", "The first time the folder on a machine cannot be "
                                      "written, until it works again"),
    "deletion_waiting": EventInfo("Deletion waits for approval", "An API token wants to delete something and may not "
                                  "do it alone"),
    "login_locked": EventInfo("Login locked", "Too many failed logins from one address"),
    "service": EventInfo("Service does not answer", "A service check of a module fails or its machine is not "
                         "reachable, and when it answers again"),
    "connection": EventInfo("External service: outage, conflict or alert", "A connection (DNS server, proxy, NAS, "
                            "backup server) does not answer twice in a row, and when it answers again; a new conflict "
                            "on it; a new alert of the NAS; an app of deployz that does not run, and when it "
                            "runs again. Each is told once"),
    "space_low": EventInfo("Disk almost full", "A space check found a machine or a storage of Proxmox over the limit "
                           "of its job. Told once, until there is space again"),
    "drift": EventInfo("New drift", "Only what the last drift check did not have"),
    "vulns": EventInfo("New vulnerabilities", "What the last update check did not have, from the severity set on this "
                       "page"),
    "summary": EventInfo("Daily summary", "Once a day, at the time set on this page: what is urgent, what comes up "
                         "soon and what is news", False),
    "message": EventInfo("Message of an assistant", "What an AI agent or a script sends through Proxer, such as its "
                         "own look at the updates", False),
    "proxer_release": EventInfo("New release of Proxer", "Once per version. Nothing is installed by itself"),
    "updates": EventInfo("New updates", "Packages and container images the last update check did not have", False),
    "machine_changed": EventInfo("Machine created, replaced or deleted", "On Proxmox, by a run", False),
    "certificate_issued": EventInfo("Certificate issued or renewed", "Successful issues and renewals", False),
    "run_succeeded": EventInfo("Run succeeded", "Every job, and runs by hand that change something", False),
}
NotifyEvent = Literal[tuple(NOTIFY_EVENTS)]  # type: ignore[valid-type]
NTFY_TOPIC_RE = re.compile(r"^[-_A-Za-z0-9]{1,64}\Z")
MAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\Z")
MAIL_HOST_RE = re.compile(r"^[A-Za-z0-9._-]{1,253}\Z|^[0-9A-Fa-f:.]{2,45}\Z")


def _entry_name(v: str | None) -> str | None:
    v = (v or "").strip()
    return (_match(VAULT_NAME_RE, "secret name", v) or v) if v else None


class ChannelBase(BaseModel):
    """What every notification channel has. A credential is always the NAME of a secret-store entry."""
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9]([A-Za-z0-9 ._-]*[A-Za-z0-9])?$")
    events: list[NotifyEvent] = Field(default_factory=lambda: [k for k, e in NOTIFY_EVENTS.items() if e.default])

    @field_validator("events")
    @classmethod
    def _events(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(v))


class DiscordChannel(ChannelBase):
    type: Literal["discord"]
    secret: str  # secret-store entry (kind url) with the webhook URL
    mention: str | None = None  # @here, @everyone, <@user id> or <@&role id>

    @field_validator("secret")
    @classmethod
    def _secret(cls, v: str) -> str:
        return _match(VAULT_NAME_RE, "secret name", v) or v

    @field_validator("mention")
    @classmethod
    def _mention(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if v and not MENTION_RE.match(v):
            raise ValueError("@here, @everyone, <@user id> or <@&role id>")
        return v or None


class NtfyChannel(ChannelBase):
    type: Literal["ntfy"]
    url: str = "https://ntfy.sh"  # the server's root URL, without the topic
    topic: str | None = None
    # On a server without access control the topic is the password: then it belongs into the secret store.
    topic_secret: str | None = None  # secret-store entry that holds the topic, instead of ``topic``
    secret: str | None = None  # secret-store entry with an access token (tk_...)
    tls: IntegrationTLS = Field(default_factory=IntegrationTLS)

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        return Integration._endpoint(v)

    @field_validator("topic")
    @classmethod
    def _topic(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if v and not NTFY_TOPIC_RE.match(v):
            raise ValueError("up to 64 letters, digits, - and _")
        return v or None

    @field_validator("secret", "topic_secret")
    @classmethod
    def _secrets(cls, v: str | None) -> str | None:
        return _entry_name(v)

    @model_validator(mode="after")
    def _one_topic(self) -> NtfyChannel:
        if bool(self.topic) == bool(self.topic_secret):
            raise ValueError("ntfy needs either topic or topic_secret")
        return self


class SmtpChannel(ChannelBase):
    type: Literal["smtp"]
    host: str
    port: int = Field(587, ge=1, le=65535)
    security: Literal["starttls", "tls", "none"] = "starttls"
    username: str | None = Field(None, max_length=254)
    secret: str | None = None  # secret-store entry with the password
    sender: str
    to: list[str] = Field(min_length=1, max_length=20)
    tls: IntegrationTLS = Field(default_factory=IntegrationTLS)

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        v = v.strip()
        if not MAIL_HOST_RE.match(v):
            raise ValueError("a host name or IP address, without port")
        return v

    @field_validator("username")
    @classmethod
    def _user(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if not v.isprintable():
            raise ValueError("no control characters")
        return v or None

    @field_validator("secret")
    @classmethod
    def _secret(cls, v: str | None) -> str | None:
        return _entry_name(v)

    @field_validator("sender", "to")
    @classmethod
    def _mail(cls, v: str | list[str]) -> str | list[str]:
        out = [a.strip() for a in ([v] if isinstance(v, str) else v)]
        for a in out:
            if len(a) > 254 or not MAIL_RE.match(a):
                raise ValueError(f"not an e-mail address: {a[:80]}")
        return out[0] if isinstance(v, str) else list(dict.fromkeys(out))

    @model_validator(mode="after")
    def _login(self) -> SmtpChannel:
        if bool(self.username) != bool(self.secret):
            raise ValueError("a login needs both username and secret (the entry with the password)")
        if self.secret and self.security == "none":
            raise ValueError("a login needs security starttls or tls: the password would cross the network in clear")
        return self


TELEGRAM_CHAT_RE = re.compile(r"^(-?[0-9]{1,20}|@[A-Za-z][A-Za-z0-9_]{3,63})\Z")


class TelegramChannel(ChannelBase):
    """A chat of a Telegram bot, written to through Telegram's own Bot API."""
    type: Literal["telegram"]
    secret: str  # secret-store entry with the token of the bot (from @BotFather)
    chat_id: str  # the number of the chat (groups: negative), or @name of a public channel

    @field_validator("secret")
    @classmethod
    def _secret(cls, v: str) -> str:
        return _match(VAULT_NAME_RE, "secret name", v) or v

    @field_validator("chat_id", mode="before")
    @classmethod
    def _chat(cls, v: Any) -> str:
        v = str(v if v is not None else "").strip()
        if not TELEGRAM_CHAT_RE.match(v):
            raise ValueError("the number of a chat, like 123456789 or -1001234567890, or @name of a public channel")
        return v


# Headers a token must not replace: they belong to the request itself.
OWN_HEADERS = {"host", "content-type", "content-length", "transfer-encoding", "connection"}


class WebhookChannel(ChannelBase):
    """Any HTTP endpoint: gets every message as JSON (format: docs/reference.md, notification webhook)."""
    type: Literal["webhook"]
    secret: str  # secret-store entry (kind url) with the URL: many of them carry a token
    token_secret: str | None = None  # secret-store entry sent in ``token_header``
    token_header: str = Field("Authorization", pattern=r"^[A-Za-z0-9-]{1,64}$")  # Authorization: as "Bearer <token>"
    tls: IntegrationTLS = Field(default_factory=IntegrationTLS)

    @field_validator("secret")
    @classmethod
    def _secret(cls, v: str) -> str:
        return _match(VAULT_NAME_RE, "secret name", v) or v

    @field_validator("token_secret")
    @classmethod
    def _token(cls, v: str | None) -> str | None:
        return _entry_name(v)

    @field_validator("token_header")
    @classmethod
    def _header(cls, v: str) -> str:
        if v.lower() in OWN_HEADERS:
            raise ValueError(f"{v} cannot carry a token")
        return v


NotifyChannel = Annotated[DiscordChannel | TelegramChannel | NtfyChannel | SmtpChannel | WebhookChannel,
                          Field(discriminator="type")]


class DailySummary(BaseModel):
    """The message once a day about how the homelab is (summary.py), to the channels with the event ``summary``."""
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    time: str = "07:30"  # local time of the container
    language: Literal["en", "de"] = "en"  # of the summary only
    only_problems: bool = False  # send nothing on a day on which nothing needs anybody

    @field_validator("time", mode="before")
    @classmethod
    def _time(cls, v: Any) -> Any:
        if isinstance(v, int) and not isinstance(v, bool):  # YAML reads an unquoted 12:30 as 750
            v = f"{v // 60:02d}:{v % 60:02d}"
        if not isinstance(v, str) or not re.match(r"^([01][0-9]|2[0-3]):[0-5][0-9]\Z", v):
            raise ValueError("a time like 07:30")
        return v


# The official hub's published index (docs/hub.md). A source that cannot be reached and has no cached index is
# stood in for by the snapshot inside Proxer when it is this one.
HUB_INDEX = "https://raw.githubusercontent.com/Bernotese/proxer-hub/gh-pages/index.json"


class HubSettings(BaseModel):
    """Where modules and images are installed from (docs/hub.md)."""
    # Index URLs, searched in this order: the first one that has an id wins.
    sources: list[str] = Field(default_factory=lambda: [HUB_INDEX], max_length=10)
    # How often the scheduler fetches the indexes again. 0 = never.
    refresh_hours: int = Field(24, ge=0, le=720)

    @field_validator("sources")
    @classmethod
    def _sources(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for url in v:
            url = url.strip()
            if not url.lower().startswith(("https://", "http://")) or any(c.isspace() for c in url) or len(url) > 500:
                raise ValueError("a hub source must be the URL of an index.json (https://...)")
            if url not in out:
                out.append(url)
        return out


NFS_SOURCE_RE = re.compile(r"^(\[[0-9A-Fa-f:]+\]|[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?):/[^\s\x00-\x1f\x7f]+\Z")


class OwnBackup(BaseModel):
    """Where the backups of Proxer itself go besides its own disk (nasbackup.py)."""
    model_config = ConfigDict(extra="forbid")
    # An NFS share, server:/path. Every encrypted backup is copied there. Empty = no copy.
    nfs: str = Field("", max_length=1000)
    # How many copies stay there; the oldest ones beyond that are removed. 0 = all of them.
    keep: int = Field(30, ge=0, le=10000)

    @field_validator("nfs")
    @classmethod
    def _nfs(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if v and not NFS_SOURCE_RE.match(v):
            raise ValueError("an NFS share like nas.lab:/mnt/tank/proxer")
        return v


class NotesFolder(BaseModel):
    """proxer.yaml ``documentation``: the vault of Obsidian Proxer keeps the documentation of the homelab in, in
    ``Homelab/``: a folder on a machine (notesfolder.py), or a private git repository (notesgit.py)."""
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    machine: str | None = None  # a VM, a container or a physical host
    # The vault folder; it has to exist. With `url`: the folder in the repository, empty when that is the vault itself
    path: str = Field("", max_length=1000)
    url: str | None = None  # instead of a machine: git@host:owner/vault.git
    branch: str = "main"

    @field_validator("machine")
    @classmethod
    def _machine(cls, v: str | None) -> str | None:
        if v and not NAME_RE.match(v):
            raise ValueError("the name of a machine")
        return v or None

    @field_validator("url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        return git_url(v)

    @field_validator("branch")
    @classmethod
    def _branch(cls, v: str) -> str:
        return git_branch(v)

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        v = v.rstrip("/") if v.strip("/") else v
        if v and (not v.isprintable() or any(p in ("", ".", "..") for p in v.removeprefix("/").split("/"))):
            raise ValueError("the full path of a folder, like /srv/notes/vault")
        return v

    @model_validator(mode="after")
    def _complete(self) -> NotesFolder:
        if self.machine and self.url:
            raise ValueError("a machine or a git repository, not both")
        if self.url:
            if self.path.startswith("/") or ".git" in self.path.lower().split("/"):
                raise ValueError("path: a folder in the repository, like notes/vault, or nothing")
        elif self.path and not self.path.startswith("/"):
            raise ValueError("path: the full path of a folder, like /srv/notes/vault")
        elif self.enabled and not (self.machine and self.path):
            raise ValueError("a machine and a path are needed, or the address of a git repository")
        return self

    @property
    def place(self) -> tuple[str, str]:
        """Which vault this is, as notesfolder.py keeps it: another place starts afresh. No address of a repository
        is the name of a machine."""
        return (self.url, f"{self.branch}:{self.path}") if self.url else (self.machine or "", self.path)


class AiMode(BaseModel):
    """The AI mode (proxer/ai/): a small language model in Proxer's own container, and the chat that asks it."""
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    # The model stays in memory (1.7 GB) also when nobody asks, so that the first answer comes as fast as the next.
    keep_loaded: bool = False
    # The model is still on this machine, which Proxer 0.33 made for it. None: in Proxer's own container.
    machine: str | None = None
    # That machine, once the model is not there any more: until somebody deletes it.
    old_machine: str | None = None

    @field_validator("machine", "old_machine")
    @classmethod
    def _machine(cls, v: str | None) -> str | None:
        return _match(NAME_RE, "machine name", v) if v else None


class Settings(BaseModel):
    proxmox_endpoint: str = "https://proxmox.local:8006/"
    # Skip TLS verification. Only used while no CA is configured (PROXMOX_VE_CA / pve-ca.pem next to
    # secrets.env, written by the installer or `proxer trust`); the CA always wins.
    proxmox_insecure: bool = False
    default_node: str = "pve"
    default_storage: str = "local-lvm"
    default_bridge: str = "vmbr0"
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
    # Ask the service checks of the modules on every machine again every N minutes. 0 = only in runs.
    service_check_interval_min: int = Field(5, ge=0, le=1440)
    # Ask every connection (DNS server, proxy, NAS, backup server) again whether it answers, every N minutes, and
    # compare it once an hour with what is wanted there. 0 = only in runs and connection tests.
    connection_check_interval_min: int = Field(5, ge=0, le=1440)
    # Ask every running VM and container how much memory it needs, every N minutes, for the page Optimization. 0 = off.
    sizing_interval_min: int = Field(15, ge=0, le=1440)
    # On how many machines a run that only reads (check, drift, updates, service and space check) works at the same
    # time. 1 = one after the other. Runs that change something always take one machine after the other.
    parallel_machines: int = Field(4, ge=1, le=16)
    # How many runs may go at the same time. Only runs that cannot get in each other's way do (proxer/claims.py):
    # those that only read, and changes to different machines. 1 = one run at a time.
    parallel_runs: int = Field(2, ge=1, le=8)
    # How many runs are kept with their log. The oldest go first; of the successful runs of a schedule only the last few
    # stay anyway (proxer/jobs.py).
    keep_runs: int = Field(200, ge=20, le=2000)
    # How long the full output of the steps of a run is kept (.proxer/run-output). 0 = only while the run goes.
    keep_output_days: int = Field(30, ge=0, le=365)
    # Before a VM is replaced (destroyed and built again) Proxer looks for its newest backup on the backup
    # storages of Proxmox. "warn": plan and run say what was found; "block": without a backup that is at
    # most replace_backup_max_age_hours old the VM is not replaced (also when the storages cannot be
    # read); "off": no check.
    replace_backup: Literal["off", "warn", "block"] = "warn"
    replace_backup_max_age_hours: int = Field(24, ge=1, le=8760)
    # Keep a backup job in Proxmox for every job here that only backs up machines on a schedule, so that Proxmox starts
    # it. Needs rights a new Proxer does not have (page Backups); without them Proxer starts the backups itself.
    proxmox_backup_jobs: bool = True
    # Check every running machine for pending updates and known vulnerabilities every N hours. 0 = off.
    updates_interval_hours: int = Field(0, ge=0, le=720)
    # Ask the repository for a newer release of Proxer itself every N hours. 0 = only when somebody asks.
    release_check_hours: int = Field(24, ge=0, le=720)
    alerts: Alerts = Field(default_factory=Alerts)
    # Global notifications: channels and what each one is told about. Empty = nothing is sent.
    notifications: list[NotifyChannel] = Field(default_factory=list, max_length=MAX_CHANNELS)
    # Once a day a message about how everything is.
    summary: DailySummary = Field(default_factory=DailySummary)
    # ACME account contact for certificates that name none (optional: Let's Encrypt sends no expiry mails).
    acme_email: str | None = None
    # The image of a machine that names none: preselected for a new machine in the UI and used for a
    # vms/*.yaml file or an API request without `image`. An image id or a static template key; empty = none.
    default_image: str = DEFAULT_IMAGE
    # The disk layout of a machine that names none: preselected for a new machine in the UI and used for a
    # vms/*.yaml file or an API request without `disk` / `disks`. Changing it never changes a machine that
    # exists: its file holds its own layout.
    default_layout: DiskLayout = Field(default_factory=DiskLayout)
    # How people reach this Proxer (e.g. https://proxer.lab:8443). Used for links in notifications.
    public_url: str | None = None
    # How much the service logs: debug, info, warning or error. Unset = PROXER_LOG_LEVEL (default info).
    log_level: Literal["debug", "info", "warning", "error"] | None = None
    # The hubs modules and images are installed from, and how often their indexes are fetched.
    hub: HubSettings = Field(default_factory=HubSettings)
    # A private git repository that mirrors the workspace: every commit is pushed there over SSH.
    git_remote: GitRemote = Field(default_factory=GitRemote)
    # A second place for the backups of Proxer itself: an NFS share, usually on the NAS.
    own_backup: OwnBackup = Field(default_factory=OwnBackup)
    # Keep the documentation of the homelab in an Obsidian vault on a machine.
    documentation: NotesFolder = Field(default_factory=NotesFolder)
    # The chat and its language model. Switched with POST /api/ai/on and /off; a save of the settings leaves it alone.
    ai: AiMode = Field(default_factory=AiMode)
    # Templates that already exist on Proxmox. A VM's `image` may name one of these.
    templates: dict[str, Template] = Field(default_factory=dict)

    @field_validator("proxmox_endpoint")
    @classmethod
    def _endpoint(cls, v: str) -> str:
        v = v.strip()
        if not v.lower().startswith(("https://", "http://")) or any(c.isspace() for c in v):
            raise ValueError("must be a URL like https://192.168.1.5:8006/")
        return v

    @field_validator("public_url")
    @classmethod
    def _public_url(cls, v: str | None) -> str | None:
        v = (v or "").strip().rstrip("/")
        if not v:
            return None
        if not v.lower().startswith(("https://", "http://")) or any(c.isspace() for c in v):
            raise ValueError("must be a URL like https://proxer.lab:8443")
        return v

    @field_validator("notifications")
    @classmethod
    def _channels(cls, v: list[Any]) -> list[Any]:
        names = [c.name.lower() for c in v]
        if len(names) != len(set(names)):
            raise ValueError("two channels have the same name")
        return v

    @field_validator("acme_email")
    @classmethod
    def _acme_email(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if v and not EMAIL_RE.match(v):
            raise ValueError("not an e-mail address")
        return v or None

    @field_validator("default_image", mode="before")
    @classmethod
    def _dimage(cls, v: Any) -> Any:
        return "" if v is None else v.strip() if isinstance(v, str) else v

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

