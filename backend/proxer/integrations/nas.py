"""The nas capability: what a storage provider implements, and the config such a connection has.

A provider reads a NAS (pools, disks, alerts, datasets, shares, services) and creates and changes single
datasets, volumes and shares. It decides nothing: which ones Proxer wants, which it owns and what is a
conflict is worked out in engine/nas.py. There is no method that deletes a dataset, a volume or a
snapshot, on purpose: Proxer never deletes data on a NAS.

Identities: a dataset or volume is its full name (``tank/media``), an NFS share its path, an SMB share
its name without regard to case. The product's numeric ids are only handles.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ..models import NAME_RE
from . import Provider

GIB = 1024 ** 3
# pool/path: what ZFS and TrueNAS both accept, without spaces (they make every mount line a trap)
DATASET_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]*(/[A-Za-z0-9_][A-Za-z0-9_.:-]*)+\Z")
PATH_RE = re.compile(r"^/mnt/[^/\x00-\x1f\x7f]+(/[^/\x00-\x1f\x7f]+)*\Z")
SMB_NAME_RE = re.compile(r'^[^\\/\[\]:|<>+=;,*?"\x00-\x1f\x7f]{1,80}\Z')
SMB_RESERVED = {"global", "printers", "homes"}
ACCOUNT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.@\\-]{0,63}\$?\Z")
CLIENT_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?\Z")
COMPRESSION = ("inherit", "off", "lz4", "zstd")
Protocol = Literal["nfs", "smb"]


def _line(v: str) -> str:
    v = v.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in v):
        raise ValueError("one line of text")
    return v


def _path(v: str) -> str:
    v = v.strip().rstrip("/")
    if not PATH_RE.match(v) or any(p in (".", "..") for p in v.split("/")):
        raise ValueError("a path on the NAS like /mnt/tank/media")
    return v


class DatasetSpec(BaseModel):
    """A dataset (kind filesystem) or a volume (kind volume, a block device) Proxer wants on the NAS."""
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=200, description="pool/path, for example tank/media")
    kind: Literal["filesystem", "volume"] = "filesystem"
    comment: str = Field("", max_length=200)
    compression: Literal["inherit", "off", "lz4", "zstd"] = "inherit"
    quota_gib: int | None = Field(None, ge=1, le=1024 * 1024, description="filesystem: the most it may take, with "
                                                                          "everything below it")
    size_gib: int | None = Field(None, ge=1, le=1024 * 1024, description="volume: its size; it only ever grows")
    sparse: bool = Field(True, description="volume: take the space when it is written, not in advance (only "
                                           "when it is created)")
    preset: Literal["generic", "nfs", "smb", "multiprotocol"] = Field(
        "generic", description="filesystem: what it is used for; sets its permission model (only when it is created)")

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip().strip("/")
        if not DATASET_RE.match(v):
            raise ValueError("pool/name, for example tank/media: letters, digits and _ . : -, no spaces")
        return v

    @field_validator("comment")
    @classmethod
    def _comment(cls, v: str) -> str:
        return _line(v)

    @model_validator(mode="after")
    def _check(self) -> DatasetSpec:
        if self.kind == "volume":
            if not self.size_gib:
                raise ValueError("a volume needs size_gib")
            if self.quota_gib or self.preset != "generic":
                raise ValueError("quota_gib and preset are for filesystems, a volume has size_gib")
        elif self.size_gib:
            raise ValueError("size_gib is for volumes, a filesystem has quota_gib")
        return self

    @property
    def key(self) -> str:
        return self.name


class NfsShareSpec(BaseModel):
    """An NFS share Proxer wants. Who may mount it has to be said: machines, clients or networks, or
    ``everyone``; an empty list would silently open it to the whole network."""
    model_config = ConfigDict(extra="forbid")
    path: str = Field(max_length=1000)
    comment: str = Field("", max_length=200)
    machines: list[str] = Field(default_factory=list, max_length=200)  # their addresses are looked up
    clients: list[str] = Field(default_factory=list, max_length=200)  # addresses or host names
    networks: list[str] = Field(default_factory=list, max_length=100)  # CIDR
    everyone: bool = False
    readonly: bool = False
    # Whose rights a client has: root is squashed to nobody ("squash", the NFS default), stays root
    # ("root"), or every user of a client acts as map_user ("all").
    access: Literal["squash", "root", "all"] = "squash"
    map_user: str | None = None
    map_group: str | None = None
    enabled: bool = True

    @field_validator("path")
    @classmethod
    def _p(cls, v: str) -> str:
        return _path(v)

    @field_validator("comment")
    @classmethod
    def _comment(cls, v: str) -> str:
        return _line(v)

    @field_validator("machines")
    @classmethod
    def _machines(cls, v: list[str]) -> list[str]:
        out = list(dict.fromkeys(x.strip() for x in v if x.strip()))
        for n in out:
            if not NAME_RE.match(n):
                raise ValueError(f"not a machine name: {n!r}")
        return out

    @field_validator("clients")
    @classmethod
    def _clients(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for c in (x.strip() for x in v):
            if not c:
                continue
            try:
                c = str(ipaddress.ip_address(c))
            except ValueError:
                # a wildcard would open the share wider than the list looks
                if not CLIENT_RE.match(c):
                    raise ValueError(f"not an address or a host name: {c!r} (networks have a field of their "
                                     "own)") from None
                c = c.lower()
            if c not in out:
                out.append(c)
        return out

    @field_validator("networks")
    @classmethod
    def _networks(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for n in (x.strip() for x in v):
            if not n:
                continue
            try:
                net = ipaddress.ip_network(n, strict=False)
            except ValueError:
                raise ValueError(f"not a network like 192.168.1.0/24: {n!r}") from None
            if net.prefixlen == 0:
                raise ValueError(f"{n} is every address: use everyone")
            if str(net) not in out:
                out.append(str(net))
        return out

    @field_validator("map_user", "map_group")
    @classmethod
    def _account(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if v and not ACCOUNT_RE.match(v):
            raise ValueError("the name of a user or group on the NAS")
        return v or None

    @model_validator(mode="after")
    def _check(self) -> NfsShareSpec:
        named = bool(self.machines or self.clients or self.networks)
        if self.everyone and named:
            raise ValueError("everyone does not go together with machines, clients or networks")
        if not self.everyone and not named:
            raise ValueError("say who may mount it: machines, clients or networks, or everyone: true")
        if self.access == "all" and not self.map_user:
            raise ValueError("access all needs map_user, the user on the NAS everyone acts as")
        if self.access != "all" and (self.map_user or self.map_group):
            raise ValueError("map_user and map_group go with access: all")
        return self

    @property
    def key(self) -> str:
        return self.path


class SmbShareSpec(BaseModel):
    """An SMB (Windows) share Proxer wants. Who may open it is decided by the users and permissions on the
    NAS, which Proxer does not manage."""
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=80)
    path: str = Field(max_length=1000)
    comment: str = Field("", max_length=200)
    readonly: bool = False
    browsable: bool = True
    # multiprotocol: safe together with an NFS share of the same path (only when the share is created)
    purpose: Literal["default", "multiprotocol", "timemachine"] = "default"
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not SMB_NAME_RE.match(v) or v.lower() in SMB_RESERVED:
            raise ValueError('a share name without \\ / [ ] : | < > + = ; , * ? " (and not global, printers or homes)')
        return v

    @field_validator("path")
    @classmethod
    def _p(cls, v: str) -> str:
        return _path(v)

    @field_validator("comment")
    @classmethod
    def _comment(cls, v: str) -> str:
        return _line(v)

    @property
    def key(self) -> str:
        return self.name.lower()


class NasConfig(BaseModel):
    """The config of a NAS connection: the datasets, volumes and shares Proxer wants on it."""
    model_config = ConfigDict(extra="forbid")
    datasets: list[DatasetSpec] = Field(
        default_factory=list, max_length=500,
        description="Datasets and volumes Proxer manages. Others are never changed, and none is ever deleted.")
    nfs: list[NfsShareSpec] = Field(default_factory=list, max_length=500, description="NFS shares Proxer manages.")
    smb: list[SmbShareSpec] = Field(default_factory=list, max_length=500, description="SMB shares Proxer manages.")
    manage_services: bool = Field(True, description="Start the NFS or SMB service, and start it at boot, when a "
                                                    "wanted share needs it. It is never stopped.")

    @model_validator(mode="after")
    def _unique(self) -> NasConfig:
        for label, specs in (("datasets", self.datasets), ("nfs", self.nfs), ("smb", self.smb)):
            seen: set[str] = set()
            for s in specs:
                if s.key in seen:
                    raise ValueError(f"{label}: {s.key} is listed twice")
                seen.add(s.key)
        return self


class NasShareOpts(BaseModel):
    """The options of a job step ``nas-share``: one folder on the NAS and how it is shared. The step is the desired
    state, like an entry of the connection is; the connection only says where the NAS is."""
    model_config = ConfigDict(extra="forbid")
    path: str = Field(max_length=1000, description="the folder on the NAS, for example /mnt/tank/media")
    dataset: bool = Field(True, description="create the dataset, and the ones above it, when there is none. One that "
                                            "is there stays as it is, with its data. false: a folder in a dataset")
    comment: str = Field("", max_length=200)
    quota_gib: int | None = Field(None, ge=1, le=1024 * 1024, description="the most the dataset may take")
    compression: Literal["inherit", "off", "lz4", "zstd"] = "inherit"
    preset: Literal["generic", "nfs", "smb", "multiprotocol"] | None = Field(
        None, description="the permission model of a new dataset; left out = what fits the shares")
    nfs: dict[str, Any] | None = Field(None, description="an NFS share: machines, clients, networks or everyone, and "
                                                         "readonly, access, map_user, map_group, enabled")
    smb: dict[str, Any] | None = Field(None, description="an SMB share: name, and readonly, browsable, purpose, "
                                                         "enabled")

    @field_validator("path")
    @classmethod
    def _p(cls, v: str) -> str:
        return _path(v)

    @field_validator("comment")
    @classmethod
    def _comment(cls, v: str) -> str:
        return _line(v)

    @model_validator(mode="after")
    def _check(self) -> NasShareOpts:
        if self.dataset:
            if not DATASET_RE.match(self.name):
                raise ValueError("path: /mnt/pool/name without spaces, or dataset: false for a folder in a dataset")
            try:
                self.dataset_spec()
            except ValidationError as e:
                raise ValueError("; ".join(f"dataset: {x['msg']}" for x in e.errors())) from None
        elif self.quota_gib or self.compression != "inherit" or self.preset:
            raise ValueError("quota_gib, compression and preset belong to a dataset, not to a folder in one")
        elif self.nfs is None and self.smb is None:
            raise ValueError("say what to do with the folder: nfs, smb, or dataset: true")
        for kind, build in (("nfs", self.nfs_spec), ("smb", self.smb_spec)):
            if {"path", "comment"} & set(getattr(self, kind) or {}):
                raise ValueError(f"{kind}: path and comment belong to the step, not to the share")
            try:
                build()
            except ValidationError as e:
                raise ValueError("; ".join(f"{'.'.join([kind, *map(str, x['loc'])])}: {x['msg']}"
                                           for x in e.errors())) from None
        return self

    @property
    def name(self) -> str:
        """The dataset at the path."""
        return self.path.removeprefix("/mnt/")

    def nfs_spec(self) -> NfsShareSpec | None:
        return None if self.nfs is None else NfsShareSpec.model_validate(
            {**self.nfs, "path": self.path, "comment": self.comment})

    def smb_spec(self) -> SmbShareSpec | None:
        if self.smb is None:
            return None
        both = {"purpose": "multiprotocol"} if self.nfs is not None else {}
        return SmbShareSpec.model_validate({**both, **self.smb, "path": self.path, "comment": self.comment})

    def dataset_spec(self) -> DatasetSpec:
        preset = self.preset or ("multiprotocol" if self.nfs is not None and self.smb is not None
                                 else "smb" if self.smb is not None else "generic")
        return DatasetSpec(name=self.name, comment=self.comment, quota_gib=self.quota_gib,
                           compression=self.compression, preset=preset)


@dataclass
class Dataset:
    """A dataset or volume as it is on the NAS. Sizes in bytes."""
    name: str
    kind: str = "filesystem"
    comment: str = ""
    compression: str = "inherit"  # the word of the spec, or the product's own in lower case
    quota: int = 0  # 0 = none
    size: int = 0  # volumes
    used: int = 0
    available: int = 0
    mountpoint: str | None = None
    encrypted: bool = False
    locked: bool = False


@dataclass
class NfsShare:
    id: int
    path: str
    comment: str = ""
    hosts: list[str] = field(default_factory=list)
    networks: list[str] = field(default_factory=list)
    readonly: bool = False
    access: str = "squash"
    map_user: str | None = None
    map_group: str | None = None
    enabled: bool = True
    unmapped: list[str] = field(default_factory=list)  # settings a spec cannot hold; they stay as they are


@dataclass
class SmbShare:
    id: int
    name: str
    path: str
    comment: str = ""
    readonly: bool = False
    browsable: bool = True
    purpose: str = "default"
    enabled: bool = True
    unmapped: list[str] = field(default_factory=list)


@dataclass
class NfsWrite:
    """What create_nfs/update_nfs send: the share with its machines resolved to addresses."""
    path: str
    comment: str
    hosts: list[str]
    networks: list[str]
    readonly: bool
    access: str
    map_user: str | None
    map_group: str | None
    enabled: bool


@dataclass
class Service:
    protocol: str  # nfs | smb
    running: bool
    enabled: bool  # starts at boot


class NasProvider(Provider):
    """Capability "nas"."""
    capabilities: ClassVar[frozenset[str]] = frozenset({"nas"})
    Config: ClassVar[type[BaseModel]] = NasConfig

    def nas_id(self) -> str:
        """What tells this NAS from any other one: ownership is only valid on the NAS it was recorded for."""
        raise NotImplementedError

    def overview(self) -> dict[str, Any]:
        """The state of the NAS for people: ``system``, ``pools``, ``disks``, ``alerts``, ``update`` and
        ``load``. A part the credentials may not read, or that fails, is None and named in ``notes``."""
        raise NotImplementedError

    def alerts(self) -> list[dict[str, Any]]:
        """What the NAS warns about: [{id, level, text, since}], newest first. ``id`` stays the same while the alert
        does, also when its text changes."""
        raise NotImplementedError

    def update_status(self) -> dict[str, Any]:
        """``version`` and ``update`` (available, url, error) alone, as in the overview."""
        raise NotImplementedError

    def list_pools(self) -> list[str]:
        raise NotImplementedError

    def list_datasets(self) -> list[Dataset]:
        """Every dataset and volume except the ones the product keeps for itself."""
        raise NotImplementedError

    def create_dataset(self, spec: DatasetSpec) -> None:
        raise NotImplementedError

    def update_dataset(self, spec: DatasetSpec, fields: list[str]) -> None:
        """Set exactly these ``fields`` of the spec (comment, compression, quota_gib, size_gib)."""
        raise NotImplementedError

    def list_nfs(self) -> list[NfsShare]:
        raise NotImplementedError

    def create_nfs(self, share: NfsWrite) -> int:
        """Returns the product's id of the new share."""
        raise NotImplementedError

    def update_nfs(self, share_id: int, share: NfsWrite) -> None:
        raise NotImplementedError

    def list_smb(self) -> list[SmbShare]:
        raise NotImplementedError

    def create_smb(self, share: SmbShareSpec) -> int:
        raise NotImplementedError

    def update_smb(self, share_id: int, share: SmbShareSpec) -> None:
        raise NotImplementedError

    def delete_share(self, protocol: str, share_id: int) -> None:
        """Remove a share. Its files stay. One that is gone already is not an error."""
        raise NotImplementedError

    def services(self) -> dict[str, Service]:
        """The services behind the shares: nfs and smb."""
        raise NotImplementedError

    def start_service(self, protocol: str) -> None:
        """Start the service now and at every boot."""
        raise NotImplementedError
