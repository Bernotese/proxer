"""What runs where, and what brings it there (GET /api/what-runs): per machine its apps and modules, the DNS records and
proxy hosts that lead to it, the NAS folders it may mount, and the jobs that work on it, its backup among them.

Worked out from the workspace on every call. It is what is *wanted*: nothing is asked, neither Proxmox nor a connection,
so it also answers while one of them is down. A module, record, proxy host or folder has ``by``, where it is written
down: a job, an app, the connection, the machine or the baseline. Apps and jobs are such places themselves.
"""
from __future__ import annotations

import ipaddress
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from .engine import dns, nas, proxy
from .engine.modules import BUILTIN_IDS, base_id
from .integrations import IntegrationError, parse_config, provider_class
from .integrations.dns import DnsConfig
from .integrations.nas import NasConfig
from .integrations.proxy import ProxyConfig
from .models import Baseline, Host, Integration, JobDef, Machine
from .pipelines import SCOPED, resolve_hosts

if TYPE_CHECKING:
    from .store import Store

KINDS = ("dns", "proxy", "nas")  # the entries that can also lead to something that is no machine here


def _by(kind: str, ident: str = "", name: str = "") -> dict[str, str]:
    return {"kind": kind, "id": ident, "name": name or ident}


class WhatRuns:
    def __init__(self, store: Store, connections: list[Integration] | None = None, without_baseline: bool = False):
        """``connections``: the ones a caller has read already, so that both talk about the same. ``without_baseline``:
        go on without its modules when baseline.yaml does not load, and say so in ``baseline_error``."""
        self.store = store
        self.machines = store.list_machines()
        self.jobs = {j.id: j for j in store.list_jobdefs()}
        self.apps = {a.id: a for a in store.list_apps()}
        self.rows: dict[str, dict[str, Any]] = {m.name: self._row(m) for m in self.machines}
        self.elsewhere: dict[str, list[dict]] = {k: [] for k in KINDS}
        self.unread: list[dict[str, str]] = []  # connections whose settings do not load
        self.at: dict[str, str] = {}  # address -> the one machine that has it
        for m in self.machines:
            if ip := store.vm_address(m):
                self.at[ip] = "" if ip in self.at else m.name
        self.baseline_error = ""
        try:
            baseline = store.load_baseline()
        except (yaml.YAMLError, TypeError, ValueError, OSError) as e:
            if not without_baseline:
                raise
            baseline, self.baseline_error = Baseline(enabled=False, modules=[]), str(e)
        self._modules(baseline)
        for app in self.apps.values():
            for name in app.machines:
                self._put("apps", name, {"id": app.id, "name": self.app_name(app.id), "set": app.set,
                                         "part": "app" if name == app.machine else "database"})
        for jd in self.jobs.values():
            self._job(jd)
        for file, error in store.broken_integrations().items():
            self.unread.append({"id": Path(file).stem, "name": Path(file).stem, "error": error})
        self.connections = store.list_integrations() if connections is None else connections
        for integ in self.connections:
            if integ.enabled:
                self._connection(integ)

    def _row(self, m: Machine) -> dict[str, Any]:
        kind = "host" if isinstance(m, Host) else "container" if m.is_container else "vm"
        return {"name": m.name, "kind": kind, "address": self.store.vm_address(m), "started": m.started,
                "tags": m.tags, "apps": [], "modules": [], **{k: [] for k in KINDS}, "jobs": []}

    def _put(self, kind: str, machine: str | None, entry: dict[str, Any]) -> None:
        """Under its machine, or under ``elsewhere``: an address or a machine that is not in the workspace."""
        if machine in self.rows:
            self.rows[machine][kind].append(entry)
        elif kind in self.elsewhere:
            self.elsewhere[kind].append(entry)

    def app_name(self, app_id: str) -> str:
        app = self.apps.get(app_id)
        found = self.store.get_set(app.set, app.version) if app and not app.name else None
        return (app.name if app else "") or (found.spec.name if found and found.spec else "") or app_id

    def _of(self, job: str | None, app: str | None, integ: Integration) -> dict[str, str]:
        if job:
            return _by("job", job, self.jobs[job].name if job in self.jobs else "")
        return _by("app", app, self.app_name(app)) if app else _by("connection", integ.id, integ.name)

    # --- on the machine ----------------------------------------------------------------------------
    def _modules(self, baseline: Baseline) -> None:
        known = self.store.modules()
        name = {k: m.name for k, m in known.items()} | {k: known[k].name for k in BUILTIN_IDS}
        for m in self.machines:
            for key, _, origin in self.store.selections(m, baseline):
                app = origin.removeprefix("app:") if origin.startswith("app:") else ""
                by = _by("app", app, self.app_name(app)) if app else _by("machine" if origin == "vm" else origin)
                self._put("modules", m.name, {"id": key, "name": name.get(base_id(key), base_id(key)), "by": by})
        # modules a job brings along itself: they run on the machine without being in its file
        for jd in self.jobs.values():
            for step in (s for stage in jd.stages for s in stage.steps if s.modules and s.action != "check"):
                for host in resolve_hosts(step.hosts, self.machines):
                    there = {e["id"] for e in self.rows[host]["modules"]}
                    for sel in step.modules or []:
                        if sel.key not in there:
                            self._put("modules", host, {"id": sel.key, "name": name.get(sel.id, sel.id),
                                                        "by": _by("job", jd.id, jd.name)})

    def _job(self, jd: JobDef) -> None:
        """Which jobs work on a machine, and what they do there. A step about a connection stands with its entries."""
        actions: dict[str, list[str]] = {}
        for step in (s for stage in jd.stages for s in stage.steps if s.action in SCOPED):
            for host in resolve_hosts(step.hosts, self.machines):
                if step.action not in actions.setdefault(host, []):
                    actions[host].append(step.action)
        for host, did in actions.items():
            self._put("jobs", host, {"id": jd.id, "name": jd.name or jd.id, "actions": did, "enabled": jd.enabled,
                                     "schedules": jd.triggers.schedules})

    # --- through connections -------------------------------------------------------------------------
    def _connection(self, integ: Integration) -> None:
        try:
            cls = provider_class(integ)
            cfg = parse_config(cls, integ.config)
            if isinstance(cfg, DnsConfig):
                self._dns(integ, cfg)
            elif isinstance(cfg, ProxyConfig):
                self._proxy(integ, cfg)
            elif isinstance(cfg, NasConfig):
                self._nas(integ, cfg)
        except (IntegrationError, ValueError) as e:
            self.unread.append({"id": integ.id, "name": integ.name or integ.id, "error": str(e)})

    def _dns(self, integ: Integration, cfg: DnsConfig) -> None:
        wanted, _ = dns.wanted_records(self.store, integ.id, cfg, self.store.vm_address)

        def leads_to(w: Any) -> str | None:
            kind, _, ident = w.source.partition(":")
            app = self.apps.get(ident) if kind == "app" else None
            return ident if kind == "vm" else app.machine if app else \
                w.opts.vm if w.opts and w.opts.vm else self.at.get(w.record.value)

        machine: dict[str, str] = {}  # the machine a name leads to; one name can have an A and an AAAA record
        for w in wanted:
            if there := leads_to(w):
                machine.setdefault(w.record.name, there)
        names = {w.record.name: w.record.value for w in wanted if w.record.type == "CNAME"}
        for w in wanted:
            kind, _, ident = w.source.partition(":")
            name, hops, there = w.record.name, 0, leads_to(w)
            # an alias leads where its target leads
            while w.record.type == "CNAME" and not machine.get(name) and name in names and hops < 8:
                name, hops = names[name].rstrip("."), hops + 1
            self._put("dns", machine.get(name) if w.record.type == "CNAME" else there, {
                "name": w.record.name, "type": w.record.type, "value": w.record.value,
                "connection": integ.id, "by": self._of(w.job, ident if kind == "app" else None, integ)})

    def _proxy(self, integ: Integration, cfg: ProxyConfig) -> None:
        for w in proxy.wanted_hosts(self.store, integ.id, cfg, self.store.vm_address):
            app = self.apps.get(w.app or "")
            self._put("proxy", w.spec.vm or (app.machine if app else self.at.get(w.forward_host or "")), {
                "domains": w.spec.domains, "target": f"{w.forward_host or w.spec.vm or '?'}:{w.spec.forward_port}",
                "connection": integ.id, "by": self._of(w.job, w.app, integ)})

    def _nas(self, integ: Integration, cfg: NasConfig) -> None:
        want = nas.wanted(self.store, integ.id, cfg)
        shared: set[str] = set()

        def entry(path: str, kind: str, job: str | None, **more: Any) -> dict[str, Any]:
            return {"path": path, "kind": kind, "open_to": [], **more, "connection": integ.id,
                    "by": self._of(job, None, integ)}

        for s in want.config.nfs:
            shared.add(s.path.rstrip("/"))
            item = entry(s.path, "nfs", want.jobs.get(("nfs", s.key)), readonly=s.readonly)
            here = {n for n in s.machines if n in self.rows} | {n for c in s.clients if (n := self._client(c))}
            for name in sorted(here):
                self._put("nas", name, item)
            others = [*(n for n in s.machines if n not in self.rows), *(c for c in s.clients if not self._client(c)),
                      *s.networks, *(["everyone"] if s.everyone else [])]
            if others or not here:
                self._put("nas", None, {**item, "open_to": others})
        for s in want.config.smb:
            shared.add(s.path.rstrip("/"))
            self._put("nas", None, entry(s.path, "smb", want.jobs.get(("smb", s.key)), share=s.name,
                                         readonly=s.readonly))
        for d in want.config.datasets:
            if d.kind == "volume" or f"/mnt/{d.name}" not in shared:
                self._put("nas", None, entry(d.name if d.kind == "volume" else f"/mnt/{d.name}",
                                             "volume" if d.kind == "volume" else "folder", None))
                shared.add(f"/mnt/{d.name}")
        for st in want.steps:
            if st.opts.path.rstrip("/") not in shared:
                self._put("nas", None, entry(st.opts.path, "folder", st.job))

    def _client(self, client: str) -> str:
        """The machine an NFS client entry names by its address."""
        try:
            return self.at.get(str(ipaddress.ip_address(client.split("/")[0])), "")
        except ValueError:
            return ""

    # --- the answer ------------------------------------------------------------------------------------
    def report(self, sees: Callable[[str | None], bool], shows_job: Callable[[JobDef], bool],
               limited: bool) -> dict[str, Any]:
        """For one account. One that is limited to some machines gets their rows only, without the names of
        connections, of jobs that reach further than it does and of apps on other machines, and without addresses that
        are not one of its machines (an app can be published through a proxy elsewhere)."""
        rows = [r for n, r in self.rows.items() if sees(n)]
        if not limited:
            return {"machines": rows, "elsewhere": self.elsewhere, "unread": self.unread}
        jobs = {i for i, j in self.jobs.items() if shows_job(j)}
        apps = {i for i, a in self.apps.items() if sees(a.machine)}

        def cut(e: dict[str, Any]) -> dict[str, Any]:
            by, out = e.get("by"), {k: v for k, v in e.items() if k != "connection"}
            hidden = by and (by["kind"] == "connection" or (by["kind"] == "job" and by["id"] not in jobs)
                             or (by["kind"] == "app" and by["id"] not in apps))
            if "value" in out and not sees(self.at.get(out["value"]) or None):
                out["value"] = ""
            if not hidden:
                return out
            if by["kind"] == "app" and "id" in out:  # the copy of a module has the name of its app
                out["id"] = base_id(out["id"])
            return {**out, "by": _by(by["kind"])}

        return {"machines": [{**r, "apps": [a for a in r["apps"] if a["id"] in apps],
                              "jobs": [j for j in r["jobs"] if j["id"] in jobs],
                              **{k: [cut(e) for e in r[k]] for k in ("modules", *KINDS)}} for r in rows],
                "elsewhere": {k: [] for k in KINDS}, "unread": []}
