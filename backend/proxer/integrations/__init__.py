"""Integrations: external applications Proxer manages over their API (DNS servers first).

A *connection* is a workspace file ``integrations/<id>.yaml`` (model ``Integration``): the endpoint,
a reference to the credentials in the secret store, TLS options and the provider's ``config``.
A *provider* is a class in this package that speaks one product's API. What a provider can do is its
``capabilities``:

    dns     list, create, update and delete A, AAAA and CNAME records (class DnsProvider, dns.py)
    txt     additionally set and remove TXT records (class TxtProvider; for ACME DNS-01)
    proxy   list, create, update and delete proxy hosts and custom certificates of a reverse proxy
            (class ProxyProvider, proxy.py; provider npm = Nginx Proxy Manager)
    nas     read a NAS (pools, disks, alerts), create and change datasets, volumes, NFS and SMB shares
            (class NasProvider, nas.py; provider truenas)
    backup  a datastore of a backup server: its state, retention, garbage collection and verification
            (provider pbs = Proxmox Backup Server, pbs.py)
    apps    list the applications another system deploys, with their state and version (class AppsProvider,
            apps.py; provider deployz). It only reads
    energy  what smart plugs measure: power now, energy of the past (class EnergyProvider, energy.py; provider
            homeassistant). It only reads
    watch   nothing but answer: a web address or a TCP port (provider web, web.py)

The contract other parts of Proxer code against is in this file: ``Provider``, ``provider_types()``,
``open_provider()``, ``txt_provider()``, ``capabilities_of()`` and ``IntegrationError``. The HTTP rules
(timeouts, no redirects, readable TLS and permission errors) are in http.py.
"""
from __future__ import annotations

import logging
from typing import Any, ClassVar, Literal

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from ..models import Integration

log = logging.getLogger(__name__)
# Tests put an httpx.MockTransport here: open_provider() uses it when no transport is passed.
TEST_TRANSPORT: httpx.BaseTransport | None = None


class IntegrationError(Exception):
    """A problem with a connection. The message is safe to log and to show: it never contains
    credentials. ``kind``: tls, auth, permission, not_found, timeout, connect, redirect, rate, http, api
    (the product refused or answered oddly) or config (the connection itself is not usable)."""

    def __init__(self, message: str, kind: str = "api", status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


class NoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Provider:
    """One product's API. Subclasses set the class attributes and implement test()."""
    type: ClassVar[str] = ""  # "pihole", "technitium", ...
    label: ClassVar[str] = ""  # shown in the UI
    capabilities: ClassVar[frozenset[str]] = frozenset()  # e.g. {"dns"}, {"dns", "txt"}, later {"proxy"}
    products: ClassVar[str] = ""  # supported products and versions, for the docs and the UI
    Config: ClassVar[type[BaseModel]] = NoConfig  # provider-specific config (Integration.config)
    # What the UI shows next to the form (extras; not part of the contract other code relies on).
    credentials_help: ClassVar[str] = ""  # what the secret (and the user name) must be
    permissions: ClassVar[str] = ""  # the rights the credentials need on the product
    needs_username: ClassVar[bool] = False
    token: ClassVar[bool] = False  # the secret is an API token or key, no password
    default_endpoint: ClassVar[str] = ""  # an example or the fixed address of a cloud service
    https_only: ClassVar[bool] = False  # a plain http endpoint is refused before anything is sent
    schemes: ClassVar[tuple[str, ...]] = ("http", "https")  # "tcp": tcp://host:port
    takes_credentials: ClassVar[bool] = True
    # What installs this product from the hub: the UI offers "Already running? Connect it" beside it.
    hub_modules: ClassVar[tuple[str, ...]] = ()
    hub_app_sets: ClassVar[tuple[str, ...]] = ()

    def __init__(self, integration: Integration, secret: str | None, username: str | None,
                 transport: httpx.BaseTransport | None = None):
        self.integration = integration
        self.secret = secret
        self.username = username
        self.transport = transport
        self.config: Any = parse_config(type(self), integration.config)

    @classmethod
    def secret_is(cls, username: str) -> Literal["password", "token"]:
        """What the secret of a connection with this user name is."""
        return "token" if cls.token else "password"

    def test(self) -> str:
        """One line like "Pi-hole v6.1 reachable"; raises IntegrationError."""
        raise NotImplementedError

    def close(self) -> None:
        pass

    def __enter__(self) -> Provider:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


_REGISTRY: dict[str, type[Provider]] = {}


def register(cls: type[Provider]) -> type[Provider]:
    """Class decorator: make a provider known under its ``type``."""
    if not cls.type:
        raise ValueError(f"{cls.__name__} has no type")
    _REGISTRY[cls.type] = cls
    return cls


def provider_types() -> dict[str, type[Provider]]:
    """Every provider by its type id."""
    return dict(_REGISTRY)


def parse_config(cls: type[Provider], config: dict[str, Any] | None) -> BaseModel:
    """The provider's config model for a connection's ``config``; IntegrationError names what is wrong."""
    try:
        return cls.Config.model_validate(config or {})
    except ValidationError as e:
        msgs = [f"{'.'.join(map(str, err['loc'])) or 'config'}: {err['msg']}" for err in e.errors()]
        raise IntegrationError("config: " + "; ".join(msgs), kind="config") from None


def provider_class(integration: Integration) -> type[Provider]:
    cls = _REGISTRY.get(integration.type)
    if cls is None:
        raise IntegrationError(f"connection '{integration.id}': unknown type '{integration.type}' (known: "
                               f"{', '.join(sorted(_REGISTRY))})", kind="config")
    return cls


def _check_endpoint(cls: type[Provider], integration: Integration) -> None:
    if integration.endpoint.split(":")[0].lower() not in cls.schemes:
        raise IntegrationError(f"endpoint: {cls.label} needs an http:// or https:// address", kind="config")
    if cls.https_only and not integration.endpoint.lower().startswith("https://"):
        raise IntegrationError(f"endpoint: {cls.label} needs an https:// address: over plain http the credentials "
                               "would cross the network unencrypted", kind="config")


def check_integration(integration: Integration) -> Integration:
    """Validate a connection against its provider and return it with the config normalized (defaults
    filled in). Raises IntegrationError."""
    cls = provider_class(integration)
    _check_endpoint(cls, integration)
    cfg = parse_config(cls, integration.config)
    if not cls.takes_credentials and (integration.credentials.secret or integration.credentials.username):
        raise IntegrationError(f"credentials: {cls.label} takes none, it is only watched", kind="config")
    if cls.needs_username and integration.credentials.secret and not integration.credentials.username:
        raise IntegrationError(f"credentials.username: {cls.label} logs in with a user name and a password",
                               kind="config")
    return integration.model_copy(update={"config": cfg.model_dump(mode="json", exclude_none=True)})


def capabilities_of(store: Any, integration_id: str) -> frozenset[str]:
    """What the connection can do ("dns", "txt", ...), without reading any secret. IntegrationError when
    there is no such connection or its type is unknown."""
    return provider_class(_get(store, integration_id)).capabilities


def _get(store: Any, integration_id: str) -> Integration:
    try:
        integration = store.get_integration(integration_id)
    except Exception as e:  # noqa: BLE001 - a hand-edited file that does not load
        raise IntegrationError(f"connection '{integration_id}' does not load: {str(e).splitlines()[0][:200]}",
                               kind="config") from None
    if integration is None:
        raise IntegrationError(f"no connection '{integration_id}' (integrations/{integration_id}.yaml)",
                               kind="config")
    return integration


def instantiate(integration: Integration, secret: str | None, username: str | None = None,
                transport: httpx.BaseTransport | None = None) -> Provider:
    """A provider for a connection that need not be saved (the editor's test button)."""
    cls = provider_class(integration)
    _check_endpoint(cls, integration)
    return cls(integration, secret, username if username is not None else integration.credentials.username,
               transport or TEST_TRANSPORT)


def open_provider(store: Any, vault: Any, integration_id: str, actor: str | None,
                  transport: httpx.BaseTransport | None = None) -> Provider:
    """The provider of a saved connection, ready to use; close() it afterwards. Reads the credentials
    from the secret store (audited as ``actor``; None = not audited, for what asks every few minutes) and refuses
    disabled connections, a missing secret and a secret whose environment jobs may not use."""
    integration = _get(store, integration_id)
    if not integration.enabled:
        raise IntegrationError(f"connection '{integration_id}' is disabled", kind="config")
    cls = provider_class(integration)
    secret = None
    name = integration.credentials.secret
    if name and cls.takes_credentials:
        meta = vault.meta(name)
        if meta is None:
            raise IntegrationError(f"connection '{integration_id}': no secret named '{name}' in the secret store",
                                   kind="config")
        env = vault.env(meta.get("env") or "default")
        if env is not None and not env.get("jobs"):
            raise IntegrationError(f"connection '{integration_id}': the secret '{name}' is in the environment "
                                   f"'{env.get('id')}', which jobs may not use", kind="config")
        secret = vault.get(name, actor=actor)
    return instantiate(integration, secret, transport=transport)


def txt_provider(store: Any, vault: Any, integration_id: str, actor: str) -> TxtProvider:
    """A provider that can set TXT records (capability "txt"), else IntegrationError."""
    cls = provider_class(_get(store, integration_id))
    if "txt" not in cls.capabilities:
        raise IntegrationError(f"connection '{integration_id}' ({cls.label}) cannot set TXT records", kind="config")
    p = open_provider(store, vault, integration_id, actor)
    assert isinstance(p, TxtProvider)
    return p


def describe_types() -> list[dict[str, Any]]:
    """What GET /api/integrations/types returns: every provider with its config schema."""
    return [{"type": c.type, "label": c.label, "capabilities": sorted(c.capabilities), "products": c.products,
             "credentials_help": c.credentials_help, "permissions": c.permissions,
             "needs_username": c.needs_username, "default_endpoint": c.default_endpoint, "https_only": c.https_only,
             "schemes": list(c.schemes), "takes_credentials": c.takes_credentials,
             "hub_modules": list(c.hub_modules), "hub_app_sets": list(c.hub_app_sets),
             "config_schema": c.Config.model_json_schema()}
            for c in sorted(_REGISTRY.values(), key=lambda c: c.label.lower())]


from . import adguard, cloudflare, deployz, homeassistant, npm, pbs, pihole, technitium, truenas, unifi, web  # noqa: E402, F401
from .dns import MARKER, DnsConfig, DnsProvider, Record, TxtProvider  # noqa: E402

__all__ = ["MARKER", "DnsConfig", "DnsProvider", "IntegrationError", "Provider", "Record", "TxtProvider",
           "capabilities_of", "check_integration", "describe_types", "instantiate", "open_provider",
           "parse_config", "provider_class", "provider_types", "register", "txt_provider"]
