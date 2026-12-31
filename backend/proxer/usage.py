"""What uses what: the direct references between machines, modules and job definitions (GET /api/usage).

Worked out from the workspace on every call, nothing is stored, so a rename or a removal shows at once. A
reference is one line in a spec: a machine's module, a job's machine, a proxy host's target. ``missing`` marks
one that leads nowhere. Secrets appear by name only (main.secret_usage finds them).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from .energy_api import load as load_energy
from .engine.modules import BUILTIN_IDS, base_id
from .integrations.dns import DnsRecordOpts
from .integrations.nas import NasShareOpts
from .integrations.proxy import ProxyHostSpec
from .models import INTEGRATION_ACTIONS, Host, HostScope, JobDef, Machine
from .pipelines import SCOPED, resolve_hosts

if TYPE_CHECKING:
    from .store import Store

# (kind, id); kind: vm, host, baseline, module, job, image, certificate, integration, secret, app, documentation, energy
Node = tuple[str, str]
SUBJECTS = {"machine": ("vm", "host"), "module": ("module",), "job": ("job",)}  # what GET /api/usage answers for


@dataclass
class Reference:
    source: Node
    target: Node
    how: list[str] = field(default_factory=list)  # short notes, "tag web"; empty when there is nothing to add
    missing: bool = False


class Usage:
    """Every reference of the workspace. ``secrets``: main.secret_usage(), ``stored``: the names in the vault."""

    def __init__(self, store: Store, secrets: dict[str, list[dict]] | None = None, stored: set[str] | None = None):
        self._refs: dict[tuple[Node, Node], Reference] = {}
        self._machines = store.list_machines()
        self._kind = {m.name: "host" if isinstance(m, Host) else "vm" for m in self._machines}
        # a file that does not load is still there
        self._kind.update({PurePath(f).stem: "vm" for f in store.broken_vms()})
        self._kind.update({PurePath(f).stem: "host" for f in store.broken_hosts()})
        modules, images, jobs = store.modules(), store.list_images(), store.list_jobdefs()
        settings, baseline = store.load_settings(), store.load_baseline()
        self._apps = {a.id for a in store.list_apps()}
        self._known = {
            "module": set(modules), "job": {j.id for j in jobs} | _stems(store.broken_jobdefs()),
            "image": {i.id for i in images} | set(settings.templates) | _stems(store.broken_images()),
            "certificate": {c.id for c in store.list_certificates()} | _stems(store.broken_certificates()),
            "integration": {i.id for i in store.list_integrations()} | _stems(store.broken_integrations())}

        for m in self._machines:
            me = (self._kind[m.name], m.name)
            for mid, _, origin in store.selections(m, baseline):
                if base_id(mid) in BUILTIN_IDS:  # the area Users: no module a person could open
                    continue
                self._add(me, ("module", base_id(mid)), "from the baseline" if origin == "baseline" else
                          f"app {origin[4:]}" if origin.startswith("app:") else "")
            if not isinstance(m, Host) and not m.imported and not m.is_container:
                self._add(me, ("image", m.image))
        for app in store.list_apps():
            for name in app.machines:
                self._machine(("app", app.id), name, "runs on it" if name == app.machine else "its database")
            a = app.address
            for conn, how in ((a.dns, "DNS record"), (a.proxy, "proxy host")):
                if conn:
                    self._add(("app", app.id), ("integration", conn), how)
        for sel in baseline.modules:
            self._add(("baseline", "baseline"), ("module", sel.id), "" if baseline.enabled else "baseline is off")
        for name in baseline.exclude:
            self._machine(("baseline", "baseline"), name, "left out")
        if settings.documentation.machine:
            self._machine(("documentation", "documentation"), settings.documentation.machine,
                          "its folder" if settings.documentation.enabled else "its folder, switched off")
        for meter in load_energy(store)[0].meters:
            if meter.measures.kind == "machine":
                self._machine(("energy", "energy"), meter.measures.id, "its plug")
        for mod in modules.values():
            for mid in mod.requires:
                self._add(("module", mod.id), ("module", mid), "requires it")
        for img in images:
            for mid in img.vm_defaults.modules:
                self._add(("image", img.id), ("module", mid), "for new machines")
        for jd in jobs:
            self._job(jd)
        for cert in store.list_certificates():
            if cert.deploy:
                self._add(("certificate", cert.id), ("job", cert.deploy), "after it is renewed")
        for integ in store.list_integrations():
            self._integration(("integration", integ.id), integ.config)
        for name, uses in (secrets or {}).items():
            if name.startswith("inputs/"):  # a machine's own value, not a reference
                continue
            for u in uses:
                missing = stored is not None and name not in stored and not u["generate"]
                self._add((u["kind"], u["id"]), ("secret", name), missing=missing)

    def _add(self, source: Node, target: Node, how: str = "", missing: bool | None = None) -> None:
        ref = self._refs.setdefault((source, target), Reference(source, target))
        if how and how not in ref.how:
            ref.how.append(how)
        ref.missing = target[1] not in self._known[target[0]] if missing is None else missing

    def _machine(self, source: Node, name: str, how: str) -> None:
        self._add(source, (self._kind.get(name, "vm"), name), how, missing=name not in self._kind)

    def _scope(self, source: Node, scope: HostScope, machines: list[Machine], what: str = "") -> None:
        tags = {m.name: sorted(set(m.tags) & set(scope.tags)) for m in machines}
        for name in dict.fromkeys([*(n for n in scope.names if n not in scope.exclude),
                                   *resolve_hosts(scope, machines)]):
            how = "every machine" if scope.all else "" if name in scope.names else \
                ", ".join(f"tag {t}" for t in tags[name])
            self._machine(source, name, what or how)
        for name in scope.exclude:
            self._machine(source, name, "left out")

    def _job(self, jd: JobDef) -> None:
        me = ("job", jd.id)
        for step in (s for stage in jd.stages for s in stage.steps):
            for sel in step.modules or []:
                self._add(me, ("module", sel.id))
            for key in step.options.get("only") or []:
                self._add(me, ("module", base_id(key)), "only it")
            if app := step.options.get("app"):
                self._add(me, ("app", app), "only its modules", missing=app not in self._apps)
            if step.action in SCOPED:
                self._scope(me, step.hosts, self._machines)
            pilot = step.options.get("pilot")
            if isinstance(pilot, str) and "${" not in pilot:
                self._machine(me, pilot, "pilot")
            shared = NasShareOpts.model_validate(step.options).nfs_spec() if step.action == "nas-share" else None
            for name in shared.machines if shared else []:
                self._machine(me, name, "NFS share")
            if step.action == "dns-machines":
                self._scope(me, step.hosts, self._machines, "DNS record")
            elif step.action == "dns-record" and (vm := DnsRecordOpts.model_validate(step.options).vm):
                self._machine(me, vm, "DNS record")
            elif step.action == "proxy-host" and (vm := ProxyHostSpec.model_validate(step.options).vm):
                self._machine(me, vm, "proxy host")
            if step.target:
                kind = "image" if step.action == "image-build" else \
                    "integration" if step.action in INTEGRATION_ACTIONS else "certificate"
                self._add(me, (kind, step.target))

    def _integration(self, me: Node, config: dict[str, Any]) -> None:
        """Its proxy hosts, NFS shares and DNS names. Read as plain data: a connection's settings are its provider's."""
        hosts = config.get("proxy_hosts")
        for h in hosts if isinstance(hosts, list) else []:
            if isinstance(h, dict) and isinstance(h.get("vm"), str) and h["vm"]:
                self._machine(me, h["vm"], "proxy host")
        shares = config.get("nfs")
        for s in shares if isinstance(shares, list) else []:
            names = s.get("machines") if isinstance(s, dict) else None
            for name in names if isinstance(names, list) else []:
                if isinstance(name, str) and name:
                    self._machine(me, name, "NFS share")
        if isinstance(config.get("machine"), str):
            self._machine(me, config["machine"], "backup server")
        machines = config.get("machines")
        if isinstance(machines, dict) and machines.get("enabled"):
            try:
                scope = HostScope.model_validate(machines.get("hosts") or {"all": True})
            except ValidationError:
                return  # the connection's own page says what is wrong
            for name in resolve_hosts(scope, self._machines):
                self._machine(me, name, "DNS record")

    def of(self, kind: str, ident: str, shown: Callable[[Node], bool]) -> dict[str, list[dict]] | None:
        """``used_by`` and ``uses`` of one machine, module or job, without what ``shown`` refuses."""
        node = next(((k, ident) for k in SUBJECTS[kind] if ident in (
            {n for n, v in self._kind.items() if v == k} if kind == "machine" else self._known[k])), None)
        if node is None or not shown(node):
            return None

        def out(n: Node, r: Reference) -> dict:
            return {"kind": n[0], "id": n[1], "how": r.how, "missing": r.missing}

        rows = sorted(self._refs.values(), key=lambda r: (r.source, r.target))
        return {"used_by": [out(r.source, r) for r in rows if r.target == node and shown(r.source)],
                "uses": [out(r.target, r) for r in rows if r.source == node and shown(r.target)]}


def _stems(files: dict[str, str]) -> set[str]:
    return {PurePath(f).stem for f in files}
