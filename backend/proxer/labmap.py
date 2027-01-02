"""The map of the lab (GET /api/map): what there is, what depends on what, and how each part is.

Two halves that do not mix:

* ``parts()`` and ``connections()`` are what is *wanted*. They read the workspace (and the addresses Proxer noted for
  machines without a fixed one), ask nobody, and give the same list for the same workspace. ``whatruns.py`` works out
  what leads where; this module only names the two ends.
* ``States`` is how the parts are *now*, from results that exist already: the list of Proxmox, the service checks, the
  checks of the connections, the last run of an app. It starts no check. What nobody knows, or what was asked too long
  ago, has the state ``none`` and never ``ok``.

Ids: ``node:<name>``, ``machine:<name>``, ``app:<id>``, ``service:<connection>``,
``database:<machine>:<engine>[:<container>]``.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import PurePath
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from . import connectionchecks
from .engine.backups import connections as backup_connections
from .engine.modules import base_id
from .engine.survey import ENGINES
from .integrations import provider_types
from .models import VM, App, Host, Machine
from .pipelines import resolve_hosts, substitute
from .proxmox import ClusterView, match_vm
from .states import States as OwnStates
from .whatruns import WhatRuns

if TYPE_CHECKING:
    from .engine.service import Engine
    from .store import Store

log = logging.getLogger(__name__)

# The kinds of a connection, in the order of the list. `from` needs `to`, except for a backup: it is only kept there.
KINDS = ("runs-on", "database", "proxy", "dns", "nas", "backup")
# What a connection is for, by the capability of its provider; anything else is only watched.
ROLES = {"proxy": "proxy", "dns": "dns", "nas": "nas", "backup": "backup"}
FAMILY = {"mysql": "mariadb", "mariadb": "mysql"}  # the same port and files: a machine has one of them
HOST_FRESH = 24 * 3600.0  # nobody asks a physical host regularly; an older answer says nothing about now
SHOWN = 2  # names in a reason, the others are a number


def machine_id(name: str) -> str:
    return f"machine:{name}"


def app_id(ident: str) -> str:
    return f"app:{ident}"


def service_id(ident: str) -> str:
    return f"service:{ident}"


def database_id(machine: str, engine: str, container: str = "") -> str:
    return ":".join(["database", machine, engine, *([container] if container else [])])


def _short(what: str, names: list[str]) -> str:
    names = list(dict.fromkeys(names))
    more = len(names) - SHOWN
    return f"{what}{', '.join(names[:SHOWN])}" + (f" and {more} more" if more > 0 else "")


# --- what there is ---------------------------------------------------------------------------------------------
def parts(store: Store, there: WhatRuns | None = None) -> list[dict[str, Any]]:
    """Machines, apps, database servers and external services of the workspace, each kind by name: ``id``, ``kind``
    (machine, app, database, service), ``name`` and, by kind, ``type`` (vm, container, host), ``address``, ``machine``,
    ``set``, ``engine``, ``container``, ``role`` (proxy, dns, nas, backup, other), ``label``, ``capabilities``."""
    there = there or WhatRuns(store)
    out: list[dict[str, Any]] = [{"id": machine_id(n), "kind": "machine", "name": n, "type": r["kind"],
                                  "address": r["address"]} for n, r in sorted(there.rows.items())]
    for i, app in sorted(there.apps.items()):
        found = store.get_set(app.set, app.version)
        spec = found.spec if found else None
        out.append({"id": app_id(i), "kind": "app", "name": there.app_name(i),
                    "machine": app.machine if app.machine in there.rows else None, "set": app.set,
                    "category": spec.category if spec else "", "icon": spec.icon if spec else ""})
    out += [{"id": k, "kind": "database", "name": ENGINES.get(engine, "Database"), "machine": machine,
             "engine": engine, "container": container}
            for k, (machine, engine, container) in sorted(_databases(there).items())]
    types = provider_types()
    for c in sorted(there.connections, key=lambda c: c.id):
        cls = types.get(c.type)
        can = sorted(cls.capabilities) if cls else []
        out.append({"id": service_id(c.id), "kind": "service", "name": c.name or c.id, "type": c.type,
                    "label": cls.label if cls else c.type, "capabilities": can,
                    "role": next((r for k, r in ROLES.items() if k in can), "other")})
    return out


def _databases(there: WhatRuns) -> dict[str, tuple[str, str, str]]:
    """Database servers: the ones a module sets up, and the ones an app uses beside its own containers."""
    out = {}
    for name, row in there.rows.items():
        for m in row["modules"]:
            if base_id(m["id"]) in ENGINES:
                out[database_id(name, base_id(m["id"]))] = (name, base_id(m["id"]), "")
    # the ones that name their engine first: it is what the others on that machine use as well
    for app in sorted(there.apps.values(), key=lambda a: not (a.needs.database and a.needs.database.engine)):
        if (at := _database_of(app, out)) and at[0] in there.rows:
            out.setdefault(database_id(*at), at)
    return out


def _database_of(app: App, known: dict[str, Any]) -> tuple[str, str, str] | None:
    """The server an app keeps its data on: (machine, engine, container). None for one that comes with the app."""
    db = app.needs.database
    if db is None or db.use == "bundled":
        return None
    machine = db.machine or app.machine
    engine = str(db.engine or "")
    if not db.container and database_id(machine, engine) not in known:
        here = sorted(e for m, e, c in known.values() if m == machine and not c)
        if not engine and len(here) == 1:
            engine = here[0]
        elif FAMILY.get(engine) in here:
            engine = FAMILY[engine]
    return machine, engine or "database", db.container


# --- what depends on what --------------------------------------------------------------------------------------
def connections(store: Store, there: WhatRuns | None = None) -> list[dict[str, str]]:
    """What depends on what, from the workspace alone: [{``from``, ``to``, ``kind``, ``reason``}]. Nothing is asked and
    no state is read, and the same workspace gives the same list in the same order (KINDS, then the ids). There is one
    entry for each pair and kind; ``reason`` is a few words, like "docs.lab.example" or "job Nightly".

    * ``runs-on``: an app or a database server on its machine, an external service on the machine behind its address
    * ``database``: an app and the server its data is on. A database that comes with the app has no entry
    * ``proxy``, ``dns``: an app or a machine and the connection that holds its proxy host or record
    * ``nas``: a machine and the NAS whose folders it may mount
    * ``backup``: a machine and the backup server its vm-backup jobs write to

    Which Proxmox node a machine is on is not in it: only Proxmox knows (``States``)."""
    there = there or WhatRuns(store)
    found: dict[tuple[str, str, str], list[str]] = {}

    def add(kind: str, a: str, b: str, *why: str) -> None:
        reasons = found.setdefault((kind, a, b), [])
        reasons += [w for w in why if w]

    services = {c.id for c in there.connections}
    databases = _databases(there)
    for ident, app in there.apps.items():
        if app.machine in there.rows:
            add("runs-on", app_id(ident), machine_id(app.machine))
        if (at := _database_of(app, databases)) and at[0] in there.rows:
            add("database", app_id(ident), database_id(*at))
        for kind, conn in (("proxy", app.address.proxy), ("dns", app.address.dns)):
            if app.address.name and conn in services:
                add(kind, app_id(ident), service_id(conn), app.address.name)
        for value in app.values.values():  # a folder on a NAS: nas:<connection>:<path>
            if isinstance(value, str) and value.startswith("nas:") and value.count(":") >= 2:
                _, conn, path = value.split(":", 2)
                if conn in services and app.machine in there.rows:
                    add("nas", machine_id(app.machine), service_id(conn), path)
    for ident, (name, _, _) in databases.items():
        add("runs-on", ident, machine_id(name))
    behind = _behind(store, there)
    for conn, name in behind.items():
        add("runs-on", service_id(conn), machine_id(name))
    for name, row in there.rows.items():
        for kind, words in (("proxy", lambda e: e["domains"]), ("dns", lambda e: [e["name"]]),
                            ("nas", lambda e: [e["path"]])):
            for e in row[kind]:
                # the address of an app is the app's; a server's own record on itself is no dependency
                if (kind == "nas" or e["by"]["kind"] != "app") and behind.get(e["connection"]) != name:
                    add(kind, machine_id(name), service_id(e["connection"]), *words(e))
    for name, conn, job in _backups(store, there):
        if behind.get(conn) != name:
            add("backup", machine_id(name), service_id(conn), job)
    said = {"runs-on": "runs on it", "database": "its database"}
    what = {"proxy": "", "dns": "DNS record ", "nas": "folder ", "backup": "job "}
    return [{"from": a, "to": b, "kind": kind, "reason": said.get(kind) or _short(what[kind], sorted(why))}
            for (kind, a, b), why in sorted(found.items(), key=lambda x: (KINDS.index(x[0][0]), x[0]))]


def _behind(store: Store, there: WhatRuns) -> dict[str, str]:
    """{connection: the machine its service runs on}, only where it is certain: the address is the machine's, or a name
    that leads to it. A name on a proxy leads to what is behind the proxy, not to the proxy."""
    at: dict[str, set[str]] = {}
    for m in there.machines:
        nets = [] if isinstance(m, Host) else [n.address.split("/")[0] for n in m.networks
                                               if n.mode == "static" and n.address]
        for a in {store.vm_address(m), *nets} - {None}:
            at.setdefault(str(a).lower(), set()).add(m.name)
        for a in {m.name, *m.dns_names}:
            at.setdefault(a.lower(), set()).add(m.name)
    published = {str(d).lower(): None for e in there.elsewhere["proxy"] for d in e["domains"]}
    for name, row in there.rows.items():
        for e in row["dns"]:
            at.setdefault(e["name"].lower().rstrip("."), set()).add(name)
    proxied: dict[str, set[str]] = {d: set() for d in published}
    for name, row in there.rows.items():
        for e in row["proxy"]:
            for d in e["domains"]:
                proxied.setdefault(d.lower(), set()).add(name)
    out = {}
    said = {i.id: cfg.machine for i, cfg in backup_connections(store) if cfg.machine}
    for c in there.connections:
        try:
            host = (urlsplit(c.endpoint).hostname or "").lower().rstrip(".")
        except ValueError:
            host = ""
        names = {said[c.id]} if c.id in said else proxied[host] if host in proxied else at.get(host, set())
        if len(names) == 1 and (name := next(iter(names))) in there.rows:
            out[c.id] = name
    return out


def _backups(store: Store, there: WhatRuns) -> list[tuple[str, str, str]]:
    """(machine, backup connection, job) for every job that is on. A step that names another storage goes elsewhere,
    and one without a storage goes to the backup server when there is just one (engine/backups.py)."""
    servers = backup_connections(store)
    storages = {cfg.storage for _, cfg in servers}
    out = []
    for jd in there.jobs.values():
        params = {k: p.default for k, p in jd.params.items()}  # what a scheduled run takes
        for step in (s for stage in jd.stages for s in stage.steps if s.action == "vm-backup"):
            storage = substitute(step.options.get("storage"), params) or \
                (next(iter(storages)) if len(storages) == 1 else None)
            for conn in (i.id for i, cfg in servers if cfg.storage == storage) if jd.enabled else ():
                out += [(n, conn, jd.name or jd.id) for n in resolve_hosts(step.hosts, there.machines)
                        if there.rows[n]["kind"] != "host"]
    return out


def unread(store: Store, there: WhatRuns) -> list[dict[str, str]]:
    """What is not on the map, or not with everything, because its file does not load."""
    out = [{"kind": "service", **u} for u in there.unread]
    if there.baseline_error:
        out.append({"kind": "baseline", "id": "baseline", "name": "baseline", "error": there.baseline_error})
    for kind, broken in (("machine", store.broken_vms()), ("machine", store.broken_hosts()),
                         ("app", store.broken_apps()), ("job", store.broken_jobdefs())):
        out += [{"kind": kind, "id": PurePath(f).stem, "name": PurePath(f).stem, "error": e}
                for f, e in broken.items()]
    return out


# --- how it is now --------------------------------------------------------------------------------------------
def _state(state: str, text: str, **more: Any) -> dict[str, Any]:
    return {"state": state, "text": text, **{k: v for k, v in more.items() if v is not None}}


# the states of states.py that need a look, with their lamp and the word of frontend/src/states.ts
OWN = {"incomplete": ("bad", "incomplete"), "no_access": ("bad", "no access"), "changes": ("warn", "changes open"),
       "restart": ("warn", "reboot needed")}


class States:
    """How the parts are, for one answer. ``describe``: an app as /api/apps shows it; ``runs``: every run."""

    def __init__(self, store: Store, engine: Engine, there: WhatRuns, live: ClusterView,
                 describe: Callable[[App], dict[str, Any]], runs: list[Any]):
        self.store, self.engine, self.there, self.live, self.describe = store, engine, there, live, describe
        self.now = time.time()
        settings = store.load_settings()
        self.connection_min = settings.connection_check_interval_min
        every = settings.service_check_interval_min * 60
        self.answers_for = 3 * every + 600 if every else 3600.0
        self.default_node = settings.default_node
        self.busy = {n for j in runs if j.status in ("queued", "running") and not j.waiting
                     and j.action in ("apply", "deploy", "pipeline") for n in j.machines or ()}
        noted = store.load_outputs()

        def match(rows: list[dict]) -> dict[str, dict | None]:
            return {m.name: match_vm(m, (noted.get(m.name) or {}).get("vm_id"), rows, settings.default_node)
                    for m in there.machines if isinstance(m, VM)}

        self.rows = match(live.guests)
        # after an outage begins, a machine stays where it was seen last
        self.placed = self.rows if live.ok else match(live.last)
        self.hosts = store.load_host_states()
        self.own: OwnStates | None = None
        try:
            self.own = OwnStates(store, engine, live, runs)
        except Exception as e:  # a file that does not load must not take the map away
            log.warning("the states of the machines could not be worked out: %s", type(e).__name__, exc_info=True)

    def node_of(self, m: Machine) -> str | None:
        """Where Proxmox has it, or had it last; else where the spec wants it."""
        if isinstance(m, Host):
            return None
        return (self.placed.get(m.name) or {}).get("node") or m.node or self.default_node

    def of(self, part: dict[str, Any], machines: dict[str, Machine]) -> dict[str, Any]:
        try:
            match part["kind"]:
                case "node":
                    return self.node(part["name"])
                case "machine":
                    m = machines[part["name"]]
                    return self.with_own(m, self.host(m) if isinstance(m, Host) else self.vm(m))
                case "app":
                    return self.app(self.there.apps[part["id"].partition(":")[2]])
                case "database":
                    return self.database(part)
                case _:
                    return self.service(part["id"].partition(":")[2])
        except Exception as e:  # one part must not take the map away
            log.warning("the state of %s could not be worked out: %s", part["id"], type(e).__name__, exc_info=True)
            return _state("none", "not known")

    def node(self, name: str) -> dict[str, Any]:
        said = self.live.nodes.get(name)
        if not self.live.ok or said is None:
            return _state("none", "not known")
        return _state("ok", "online") if said == "online" else \
            _state("bad", "offline") if said == "offline" else _state("none", "not known")

    def with_own(self, m: Machine, seen: dict[str, Any]) -> dict[str, Any]:
        """What is seen of a machine, with the state it has on every other page (states.py) when that needs a look."""
        if not self.own or seen["state"] == "busy" or not (self.live.ok or isinstance(m, Host)):
            return seen
        if (own := self.own.machine(m.name))["busy"] or own["state"] not in OWN:
            return seen
        tone, text = OWN[own["state"]]
        if own["restart"] and own["state"] != "restart":
            text += f", {OWN['restart'][1]}"
        if tone == "warn" and seen["state"] == "bad":
            return seen
        return {**seen, "state": tone, "text": f"{seen['text']}, {text}",
                "detail": "; ".join(x for x in (seen.get("detail"), own["reason"]) if x)}

    def vm(self, m: VM) -> dict[str, Any]:
        if not self.live.ok:
            return _state("none", "not known")
        row = self.rows.get(m.name)
        if not row:
            return _state("busy", "being created") if m.name in self.busy else _state("none", "not created")
        if row.get("lock"):
            return _state("busy", f"{row['lock']}…")
        is_, up = str(row.get("status") or "unknown"), row.get("uptime") or None
        if is_ == "unknown":  # Proxmox lists it, but its node says nothing
            return _state("none", "not known")
        if m.started != (is_ == "running"):
            return _state("warn", f"{is_}, should be {'running' if m.started else 'stopped'}")
        return _state({"running": "ok", "stopped": "off"}.get(is_, "warn"), is_, uptime=up)

    def host(self, h: Host) -> dict[str, Any]:
        st = self.hosts.get(h.name) or {}
        if st.get("endpoint") != h.endpoint:
            st = {}  # checked with another address, port or user
        seen = self.engine.service_state.load(h.name)
        asked = seen["checked"] or 0
        if asked > (st.get("checked") or 0) and seen["error"]:
            return _state("bad", "cannot be reached", checked=asked)
        if not st.get("connected"):
            return _state("bad", "last check failed", checked=st.get("checked")) if st.get("ok") is False else \
                _state("none", "not connected")
        if st.get("ok") is False and st.get("checked", 0) > asked:
            return _state("bad", "last check failed", checked=st.get("checked"))
        last = max(st.get("last_ok") or st.get("checked") or 0, asked)
        if self.now - last > HOST_FRESH:
            return _state("none", "not asked lately", checked=last)
        return _state("ok", "connected", checked=last)

    def answers(self, checks: list[dict[str, Any]]) -> dict[str, Any] | None:
        """What service checks say together; None when there are none."""
        if not checks:
            return None
        if down := [c for c in checks if c["status"] == "failed"]:
            return _state("bad", "does not answer", since=min((c["since"] for c in down if c["since"]), default=None),
                          detail="; ".join(f"{c['name']}: {c['reason'] or 'failed'}" for c in down))
        oldest = min(c["checked"] or 0 for c in checks)
        if any(c["status"] != "ok" for c in checks):
            return _state("none", "could not be asked", checked=oldest or None)
        if self.now - oldest > self.answers_for:
            return _state("none", "not asked lately", checked=oldest or None)
        return _state("ok", "answers", checked=oldest,
                      ms=next((c["ms"] for c in checks if c["type"] == "http" and c["ms"] is not None), None))

    def app(self, app: App) -> dict[str, Any]:
        """The order and the words of the page Apps (appState() in frontend/src/apps.ts)."""
        a = self.describe(app)
        run = a["last_run"] or {}
        going = {"run": run.get("id")}
        away = run.get("action") == "app-remove"
        if run.get("waiting"):
            return _state("off", f"{'removal' if away else 'installation'} waits for another run", **going)
        if run.get("status") in ("queued", "running"):
            return _state("busy", "being removed" if away else "being installed", **going)
        if a["problem"]:
            return _state("bad", "does not work out", detail=a["problem"])
        if run.get("status") == "failed" and away:
            return _state("bad", "removal failed", **going)
        if not a["running"]:
            return _state("bad", "installation failed", **going) if run.get("status") == "failed" else \
                _state("warn", "not installed yet")
        return self.answers(a["checks"]) or _state("none", "installed, nothing checks it")

    def database(self, part: dict[str, Any]) -> dict[str, Any]:
        checks = [] if part["container"] else [
            c for c in self.engine.service_state.view(part["machine"])["checks"]
            if base_id(c["module"]) == part["engine"]]
        return self.answers(checks) or _state("none", "nothing checks it")

    def service(self, ident: str) -> dict[str, Any]:
        """The words of connectionState() in frontend/src/pages/connections.ts."""
        integ = next(c for c in self.there.connections if c.id == ident)
        if not integ.enabled:
            return _state("off", "disabled")
        state = self.store.integration_state(ident)
        h = connectionchecks.view(self.store, integ, state, self.connection_min)
        if h is None:
            return _state("none", "not checked yet")
        when = {"checked": h["checked"]}
        if h["state"] == "down":
            return _state("bad", connectionchecks.problem_word(h["kind"]), since=h["since"], detail=h["message"],
                          **when)
        if h["stale"]:
            return _state("none", "not asked lately", **when)
        if h["state"] == "failing":
            return _state("warn", f"{connectionchecks.problem_word(h['kind'])}, is asked again", detail=h["message"],
                          **when)
        if h["state"] != "ok":
            return _state("none", "not known yet", detail=h["message"], **when)
        if alerts := connectionchecks.nas_alerts(self.store, integ, state)["items"]:
            n = len(alerts)
            return _state("warn", f"reachable, {n} {'alert' if n == 1 else 'alerts'}", detail=alerts[0]["text"], **when)
        return _state("ok", "reachable", **when)


# --- the answer ------------------------------------------------------------------------------------------------
def report(store: Store, engine: Engine, live: ClusterView, describe: Callable[[App], dict[str, Any]],
           runs: list[Any], sees: Callable[[str | None], bool], limited: bool) -> dict[str, Any]:
    """For one account, with the ``runs`` it may see. One that is limited to some machines gets these with what is on
    them: no external service, no app on another machine, not even as the reason why a database server is known (as in
    WhatRuns.report)."""
    there = WhatRuns(store, without_baseline=True)
    if limited:
        there.apps = {i: a for i, a in there.apps.items() if sees(a.machine)}
    out, links = parts(store, there), connections(store, there)
    if limited:
        out = [p for p in out if p["kind"] != "service" and sees(p["name"] if p["kind"] == "machine" else p["machine"])]
        shown = {p["id"] for p in out}
        links = [c for c in links if c["from"] in shown and c["to"] in shown]
    states = States(store, engine, there, live, describe, runs)
    machines = {m.name: m for m in there.machines}
    for p in out:
        if p["kind"] == "machine":
            p["node"] = states.node_of(machines[p["name"]])
    nodes = {p["node"] for p in out if p["kind"] == "machine" and p["node"]}
    out = [{"id": f"node:{n}", "kind": "node", "name": n} for n in sorted(nodes)] + out
    return {"checked": states.now, "proxmox": {"ok": live.ok, "error": live.error},
            "parts": out, "connections": links, "states": {p["id"]: states.of(p, machines) for p in out},
            "unread": [] if limited else unread(store, there)}
