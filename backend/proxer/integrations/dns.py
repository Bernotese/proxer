"""The DNS capability: what every DNS provider implements, and the config they share.

A provider lists the A, AAAA and CNAME records of one zone and creates, updates and deletes single
records. It decides nothing: which records Proxer wants, which it owns and what is a conflict is
worked out in engine/dns.py. Providers with capability "txt" also set and remove TXT records
(``TxtProvider``), which the ACME DNS-01 challenge uses.
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field, replace
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..models import DNS_NAME_RE, NAME_RE, HostScope
from . import IntegrationError, Provider

# Written into the comment/description field of a record where the product has one; a record that
# carries it is Proxer's even when .proxer/integrations.json is lost.
MARKER = "managed by Proxer"
RECORD_TYPES = ("A", "AAAA", "CNAME")


def norm_name(name: str) -> str:
    return name.strip().lower().rstrip(".")


def norm_value(rtype: str, value: str) -> str:
    """A record value in one spelling: addresses compressed, host names lower case without the dot."""
    value = value.strip()
    if rtype in ("A", "AAAA"):
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            return value.lower()
    if rtype == "CNAME":
        return norm_name(value)
    return value


def type_for(value: str) -> str:
    """The type of a record with this value."""
    try:
        return "AAAA" if ipaddress.ip_address(value).version == 6 else "A"
    except ValueError:
        return "AAAA" if ":" in value else "A" if value.replace(".", "").isdigit() else "CNAME"


def in_zone(name: str, zone: str) -> bool:
    name, zone = norm_name(name), norm_name(zone)
    return name == zone or name.endswith("." + zone)


@dataclass(frozen=True)
class Record:
    """One DNS record. ``name`` is the full name; ``ttl`` None = the product's default (or it has none).
    ``id`` (the product's handle) and ``owned`` (the record carries Proxer's marker) are set by
    providers on records they list and do not count when two records are compared."""
    name: str
    type: str
    value: str
    ttl: int | None = None
    id: str | None = field(default=None, compare=False)
    owned: bool = field(default=False, compare=False)

    def normalized(self) -> Record:
        t = self.type.upper()
        return replace(self, name=norm_name(self.name), type=t, value=norm_value(t, self.value))

    @property
    def key(self) -> tuple[str, str]:
        return (self.name, self.type)

    def __str__(self) -> str:
        return f"{self.name} {self.type} {self.value}"


def check_record(name: str, rtype: str, value: str) -> str | None:
    """Why this is not a record Proxer can manage, or None."""
    if not DNS_NAME_RE.match(norm_name(name)) or len(name) > 253:
        return f"not a DNS name: {name!r}"
    try:
        if rtype == "A":
            ipaddress.IPv4Address(value)
        elif rtype == "AAAA":
            ipaddress.IPv6Address(value)
        elif rtype == "CNAME":
            if not DNS_NAME_RE.match(norm_name(value)) or norm_name(value) == norm_name(name):
                return f"{name}: a CNAME needs another host name as its target, not {value!r}"
        else:
            return f"{name}: type {rtype} is not supported (A, AAAA, CNAME)"
    except ValueError:
        return f"{name}: {value!r} is not an {'IPv4' if rtype == 'A' else 'IPv6'} address"
    return None


class RecordSpec(BaseModel):
    """An explicit record of a connection (config.records)."""
    model_config = ConfigDict(extra="forbid")
    name: str  # full name, or relative to the zone ("nas" = nas.<zone>; "@" = the zone itself)
    type: Literal["A", "AAAA", "CNAME"] = "A"
    value: str
    ttl: int | None = Field(None, ge=1, le=604800)

    @field_validator("name", "value")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip().lower().rstrip(".")
        if not v:
            raise ValueError("must not be empty")
        return v

    @model_validator(mode="after")
    def _check(self) -> RecordSpec:
        if self.name != "@" and (err := check_record(self.name, self.type, self.value)):
            raise ValueError(err)
        return self


def check_pattern(v: str) -> str:
    v = v.strip().lower().rstrip(".")
    if "{name}" not in v:
        raise ValueError("needs {name} (the VM name), e.g. {name}.{zone}")
    probe = v.replace("{name}", "vm").replace("{zone}", "zone.example")
    if "{" in probe or "}" in probe or not DNS_NAME_RE.match(probe):
        raise ValueError("a DNS name with {name} and optionally {zone}, e.g. {name}.{zone}")
    return v


class MachineRecords(BaseModel):
    """Records taken from the VM configuration: one name per machine in the scope, pointing at its
    address (the first card's static address, else the address Proxer last saw)."""
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    hosts: HostScope = Field(default_factory=lambda: HostScope(all=True))
    pattern: str = "{name}.{zone}"  # {name} = VM name, {zone} = the connection's zone
    ttl: int | None = Field(None, ge=1, le=604800)

    @field_validator("pattern")
    @classmethod
    def _pattern(cls, v: str) -> str:
        return check_pattern(v)


class DnsRecordOpts(BaseModel):
    """The options of a job step ``dns-record``: one record. It points at ``value``, or at the address of a machine
    (``vm``). The step is the desired state, like an entry of the connection is."""
    model_config = ConfigDict(extra="forbid")
    name: str = Field(description='a full name, or relative to the zone ("nas" = nas.<zone>; "@" = the zone itself)')
    type: Literal["A", "AAAA", "CNAME"] | None = Field(None, description="left out = what fits the value; "
                                                                          "never with vm")
    value: str | None = Field(None, description="an IP address, or a host name for a CNAME")
    vm: str | None = Field(None, description="a machine, instead of a value: the record follows its address")
    ttl: int | None = Field(None, ge=1, le=604800)

    @field_validator("name", "value")
    @classmethod
    def _strip(cls, v: str | None) -> str | None:
        return None if v is None else v.strip().lower().rstrip(".") or None

    @field_validator("vm")
    @classmethod
    def _vm(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if v and not NAME_RE.match(v):
            raise ValueError(f"not a machine name: {v!r}")
        return v or None

    @model_validator(mode="after")
    def _check(self) -> DnsRecordOpts:
        if not self.name:
            raise ValueError("name: must not be empty")
        if bool(self.value) == bool(self.vm):
            raise ValueError("give exactly one target: value (an address or a host name) or vm (a machine)")
        if self.vm:
            if self.type:
                raise ValueError("type: a record for a machine takes it from the machine's address")
            if self.name != "@" and not DNS_NAME_RE.match(self.name):
                raise ValueError(f"not a DNS name: {self.name!r}")
        else:
            self.record_spec()
        return self

    @property
    def record_type(self) -> str | None:
        """None: the machine's address decides."""
        return self.type or (type_for(self.value) if self.value else None)

    def record_spec(self) -> RecordSpec:
        return RecordSpec.model_validate({"name": self.name, "type": self.record_type, "value": self.value,
                                          "ttl": self.ttl})


class DnsMachinesOpts(BaseModel):
    """The options of a job step ``dns-machines``: a record for every machine in the step's host scope."""
    model_config = ConfigDict(extra="forbid")
    pattern: str = Field("{name}.{zone}", description="{name} = the machine's name, {zone} = the connection's zone")
    ttl: int | None = Field(None, ge=1, le=604800)

    @field_validator("pattern")
    @classmethod
    def _pattern(cls, v: str) -> str:
        return check_pattern(v)

    def rule(self, hosts: HostScope) -> MachineRecords:
        return MachineRecords(enabled=True, hosts=hosts, pattern=self.pattern, ttl=self.ttl)


class DnsConfig(BaseModel):
    """The config of every DNS connection: the zone and the records Proxer wants in it."""
    model_config = ConfigDict(extra="forbid")
    zone: str = Field(description="The DNS zone (domain) Proxer manages records in, e.g. lab.example. "
                                  "Records outside it are never read or touched.")
    records: list[RecordSpec] = Field(default_factory=list)
    machines: MachineRecords = Field(default_factory=MachineRecords)

    @field_validator("zone")
    @classmethod
    def _zone(cls, v: str) -> str:
        v = v.strip().lower().strip(".")
        if not v or not DNS_NAME_RE.match(v) or v.startswith("*") or len(v) > 253:
            raise ValueError("a domain like lab.example")
        return v


class DnsProvider(Provider):
    """Capability "dns". Records passed in and out are normalized (see Record.normalized)."""
    capabilities: ClassVar[frozenset[str]] = frozenset({"dns"})
    Config: ClassVar[type[BaseModel]] = DnsConfig
    ttl_types: ClassVar[frozenset[str]] = frozenset(RECORD_TYPES)  # record types whose TTL can be set

    def list_records(self, zone: str) -> list[Record]:
        """Every A, AAAA and CNAME record in the zone."""
        raise NotImplementedError

    def create(self, record: Record) -> None:
        """Add the record. Adding one that exists already exactly like this is not an error."""
        raise NotImplementedError

    def update(self, old: Record, new: Record) -> None:
        """Change ``old`` (as listed) into ``new`` (same name and type)."""
        raise NotImplementedError

    def delete(self, record: Record) -> None:
        """Remove the record (as listed). Removing one that is gone already is not an error."""
        raise NotImplementedError

    def _own_zone(self, fqdn: str) -> str:
        zone = self.config.zone
        if not in_zone(fqdn, zone):
            raise IntegrationError(f"{norm_name(fqdn)} is not in the zone {zone} of connection "
                                   f"'{self.integration.id}'", kind="config")
        return zone


class TxtProvider(DnsProvider):
    """Capability "txt": TXT records, as the ACME DNS-01 challenge needs them. Both calls are idempotent
    and several values can exist on one name (two challenges for one domain)."""
    capabilities: ClassVar[frozenset[str]] = frozenset({"dns", "txt"})

    def set_txt(self, fqdn: str, value: str) -> None:
        """Make sure a TXT record ``fqdn`` with this value exists; other values on the name stay."""
        raise NotImplementedError

    def delete_txt(self, fqdn: str, value: str) -> None:
        """Remove the TXT record ``fqdn`` with this value; other values on the name stay."""
        raise NotImplementedError
