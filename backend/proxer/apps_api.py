"""Routes of the apps (/api/apps) and of the app sets of the workspace (/api/app-sets). Registered by main.py.
An app is an app set on a machine (engine/appsets.py): saving one changes the workspace only, the runs
``app-install`` and ``app-remove`` work on the machine."""
from __future__ import annotations

import logging
import tempfile
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import yaml
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import __version__, auditlog, integrations
from .access import Machines, need
from .certificates_api import check_target
from .engine import appupdate, publish, setdraft, setshare, takeover
from .engine.appsets import (
    APP_SECRETS,
    FILE_NAME_RE,
    MAX_FILE,
    MAX_FILES,
    SET_FILE,
    AppSet,
    AppSetError,
    LoadedSet,
    Placed,
    address_of,
    check_answers,
    compose_services,
    derive,
    load_set,
    secret_name,
    set_files,
)
from .engine.dns import full_name, job_dns, other_place, rule_names
from .engine.modules import (
    NFS_IN_CONTAINER,
    SECRET_REF,
    VAULT_REF,
    base_id,
    check_inputs,
    check_lines,
    order_modules,
    plan_lines,
    resolve_inputs,
    same_copies,
    secret_refs,
    version_tuple,
    vm_context,
    with_checks,
)
from .engine.offers import (
    database_notes,
    database_problem,
    databases,
    docker_note,
    find_database,
    nas_shares,
    places,
    storage,
)
from .engine.proxy import job_hosts
from .engine.service import Engine, EngineError
from .engine.setdraft import DraftError
from .hub import Hub
from .integrations.dns import DnsConfig, in_zone
from .integrations.proxy import ProxyConfig
from .models import NAME_RE, NEW_CERTIFICATE, VM, App, AppAddress, AppNeeds, Certificate, Host, ModuleSelection
from .store import Change, Store, input_secret_name
from .vault import Principal

log = logging.getLogger(__name__)
github_transport: httpx.BaseTransport | None = None  # the tests put a fake GitHub here


class AppIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app: App
    install_modules: bool = Field(True, description="Install modules the app needs and the workspace does not have "
                                                    "from the hub. Without it they are an error.")
    take_over: bool = Field(False, description="Make a DNS record or proxy host that is under the app's address "
                                               "already Proxer's own: the run app-install then changes it.")
    take_over_modules: bool = Field(False, description="A new app: move the modules the preview lists under "
                                    "`takes_over` from the machine's own list into the app, with their values and "
                                    "stored secrets. Nothing is installed again.")
    drop_values: list[str] = Field(default_factory=list, max_length=500, description="The values the app does not "
                                   "keep, agreed to one by one: `takes_over.confirm` of the preview.")
    new_machine: VM | None = Field(None, description="A new app: the machine it runs on, saved in the same commit. "
                                   "The run app-install makes it first.")


class PreviewIn(App):
    new_machine: VM | None = Field(None, description="A machine that is not there yet, which the app would run on.")

    def app(self) -> App:
        return App.model_validate(self.model_dump(exclude={"new_machine"}, exclude_unset=True))


class SetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    yaml: str = Field("", description="set.yaml as text")
    spec: dict[str, Any] | None = Field(None, description="Instead of yaml: its content")
    files: dict[str, str] = Field(default_factory=dict, description="The other files, {name: text}")


class SurveyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    machines: list[str] | None = Field(None, description="Left out: every running VM and container Proxer manages. A "
                                                         "physical host is only looked at when it is named here.")


class DraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(description="The id of the new app")
    name: str = Field("", max_length=80)
    compose: str = Field("", description="A compose file. Or leave it out and name what runs already:")
    env: str = Field("", description="The .env file that belongs to it. Its passwords do not get into the draft")
    machine: str = Field("", description="A machine Proxer manages, and in `app` the name of a compose project or "
                                         "container on it (POST /api/app-sets/running lists them)")
    app: str = ""
    ask: list[str] = Field(default_factory=list, max_length=100, description="Variables that become questions")
    keep: list[str] = Field(default_factory=list, max_length=100, description="Variables that keep their value")


class RunningIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    machine: str


class SubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = ""
    digest: str = Field(description="`digest` of the preview (GET .../share): only what was shown is published")
    token_secret: str = Field(description="The entry of the secret store with a GitHub token")
    repository: str = Field("", pattern=r"^([\w.-]+/[\w.-]+)?$", description="Default: the repository of the hub")
    text: str = Field("", max_length=5000, description="What to say in the pull request. It is public")


class OffersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    set: str
    version: str = ""
    machine: str = Field("", description="Where the app would run; left out: the best one found.")
    name: str = Field("", max_length=253, description="The DNS name the app should get: asks the DNS and proxy "
                                                      "connections what they have for it.")
    new_machine: VM | None = Field(None, description="A machine that is not there yet, which the app would run on.")


class Plan(BaseModel):
    """What saving an app means. ``errors`` keep it from being saved."""
    app: App
    found: LoadedSet
    own: list[Placed] = Field(default_factory=list)
    add: list[Placed] = Field(default_factory=list)  # shared modules their machine does not have yet
    shared: list[Placed] = Field(default_factory=list)
    checks: list[dict[str, Any]] = Field(default_factory=list)  # the set's own ones
    off: list[Placed] = Field(default_factory=list)  # switched off and still on the machine
    install: list[str] = Field(default_factory=list)  # modules that come from the hub first
    certificate: Certificate | None = None  # a definition that is written with the app
    takes: takeover.TakeOver | None = None  # modules that are in a machine's own list now
    moves: dict[str, takeover.Move] = Field(default_factory=dict)  # secrets of theirs that become the app's
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def register(app: FastAPI, *, store: Store, engine: Engine, hub: Hub, runs: Callable[[], list[Any]],
             commit: Callable[[Request, str], AbstractContextManager[Change]], actor: Callable[[Request], str],
             author: Callable[[Request], str | None], machines: Callable[[Request], Machines],
             approvals: Callable[..., AbstractContextManager[None]],
             check_rights: Callable[..., None],
             secret_names: Callable[[list[ModuleSelection]], dict[str, dict]],
             principal: Callable[[Request], Principal],
             new_machine: Callable[[VM, Request], None], addresses: AbstractContextManager[Any]
             ) -> tuple[Callable[..., dict], Callable[[App], dict[str, Any]]]:
    """Returns the handler that saves an app, and what describes one as /api/apps does. ``new_machine``: checks one that
    is to be saved as a save of its own would, and gives it its address; ``addresses``: the lock from picking a free
    address until it is saved."""

    @contextmanager
    def with_new(vm: VM | None, request: Request, spec: App | None = None) -> Iterator[None]:
        """In here the machine that is made together with the app is known, although it is not saved."""
        if vm is None:
            yield
            return
        if machines(request) is not None:
            raise HTTPException(403, "new_machine: only somebody with access to every machine makes one")
        if spec and vm.name not in spec.machines:
            raise HTTPException(422, f"new_machine: the app is not on {vm.name}")
        new_machine(vm, request)
        with store.planned(vm):
            yield

    def the_app(app_id: str, request: Request, right: str = "read") -> App:
        try:
            found = store.get_app(app_id)
        except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
            if machines(request) is not None:  # nobody knows whose machine it is on
                raise HTTPException(404, "app not found") from None
            raise HTTPException(422, f"apps/{app_id}.yaml does not load: {str(e).splitlines()[0][:300]}") from None
        limited = machines(request)
        if found is None or (limited is not None and found.machine not in limited):
            raise HTTPException(404, "app not found")
        need(limited, [found.machine], right)
        return found

    def the_set(set_id: str, version: str = "") -> LoadedSet:
        found = store.get_set(set_id, version)
        if found is None:
            raise HTTPException(404, f"the workspace has no app '{set_id}'{f' {version}' if version else ''} to set up")
        return found

    def may_not_read(request: Request | None, name: str) -> str:
        """Why the author of a request may not pass this secret on; empty when they may."""
        try:
            if request is not None:
                check_rights(request, {name: {"generate": False, "env": None}})
        except HTTPException as e:
            return str(e.detail)
        return ""

    def stored_keys(app_id: str) -> set[str]:
        prefix = secret_name(app_id, "")
        return {e["name"][len(prefix):] for e in store.vault.list(prefix)}

    def prepare(spec: App, old: App | None, request: Request | None = None) -> Plan:
        """``request``: who saves a new app, which can take modules of the machine over."""
        found = store.get_set(spec.set, spec.version)
        if found is None:
            what = f"{spec.set} {spec.version}".rstrip()
            raise HTTPException(422, f"set: {what} is not in the workspace")
        spec = spec.model_copy(update={"version": found.version})
        out = Plan(app=spec, found=found)
        if found.spec is None or found.errors:
            out.errors = [f"{spec.set} {found.version}: {e}" for e in found.errors]
            return out
        if old and old.machine != spec.machine:
            out.errors.append(f"machine: the app is on {old.machine}. Remove it there and make a new one; Proxer does "
                              "not move its data")
            return out
        spec = settle_database(out, spec, old)
        spec = settle_address(out, spec, old)
        vms = {name: store.try_machine(name) for name in spec.machines}
        out.errors += [f"machine: there is no machine '{name}'" for name, vm in vms.items() if vm is None]
        out.errors += [f"machine: {name} is an appliance, Proxer sets nothing up on it" for name, vm in vms.items()
                       if vm is not None and vm.appliance]
        if out.errors:
            return out
        if not hub.compatible(found.spec.min_proxer):
            out.errors.append(f"{found.spec.name} needs Proxer {found.spec.min_proxer} or newer")
        mods, every = store.modules(), {}
        lists = {n: vm.modules for n, vm in vms.items() if vm} if request else {}
        there_now = takeover.entries(found.spec, spec, lists)
        before = takeover.Answers(there_now, found.spec, spec, mods, store.vault, input_secret_name,
                                  lambda name: may_not_read(request, name))
        if before.values:
            out.app = spec = spec.model_copy(update={"values": {**before.values, **spec.values}})
        out.moves, out.errors = before.moves, [*out.errors, *before.errors]
        have_secrets = stored_keys(spec.id) | set(before.moves)
        out.errors += check_answers(found.spec, spec, have_secrets)
        if out.errors:
            return out
        typed = {k for k, v in spec.values.items() if v not in (None, "")}
        try:
            derived = derive(found.spec, Path(found.path), spec, have_secrets | typed, store)
            out.own, out.shared, out.checks, _ = derived
            out.off = store.app_leftovers(spec, derived)
        except AppSetError as e:
            out.errors.append(str(e))
            return out
        out.takes = takes if (takes := before.compare(out.own)).modules else None
        taken = {(t["machine"], t["module"]) for t in takes.modules}
        for name, vm in vms.items():
            assert vm is not None
            have = [(k, i, o) for k, i, o in store.selections(vm) if o != f"app:{spec.id}"
                    and not (o == "vm" and (name, k) in taken)]
            there = {base_id(k) for k, _, _ in have}
            for p in out.shared:
                if p.machine == name and p.module.id not in there:
                    out.add.append(p)
                    there.add(p.module.id)
            mine = [p.module for p in [*out.add, *out.own] if p.machine == name]
            for m in mine:
                for key, _, origin in have:
                    if key == m.key and origin != "baseline":
                        whose = f" (app {origin[4:]})" if origin.startswith("app:") else " in its module list"
                        out.errors.append(f"{name} has '{key}' already{whose}")
            if isinstance(vm, VM) and vm.made_unprivileged and any(m.id == "nfs" for m in mine):
                out.errors.append(f"{name}: {NFS_IN_CONTAINER}")
            every[name] = [*((k, i) for k, i, _ in have), *((m.key, m.inputs) for m in mine)]
        if out.off:
            out.errors += appupdate.needed_by(out.off, [k for k, _ in every[spec.machine]], mods)
            for p in out.off:
                mod = mods.get(p.module.key)
                out.warnings.append(
                    f"app-install takes {p.module.key} off {spec.machine}, because it is switched off now"
                    if mod and mod.remove and not mod.errors else
                    f"{p.module.key} is switched off, but what it set up stays on {spec.machine}: the module "
                    + ("does not say how it is removed" if mod and not mod.errors else "cannot be used"))
        new = [p.module for p in [*out.add, *out.own]]
        lacking = list(dict.fromkeys(m.id for m in new if m.id not in mods))
        offered = {m["id"]: m for m in hub.catalog()["modules"]} if lacking else {}
        for mid in lacking:
            if mid in offered and offered[mid]["compatible"]:
                out.install.append(mid)
            else:
                out.errors.append(f"the module '{mid}' is neither in the workspace nor in the hub")
        for m in new:
            mod = mods.get(m.key)
            if mod is None:
                continue
            if mod.errors:
                hint = " (a newer version from the hub may have it)" if m.instance and not mods[m.id].instances else ""
                out.errors.append(f"module '{m.key}': {'; '.join(mod.errors)}{hint}")
                continue
            if wrong := check_inputs(mod, m.inputs):
                newer = next((h.get("update") for h in hub.catalog()["modules"] if h["id"] == m.id), None)
                out.errors += [f"{e} (the hub has version {newer} of the module)" if newer else e for e in wrong]
        for sels in every.values():
            out.errors += same_copies(sels, mods)
            out.warnings += [w for w in order_modules([k for k, _ in sels if k in mods], mods)[1]
                             if not any(f"'{i}'" in w for i in out.install)]
        for name in {p.machine for p in out.add if p.module.id == "docker"}:
            if why := docker_note(store.load_survey().get(name, {})):
                out.warnings.append(f"{name}: {why}")
        db = spec.needs.database
        if db and db.machine and any(base_id(k) == "firewall" for k, _ in every[db.machine]):
            out.warnings.append(f"{db.machine} has a firewall: it has to let the app in on port {db.port}")
        running = store.app_running(spec.id)
        if change := appupdate.compare(running, spec, derived):
            if change.jumps and (running or {}).get("removed"):
                out.warnings.append(f"data of an earlier app '{spec.id}' may still be there: "
                                    f"{'; '.join(change.jumps)}. The database does not start "
                                    "with data of another major version")
            elif change.jumps:
                out.errors.append(appupdate.jump_error(change))
            hosts = [n for n, vm in vms.items() if isinstance(vm, Host)]
            out.warnings.append(f"app-install updates it from {change.before}" + (
                f" ({change.text})" if change.text else "") + (
                f". Proxmox cannot back up the physical host {', '.join(hosts)}: do it yourself and start the run "
                "with backup=false" if hosts else f" and backs up {' and '.join(vms)} first"))
            if nas := [found.spec.ask[k].label or k for k, v in spec.values.items()
                       if k in found.spec.ask and str(v).startswith("nas:")]:
                out.warnings.append(f"what is on the NAS is not in that backup: {', '.join(nas)}")
        if old and old.version != spec.version:
            try:
                now = {p.module.key for p in [*out.own, *out.off]}
                gone = [m.key for m in store.app_modules(old).modules if m.key not in now]
            except AppSetError:
                gone = []
            if gone:
                out.warnings.append(f"version {spec.version} no longer has {', '.join(gone)}: what it set up stays on "
                                    f"{spec.machine}")
        return out

    def settle_database(out: Plan, spec: App, old: App | None) -> App:
        """The app with its database choice written out, so a later change of the set's default does not move it.
        An existing server has to be one Proxer has found, and has to fit."""
        need_db = out.found.spec.needs.database if out.found.spec else None
        db = spec.needs.database
        if need_db is None:
            if db:
                out.errors.append("needs.database: this app does not ask for a database")
            return spec
        before = old.needs.database if old else None
        db = db or before or need_db.choice()
        if db is None:
            out.errors.append("needs.database: say which database the app uses (POST /api/apps/offers lists them)")
            return spec
        if db.use not in need_db.options:
            out.errors.append(f"needs.database: this app offers {', '.join(need_db.options)}, not '{db.use}'")
            return spec
        if db.use == "new" and not db.machine:
            db = db.model_copy(update={"machine": spec.machine})
        if before and all(getattr(db, k) in (None, "", getattr(before, k)) for k in ("machine", "container", "engine",
                                                                                     "port")) and db.use == before.use:
            db = before
        elif before:
            out.errors.append("needs.database: the app has its data in the database it was set up with; Proxer does "
                              "not move it. Remove the app and make a new one")
            return spec
        elif db.use == "existing":
            seen = find_database(store.load_survey(), db, need_db)
            where = f"{db.machine}, container {db.container}" if db.container else db.machine
            if seen is None:
                out.errors.append(f"needs.database: Proxer has found no such server on {where}. Look again with "
                                  "POST /api/survey")
                return spec
            if why := database_problem(need_db, seen, {a.id for a in store.list_apps() if a.machine == db.machine}):
                out.errors.append(f"needs.database: {seen['engine']} on {where} cannot be used: {why}")
                return spec
            db = db.model_copy(update={"engine": seen["engine"], "port": seen["port"]})
            out.warnings += database_notes(seen, db.machine, spec.machine)
        else:
            db = db.model_copy(update={"engine": db.engine or need_db.engine[0], "port": None})
            if db.use == "new":
                out.warnings.append(f"{db.machine} gets a database server ({db.engine}) that other apps can use too")
        spec = spec.model_copy(update={"needs": AppNeeds(database=db)})
        out.app = spec
        return spec

    def settle_address(out: Plan, spec: App, old: App | None) -> App:
        """The connections of the address exist and fit, and a new certificate has a definition of its own."""
        a = spec.address
        if old and old.address.name and old.address != a:
            gone = [c for c in (old.address.dns, old.address.proxy) if c]
            if gone and (a.name != old.address.name or {*gone} - {a.dns, a.proxy}):
                out.warnings.append(f"{old.address.name} goes away on {' and '.join(gone)} with the next app-install")
        if not a.name:
            return spec
        assert out.found.spec is not None
        if out.found.spec.publish is None:
            out.errors.append("address: this app has none, it does not say what to publish")
            return spec
        for other in store.list_apps():
            if other.id != spec.id and other.address.name == a.name:
                out.errors.append(f"address.name: {a.name} is the address of the app '{other.id}'")
        zones = {i.id: c.zone for i, c in publish.configs(store, DnsConfig)}
        if a.dns and a.dns not in zones:
            out.errors.append(f"address.dns: there is no enabled DNS connection '{a.dns}'")
        elif a.dns and not in_zone(a.name, zones[a.dns]):
            out.errors.append(f"address.name: {a.name} is not in the zone {zones[a.dns]} of the connection '{a.dns}'")
        proxies = {i.id: c for i, c in publish.configs(store, ProxyConfig)}
        if a.proxy and a.proxy not in proxies:
            out.errors.append(f"address.proxy: there is no enabled proxy connection '{a.proxy}'")
        elif a.proxy and any(a.name in h.domains for h in proxies[a.proxy].proxy_hosts):
            out.errors.append(f"address.name: the connection '{a.proxy}' has a proxy host for {a.name} in its own list")
        elif a.proxy and (job := next((h.job for h in job_hosts(store, a.proxy) if a.name in h.spec.domains), None)):
            out.errors.append(f"address.name: the job '{job}' has a proxy host for {a.name}")
        if a.dns in zones and (job := next((r.job for r in job_dns(store, a.dns).records
                                            if full_name(r.opts.name, zones[a.dns]) == a.name), None)):
            out.errors.append(f"address.name: the job '{job}' has a DNS record for {a.name}")
        elif a.dns in zones and (rules := job_dns(store, a.dns).rules):
            cfg = next(c for i, c in publish.configs(store, DnsConfig) if i.id == a.dns)
            names = rule_names(store, cfg, rules[0][1])
            if other_place(spec, names):
                out.errors.append(f"address.name: the job '{rules[0][0]}' gives {a.name} to the machine "
                                  f"{names[a.name]}")
        if a.certificate == NEW_CERTIFICATE:
            txt = [c for c in ([a.dns] if a.dns else []) + sorted(zones, key=lambda c: -len(zones[c]))
                   if c in zones and in_zone(a.name, zones[c]) and "txt" in integrations.capabilities_of(store, c)]
            if not txt:
                out.errors.append(f"address.certificate: no DNS connection can prove that {a.name} is yours (one with "
                                  "TXT records for its zone, like Cloudflare)")
                return spec
            mark = f"Certificate of the app '{spec.id}'"
            try:
                was = store.get_certificate(spec.id)
            except Exception:  # noqa: BLE001 - a hand-edited file
                was = Certificate(id=spec.id, domains=[a.name], dns=txt[0])
            if was and was.description != mark:
                out.errors.append(f"address.certificate: there is a certificate '{spec.id}' that is not the app's own. "
                                  f"Use its secret, or give the app another id")
                return spec
            cert = Certificate(id=spec.id, description=mark, domains=[a.name], dns=txt[0]) if was is None else \
                was.model_copy(update={"domains": [a.name], "dns": txt[0]})
            out.certificate = cert if cert != was else None
            spec = spec.model_copy(update={"address": a.model_copy(update={"certificate": cert.secret_name})})
            out.app = spec
        elif a.certificate and not a.certificate.startswith("npm:"):
            own = publish.certificate_of(store, spec)
            meta = store.vault.meta(a.certificate)
            if meta is None and own is None:
                out.errors.append(f"address.certificate: there is no certificate '{a.certificate}' in the secret store")
            elif meta and meta.get("kind") != "certificate":
                out.errors.append(f"address.certificate: '{a.certificate}' is a {meta.get('kind')}, not a certificate")
            elif meta and not (store.vault.env(meta.get("env") or "default") or {}).get("jobs"):
                out.errors.append(f"address.certificate: '{a.certificate}' is in an environment that runs may not use")
            else:
                names = own.domains if own else ((meta or {}).get("info") or {}).get("dns_names") or []
                if names and not publish.covers(names, a.name):
                    out.errors.append(f"address.certificate: '{a.certificate}' is for {', '.join(names)}, not for "
                                      f"{a.name}")
        if a.dns and a.dns in zones and (why := publish.record_of(store, spec, engine.address).error):
            out.errors.append(f"address: {why}")
        return spec

    def own_address(request: Request, spec: App, old: App | None) -> None:
        if machines(request) is not None and spec.address != (old.address if old else AppAddress()):
            raise HTTPException(403, "address: only somebody with access to every machine gives an app its address")

    def certificate_refs(spec: App | None) -> dict[str, dict]:
        """The certificate of the secret store that goes to the proxy with its private key."""
        c = spec.address.certificate if spec else ""
        return {c: {"generate": False, "env": None}} if c and not c.startswith("npm:") else {}

    def check_address(request: Request, p: Plan, old: App | None) -> None:
        """A certificate is a secret: the new one is written, an existing one goes to the proxy with its key."""
        a, was = p.app.address, old.address if old else None
        if p.certificate:
            check_target(store, store.vault, principal(request), p.certificate, store.get_certificate(p.certificate.id))
        else:
            kept = old if was and was.proxy == a.proxy else None
            check_rights(request, certificate_refs(p.app), certificate_refs(kept))

    def names_of(spec: App) -> set[str]:
        """The app's own secrets: whoever may save the app may have it use them."""
        found = store.get_set(spec.set, spec.version)
        keys = found.spec.secret_keys if found and found.spec else []
        return {secret_name(spec.id, k) for k in keys}

    def foreign(sels: list[ModuleSelection], spec: App) -> dict[str, dict]:
        return {k: v for k, v in secret_names(sels).items() if k not in names_of(spec)}

    def modules_of(spec: App | None) -> list[ModuleSelection]:
        try:
            return store.app_modules(spec).modules if spec else []
        except AppSetError:
            return []

    def shown(p: Plan) -> dict[str, Any]:
        """The preview: what the app sets up, before anything is saved."""
        mods = store.modules()
        if p.own:
            mods = with_checks(mods, {p.own[-1].module.key: p.checks})
        coming = [*p.add, *p.own]

        def seen(vm: Any, *extra: str) -> dict[str, Any]:
            """The machine as the app-install will show it to a module: with everything the app brings. A module may
            behave differently next to another one."""
            run = [m.key for name, m in coming if name == vm.name] + list(extra)
            others = [k for k, _, source in store.selections(vm) if source != f"app:{p.app.id}"]
            return vm_context(vm, None, {}, run, others + run)

        rows = []
        for (name, m), state in [*((m, "add") for m in p.add), *((m, "app") for m in p.own)]:
            mod, vm = mods.get(m.key), store.try_machine(name)
            row: dict[str, Any] = {"module": m.key, "machine": name, "name": mod.name if mod else m.id, "state": state,
                                   "from_hub": m.id in p.install, "inputs": m.inputs, "steps": []}
            if mod and not mod.errors and vm:
                try:
                    ctx = seen(vm)
                    row["steps"] = plan_lines(mod, resolve_inputs(mod, m.inputs, {}), ctx) + \
                        check_lines(mod, m.inputs, ctx)
                except (ValueError, TypeError) as e:
                    row["steps"] = [f"! {e}"]
            rows.append(row)
        for name, m in p.off:
            mod, vm = mods.get(m.key), store.try_machine(name)
            steps = plan_lines(mod.model_copy(update={"steps": mod.remove}), resolve_inputs(mod, m.inputs, {}),
                               seen(vm, m.key)) if mod and not mod.errors and vm else []
            rows.append({"module": m.key, "machine": name, "name": mod.name if mod else m.id,
                         "state": "remove" if steps else "stays", "from_hub": False, "inputs": {}, "steps": steps})
        rows += [{"module": m.id, "machine": name, "name": mods[m.id].name if m.id in mods else m.id,
                  "state": "present", "from_hub": False, "inputs": {}, "steps": []}
                 for name, m in p.shared if (name, m.id) not in {(a.machine, a.module.id) for a in p.add}]
        refs: dict[str, dict] = {r["name"]: r for m in p.own for r in secret_refs(m.module.inputs)}
        data = p.app.model_dump(mode="json", exclude_defaults=True)
        questions = p.found.spec.ask if p.found.spec else {}
        for key in list(data.get("values") or {}):
            v = data["values"][key]
            if key in questions and questions[key].type == "secret" and not str(v).startswith((VAULT_REF, SECRET_REF)):
                data["values"].pop(key)  # typed in: it goes to the secret store
        return {"app": data, "set": {"id": p.app.set, "version": p.found.version,
                                     "name": p.found.spec.name if p.found.spec else p.app.set},
                "ok": not p.errors, "errors": p.errors, "warnings": p.warnings, "modules": rows,
                "address": address_out(p.app),
                "certificate": p.certificate.model_dump(mode="json", exclude_defaults=True) if p.certificate else None,
                "takes_over": p.takes.model_dump() | {"confirm": p.takes.confirm} if p.takes else None,
                "install_from_hub": p.install, "services": compose_services([m.module for m in p.own]),
                "secrets": [{"name": n, "generate": r["generate"], "exists": store.vault.exists(n)
                             if n.startswith(f"inputs/{APP_SECRETS}{p.app.id}/") else None}
                            for n, r in sorted(refs.items())],
                "file": yaml.safe_dump(data, sort_keys=False, allow_unicode=True)}

    def address_out(spec: App) -> dict[str, Any]:
        """``url`` = where people reach the app; empty when its set does not say what it publishes."""
        found = store.get_set(spec.set, spec.version)
        try:
            url = address_of(found.spec, spec, store)["url"] if found and found.spec else ""
        except AppSetError:
            url = ""
        return {"url": url, "name": spec.address.name}

    def describe(spec: App) -> dict[str, Any]:
        found = store.get_set(spec.set, spec.version)
        problem, own, shared, images, off = "", [], [], set(), []
        running, backed_up, outdated = store.app_running(spec.id) or {}, False, False
        if lost := [name for name in spec.machines if store.try_machine(name) is None]:
            problem = f"the machine '{lost[0]}' is not in the spec"
        try:
            found_modules = store.app_modules(spec)
            own = [m.module.key for m in found_modules.own]
            shared = [m.module.id for m in found_modules.shared]
            off = [m.module.key for m in store.app_leftovers(spec, found_modules)]
            images = {s["image"] for s in compose_services([m.module for m in found_modules.own])}
            change = appupdate.compare(running, spec, found_modules)
            outdated = change is not None
            backed_up = change is not None and appupdate.has_backup(running, spec, change)
        except AppSetError as e:
            problem = problem or str(e)
        mark = f"app '{spec.id}': "
        problem = problem or "; ".join(p.removeprefix(mark) for name in spec.machines
                                       for p in store.app_problems(name) if p.startswith(mark))
        checks = [{**c, "machine": name} for name in spec.machines
                  for c in engine.service_state.view(name, False)["checks"]
                  if not c["source"] and c["module"] in own]
        states = {c["status"] for c in checks}
        last = max((j for j in runs() if j.action in ("app-install", "app-remove") and j.target == spec.id),
                   key=lambda j: j.created, default=None)
        newest = store.get_set(spec.set)
        update = newest.version if newest and newest.spec and not newest.errors and found and \
            version_tuple(newest.version) > version_tuple(found.version) else None
        return {"app": spec.model_dump(mode="json"), "name": spec.name or (found.spec.name if found and found.spec
                                                                         else spec.id),
                "running": running.get("version") if running.get("installed") else None,
                "url": address_out(spec)["url"], "problem": problem, "modules": own, "shared": shared, "update": update,
                "outdated": outdated,  # an app-install would bring another version or image
                "switched_off": off,  # and still on the machine: the next app-install takes them off
                # an earlier try of the update that waits made its backup: the next one uses it
                "backed_up": backed_up,
                "secrets_set": sorted(stored_keys(spec.id)),
                # an entry the set has caught up with no longer counts
                "own_images": [f"{i}:{t}" for i, t in spec.images.items() if f"{i}:{t}" in images],
                "status": "failed" if "failed" in states else "unknown" if "unknown" in states else
                "ok" if states else "none", "checks": checks,
                "last_run": {"id": last.id, "action": last.action, "status": last.status, "created": last.created,
                             "waiting": last.waiting}
                if last else None}

    # --- apps ----------------------------------------------------------------------------------------
    @app.get("/api/apps")
    def list_apps(request: Request) -> dict:
        """Every app: its file (``app``), its own ``modules`` on the machine and the ``shared`` ones it needs,
        ``status`` of their service checks (ok, failed, unknown, none), ``problem`` when it does not work out,
        ``update`` = a newer version of its set in the workspace, ``last_run``."""
        limited = machines(request)
        return {"apps": [describe(a) for a in store.list_apps() if limited is None or a.machine in limited],
                "broken": store.broken_apps() if limited is None else {}}

    @app.get("/api/apps/{app_id}")
    def get_app(app_id: str, request: Request) -> dict:
        return describe(the_app(app_id, request))

    @app.post("/api/apps/preview")
    def preview_app(body: PreviewIn, request: Request) -> dict:
        """What saving and installing this app means, without changing anything: its modules with inputs and steps
        (``state``: app = its own, add = goes into the machine's module list, present = is there already, remove = its
        answers switch it off and app-install runs its `remove` steps, stays = switched off without such steps),
        modules that come from the hub first, the containers its compose file starts with their ``risks``, the secrets,
        and ``errors`` that keep it from being saved. ``takes_over``: modules the machine has in its own list and a
        new app would take over (``take_over_modules``), with the answers and secrets that come from them (``values``,
        ``secrets``), the inputs that change (``changes``) and those that need a yes (``confirm``, ``drop_values``).
        With ``new_machine`` the machine is made together with the app; ``new_machine`` in the answer is its spec."""
        with with_new(body.new_machine, request, spec := body.app()):
            return {**preview(spec, request),
                    "new_machine": body.new_machine.model_dump(mode="json") if body.new_machine else None}

    def preview(spec: App, request: Request) -> dict[str, Any]:
        need(machines(request), spec.machines, "read")
        old = store.try_app(spec.id)
        if old:
            the_app(spec.id, request)
        own_address(request, spec, old)
        p = prepare(spec, old, by(request, spec.id))
        out, a = shown(p), p.app.address
        if a.name and not p.errors and (a.dns or a.proxy) and machines(request) is None:
            found = publish.look(store, p.app, engine.address, actor(request))
            vm = store.try_machine(p.app.machine)
            if isinstance(vm, VM) and vm.vmid is None and engine.address(vm) is None:
                # DHCP: nothing is wrong, app-install knows the address once the machine runs
                found |= {"dns": None, "proxy": None, "problems": [
                    f"{vm.name} gets its address when it is made; {p.app.address.name} is set up after that"]}
            out["address"] |= {k: found[k] for k in ("dns", "proxy")}
            out["address"]["conflicts"] = publish.conflicts(found)
            out["warnings"] = [*out["warnings"], *found["problems"], *out["address"]["conflicts"]]
        return out

    def by(request: Request, app_id: str) -> Request | None:
        return None if (store.apps_dir / f"{app_id}.yaml").exists() else request

    def check_take_over(p: Plan, body: AppIn) -> None:
        """The modules leave the machine's list only when that was asked for, with a yes for each lost value."""
        if p.takes is None:
            return
        if not body.take_over_modules:
            raise HTTPException(409, "; ".join(f"{t['machine']} has '{t['module']}' already in its module list"
                                               for t in p.takes.modules)
                                + ". The app can take that over (take_over_modules); the preview says what changes")
        if missing := [n for n in p.takes.confirm if n not in body.drop_values]:
            raise HTTPException(409, f"the app does not keep these values of the machine: {', '.join(missing)}. "
                                     "Agree to each with drop_values")

    def to_take_over(spec: App, request: Request) -> tuple[App, dict[str, Any] | None]:
        """(the app, what is under its address). An access list of a proxy host that is taken over stays."""
        a = spec.address
        if not a.name or not (a.dns or a.proxy) or store.get_set(spec.set, spec.version) is None:
            return spec, None
        if machines(request) is not None:
            raise HTTPException(403, "take_over: only somebody with access to every machine takes things over")
        found = publish.look(store, spec, engine.address, actor(request))
        if found["problems"]:
            raise HTTPException(502, "take_over: " + "; ".join(found["problems"]))
        host = found["proxy"]
        if host and host["status"] == "conflict":
            if host["others"]:
                raise HTTPException(409, f"take_over: the proxy host serves {', '.join(host['others'])} too. Take it "
                                         "over on the page of the connection, or use another name")
            if host["access_list"] and a.access_list is None:
                spec = spec.model_copy(update={"address": a.model_copy(update={"access_list": host["access_list"]})})
        return spec, found

    def save(body: AppIn, old: App | None, request: Request) -> dict:
        if body.new_machine and old:
            raise HTTPException(422, "new_machine: only a new app comes with its machine")
        with addresses if body.new_machine else nullcontext(), with_new(body.new_machine, request, body.app):
            return save_app(body, old, request)

    def save_app(body: AppIn, old: App | None, request: Request) -> dict:
        need(machines(request), body.app.machines, "run")
        own_address(request, body.app, old)
        found = None
        if body.take_over:
            body.app, found = to_take_over(body.app, request)
        with store.lock:
            who = by(request, body.app.id)
            p = prepare(body.app, old, who)
            if p.errors:
                raise HTTPException(422, "; ".join(p.errors))
            check_take_over(p, body)
            if p.install:
                if not body.install_modules:
                    raise HTTPException(409, f"{p.app.set} needs modules that are not in the workspace: "
                                             + ", ".join(p.install))
                if machines(request) is not None:
                    raise HTTPException(403, f"{p.app.set} needs {', '.join(p.install)} from the hub: only somebody "
                                             "with access to every machine installs modules")
            need(machines(request), p.app.machines, "run")
            check_address(request, p, old)
            check_rights(request, foreign([m.module for m in p.own + p.add], p.app),
                         foreign(modules_of(old), old) if old else None)
            from_hub = p.install
            for mid in from_hub:
                if mid not in store.modules():  # another one may have brought it along
                    with approvals(request, trusted=True):
                        hub.install(mid, author=author(request))
            if from_hub:  # the inputs are checked against what came
                p = prepare(body.app, old, who)
                if p.errors:
                    raise HTTPException(422, "; ".join(p.errors))
                check_take_over(p, body)
            place = APP_SECRETS + p.app.id
            takes = p.takes.modules if p.takes else []
            changed = list(dict.fromkeys([*(m.machine for m in p.add), *(t["machine"] for t in takes)]))
            what = f"proxer: {'update' if old else 'add'} app {p.app.id}"
            new = body.new_machine
            if new:
                what += f" on the new machine {new.name}"
                auditlog.note(p.app.id, f"with the new machine {new.name}")
            if takes:
                what += f", with {', '.join(t['module'] for t in takes)} of {' and '.join(changed)}"
                auditlog.note(p.app.id, f"took over {', '.join(t['module'] for t in takes)}")
            with commit(request, what), store.all_or_nothing(
                    app=p.app, machines=[*changed, *([new.name] if new and new.name not in changed else [])]), \
                    approvals(request, place, provided=names_of(p.app)):
                if new:
                    with approvals(request, new.name, new.modules):
                        store.save_vm(new, actor(request))
                for key, move in p.moves.items():
                    store.vault.put(secret_name(p.app.id, key), move.value, "password",
                                    f"{key} of the app {p.app.id}", actor(request))
                if p.certificate:
                    store.save_certificate(p.certificate)
                store.save_app(p.app, actor(request))  # first: a module in both lists is the machine's
                if p.off and (running := store.app_running(p.app.id)):
                    store.save_app_running(p.app.id, appupdate.switched_off(running, p.off))
                for name in changed:
                    vm = store.get_machine(name)
                    assert vm is not None  # prepare checked it
                    gone = {t["module"] for t in takes if t["machine"] == name}
                    more = [m.module for m in p.add if m.machine == name]
                    with approvals(request, name, more):
                        vm.modules = [*(m for m in vm.modules if m.key not in gone), *more]
                        (store.save_host if isinstance(vm, Host) else store.save_vm)(vm, actor(request))
                    for key in gone:
                        prefix = input_secret_name(name, key, "")
                        for move in p.moves.values():
                            if move.entry.startswith(prefix):
                                store.vault.delete(move.entry, actor(request))
        if found:
            try:
                publish.take_over(store, p.app, engine.address, actor(request), found)
            except integrations.IntegrationError as e:
                p.warnings.append(f"nothing was taken over: {e}")
        return {**describe(store.get_app(p.app.id)), "warnings": p.warnings,  # type: ignore[arg-type]
                "installed": from_hub, "added": [m.module.id for m in p.add],
                "taken_over": [t["module"] for t in takes]}

    @app.post("/api/apps", status_code=201)
    def create_app(body: AppIn, request: Request) -> dict:
        """Save a new app (apps/<id>.yaml). Missing modules are installed from the hub, shared ones are added to
        the machine's list. Nothing happens on the machine before the run ``app-install``."""
        auditlog.note(body.app.id)
        if (store.apps_dir / f"{body.app.id}.yaml").exists():
            raise HTTPException(409, f"an app '{body.app.id}' exists already")
        return save(body, None, request)

    @app.put("/api/apps/{app_id}")
    def put_app(app_id: str, body: AppIn, request: Request) -> dict:
        """Change the answers, the name or the version of the set. The machine is fixed. An empty secret answer keeps
        the stored one. Run ``app-install`` afterwards."""
        if body.app.id != app_id:
            raise HTTPException(400, "id in path and body differ")
        if not (store.apps_dir / f"{app_id}.yaml").exists():
            raise HTTPException(404, "app not found")
        old = store.try_app(app_id)
        if old:
            the_app(app_id, request, "run")
        elif machines(request) is not None:
            raise HTTPException(404, "app not found")
        return save(body, old, request)

    @app.delete("/api/apps/{app_id}")
    def delete_app(app_id: str, request: Request) -> dict:
        """Take the app out of the workspace only: what it set up keeps running, and Proxer no longer looks after
        it. The run ``app-remove`` takes it off the machine first and is what is usually wanted."""
        old = store.try_app(app_id)
        if old or machines(request) is not None:
            the_app(app_id, request, "run")
        with commit(request, f"proxer: forget app {app_id}"), approvals(request, APP_SECRETS + app_id):
            if not store.delete_app(app_id, actor(request)):
                raise HTTPException(404, "app not found")
        return {"ok": True, "note": f"What the app set up on {old.machine} is still there." if old else ""}

    # --- what is there already ----------------------------------------------------------------------
    def in_reach(request: Request, right: str = "read") -> list[Any]:
        limited = machines(request)
        return [m for m in store.list_machines() if limited is None or right in limited.get(m.name, ())]

    @app.get("/api/survey")
    def get_survey(request: Request) -> dict:
        """What the last look at each machine found: Docker with free space, database servers (installed or in a
        container) with version and extensions, disks and mounted shares. Asks no machine."""
        mine = {m.name for m in in_reach(request)}
        return {"machines": {k: v for k, v in store.load_survey().items() if k in mine}}

    @app.post("/api/survey")
    def make_survey(body: SurveyIn, request: Request) -> dict:
        """Look at the machines now. Reads only, over SSH; may take some seconds. A physical host has to be named."""
        if body.machines is None:
            names = [m.name for m in in_reach(request, "run") if m.started and not isinstance(m, Host)
                     and not m.appliance]
        else:
            names = body.machines
            need(machines(request), names, "run")
            if unknown := [n for n in names if not NAME_RE.match(n) or store.try_machine(n) is None]:
                raise HTTPException(404, f"no machine '{unknown[0]}'")
        return {"machines": engine.survey(names)}

    @app.post("/api/apps/offers")
    def app_offers(body: OffersIn, request: Request) -> dict:
        """What of the things that are there already an app of this set can use, from the last look at the
        machines (POST /api/survey): ``machines`` for it (``runs``: has it already)
        and ``new_machine`` (what a new one should have),
        ``needs.database`` and ``storage`` per question of that type. Each list starts with the suggestion;
        ``ok: false`` says in ``notes`` why not. ``choice`` goes into the app's ``needs.database``, ``value`` into
        its answer. ``address``: DNS and proxy connections and certificates; with a ``name`` what they have for it."""
        found = the_set(body.set, body.version)
        if found.spec is None or found.errors:
            raise HTTPException(422, f"{body.set} {found.version}: {'; '.join(found.errors)}")
        mine, survey = in_reach(request, "run"), store.load_survey()
        ranked = places(found.spec, mine, survey)
        with with_new(body.new_machine, request):
            return offers(body, request, found, [*mine, *([body.new_machine] if body.new_machine else [])], survey,
                          ranked)

    def offers(body: OffersIn, request: Request, found: LoadedSet, mine: list[Any], survey: dict[str, dict],
               ranked: list[dict]) -> dict[str, Any]:
        assert found.spec is not None
        if body.machine:
            need(machines(request), [body.machine], "run")
            if store.try_machine(body.machine) is None:
                raise HTTPException(404, f"no machine '{body.machine}'")
        best = next((p["machine"] for p in ranked if p["runs"] or p["fits"] and p["asked"]), "")
        where = body.machine or best
        # whole connections, not machines: only for accounts that see everything
        shares = nas_shares(store.load_integration_state()) if machines(request) is None else []
        db = found.spec.needs.database
        there = store.try_machine(where) if where else None
        name = body.name.strip().lower().rstrip(".")
        addresses = publish.offers(store, name, engine.address, actor(request)) \
            if found.spec.publish and machines(request) is None else None
        return {"set": {"id": found.id, "version": found.version}, "machine": where, "machines": ranked,
                "new_machine": found.spec.machine.model_dump() if found.spec.machine else None,
                "needs": {"database": databases(db, where, mine, survey, store.list_apps())} if db else {},
                "storage": {k: storage(where, store.address_of(where) if where else None, survey, shares,
                                       isinstance(there, VM) and there.made_unprivileged)
                            for k, q in found.spec.ask.items() if q.type == "storage"},
                "address": addresses}

    # --- app sets ----------------------------------------------------------------------------------
    def set_out(s: LoadedSet, full: bool = False) -> dict[str, Any]:
        used = sorted(a.id for a in store.list_apps() if (a.set, a.version) == (s.id, s.version))
        state = hub.app_set_state(s.id, s.version)
        out: dict[str, Any] = {"id": s.id, "version": s.version, "errors": s.errors, "warnings": s.warnings,
                               "used_by": used,
                               "state": state["state"] if state else "own",
                               **{k: getattr(s.spec, k) if s.spec else "" for k in (
                                   "name", "description", "category", "icon", "homepage", "min_proxer")}}
        if full:
            folder = Path(s.path)
            out |= {"set": s.spec.model_dump(mode="json") if s.spec else None, "files": set_files(folder),
                    "yaml": (folder / SET_FILE).read_text() if (folder / SET_FILE).is_file() else ""}
        return out

    def visible(out: dict, request: Request) -> dict:
        limited = machines(request)
        if limited is not None:
            mine = {a.id for a in store.list_apps() if a.machine in limited}
            out["used_by"] = [i for i in out["used_by"] if i in mine]
        return out

    def checked(body: SetIn) -> tuple[LoadedSet, str]:
        """The set as it would load from the workspace, and the text of its set.yaml."""
        text = yaml.safe_dump(body.spec, sort_keys=False, allow_unicode=True) if body.spec is not None else body.yaml
        if len(body.files) > MAX_FILES or any(len(t.encode()) > MAX_FILE for t in [text, *body.files.values()]):
            raise HTTPException(422, f"at most {MAX_FILES} files of {MAX_FILE // 1024} KiB each")
        if bad := [n for n in body.files if not FILE_NAME_RE.match(n) or n == SET_FILE]:
            raise HTTPException(422, f"files: '{bad[0]}' is not possible (plain names, without {SET_FILE})")
        try:
            data = yaml.safe_load(text)
            head = AppSet(**(data if isinstance(data, dict) else {}))
        except ValidationError as e:
            raise HTTPException(422, "; ".join(
                f"{'.'.join(map(str, x['loc'])) or SET_FILE}: {x['msg'].removeprefix('Value error, ')}"
                for x in e.errors())) from None
        except (yaml.YAMLError, TypeError) as e:
            raise HTTPException(422, f"{SET_FILE}: {' '.join(str(e).split())[:300]}") from None
        with tempfile.TemporaryDirectory(prefix="proxer-set-") as tmp:
            folder = Path(tmp) / head.id / head.version
            folder.mkdir(parents=True)
            for name, content in {**body.files, SET_FILE: text}.items():
                (folder / name).write_text(content)
            return load_set(folder), text

    @app.get("/api/app-sets")
    def list_sets(request: Request) -> dict:
        """The app sets of the workspace, every version (newest first), with the apps made from each."""
        return {"sets": [visible(set_out(s), request) for s in store.list_sets()]}

    @app.get("/api/app-sets/{set_id}")
    def get_set(set_id: str, request: Request, version: str = "") -> dict:
        """One version (default: the newest) with its questions (``set.ask``), modules and files."""
        out = visible(set_out(the_set(set_id, version), full=True), request)
        out["versions"] = [s.version for s in store.list_sets() if s.id == set_id]
        return out

    @app.post("/api/app-sets/check")
    def check_set(body: SetIn) -> dict:
        """Whether a set is written correctly. Saves nothing. ``warnings``: keys of a question that nothing reads."""
        found, _ = checked(body)
        return {"ok": not found.errors, "id": found.id, "version": found.version, "errors": found.errors,
                "warnings": found.warnings, "set": found.spec.model_dump(mode="json") if found.spec else None}

    # --- a set of your own ------------------------------------------------------------------------------
    def ask_machine(name: str, request: Request, ask: Callable[[Any], Any]) -> Any:
        need(machines(request), [name], "run")
        vm = store.try_machine(name) if NAME_RE.match(name) else None
        if vm is None:
            raise HTTPException(404, f"no machine '{name[:80]}'")
        try:
            return engine.on_machine(vm, ask)
        except (DraftError, EngineError) as e:
            raise HTTPException(422, f"{name}: {e}") from None

    @app.post("/api/app-sets/running")
    def running_apps(body: RunningIn, request: Request) -> dict:
        """What runs in Docker on a machine: compose projects and single containers. Reads only."""
        found = ask_machine(body.machine, request, setdraft.running)
        return {"machine": body.machine, "running": [{k: a[k] for k in ("name", "kind", "containers")} for a in found]}

    @app.post("/api/app-sets/draft")
    def draft_set(body: DraftIn, request: Request) -> dict:
        """A set made from a compose file, or from what runs on a machine. Saves nothing: look through it, change
        what does not fit, and PUT it. ``variables`` says what became of each variable of the compose file: ``fixed``,
        ``question``, ``secret``, ``database`` or ``address``. Passwords are not in the answer."""
        if bool(body.compose.strip()) == bool(body.app):
            raise HTTPException(422, "give either `compose`, or `machine` and `app`")
        compose, env = body.compose, body.env
        if body.app:
            compose, found_env = ask_machine(body.machine, request, lambda c: setdraft.read_running(c, body.app))
            env = f"{found_env}\n{env}"
        try:
            made = setdraft.draft(compose, set_id=body.id, name=body.name or body.id, env=env, ask=body.ask,
                                  keep=body.keep, min_proxer=__version__)
        except DraftError as e:
            raise HTTPException(422, str(e)) from None
        except (TypeError, ValueError, AttributeError, KeyError, IndexError) as e:
            log.warning("draft of an app set: %s", type(e).__name__)  # not the message: it may quote the file
            raise HTTPException(422, "the compose file has a form Proxer does not understand. The output of "
                                     "`docker compose config` is easier to read") from None
        found, text = checked(SetIn(spec=made.spec, files=made.files))
        notes = list(made.notes)
        if body.app:
            notes.append(f"The new app starts empty. The data of {body.app} on {body.machine} is not copied")
        return {"id": found.id, "version": found.version, "yaml": text, "files": made.files, "spec": made.spec,
                "variables": made.variables, "notes": notes, "errors": found.errors}

    def shared(set_id: str, version: str) -> tuple[LoadedSet, setshare.Shared]:
        found = the_set(set_id, version)
        folder = Path(found.path)
        files = {SET_FILE: (folder / SET_FILE).read_text(), **set_files(folder)}
        apps, vms = store.list_apps(), store.list_machines()
        known = setshare.Known(
            addresses={a for m in vms if (a := store.vm_address(m))},
            names={a.address.name for a in apps if a.address} | {
                d.removeprefix("*.") for c in store.list_certificates() for d in c.domains} | {
                h for i in store.list_integrations()
                if i.type != "cloudflare" and (h := urlsplit(i.endpoint).hostname)},
            words={m.name for m in vms} - {set_id} - set(store.modules()),
            secrets=set(store.vault.values().values()))
        offered = {m["id"] for m in hub.catalog()["modules"]}
        return found, setshare.share(files, known, offered, store.modules())

    def share_out(found: LoadedSet, out: setshare.Shared) -> dict:
        return {"id": found.id, "version": found.version, "files": out.files, "changes": out.changes,
                "check": out.check, "problems": out.problems, "digest": out.digest,
                "repository": setshare.repository(store.load_settings().hub.sources)}

    @app.get("/api/app-sets/{set_id}/share")
    def share_set(set_id: str, version: str = "") -> dict:
        """The set as others would get it. Addresses, DNS names and mail addresses of this homelab are replaced
        (``changes``), ``check`` names what a person has to look at, ``problems`` what the hub would refuse."""
        return share_out(*shared(set_id, version))

    @app.get("/api/app-sets/{set_id}/archive")
    def set_archive(set_id: str, version: str = "") -> Response:
        """The set as a .tar.gz another Proxer takes (POST /api/hub/upload), cleaned like for ``share``."""
        found, out = shared(set_id, version)
        if leaks := [p for p in out.problems if p.endswith(setshare.LEAK)]:
            raise HTTPException(422, "; ".join(leaks))
        return Response(setshare.archive(found.id, out.files), media_type="application/gzip", headers={
            "Content-Disposition": f'attachment; filename="{found.id}-{found.version}.tar.gz"'})

    @app.post("/api/app-sets/{set_id}/submit")
    def submit_set(set_id: str, body: SubmitIn, request: Request) -> dict:
        """Open a pull request with the set on GitHub, for the public hub. Everything ``share`` shows is public
        then, with the GitHub account of the token as its author, and cannot be taken back. Admins only."""
        found, out = shared(set_id, body.version)
        if out.problems:
            raise HTTPException(422, "; ".join(out.problems))
        if out.digest != body.digest:
            raise HTTPException(409, "the app is not what the preview showed: look at it again")
        repo = body.repository or setshare.repository(store.load_settings().hub.sources)
        if not repo:
            raise HTTPException(422, "the hub is not on GitHub: name a `repository`")
        auditlog.note(f"{set_id} {found.version}", f"to {repo}")
        token = store.vault.get(body.token_secret, actor(request))
        if not token:
            raise HTTPException(422, f"the secret store has no entry '{body.token_secret}'")
        assert found.spec is not None  # it has no problems
        try:
            url = setshare.GitHub(token.strip(), github_transport).submit(
                repo, found.id, found.version, out.files, f"App {found.spec.name} {found.version}",
                body.text.strip() or found.spec.description)
        except setshare.SubmitError as e:
            raise HTTPException(502, str(e)) from None
        log.info("app %s %s submitted to %s", found.id, found.version, repo)
        return {"id": found.id, "version": found.version, "repository": repo, "url": url}

    @app.put("/api/app-sets/{set_id}")
    def put_set(set_id: str, body: SetIn, request: Request, create: bool = False) -> dict:
        """Write a version of a set (sets/<id>/<version>/, the version is the one in set.yaml). Apps that use this
        version follow with their next run; a new version leaves them alone until they are moved to it.
        ``?create=true`` answers 409 when that version exists."""
        found, text = checked(body)
        if found.id != set_id:
            raise HTTPException(400, "id in path and set.yaml differ")
        if found.errors:
            raise HTTPException(422, "; ".join(found.errors))
        exists = store.get_set(set_id, found.version) is not None
        if create and exists:
            raise HTTPException(409, f"{set_id} {found.version} exists already; pick a higher version")
        with store.lock:
            users = [a for a in store.list_apps() if (a.set, a.version) == (set_id, found.version)]
            assert found.spec is not None  # it has no errors
            own = {secret_name(a.id, k) for a in users for k in found.spec.secret_keys}
            verb = "update" if exists else "add"
            with commit(request, f"proxer: {verb} version {found.version} of the app {set_id}"), \
                    approvals(request, provided=own):
                store.save_set(set_id, found.version, text, body.files)
        return get_set(set_id, request, found.version)

    @app.delete("/api/app-sets/{set_id}")
    def delete_set(set_id: str, version: str, request: Request) -> dict:
        """Remove one version of a set. Refused while an app uses it."""
        found = the_set(set_id, version)
        if users := set_out(found)["used_by"]:
            raise HTTPException(409, f"still used by {', '.join(users)}: move them to another version, or remove "
                                     "them first")
        with commit(request, f"proxer: remove version {version} of the app {set_id}"):
            store.delete_set(set_id, version)
            hub.drop_lock_entries()
        return {"ok": True}

    return put_app, describe
