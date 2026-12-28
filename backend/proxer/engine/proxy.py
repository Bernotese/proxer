"""Proxy hosts on a reverse proxy (Nginx Proxy Manager): what a proxy connection should hold, how that
differs from what it holds, the apply, and the import of what is there already.

The desired state has two places: steps ``proxy-host`` of job definitions, one host each, and the connection
(``integrations/<id>.yaml``, ``config.proxy_hosts``), where everything was before there were such steps.
``wanted_hosts`` joins the two; a step wins. A host that nothing wants any more goes with the next ``proxy-apply``,
also when its job was deleted. A host's
target is a literal ``forward_host`` or a machine (``vm``), whose address is looked up like the DNS
records for machines do (static address, else the address Proxer last saw; unknown = an error of that
host, never a guess). Its ``certificate`` is none, a certificate the proxy holds itself (``npm:<id or
name>``) or the name of a secret-store entry of kind certificate.

Identity and ownership. A proxy host is identified by its set of domain names. Proxer changes and
deletes only hosts it owns: those it created, took over or imported, kept in ``.proxer/integrations.json``
(``proxy_hosts``: the product's id plus the domains), and those that carry its marker in the host's
``meta``. For every wanted host the diff says:

    ok        the host exists with the wanted settings (a foreign one stays foreign)
    create    no host has any of these domains
    update    a host Proxer owns differs (also: it has some of the domains, so it is renamed)
    conflict  a host Proxer does not own has these domains (or some of them) with other settings; it is
              left alone until the user takes it over (adopt)
    error     the wanted host cannot be worked out (unknown machine or address, certificate, access list)
    delete    a host Proxer owns that is no longer wanted
    foreign   any other proxy host (shown for orientation, never touched)

Certificates from the secret store are uploaded as custom certificates named ``proxer:<secret name>``.
Which upload belongs to which version is in the state (``proxy_certs``: id, fingerprint, expiry). When
the store holds another certificate than the one uploaded, an apply uploads the new one, moves the hosts
to it and removes the superseded upload once no host uses it. Key material is passed to the provider and
nowhere else: it is never logged, never put into a report or an event.

A repeated apply changes nothing: an existing host with the wanted settings is ``ok``.
"""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from ..connectionchecks import heard_by_run, target_of
from ..integrations import IntegrationError, open_provider, parse_config, provider_class
from ..integrations.proxy import (
    CERT_PREFIX,
    FLAGS,
    OWN_CERT_PREFIX,
    HostWrite,
    ProxyCert,
    ProxyConfig,
    ProxyHost,
    ProxyHostSpec,
    ProxyProvider,
    domain_key,
)
from ..models import Integration, JobDef, Machine, PipelineStep
from . import NullReporter, Reporter, publish
from .declared import Home, is_there, job_steps, replace_options, steps_of, targets

log = logging.getLogger(__name__)
MAX_FOREIGN = 500  # foreign hosts kept in a report
PENDING = -1  # certificate id of an upload a check only announces
EXPIRY_SLACK = 86400.0  # NPM reports the expiry in its own time zone: a day of tolerance when matching
PEM_CERT_RE = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.S)
STATUSES = ("ok", "create", "update", "conflict", "error", "delete", "foreign")
HOST_STEP = "proxy-host"
HOSTS_JOB = "proxy-hosts"  # where a host goes that is made on a page or imported
HOSTS = Home(HOSTS_JOB, "Proxy hosts", "One step per proxy host. Can run again at any time.", "Proxy hosts",
             (HOST_STEP,))


# --- what jobs want ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class JobHost:
    """A step ``proxy-host`` of a job definition."""
    job: str
    step: str
    spec: ProxyHostSpec


def job_hosts(store: Any, connection: str) -> list[JobHost]:
    return [JobHost(j, st.name, ProxyHostSpec.model_validate(st.options))
            for j, st in job_steps(store, HOST_STEP, connection)]


def hosts_of(jd: JobDef, connection: str) -> list[JobHost]:
    return [JobHost(j, st.name, ProxyHostSpec.model_validate(st.options))
            for j, st in steps_of(jd, HOST_STEP, connection)]


def certificates_of(jd: JobDef) -> list[tuple[str, str]]:
    """The certificates of the secret store that a job's hosts use: (connection, name)."""
    return [(conn, h.spec.store_certificate) for conn in targets(jd, HOST_STEP) for h in hosts_of(jd, conn)
            if h.spec.store_certificate]


def step_clashes(store: Any, jd: JobDef) -> list[str]:
    """Why the ``proxy-host`` steps of a job to save cannot stand next to what is wanted already: a domain belongs to
    one host."""
    out = []
    for conn in targets(jd, HOST_STEP):
        integ = store.get_integration(conn)
        if integ is None:
            continue
        try:
            cfg = parse_config(provider_class(integ), integ.config)
        except IntegrationError as e:
            out.append(str(e))
            continue
        if not isinstance(cfg, ProxyConfig):
            out.append(f"connection '{conn}' is not a proxy connection")
            continue
        seen = {a.address.name: f"the app {a.id}" for a in store.list_apps() if a.address.proxy == conn}
        seen |= {d: f"the connection {conn}" for s in cfg.proxy_hosts for d in s.domains}
        seen |= {d: f"the job {h.job}" for h in job_hosts(store, conn) if h.job != jd.id for d in h.spec.domains}
        for h in hosts_of(jd, conn):
            out += [f"{h.step}: {seen[d]} has a proxy host for {d} already" for d in h.spec.domains if d in seen]
            seen |= {d: f"the step {h.step}" for d in h.spec.domains}
    return out


def config_clashes(store: Any, connection: str, cfg: ProxyConfig) -> list[str]:
    """The same for a connection to save: what of it a job wants already."""
    mine = {d for s in cfg.proxy_hosts for d in s.domains}
    return [f"the job {h.job} has a proxy host for {d} already" for h in job_hosts(store, connection)
            for d in h.spec.domains if d in mine]


def host_options(spec: ProxyHostSpec) -> dict[str, Any]:
    return spec.model_dump(mode="json", exclude_defaults=True)


def host_step(connection: str, spec: ProxyHostSpec) -> PipelineStep:
    return PipelineStep(name=spec.domains[0][-80:], action=HOST_STEP, target=connection, options=host_options(spec))


def move_to_job(cfg: ProxyConfig, jd: JobDef | None, connection: str) -> tuple[ProxyConfig, JobDef | None, int]:
    """The hosts of a connection as steps of the job ``proxy-hosts``: (what stays in the connection, the job, how
    many moved)."""
    for spec in cfg.proxy_hosts:
        jd = HOSTS.add(jd, host_step(connection, spec))
    return cfg.model_copy(update={"proxy_hosts": []}), jd, len(cfg.proxy_hosts)


# --- wanted hosts ------------------------------------------------------------------------------------
@dataclass
class Wanted:
    spec: ProxyHostSpec
    forward_host: str | None = None  # the target, resolved
    error: str | None = None
    app: str | None = None  # the app it belongs to
    job: str | None = None  # the job whose step wants it; neither: an entry of the connection

    @property
    def key(self) -> str:
        return self.spec.key


def desired_hosts(cfg: ProxyConfig, vms: list[Machine], address: Callable[[Machine], str | None],
                  apps: list[publish.AppHost] | None = None, jobs: list[JobHost] | None = None) -> list[Wanted]:
    """The wanted hosts with their targets resolved. A machine that is unknown or has no known address is
    the host's ``error``. A domain in two places belongs to the first of: ``jobs``, the connection, ``apps`` (the
    hosts of the apps, publish.hosts). Saving refuses that, but a file can be written by hand."""
    by_name = {v.name: v for v in vms}
    out: list[Wanted] = []
    taken: set[str] = set()
    todo: list[Wanted] = []
    for spec, job in [*((h.spec, h.job) for h in jobs or []), *((s, None) for s in cfg.proxy_hosts)]:
        if twice := sorted(taken & set(spec.domains)):
            log.info("the proxy host %s of %s is left out: %s is spoken for", spec.key,
                     f"the job {job}" if job else "the connection", ", ".join(twice))
            continue
        taken |= set(spec.domains)
        todo.append(Wanted(spec, spec.forward_host, job=job))
    for a in apps or []:
        if a.name in taken:
            log.info("the proxy host of the app %s is left out: %s is spoken for", a.app, a.name)
            continue
        taken.add(a.name)
        todo.append(Wanted(a.spec, error=a.error or None, app=a.app))
    for w in todo:
        spec = w.spec
        if w.error:
            out.append(w)
            continue
        if spec.vm:
            vm = by_name.get(spec.vm)
            if vm is None:
                w.error = f"no machine '{spec.vm}' in the workspace"
            else:
                w.forward_host = address(vm)
                if not w.forward_host:
                    w.error = (f"machine {spec.vm} has no known address yet (no static address in the spec and "
                               "Proxer has not seen one)")
        out.append(w)
    return out


def wanted_hosts(store: Any, connection: str, cfg: ProxyConfig, address: Callable[[Machine], str | None],
                 without: str = "") -> list[Wanted]:
    """Everything that is wanted on a connection: by jobs, by its own settings and by apps (but ``without``)."""
    return desired_hosts(cfg, store.list_machines(), address, publish.hosts(store, connection, without),
                         job_hosts(store, connection))


# --- certificates from the secret store --------------------------------------------------------------
@dataclass
class StoreCert:
    """A certificate of the secret store, ready to upload. ``key`` is the private key: never log it."""
    name: str
    certificate: str
    chain: str | None
    fingerprint: str  # SHA-256 of the certificate, hex
    not_after: float
    key: str = field(repr=False, default="")


def load_store_cert(vault: Any, name: str, actor: str | None) -> StoreCert:
    """Read a certificate entry (audited as ``actor``) and check that it can be uploaded. IntegrationError
    (kind config) says what is wrong; the message never contains key material."""
    meta = vault.meta(name)
    if meta is None:
        raise IntegrationError(f"no secret named '{name}' in the secret store", kind="config")
    if meta.get("kind") != "certificate":
        raise IntegrationError(f"the secret '{name}' is a {meta.get('kind')}, not a certificate", kind="config")
    env = vault.env(meta.get("env") or "default")
    if env is not None and not env.get("jobs"):
        raise IntegrationError(f"the certificate '{name}' is in the environment '{env.get('id')}', which jobs "
                               "may not use", kind="config")
    entry = vault.get_entry(name, actor=actor) or {}
    fields = entry.get("fields") or {}
    blocks = PEM_CERT_RE.findall(str(entry.get("value") or ""))
    if not blocks:
        raise IntegrationError(f"the secret '{name}' holds no PEM certificate", kind="config")
    key = str(fields.get("private_key") or "").strip()
    if "PRIVATE KEY-----" not in key:
        raise IntegrationError(f"the certificate '{name}' has no private key (field private_key)", kind="config")
    chain = [b for b in blocks[1:] + PEM_CERT_RE.findall(str(fields.get("chain") or "")) if b != blocks[0]]
    chain = list(dict.fromkeys(chain))
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization

        cert = x509.load_pem_x509_certificate(blocks[0].encode())
        fingerprint = cert.fingerprint(hashes.SHA256()).hex()
        not_after = cert.not_valid_after_utc.timestamp()
        spki = (serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        public = cert.public_key().public_bytes(*spki)
    except (ValueError, TypeError):
        raise IntegrationError(f"the certificate '{name}' cannot be read as a PEM certificate",
                               kind="config") from None
    try:
        private = serialization.load_pem_private_key(key.encode(), None)
    except TypeError:
        raise IntegrationError(f"the private key of '{name}' is encrypted: store it without a passphrase",
                               kind="config") from None
    except Exception:  # noqa: BLE001 - whatever the parser says, the message must not carry the key
        raise IntegrationError(f"the private key of '{name}' cannot be read as a PEM key", kind="config") from None
    if private.public_key().public_bytes(*spki) != public:
        raise IntegrationError(f"the private key of '{name}' does not belong to its certificate", kind="config")
    return StoreCert(name, blocks[0] + "\n", "\n".join(chain) + "\n" if chain else None, fingerprint, not_after,
                     key=key + "\n")


@dataclass
class CertPlan:
    """What happens to one store certificate on the proxy."""
    secret: str
    status: str = "ok"  # ok | upload | replace | error
    id: int | None = None  # the certificate on the proxy that is (or was) current
    store: StoreCert | None = None
    note: str = ""

    def to_json(self) -> dict:
        return {"secret": self.secret, "status": self.status, "id": self.id if (self.id or 0) > 0 else None,
                "fingerprint": self.store.fingerprint if self.store else None,
                "expires": self.store.not_after if self.store else None, "note": self.note}


def cert_state(state: dict) -> dict[str, dict]:
    raw = state.get("proxy_certs")
    return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}


def plan_certs(names: list[str], vault: Any, actor: str | None, certs: list[ProxyCert], known: dict[str, dict]) -> dict[
        str, CertPlan]:
    """For every store certificate the wanted hosts use: is the upload on the proxy the store's current
    version (``ok``), is there none (``upload``) or an older one (``replace``)?"""
    by_id = {c.id: c for c in certs}
    out: dict[str, CertPlan] = {}
    for name in names:
        plan = CertPlan(name)
        out[name] = plan
        try:
            plan.store = sc = load_store_cert(vault, name, actor)
        except IntegrationError as e:
            plan.status, plan.note = "error", str(e)
            continue
        mine = sorted((c for c in certs if c.secret == name), key=lambda c: c.id)
        rec = known.get(name) or {}
        current = by_id.get(int(rec.get("id") or 0))
        if current is not None and current.secret == name:
            plan.id = current.id
            if rec.get("fingerprint") != sc.fingerprint:
                plan.status, plan.note = "replace", "the secret store holds another certificate than the one uploaded"
            continue
        # no usable state: recognise an earlier upload by its name and expiry
        same = [c for c in mine if c.expires is not None and abs(c.expires - sc.not_after) <= EXPIRY_SLACK]
        if same:
            plan.id = same[-1].id
        elif mine:
            plan.id, plan.status = mine[-1].id, "replace"
            plan.note = "the uploaded certificate has another expiry than the one in the secret store"
        else:
            plan.status = "upload"
        if time.time() > sc.not_after:
            plan.note = (plan.note + "; " if plan.note else "") + "the certificate in the secret store has expired"
    return out


# --- diff --------------------------------------------------------------------------------------------
def owned_hosts(state: dict) -> dict[int, set[str]]:
    """id -> domains of the hosts Proxer owns according to the state."""
    out: dict[int, set[str]] = {}
    for o in state.get("proxy_hosts") or []:
        if isinstance(o, dict) and isinstance(o.get("id"), int):
            out[o["id"]] = {str(d) for d in o.get("domains") or []}
    return out


def _owned_list(owned: dict[int, set[str]]) -> list[dict]:
    return [{"id": i, "domains": sorted(d)} for i, d in sorted(owned.items())]


def is_mine(h: ProxyHost, owned: dict[int, set[str]]) -> bool:
    """The marker, or the id from the state as long as the host still has one of the domains it had (an
    id alone could be another host after the proxy was set up anew)."""
    return h.marked or bool(owned.get(h.id, set()) & set(h.domains))


@dataclass
class Step:
    """One change an apply makes."""
    kind: str  # create | update | delete
    write: HostWrite | None = None
    old: ProxyHost | None = None


@dataclass
class Lookups:
    """What a diff needs besides the hosts."""
    certs: list[ProxyCert]
    cert_plans: dict[str, CertPlan]
    access_lists: dict[int, str] | None  # None: the credentials may not read them

    def cert_label(self, cert_id: int) -> str | None:
        if not cert_id:
            return None
        if cert_id == PENDING:
            return "a new upload"
        c = next((c for c in self.certs if c.id == cert_id), None)
        return (c.name or f"#{cert_id}") if c else f"#{cert_id}"

    def certificate_id(self, spec: ProxyHostSpec) -> int:
        ref = spec.certificate
        if not ref:
            return 0
        if ref.startswith(OWN_CERT_PREFIX):
            want = ref[len(OWN_CERT_PREFIX):]
            if want.isdigit():
                if not any(c.id == int(want) for c in self.certs):
                    raise IntegrationError(f"the proxy has no certificate with the id {want}", kind="config")
                return int(want)
            hits = [c for c in self.certs if c.name == want]
            if len(hits) != 1:
                raise IntegrationError(f"the proxy has {'no' if not hits else len(hits)} certificate"
                                       f"{'s' if hits else ''} named '{want}'"
                                       + ("" if not hits else ": use npm:<id>"), kind="config")
            return hits[0].id
        plan = self.cert_plans.get(ref)
        if plan is None or plan.status == "error":
            raise IntegrationError(plan.note if plan else f"certificate '{ref}' was not looked up", kind="config")
        return plan.id if plan.status == "ok" and plan.id else PENDING

    def access_list_id(self, spec: ProxyHostSpec) -> int:
        if not spec.access_list:
            return 0
        if self.access_lists is None:
            raise IntegrationError("the credentials may not read the access lists of the proxy", kind="config")
        hits = [i for i, n in self.access_lists.items() if n == spec.access_list]
        if len(hits) != 1:
            raise IntegrationError(f"the proxy has {'no' if not hits else len(hits)} access list"
                                   f"{'s' if hits else ''} named '{spec.access_list}'", kind="config")
        return hits[0]

    def write(self, w: Wanted) -> HostWrite:
        if w.error or not w.forward_host:
            raise IntegrationError(w.error or "no target", kind="config")
        s = w.spec
        return HostWrite(domains=list(s.domains), scheme=s.scheme, forward_host=w.forward_host,
                         forward_port=s.forward_port, certificate_id=self.certificate_id(s),
                         access_list_id=self.access_list_id(s), flags={f: bool(getattr(s, f)) for f in FLAGS},
                         advanced_config=s.advanced_config, enabled=s.enabled)


def _text(value: str) -> str:
    return "\n".join(line.rstrip() for line in value.replace("\r\n", "\n").strip().split("\n"))


def changes(w: Wanted, write: HostWrite, have: ProxyHost, look: Lookups) -> list[dict]:
    """The settings in which the host on the proxy differs from the wanted one: [{field, have, want}]."""
    out: list[dict] = []

    def add(name: str, a: Any, b: Any) -> None:
        out.append({"field": name, "have": a, "want": b})

    if set(have.domains) != set(write.domains):
        add("domains", sorted(have.domains), sorted(write.domains))
    if have.scheme != write.scheme:
        add("scheme", have.scheme, write.scheme)
    if have.forward_host.lower() != write.forward_host.lower():
        add("forward_host", have.forward_host, write.forward_host)
    if have.forward_port != write.forward_port:
        add("forward_port", have.forward_port, write.forward_port)
    if have.certificate_id != write.certificate_id:
        plan = look.cert_plans.get(w.spec.certificate or "")
        want = w.spec.certificate
        if plan is not None and plan.status in ("upload", "replace"):
            want = f"{want} ({'renewed' if plan.status == 'replace' else 'new upload'})"
        add("certificate", look.cert_label(have.certificate_id), want)
    if have.access_list_id != write.access_list_id:
        names = look.access_lists or {}
        add("access_list", names.get(have.access_list_id) or (f"#{have.access_list_id}" if have.access_list_id
                                                             else None), w.spec.access_list)
    for f in FLAGS:
        if bool(have.flags.get(f)) != bool(write.flags.get(f)):
            add(f, bool(have.flags.get(f)), bool(write.flags.get(f)))
    if _text(have.advanced_config) != _text(write.advanced_config):
        add("advanced_config", "(differs)" if have.advanced_config.strip() else None,
            "(set)" if write.advanced_config.strip() else None)
    if have.enabled != write.enabled:
        add("enabled", have.enabled, write.enabled)
    return out


def _target(scheme: str, host: str | None, port: int) -> str:
    h = host or "?"
    return f"{scheme}://{'[' + h + ']' if ':' in h else h}:{port}"


def diff(wanted: list[Wanted], actual: list[ProxyHost], owned: dict[int, set[str]],
         look: Lookups) -> tuple[list[dict], list[Step]]:
    """Compare wanted and actual hosts. Returns the items for the report and the steps of an apply
    (deletes first, so a domain is free before another host takes it; then updates, then creates)."""
    by_key = {h.key: h for h in actual}
    by_domain = {d: h for h in actual for d in h.domains}
    handled: set[int] = set()
    items: list[dict] = []
    creates: list[Step] = []
    updates: list[Step] = []

    def item(w: Wanted, status: str, have: ProxyHost | None = None, **extra: Any) -> None:
        s = w.spec
        items.append({"key": w.key, "domains": list(s.domains), "status": status,
                      "id": have.id if have else None, "owned": bool(have and is_mine(have, owned)),
                      "target": _target(s.scheme, w.forward_host, s.forward_port), "vm": s.vm,
                      "certificate": s.certificate, "enabled": s.enabled, "changes": [], "note": "", "app": w.app,
                      "job": w.job,
                      "unmapped": list(have.unmapped) if have else [], **extra})

    for w in wanted:
        exact = by_key.get(w.key)
        touching = list({h.id: h for d in w.spec.domains if (h := by_domain.get(d)) is not None}.values())
        try:
            write = look.write(w)
        except IntegrationError as e:
            # whatever has these domains is spoken for: it must not be removed as "no longer wanted"
            handled.update(h.id for h in touching)
            item(w, "error", exact, note=str(e))
            continue
        if exact is not None:
            handled.add(exact.id)
            diffs = changes(w, write, exact, look)
            if not diffs:
                item(w, "ok", exact)
            elif is_mine(exact, owned):
                updates.append(Step("update", write, exact))
                item(w, "update", exact, changes=diffs)
            else:
                item(w, "conflict", exact, changes=diffs,
                     note="a proxy host that Proxer does not manage has these domains with other settings")
            continue
        foreign = [h for h in touching if not is_mine(h, owned)]
        if foreign:
            handled.update(h.id for h in touching)
            f = foreign[0]
            item(w, "conflict", f, changes=changes(w, write, f, look),
                 note=f"{', '.join(sorted(set(f.domains) & set(w.spec.domains)))} belong"
                      f"{'s' if len(set(f.domains) & set(w.spec.domains)) == 1 else ''} to the proxy host "
                      f"{f.key}, which Proxer does not manage")
        elif free := [h for h in touching if h.id not in handled]:
            # one of Proxer's hosts has some of the domains: it becomes this host; any other one that
            # holds a wanted domain is removed first (it is left unhandled and owned)
            old = free[0]
            handled.add(old.id)
            updates.append(Step("update", write, old))
            item(w, "update", old, changes=changes(w, write, old, look))
        else:
            creates.append(Step("create", write))
            item(w, "create")
    deletes: list[Step] = []
    foreign_count = 0
    for h in actual:
        if h.id in handled:
            continue
        base = {"key": h.key, "domains": list(h.domains), "id": h.id,
                "target": _target(h.scheme, h.forward_host, h.forward_port), "vm": None,
                "certificate": look.cert_label(h.certificate_id), "enabled": h.enabled, "changes": [],
                "unmapped": list(h.unmapped)}
        if is_mine(h, owned):
            deletes.append(Step("delete", None, h))
            items.append({**base, "status": "delete", "owned": True, "note": "no longer wanted"})
        elif foreign_count < MAX_FOREIGN:
            foreign_count += 1
            items.append({**base, "status": "foreign", "owned": False, "note": ""})
    return items, deletes + updates + creates


def _domains(s: Step) -> set[str]:
    return {*(s.write.domains if s.write else []), *(s.old.domains if s.old else [])}


def _loses(s: Step) -> set[str]:
    """The domains a host on the proxy does not have any more after this update."""
    return set(s.old.domains) - set(s.write.domains) if s.write and s.old else set()


def _counts(items: list[dict]) -> dict[str, int]:
    out = dict.fromkeys(STATUSES, 0)
    for it in items:
        out[it["status"]] = out.get(it["status"], 0) + 1
    return out


def _summary(c: dict[str, int]) -> str:
    parts = [f"{c.get('ok', 0)} as wanted"]
    for key, word in (("create", "missing"), ("update", "different"), ("conflict", "in conflict"),
                      ("error", "with an error"), ("delete", "to remove")):
        if c.get(key):
            parts.append(f"{c[key]} {word}")
    return ", ".join(parts)


def superseded(certs: list[ProxyCert], plans: dict[str, CertPlan], wanted: list[Wanted],
               hosts: list[ProxyHost], look: Lookups) -> list[ProxyCert]:
    """Certificates Proxer uploaded that are neither the current upload of a wanted store certificate nor
    used by any proxy host."""
    keep = {p.id for p in plans.values() if p.status == "ok" and p.id}
    unsure = {name for name, p in plans.items() if p.status == "error"}  # cannot tell which one is current
    for w in wanted:
        ref = w.spec.certificate or ""
        if ref.startswith(OWN_CERT_PREFIX):
            try:
                keep.add(look.certificate_id(w.spec))
            except IntegrationError:
                pass
    used = {h.certificate_id for h in hosts}
    return [c for c in certs if c.secret is not None and c.id not in keep and c.id not in used
            and c.secret not in unsure]


# --- check and apply ---------------------------------------------------------------------------------
class ProxyRunner:
    """Check or apply the proxy hosts of connections. One broken connection does not stop the others."""

    def __init__(self, store: Any, address: Callable[[Machine], str | None], actor: str | None):
        self.store, self.address, self.actor = store, address, actor
        self.cert_actor = actor  # who reads the certificates of the secret store

    def targets(self, ids: list[str] | None) -> list[Integration]:
        """The connections a run covers: the named ones, else every enabled proxy connection."""
        if ids:
            out = []
            for i in ids:
                integ = self.store.get_integration(i)
                if integ is None:
                    raise IntegrationError(f"no connection '{i}' (integrations/{i}.yaml)", kind="config")
                if "proxy" not in provider_class(integ).capabilities:
                    raise IntegrationError(f"connection '{i}' is not a proxy connection", kind="config")
                out.append(integ)
            return out
        out = []
        for integ in self.store.list_integrations():
            try:
                if integ.enabled and "proxy" in provider_class(integ).capabilities:
                    out.append(integ)
            except IntegrationError as e:
                log.warning("connection %s skipped: %s", integ.id, e)
        return out

    def run(self, r: Reporter, ids: list[str] | None, apply: bool, delete: bool = True) -> bool:
        try:
            targets = self.targets(ids)
        except IntegrationError as e:
            r.log(f"✘ {e}")
            return False
        if not targets:
            r.log("No enabled proxy connection")
            return True
        ok = True
        for integ in targets:
            report = self.one(r, integ, apply, delete)
            ok = ok and report["ok"]
        return ok

    def open(self, integ: Integration) -> ProxyProvider:
        provider = open_provider(self.store, self.store.vault, integ.id, self.actor)
        if not isinstance(provider, ProxyProvider):
            provider.close()
            raise IntegrationError(f"connection '{integ.id}' is not a proxy connection", kind="config")
        return provider

    def read(self, provider: ProxyProvider, wanted: list[Wanted], state: dict) -> tuple[list[ProxyHost], Lookups]:
        """The proxy's hosts and everything a diff looks up."""
        hosts = provider.list_hosts()
        certs = provider.list_certificates()
        access: dict[int, str] | None = None
        if any(w.spec.access_list for w in wanted) or any(h.access_list_id for h in hosts):
            try:
                access = provider.list_access_lists()
            except IntegrationError as e:
                if e.kind != "permission":
                    raise
                log.info("connection %s: the access lists are not readable", provider.integration.id)
        names = list(dict.fromkeys(w.spec.store_certificate for w in wanted if w.spec.store_certificate))
        plans = plan_certs(names, self.store.vault, self.cert_actor, certs, cert_state(state))
        return hosts, Lookups(certs, plans, access)

    def step(self, r: Reporter, step: PipelineStep) -> bool:
        """The job step ``proxy-host``: this host and its certificate, nothing else on the proxy. Unlike
        ``proxy-apply`` it fails when something is in the way (a conflict)."""
        try:
            integ = self.targets([str(step.target)])[0]
        except IntegrationError as e:
            r.log(f"✘ {e}")
            return False
        if not is_there(self.store, step):
            r.log(f"✘ {step.name}: the job was changed while it was started; start it again")
            return False
        spec = ProxyHostSpec.model_validate(step.options)
        try:
            wanted = wanted_hosts(self.store, integ.id, parse_config(provider_class(integ), integ.config), self.address)
        except IntegrationError as e:
            r.log(f"✘ {e}")
            return False
        if not any(w.job and w.spec == spec for w in wanted):
            r.log(f"✘ {spec.key}: another job has a proxy host for one of these domains")
            return False
        report = self.one(r, integ, apply=True, only=set(spec.domains), step=True)
        item = next((i for i in report["items"] if i["key"] == spec.key and i.get("job")), None)
        # an error of another host on this proxy is not this step's
        if item is not None and item["status"] == "ok" and not report["failed"]:
            return True
        if item is not None and item["status"] != "ok":
            r.log(f"✘ {spec.key}: {item['note'] or 'not set up'}")
        elif item is None and report["items"]:
            r.log(f"✘ {spec.key}: it is not wanted on this connection")
        return False

    def one(self, r: Reporter, integ: Integration, apply: bool, delete: bool = True, only: set[str] | None = None,
            without: str = "", step: bool = False, save: bool = True) -> dict:
        """Check (and apply) one connection; the report is returned and, with ``save``, kept. Never raises for a
        problem of the connection: that is the report's ``error``. ``only``: change nothing but the hosts with one of
        these domains; ``step``: these are the domains of one host, and nothing is done for it that takes something
        from another; ``without``: as if this app had no address."""
        report: dict[str, Any] = {"checked": time.time(), "mode": "apply" if apply else "check", "ok": False,
                                  "error": None, "items": [], "certificates": [], "counts": _counts([]),
                                  "changed": 0, "failed": 0}
        provider = None
        failure: IntegrationError | None = None
        target = target_of(self.store, integ)

        # the log and the event of a step are about its host; the saved report has everything
        def about(items: list[dict]) -> list[dict]:
            return [it for it in items if only is None or only & set(it["domains"])]

        def about_certs(certs: list[dict]) -> list[dict]:
            used = {it["certificate"] for it in about(report["items"])}
            return [c for c in certs if only is None or c["status"] != "remove" and c["secret"] in used]

        try:
            cls = provider_class(integ)
            r.log(f"── Proxy {integ.id} ({cls.label})")
            provider = self.open(integ)
            cfg: ProxyConfig = provider.config
            wanted = wanted_hosts(self.store, integ.id, cfg, self.address, without)
            if broken := [*self.store.broken_apps(), *self.store.broken_jobdefs()]:
                r.log(f"  ! {', '.join(broken)} does not load: no proxy host is removed")
            state = self.store.integration_state(integ.id)
            owned = owned_hosts(state)
            hosts, look = self.read(provider, wanted, state)
            failed = changed = 0
            if apply:
                failed += self._upload(r, provider, look, None if only is None else {
                    w.spec.store_certificate for w in wanted if only & set(w.spec.domains)})
            items, steps = diff(wanted, hosts, owned, look)
            if apply:
                if step and only:
                    steps = self._alone(r, steps, only, wanted, hosts, bool(broken))
                else:
                    # `only` without `step` is the address of an app: its name is its own, whatever does not load
                    steps = [s for s in steps if only is None or only & _domains(s)]
                    if broken and only is None:
                        steps = [s for s in steps if s.kind != "delete" and not _loses(s)]
                done, bad = self._apply(r, provider, steps, owned, delete)
                changed, failed = changed + done, failed + bad
                first = look.cert_plans
                # read again: the report shows what is there now
                hosts, look = self.read(provider, wanted, self.store.integration_state(integ.id))
                for name, plan in look.cert_plans.items():
                    before = first.get(name)
                    if before is not None and before.note and plan.status != "error":
                        plan.note = before.note  # "uploaded", "renewed", or why the upload failed
                present = {h.id: set(h.domains) for h in hosts}
                wanted_domains = {d for w in wanted for d in w.spec.domains}
                owned = {i: present[i] for i in owned if i in present} | {
                    h.id: set(h.domains) for h in hosts if h.marked and set(h.domains) & wanted_domains}
                self.store.update_integration_state(integ.id, proxy_hosts=_owned_list(owned))
                if delete and only is None and not broken:
                    gone = self._cleanup(r, provider, superseded(look.certs, look.cert_plans, wanted, hosts, look))
                    changed += len(gone)
                    look.certs = [c for c in look.certs if c.id not in gone]
                items, _ = diff(wanted, hosts, owned, look)
            report["items"] = items
            report["certificates"] = [p.to_json() for p in look.cert_plans.values()] + [
                {"secret": c.secret, "status": "remove", "id": c.id, "fingerprint": None, "expires": c.expires,
                 "note": "superseded and no longer used by a proxy host"}
                for c in superseded(look.certs, look.cert_plans, wanted, hosts, look)]
            report["counts"] = _counts(items)
            report.update(changed=changed, failed=failed)
            self._log_items(r, about(items), about_certs(report["certificates"]), apply)
            errors = report["counts"].get("error", 0)
            if failed:
                report["error"] = f"{failed} change(s) failed (see the run's log)"
            elif errors:
                report["error"] = f"{errors} proxy host(s) cannot be worked out (see the items)"
            report["ok"] = report["error"] is None
        except IntegrationError as e:
            report["error"], failure = str(e), e
            r.log(f"  ✘ {integ.id}: {e}")
            log.warning("proxy %s of connection %s failed: %s", report["mode"], integ.id, e)
        finally:
            if provider is not None:
                try:
                    provider.close()
                except Exception as e:  # noqa: BLE001 - closing must not change the result
                    log.debug("connection %s: close failed: %s", integ.id, type(e).__name__)
        if save:
            self.store.update_integration_state(
                integ.id, proxy=report,
                status={"ok": report["ok"], "checked": report["checked"],
                        "message": report["error"] or _summary(report["counts"])})
            heard_by_run(self.store, integ, failure, target)
        r.event("proxy", integration=integ.id, mode=report["mode"], ok=report["ok"], error=report["error"],
                counts=_counts(about(report["items"])), certificates=about_certs(report["certificates"]),
                items=[it for it in about(report["items"]) if it["status"] not in ("ok", "foreign")])
        return report

    @staticmethod
    def _alone(r: Reporter, steps: list[Step], domains: set[str], wanted: list[Wanted], hosts: list[ProxyHost],
               broken: bool) -> list[Step]:
        """The change that makes the one host with exactly these domains, or none when it would take a domain from
        another host. That needs the whole picture: a proxy-apply."""
        mine = next((s for s in steps if s.write is not None and set(s.write.domains) == domains), None)
        if mine is None:
            return []
        old = mine.old.id if mine.old else None
        held = {d: h.key for h in hosts if h.id != old for d in h.domains if d in domains}
        elsewhere = {d for w in wanted for d in w.spec.domains} - domains
        lost = _loses(mine)
        if held or lost & elsewhere or lost and broken:
            what = f"{', '.join(sorted(held))} is still on another host" if held else \
                f"its host on the proxy also has {', '.join(sorted(lost))}"
            r.log(f"  ! {domain_key(list(domains))}: {what}, which this step does not change; run Apply on the "
                  "Proxy page")
            return []
        return [mine]

    def _upload(self, r: Reporter, p: ProxyProvider, look: Lookups, only: set[str | None] | None = None) -> int:
        """Upload the store certificates the proxy does not have in their current version. A plan that
        worked is ``ok`` with the new id afterwards; one that failed becomes an ``error`` (its hosts are
        then left alone). Returns the number of failures."""
        failed = 0
        for plan in look.cert_plans.values():
            sc = plan.store
            if plan.status not in ("upload", "replace") or sc is None or only is not None and plan.secret not in only:
                continue
            was = plan.status
            try:
                cert = p.upload_certificate(CERT_PREFIX + plan.secret, sc.certificate, sc.key, sc.chain)
            except IntegrationError as e:
                failed += 1
                plan.status, plan.note = "error", f"the upload failed: {e}"
                r.log(f"  ✘ certificate {plan.secret}: {e}")
                continue
            plan.id, plan.status = cert.id, "ok"
            plan.note = "renewed: uploaded the certificate from the secret store" if was == "replace" else "uploaded"
            look.certs.append(ProxyCert(cert.id, cert.name, True, expires=sc.not_after))
            self._remember(p.integration.id, plan)
            r.log(f"  + certificate {plan.secret} uploaded as {cert.name} (#{cert.id}"
                  f"{', replaces the older upload' if was == 'replace' else ''})")
        # uploads recognised by name and expiry: remember them, so the next change in the store is seen
        for plan in look.cert_plans.values():
            if plan.status == "ok" and plan.id and plan.store is not None:
                self._remember(p.integration.id, plan)
        return failed

    def _remember(self, integration_id: str, plan: CertPlan) -> None:
        if plan.store is None or not plan.id:
            return
        with self.store.lock:
            known = cert_state(self.store.integration_state(integration_id))
            known[plan.secret] = {"id": plan.id, "fingerprint": plan.store.fingerprint,
                                  "not_after": plan.store.not_after}
            self.store.update_integration_state(integration_id, proxy_certs=known)

    def _apply(self, r: Reporter, p: ProxyProvider, steps: list[Step], owned: dict[int, set[str]],
               delete: bool) -> tuple[int, int]:
        changed = failed = 0
        for s in steps:
            name = (s.write.domains[0] if s.write else s.old.domains[0] if s.old and s.old.domains else "?")
            try:
                if s.write is not None and s.write.certificate_id == PENDING:
                    raise IntegrationError("its certificate is not on the proxy", kind="config")
                if s.kind == "delete" and s.old is not None:
                    if not delete:
                        continue
                    p.delete_host(s.old)
                    owned.pop(s.old.id, None)
                    r.log(f"  - {s.old.key} removed")
                elif s.kind == "update" and s.old is not None and s.write is not None:
                    p.update_host(s.old, s.write)
                    owned[s.old.id] = set(s.write.domains)
                    r.log(f"  ~ {domain_key(s.write.domains)} changed")
                elif s.kind == "create" and s.write is not None:
                    host = p.create_host(s.write)
                    owned[host.id] = set(s.write.domains)
                    r.log(f"  + {domain_key(s.write.domains)} created")
                changed += 1
            except IntegrationError as e:
                failed += 1
                r.log(f"  ✘ {name}: {e}")
            finally:
                # after every step: a run that dies half way must not forget what it created
                self.store.update_integration_state(p.integration.id, proxy_hosts=_owned_list(owned))
        return changed, failed

    def _cleanup(self, r: Reporter, p: ProxyProvider, old: list[ProxyCert]) -> set[int]:
        """Remove superseded uploads. Returns the ids of those that went."""
        gone: set[int] = set()
        for c in old:
            try:
                if p.delete_certificate(c):
                    gone.add(c.id)
                    r.log(f"  - certificate {c.name} (#{c.id}) removed: superseded and unused")
                else:
                    r.log(f"  ! certificate {c.name} (#{c.id}) stays: the proxy says it is still in use")
            except IntegrationError as e:
                r.log(f"  ! certificate {c.name} (#{c.id}) could not be removed: {e}")
        if gone:
            with self.store.lock:
                known = {n: v for n, v in cert_state(self.store.integration_state(p.integration.id)).items()
                         if v.get("id") not in gone}
                self.store.update_integration_state(p.integration.id, proxy_certs=known)
        return gone

    @staticmethod
    def _log_items(r: Reporter, items: list[dict], certs: list[dict], applied: bool) -> None:
        for c in certs:
            if c["status"] in ("upload", "replace") and not applied:
                r.log(f"  + certificate {c['secret']}: " + ("the secret store holds a newer one: to replace"
                                                           if c["status"] == "replace" else "not on the proxy yet"))
            elif c["status"] == "error":
                r.log(f"  ✘ certificate {c['secret']}: {c['note']}")
            elif c["status"] == "remove":
                r.log(f"  - certificate proxer:{c['secret']} (#{c['id']}): superseded, no host uses it")
        for it in items:
            st, name = it["status"], it["key"]
            what = ", ".join(c["field"] for c in it["changes"])
            if st == "create":
                r.log(f"  + {name} → {it['target']}: missing")
            elif st == "update":
                r.log(f"  ~ {name}: differs ({what})")
            elif st == "conflict":
                r.log(f"  ! {name}: conflict: {it['note']}" + (f" ({what})" if what else "")
                      + " (left alone; take it over on the Proxy page)")
            elif st == "error":
                r.log(f"  ✘ {name}: {it['note']}")
            elif st == "delete":
                r.log(f"  - {name}: Proxer's, no longer wanted")
        r.log(f"  = {_summary(_counts(items))}" + (" after the apply" if applied else ""))


def adopt(store: Any, address: Callable[[Machine], str | None], integration_id: str, host_id: int,
          expected: list[str], actor: str) -> dict:
    """Take over a proxy host Proxer does not own: after this Proxer may change it. The host must exist
    with exactly the ``expected`` domains right now (IntegrationError with kind "conflict" otherwise) and
    have a domain of a wanted host. Nothing is changed on the proxy; the next apply does that. Returns the
    new report."""
    runner = ProxyRunner(store, address, actor)
    integ = runner.targets([integration_id])[0]
    provider = runner.open(integ)
    try:
        wanted = [w.spec for w in wanted_hosts(store, integ.id, provider.config, address)]
        host = next((h for h in provider.list_hosts() if h.id == host_id), None)
        if host is None or host.key != domain_key(expected):
            raise IntegrationError(f"proxy host #{host_id} is now {host.key if host else 'gone'}, not "
                                   f"{domain_key(expected)}: check again", kind="conflict")
        if not any(set(s.domains) & set(host.domains) for s in wanted):
            raise IntegrationError(f"{host.key} is not a proxy host Proxer wants on this connection: nothing to "
                                   "take over", kind="config")
    finally:
        provider.close()
    with store.lock:
        owned = owned_hosts(store.integration_state(integ.id))
        owned[host.id] = set(host.domains)
        store.update_integration_state(integ.id, proxy_hosts=_owned_list(owned))
    log.info("connection %s: %s took over the proxy host %s", integ.id, actor, host.key)
    return runner.one(NullReporter(), integ, apply=False)


# --- import of what the proxy holds already ----------------------------------------------------------
def _spec_json(spec: ProxyHostSpec) -> dict:
    return spec.model_dump(mode="json", exclude_none=True)


def map_host(h: ProxyHost, look: Lookups, known_certs: dict[str, dict], vault: Any, existing: ProxyHostSpec | None,
             vms: list[Machine],
             address: Callable[[Machine], str | None]) -> tuple[ProxyHostSpec | None, list[str], list[str]]:
    """A proxy host as an entry of the desired state: (spec, unmapped, conflicts). ``unmapped`` are
    settings the entry cannot hold (they stay on the proxy as they are); with ``conflicts`` the host
    cannot be imported, since an apply would then take something away from it."""
    unmapped = list(h.unmapped)
    conflicts: list[str] = []
    data: dict[str, Any] = {"domains": list(h.domains), "scheme": h.scheme, "forward_port": h.forward_port,
                            "advanced_config": h.advanced_config, "enabled": h.enabled,
                            **{f: bool(h.flags.get(f)) for f in FLAGS}}
    # the target: stay with the machine an earlier import or the user linked, while it still is the target
    vm = next((v for v in vms if existing is not None and existing.vm == v.name), None)
    if vm is not None and (address(vm) or "").lower() == h.forward_host.lower():
        data["vm"] = vm.name
    else:
        data["forward_host"] = h.forward_host
    if h.certificate_id:
        cert = next((c for c in look.certs if c.id == h.certificate_id), None)
        by_state = next((n for n, v in known_certs.items() if v.get("id") == h.certificate_id), None)
        secret = by_state or (cert.secret if cert else None)
        if cert is None:
            conflicts.append(f"its certificate #{h.certificate_id} is not visible to Proxer's NPM user")
        elif secret and (vault.meta(secret) or {}).get("kind") == "certificate":
            data["certificate"] = secret  # one Proxer uploaded from the secret store
        else:
            data["certificate"] = f"{OWN_CERT_PREFIX}{cert.id}"  # referenced: its key stays on the proxy
    if h.access_list_id:
        name = (look.access_lists or {}).get(h.access_list_id)
        if not name:
            conflicts.append(f"its access list #{h.access_list_id} is not visible to Proxer's NPM user")
        elif sum(1 for n in (look.access_lists or {}).values() if n == name) > 1:
            conflicts.append(f"several access lists are named '{name}': rename one on the proxy")
        else:
            data["access_list"] = name
    # the proxy ignores these combinations; an entry may not hold them
    if not data.get("certificate"):
        for f in ("ssl_forced", "http2"):
            if data[f]:
                data[f] = False
                unmapped.append(f"{f} is set without a certificate (it has no effect): left out")
    if data["hsts"] and not data["ssl_forced"]:
        data["hsts"] = False
        unmapped.append("hsts is set without ssl_forced (it has no effect): left out")
    if data["hsts_subdomains"] and not data["hsts"]:
        data["hsts_subdomains"] = False
        unmapped.append("hsts_subdomains is set without hsts (it has no effect): left out")
    if conflicts:
        return None, unmapped, conflicts
    try:
        return ProxyHostSpec.model_validate(data), unmapped, conflicts
    except ValidationError as e:
        msgs = [f"{'.'.join(map(str, err['loc'])) or 'host'}: {err['msg']}" for err in e.errors()]
        return None, unmapped, ["cannot be written as a proxy host of Proxer: " + "; ".join(msgs)]


class ProxyImport:
    """Read the proxy hosts of a connection and write chosen ones into the desired state: a new one becomes a step of
    the job ``proxy-hosts``, one that is wanted already changes where it stands."""

    def __init__(self, store: Any, address: Callable[[Machine], str | None], actor: str):
        self.store, self.address, self.actor = store, address, actor
        self.runner = ProxyRunner(store, address, actor)

    def _read(self, integration_id: str, others: bool = False) -> tuple[Integration, ProxyConfig, list[ProxyHost],
                                                                         Lookups, list[dict]]:
        integ = self.runner.targets([integration_id])[0]
        provider = self.runner.open(integ)
        try:
            cfg: ProxyConfig = provider.config
            hosts = provider.list_hosts()
            certs = provider.list_certificates()
            access: dict[int, str] | None = None
            if any(h.access_list_id for h in hosts):
                try:
                    access = provider.list_access_lists()
                except IntegrationError as e:
                    if e.kind != "permission":
                        raise
            other = provider.other_hosts() if others else []
        finally:
            provider.close()
        return integ, cfg, hosts, Lookups(certs, {}, access), other

    def _entry(self, integration_id: str, h: ProxyHost, cfg: ProxyConfig, look: Lookups, state: dict,
               vms: list[Machine]) -> dict:
        listed = [*((j.spec, j.job) for j in job_hosts(self.store, integration_id)),
                  *((s, None) for s in cfg.proxy_hosts)]
        existing, job = next(((s, j) for s, j in listed if s.key == h.key), (None, HOSTS_JOB))
        spec, unmapped, conflicts = map_host(h, look, cert_state(state), self.store.vault, existing, vms,
                                             self.address)
        for a in publish.hosts(self.store, integration_id):
            if a.name in h.domains:
                conflicts.append(f"{a.name} is the address of the app '{a.app}'")
        for s, _ in listed:
            both = sorted(set(s.domains) & set(h.domains))
            if both and s.key != h.key:
                conflicts.append(f"{', '.join(both)} {'is' if len(both) == 1 else 'are'} already in the proxy "
                                 f"host {s.key} of the desired state")
        if conflicts:
            spec = None
        new = _spec_json(spec) if spec else None
        old = _spec_json(existing) if existing else None
        action = "conflict" if conflicts else "add" if existing is None else "same" if new == old else "update"
        # job: where the entry is, or goes to; None: the connection
        return {"id": h.id, "key": h.key, "domains": list(h.domains), "action": action, "job": job, "host": new,
                "current": old, "unmapped": unmapped, "conflicts": conflicts,
                "owned": is_mine(h, owned_hosts(state)),
                "target": _target(h.scheme, h.forward_host, h.forward_port), "enabled": h.enabled,
                "certificate": look.cert_label(h.certificate_id)}

    def candidates(self, integration_id: str) -> dict:
        """Every proxy host with what an import would do with it (``action``: add, update, same or
        conflict), and what the proxy serves besides proxy hosts (``not_imported``). Read-only."""
        integ, cfg, hosts, look, other = self._read(integration_id, others=True)
        state, vms = self.store.integration_state(integ.id), self.store.list_machines()
        return {"hosts": [self._entry(integ.id, h, cfg, look, state, vms) for h in sorted(hosts, key=lambda h: h.key)],
                "not_imported": other}

    def preview(self, integration_id: str, host_ids: list[int]) -> tuple[Integration, ProxyConfig, list[dict]]:
        integ, cfg, hosts, look, _ = self._read(integration_id)
        state, vms = self.store.integration_state(integ.id), self.store.list_machines()
        by_id = {h.id: h for h in hosts}
        entries = []
        for i in dict.fromkeys(host_ids):
            h = by_id.get(i)
            if h is None:
                entries.append({"id": i, "key": "", "domains": [], "action": "conflict", "job": None, "host": None,
                                "current": None, "unmapped": [], "owned": False, "target": "", "enabled": False,
                                "certificate": None, "conflicts": [f"the proxy has no proxy host with the id {i}"]})
            else:
                entries.append(self._entry(integ.id, h, cfg, look, state, vms))
        return integ, cfg, entries

    def merge(self, integ: Integration, cfg: ProxyConfig, entries: list[dict]) -> tuple[Integration, list[JobDef]]:
        """The connection and the jobs with the entries in them; an entry with the same domains is replaced. A
        connection without a change comes back as it is."""
        jobs: dict[str, JobDef] = {}
        specs = {s.key: s for s in cfg.proxy_hosts}
        for e in entries:
            spec = ProxyHostSpec.model_validate(e["host"])
            if e["job"] is None:
                specs[e["key"]] = spec
                continue
            jd = jobs.get(e["job"]) or self.store.get_jobdef(e["job"])
            old = next((st for _, st in (steps_of(jd, HOST_STEP, integ.id) if jd else [])
                        if ProxyHostSpec.model_validate(st.options).key == e["key"]), None)
            jobs[e["job"]] = HOSTS.add(jd, host_step(integ.id, spec)) if jd is None or old is None else \
                replace_options(jd, old, host_options(spec))
        if any(e["job"] is None for e in entries):
            new_cfg = ProxyConfig(proxy_hosts=list(specs.values()))
            integ = integ.model_copy(update={"config": new_cfg.model_dump(mode="json", exclude_none=True)})
        return integ, list(jobs.values())

    def own(self, integration_id: str, entries: list[dict]) -> None:
        """Record that Proxer owns these hosts. Nothing changes on the proxy."""
        with self.store.lock:
            owned = owned_hosts(self.store.integration_state(integration_id))
            for e in entries:
                owned[e["id"]] = set(e["domains"])
            self.store.update_integration_state(integration_id, proxy_hosts=_owned_list(owned))
