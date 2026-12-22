"""The address of an app: its DNS record, its proxy host and its certificate.

An app that has an address (``address`` in apps/<id>.yaml, models.AppAddress) wants a record on a DNS connection
and a host on a proxy connection. Both are worked out on every read, like the records of the machines, and written
into no connection: ``records`` and ``hosts`` give dns.py and proxy.py what they add to a connection's own entries. An
entry of the connection with the same name wins. The rules of ownership are theirs and hold here too: what Proxer did
not create is a conflict until a person takes it over.

What cannot be worked out right now (a machine without a known address, a set that does not load) carries an
``error``: it is not set up, and what is there for it is not removed either.

``Publisher`` sets up or takes down the address of one app and leaves everything else on the connections alone. Where
an app has been published is in ``.proxer/apps.json``, so a changed address takes the old one away.
"""
from __future__ import annotations

import ipaddress
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from ..integrations import IntegrationError, open_provider, parse_config, provider_class
from ..integrations.dns import DnsConfig, DnsProvider, Record, check_record, in_zone
from ..integrations.proxy import OWN_CERT_PREFIX, ProxyConfig, ProxyHostSpec
from ..models import NEW_CERTIFICATE, App, Certificate, Integration, Machine
from . import Reporter
from .appsets import AppSetError

log = logging.getLogger(__name__)
Address = Callable[[Machine], str | None]


@dataclass(frozen=True)
class AppRecord:
    """The DNS record an app wants."""
    app: str
    name: str
    record: Record | None = None
    error: str = ""


@dataclass(frozen=True)
class AppHost:
    """The proxy host an app wants."""
    app: str
    name: str
    spec: ProxyHostSpec
    error: str = ""


def configs(store: Any, kind: type) -> list[tuple[Integration, Any]]:
    """The enabled connections of one kind (DnsConfig, ProxyConfig) with their settings."""
    out = []
    for integ in store.list_integrations():
        try:
            cfg = parse_config(provider_class(integ), integ.config)
        except IntegrationError as e:
            log.debug("connection %s left out: %s", integ.id, e)
            continue
        if integ.enabled and isinstance(cfg, kind):
            out.append((integ, cfg))
    return out


def _target(store: Any, app: App, address: Address) -> tuple[str, str]:
    """(where the app's name points, why that is not known)."""
    a = app.address
    if a.target:
        return a.target, ""
    if a.proxy:
        integ = store.get_integration(a.proxy)
        if integ is None:
            return "", f"there is no connection '{a.proxy}'"
        host = urlsplit(integ.endpoint).hostname or ""
        local = host == "localhost" or _is_ip(host) and ipaddress.ip_address(host).is_loopback
        if not host or local or not _is_ip(host) and "." not in host:
            return "", (f"the connection '{a.proxy}' is reached as '{host}', which other computers cannot use: say "
                        "where the name should point (address.target)")
        return host, ""
    vm = store.try_machine(app.machine)
    ip = address(vm) if vm else None
    return (ip, "") if ip else ("", f"Proxer does not know the address of {app.machine} yet")


def _is_ip(v: str) -> bool:
    try:
        ipaddress.ip_address(v)
    except ValueError:
        return False
    return True


ADDRESS_CHECK = "Address"


def check_of(store: Any, app: App, address: Address) -> dict[str, Any] | None:
    """The service check of the app's address: asked on the app's machine, by the name and through the proxy, without
    DNS. A home network often cannot reach its own public address, which says nothing about the application."""
    a = app.address
    if not a.name or not a.proxy:
        return None  # without a proxy the checks of the modules ask the same
    integ = store.get_integration(a.proxy)
    host = (urlsplit(integ.endpoint).hostname or "") if integ else ""
    if host == "localhost" or _is_ip(host) and ipaddress.ip_address(host).is_loopback:
        host = _target(store, app, address)[0]
    if not host:
        return None
    cert = certificate_of(store, app)
    return {"name": ADDRESS_CHECK, "http": f"{'https' if a.certificate else 'http'}://{a.name}/", "address": host,
            "expect": ["2xx", "3xx", "4xx"], "verify": bool(cert and not cert.staging)}


def record_of(store: Any, app: App, address: Address) -> AppRecord:
    value, error = _target(store, app, address)
    if error:
        return AppRecord(app.id, app.address.name, error=error)
    kind = ("AAAA" if ":" in value else "A") if _is_ip(value) else "CNAME"
    if why := check_record(app.address.name, kind, value):
        return AppRecord(app.id, app.address.name, error=why)
    return AppRecord(app.id, app.address.name, Record(app.address.name, kind, value).normalized())


def host_of(store: Any, app: App) -> AppHost:
    a = app.address
    data: dict[str, Any] = {"domains": [a.name], "vm": app.machine, "certificate": a.certificate or None,
                            "access_list": a.access_list, "ssl_forced": bool(a.certificate),
                            "http2": bool(a.certificate)}
    try:
        port, publish = store.app_port(app)
    except AppSetError as e:
        return AppHost(app.id, a.name, ProxyHostSpec(**data, forward_port=1), str(e))
    extra = []
    if publish.max_upload_mb is not None:
        extra.append(f"client_max_body_size {publish.max_upload_mb}m;")
    if publish.timeout_seconds:
        extra += [f"proxy_read_timeout {publish.timeout_seconds}s;", f"proxy_send_timeout {publish.timeout_seconds}s;"]
    return AppHost(app.id, a.name, ProxyHostSpec(**data, forward_port=port, scheme=publish.scheme,
                                                 websockets=publish.websockets, advanced_config="\n".join(extra)))


def records(store: Any, connection: str, address: Address, without: str = "") -> list[AppRecord]:
    """What the apps want on a DNS connection."""
    return [record_of(store, a, address) for a in store.list_apps()
            if a.id != without and a.address.name and a.address.dns == connection]


def hosts(store: Any, connection: str, without: str = "") -> list[AppHost]:
    """What the apps want on a proxy connection."""
    return [host_of(store, a) for a in store.list_apps()
            if a.id != without and a.address.name and a.address.proxy == connection]


# --- what is there already --------------------------------------------------------------------------------
def covers(names: Iterable[str], name: str) -> bool:
    """Whether a certificate for ``names`` is good for ``name``. A wildcard stands for one label."""
    return name in names or f"*.{name.partition('.')[2]}" in names


def look(store: Any, app: App, address: Address, actor: str) -> dict[str, Any]:
    """What is under the app's address on its connections right now, and what setting it up would do there. Reads
    only. {dns: item | None, proxy: item | None, problems: [text]}; an item is one of a check (dns.py, proxy.py),
    with ``status`` ok, create, update or conflict."""
    from .dns import Wanted as WantedRecord
    from .dns import diff as dns_diff
    from .dns import owned_set
    from .proxy import ProxyRunner, desired_hosts, owned_hosts
    from .proxy import diff as proxy_diff

    a, out, problems = app.address, {"dns": None, "proxy": None}, []
    if a.name and a.dns:
        want = record_of(store, app, address)
        if want.record is None:
            problems.append(f"DNS: {want.error}")
        else:
            try:
                with open_provider(store, store.vault, a.dns, actor) as p:
                    assert isinstance(p, DnsProvider)
                    have = p.list_records(p.config.zone)
                    items, _ = dns_diff([WantedRecord(want.record, f"app:{app.id}")], have,
                                        owned_set(store.integration_state(a.dns)), p.ttl_types)
                out["dns"] = items[0]
            except IntegrationError as e:
                problems.append(f"DNS: {a.dns}: {e}")
    if a.name and a.proxy:
        host = host_of(store, app)
        secret = host.spec.store_certificate
        # one that is still to be issued cannot be compared
        if a.certificate == NEW_CERTIFICATE or secret and not store.vault.exists(secret):
            host = AppHost(host.app, host.name, host.spec.model_copy(update={
                "certificate": None, "ssl_forced": False, "http2": False}), host.error)
        try:
            integ = store.get_integration(a.proxy)
            if integ is None:
                raise IntegrationError(f"no connection '{a.proxy}'", kind="config")
            runner = ProxyRunner(store, address, actor)
            with runner.open(integ) as provider:
                state = store.integration_state(a.proxy)
                wanted = desired_hosts(ProxyConfig(), store.list_machines(), address, [host])
                there, lookups = runner.read(provider, wanted, state)
                items, _ = proxy_diff(wanted, there, owned_hosts(state), lookups)
            item = items[0]
            holder = next((h for h in there if h.id == item["id"]), None)
            item["others"] = sorted(set(holder.domains) - {a.name}) if holder else []
            item["access_list"] = (lookups.access_lists or {}).get(holder.access_list_id) if holder else None
            out["proxy"] = item
            if item["status"] == "error":
                problems.append(f"Proxy: {item['note']}")
        except IntegrationError as e:
            problems.append(f"Proxy: {a.proxy}: {e}")
    return {**out, "problems": problems}


def conflicts(found: dict[str, Any]) -> list[str]:
    """What stands in the way of an address, in words (from ``look``)."""
    out = []
    if (d := found["dns"]) and d["status"] == "conflict":
        out.append(f"the DNS server has {d['name']} as {d['have']} already, and Proxer did not create it")
    if (p := found["proxy"]) and p["status"] == "conflict":
        what = ", ".join(c["field"] for c in p["changes"])
        out.append("the proxy has a host with this name already, and Proxer did not create it"
                   + (f" (other settings: {what})" if what else ""))
    return out


def take_over(store: Any, app: App, address: Address, actor: str, found: dict[str, Any]) -> None:
    """Make what ``look`` found under the address of a saved app Proxer's own. Changes nothing on the connections."""
    from .dns import adopt as adopt_record
    from .proxy import adopt as adopt_host

    a = app.address
    if (d := found["dns"]) and d["status"] == "conflict":
        adopt_record(store, address, a.dns, a.name, d.get("have_type") or d["type"], d["have"], actor)
    if (p := found["proxy"]) and p["status"] == "conflict":
        adopt_host(store, address, a.proxy, p["id"], [a.name, *p["others"]], actor)


def offers(store: Any, name: str, address: Address, actor: str) -> dict[str, Any]:
    """What an address can use: DNS and proxy connections and certificates. With a ``name`` the connections are asked
    what they have for it; without one nothing is asked."""
    from .proxy import ProxyRunner

    out: dict[str, Any] = {"dns": [], "proxy": [], "certificates": [], "new_certificate": []}
    for integ, cfg in configs(store, DnsConfig):
        if name and not in_zone(name, cfg.zone):
            continue
        row: dict[str, Any] = {"connection": integ.id, "zone": cfg.zone, "have": [], "error": ""}
        if name:
            wild = f"*.{name.partition('.')[2]}"
            try:
                with open_provider(store, store.vault, integ.id, actor) as p:
                    assert isinstance(p, DnsProvider)
                    row["have"] = [{"name": r.name, "type": r.type, "value": r.value}
                                   for r in p.list_records(cfg.zone) if r.name in (name, wild)]
            except IntegrationError as e:
                row["error"] = str(e)
        out["dns"].append(row)
        if "txt" in provider_class(integ).capabilities:
            out["new_certificate"].append({"dns": integ.id, "zone": cfg.zone})
    for integ, _ in configs(store, ProxyConfig):
        row = {"connection": integ.id, "address": urlsplit(integ.endpoint).hostname, "host": None, "error": ""}
        if name:
            runner = ProxyRunner(store, address, actor)
            try:
                with runner.open(integ) as provider:
                    there = provider.list_hosts()
                    certs = provider.list_certificates()
                hit = next((h for h in there if name in h.domains), None)
                if hit:
                    row["host"] = {"id": hit.id, "domains": hit.domains, "enabled": hit.enabled,
                                   "target": f"{hit.scheme}://{hit.forward_host}:{hit.forward_port}"}
                # an upload of Proxer's own is in the list of the secret store below
                out["certificates"] += [{"certificate": f"{OWN_CERT_PREFIX}{c.id}", "name": c.name, "proxy": integ.id,
                                         "domains": list(c.domains), "expires": c.expires}
                                        for c in certs if c.secret is None and covers(c.domains, name)]
            except IntegrationError as e:
                row["error"] = str(e)
        out["proxy"].append(row)
    for e in store.vault.list() if name else []:
        names = (e.get("info") or {}).get("dns_names") or []
        if e.get("kind") == "certificate" and covers(names, name):
            out["certificates"].insert(0, {"certificate": e["name"], "name": e["name"], "proxy": None,
                                           "domains": names, "expires": (e.get("info") or {}).get("not_after")})
    return out


# --- the run ------------------------------------------------------------------------------------------------
def certificate_of(store: Any, app: App) -> Certificate | None:
    """The certificate definition that fills the secret the app uses."""
    want = app.address.certificate
    return next((c for c in store.list_certificates() if c.secret_name == want), None) if want else None


class Publisher:
    """Sets up or takes down the address of one app. Nothing else on its connections changes."""

    def __init__(self, engine: Any, r: Reporter, actor: str):
        self.engine, self.store, self.r, self.actor = engine, engine.store, r, actor

    def _places(self, app: App) -> set[tuple[str, str, str]]:
        a = app.address
        return {(kind, conn, a.name) for kind, conn in (("proxy", a.proxy), ("dns", a.dns)) if a.name and conn}

    def _known(self, app_id: str) -> set[tuple[str, str, str]]:
        return {(p["kind"], p["connection"], p["name"]) for p in self.store.app_places(app_id)}

    def _save(self, app_id: str, places: set[tuple[str, str, str]]) -> None:
        self.store.save_app_places(app_id, [{"kind": k, "connection": c, "name": n} for k, c, n in sorted(places)])

    def up(self, app: App) -> bool:
        """The certificate, then the proxy host, then the DNS record; what an earlier address left goes away."""
        want, before = self._places(app), self._known(app.id)
        if not want and not before:
            return True
        cert = certificate_of(self.store, app)
        if cert and not self.store.vault.exists(cert.secret_name):
            self.r.log(f"… certificate {cert.id} for {', '.join(cert.domains)}")
            if not self.engine.certificates(self.r, cert.id):
                self.r.log(f"✘ {app.address.name}: the certificate could not be issued")
                return False
        self._save(app.id, want | before)
        return self._go(app, want, before - want, "")

    def renew(self, app: App) -> bool:
        """Bring the app's certificate from the secret store to a proxy that has its host already."""
        place = ("proxy", app.address.proxy, app.address.name)
        return place not in self._known(app.id) or self._go(app, {place}, set(), "", self._known(app.id))

    def down(self, app: App) -> bool:
        return self._go(app, set(), self._known(app.id) | self._places(app), app.id)

    def _go(self, app: App, want: set[tuple[str, str, str]], drop: set[tuple[str, str, str]], without: str,
            known: set[tuple[str, str, str]] | None = None) -> bool:
        from .dns import DnsRunner
        from .proxy import ProxyRunner

        ok, left = True, want | drop | (known or set())
        # first what is wanted, the proxy before the name that points to it; what goes, the other way round
        todo = [(p, True) for p in sorted(want, reverse=True)] + [(p, False) for p in sorted(drop)]
        for (kind, conn, name), wanted in todo:
            if not wanted and want and not ok:
                self.r.log(f"! {name} on {conn} stays until the new address works")
                continue
            integ = self.store.get_integration(conn)
            if integ is None:
                self.r.log(f"{'✘' if wanted else '!'} {name}: there is no connection '{conn}' any more"
                           + ("" if wanted else ", so nothing was removed there"))
                ok = ok and not wanted
                left.discard((kind, conn, name))
                continue
            runner = (ProxyRunner if kind == "proxy" else DnsRunner)(self.store, self.engine.address, self.actor)
            report = runner.one(self.r, integ, True, only={name}, without=without)
            item = next((i for i in report["items"] if name in (i.get("domains") or [i.get("name")])
                         and i["status"] != "foreign"), None)
            if wanted and (item is None or item["status"] != "ok"):
                why = (item or {}).get("note") or report["error"] or \
                    next((n["note"] for n in report.get("notes") or [] if n.get("name") == name), "") or "not set up"
                self.r.log(f"✘ {name} on {conn}: {why}")
                ok = False
            elif not wanted and (item and item["status"] == "delete" or report["items"] == [] and report["error"]):
                self.r.log(f"✘ {name} on {conn}: could not be removed")
                ok = False
            elif not wanted:
                left.discard((kind, conn, name))
        self._save(app.id, left)
        return ok
