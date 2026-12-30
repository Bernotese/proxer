"""The proxy capability: what a reverse-proxy provider implements, and the config such a connection has.

A provider lists the proxy hosts, certificates and access lists of one reverse proxy and creates,
updates and deletes single hosts and custom certificates. It decides nothing: which hosts Proxer
wants, which it owns, what is a conflict and when a certificate is replaced is worked out in
engine/proxy.py.

The identity of a proxy host is its set of domain names. The product's numeric id is only a handle.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..models import DNS_NAME_RE, NAME_RE, VAULT_NAME_RE
from . import Provider

# Written into a proxy host's ``meta`` where the product keeps one: a host that carries it is Proxer's
# even when .proxer/integrations.json is lost.
MARKER_KEY = "proxer"
MARKER = "managed by Proxer"
# The name of a certificate Proxer uploaded from its secret store: "proxer:<secret name>".
CERT_PREFIX = "proxer:"
# A proxy host's ``certificate`` that names one the proxy has itself: "npm:<id>" or "npm:<its name>".
OWN_CERT_PREFIX = "npm:"
FORWARD_HOST_RE = re.compile(r"^[a-z0-9_]([a-z0-9_.-]{0,251}[a-z0-9_])?\Z")
# The switches of a proxy host, as the spec calls them (the order the UI and the docs use).
FLAGS = ("ssl_forced", "http2", "hsts", "hsts_subdomains", "block_exploits", "websockets", "caching")


def domain_key(domains: list[str] | tuple[str, ...] | frozenset[str]) -> str:
    """The identity of a proxy host: its domain names, lower case, sorted, joined with commas."""
    return ",".join(sorted({d.strip().lower() for d in domains if d.strip()}))


class ProxyHostSpec(BaseModel):
    """One proxy host Proxer wants: the options of a job step ``proxy-host``, or an entry of the connection
    (config.proxy_hosts)."""
    model_config = ConfigDict(extra="forbid")
    domains: list[str] = Field(min_length=1, max_length=100)
    scheme: Literal["http", "https"] = "http"  # how the proxy talks to the target
    # The target: either a literal host name or address, or a machine of this workspace (its address is
    # looked up at check/apply time, like the DNS records for machines).
    forward_host: str | None = None
    vm: str | None = None
    forward_port: int = Field(ge=1, le=65535)
    # None; the name of a secret-store entry of kind certificate (uploaded to the proxy and replaced when
    # the store has a newer one); or "npm:<id or name>" for a certificate the proxy holds itself.
    certificate: str | None = None
    ssl_forced: bool = False
    http2: bool = False
    hsts: bool = False
    hsts_subdomains: bool = False
    block_exploits: bool = False
    websockets: bool = False
    caching: bool = False
    access_list: str | None = Field(None, max_length=120)  # by its name on the proxy
    advanced_config: str = Field("", max_length=65536)  # extra nginx configuration, as typed
    enabled: bool = True

    @field_validator("domains")
    @classmethod
    def _domains(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for d in (x.strip().lower().rstrip(".") for x in v):
            if not d or not DNS_NAME_RE.match(d) or len(d) > 253:
                raise ValueError(f"not a domain name: {d!r}")
            if d not in out:
                out.append(d)
        return out

    @field_validator("forward_host")
    @classmethod
    def _forward_host(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if not v:
            return None
        try:
            return str(ipaddress.ip_address(v.strip("[]")))
        except ValueError:
            pass
        if not FORWARD_HOST_RE.match(v.lower()):
            raise ValueError("a host name or an IP address, without scheme, port or path")
        return v.lower()

    @field_validator("vm")
    @classmethod
    def _vm(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if v and not NAME_RE.match(v):
            raise ValueError(f"not a machine name: {v!r}")
        return v or None

    @field_validator("certificate")
    @classmethod
    def _certificate(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if not v:
            return None
        if v.startswith(OWN_CERT_PREFIX):
            ref = v[len(OWN_CERT_PREFIX):].strip()
            if not ref or len(ref) > 255 or any(ord(c) < 32 for c in ref):
                raise ValueError("npm:<id> or npm:<name> of a certificate on the proxy")
            return OWN_CERT_PREFIX + ref
        if not VAULT_NAME_RE.match(v):
            raise ValueError("the name of a certificate in the secret store, or npm:<id or name> for one "
                             "the proxy holds itself")
        return v

    @field_validator("access_list")
    @classmethod
    def _access_list(cls, v: str | None) -> str | None:
        return (v or "").strip() or None

    @model_validator(mode="after")
    def _check(self) -> ProxyHostSpec:
        if bool(self.forward_host) == bool(self.vm):
            raise ValueError("give exactly one target: forward_host (a host name or address) or vm (a machine)")
        # the same rules the proxy applies itself: it would switch these off silently
        if not self.certificate and (self.ssl_forced or self.http2):
            raise ValueError("ssl_forced and http2 need a certificate")
        if self.hsts and not self.ssl_forced:
            raise ValueError("hsts needs ssl_forced")
        if self.hsts_subdomains and not self.hsts:
            raise ValueError("hsts_subdomains needs hsts")
        return self

    @property
    def key(self) -> str:
        return domain_key(self.domains)

    @property
    def store_certificate(self) -> str | None:
        """The secret-store entry this host's certificate comes from, if it does."""
        c = self.certificate
        return c if c and not c.startswith(OWN_CERT_PREFIX) else None


class ProxyConfig(BaseModel):
    """The config of a proxy connection: the proxy hosts Proxer wants on it."""
    model_config = ConfigDict(extra="forbid")
    proxy_hosts: list[ProxyHostSpec] = Field(
        default_factory=list, description="Proxy hosts Proxer manages on this proxy, besides the steps proxy-host of "
                                          "jobs. A host that is in neither place is never changed.")

    @model_validator(mode="after")
    def _unique(self) -> ProxyConfig:
        keys: set[str] = set()
        seen: set[str] = set()
        for h in self.proxy_hosts:
            if h.key in keys:
                raise ValueError(f"proxy_hosts: the proxy host {h.key} is listed twice")
            keys.add(h.key)
            for d in h.domains:
                if d in seen:
                    raise ValueError(f"proxy_hosts: the domain {d} is in more than one proxy host")
                seen.add(d)
        return self


@dataclass
class ProxyHost:
    """A proxy host as it is on the proxy. ``unmapped`` names settings it has that a ProxyHostSpec cannot
    hold (custom locations, ...); Proxer leaves those as they are."""
    id: int
    domains: list[str]
    scheme: str = "http"
    forward_host: str = ""
    forward_port: int = 80
    certificate_id: int = 0  # 0 = none
    access_list_id: int = 0  # 0 = none
    flags: dict[str, bool] = field(default_factory=dict)  # by the names in FLAGS
    advanced_config: str = ""
    enabled: bool = True
    marked: bool = False  # carries Proxer's marker
    unmapped: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def key(self) -> str:
        return domain_key(self.domains)


@dataclass(frozen=True)
class ProxyCert:
    """A certificate on the proxy. ``custom``: uploaded (the proxy does not renew it); otherwise the
    proxy issued it itself. Never holds key material."""
    id: int
    name: str
    custom: bool
    domains: tuple[str, ...] = ()
    expires: float | None = None  # epoch seconds

    @property
    def secret(self) -> str | None:
        """The secret-store entry a certificate uploaded by Proxer came from."""
        return self.name[len(CERT_PREFIX):] if self.custom and self.name.startswith(CERT_PREFIX) else None


@dataclass
class HostWrite:
    """What create_host/update_host send: every field a ProxyHostSpec holds, resolved."""
    domains: list[str]
    scheme: str
    forward_host: str
    forward_port: int
    certificate_id: int
    access_list_id: int
    flags: dict[str, bool]
    advanced_config: str
    enabled: bool


class ProxyProvider(Provider):
    """Capability "proxy"."""
    capabilities: ClassVar[frozenset[str]] = frozenset({"proxy"})
    Config: ClassVar[type[BaseModel]] = ProxyConfig

    def list_hosts(self) -> list[ProxyHost]:
        raise NotImplementedError

    def create_host(self, host: HostWrite) -> ProxyHost:
        """Create the host with Proxer's marker; returns it as the proxy stored it."""
        raise NotImplementedError

    def update_host(self, old: ProxyHost, host: HostWrite) -> None:
        """Change ``old`` (as listed) into ``host`` and set the marker. Settings a HostWrite does not hold
        stay as they are."""
        raise NotImplementedError

    def delete_host(self, host: ProxyHost) -> None:
        """Remove the host. Removing one that is gone already is not an error."""
        raise NotImplementedError

    def list_certificates(self) -> list[ProxyCert]:
        raise NotImplementedError

    def upload_certificate(self, name: str, certificate: str, key: str, chain: str | None) -> ProxyCert:
        """Store a certificate with its private key as a new custom certificate called ``name``."""
        raise NotImplementedError

    def delete_certificate(self, cert: ProxyCert) -> bool:
        """Remove a certificate. False when the proxy keeps it because something still uses it; gone
        already is not an error."""
        raise NotImplementedError

    def list_access_lists(self) -> dict[int, str]:
        """id -> name of the access lists the credentials can see."""
        raise NotImplementedError

    def other_hosts(self) -> list[dict[str, Any]]:
        """What the proxy serves besides proxy hosts ([{kind, id, domains}]): never imported or changed,
        only listed so an import can say what it leaves out."""
        return []
