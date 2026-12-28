"""The homelab as notes for Obsidian (GET /api/documentation): one page per machine, app, external service, network and
job, and an overview, linked with each other.

``Documentation(...).build()`` answers with the finished files, path -> text. It knows no target: the preview and the
ZIP take them as they are. The pages say what is *wanted*, worked out from the workspace like whatruns.py. Nothing is
asked, no state and no time is in them, so the same workspace gives the same bytes.
One thing is outside of git: an address noted from DHCP (.proxer/outputs.json) can tell which machine an entry leads to.

**No secrets.** What is on a page is written down here field by field; inputs of modules, values of apps, commands,
requests, webhooks and references to the secret store are not. Behind that stands ``SecretCheck``: a thing whose own
words hold a stored value gets no page, and the other pages name it by its id only. A finished page is looked at once
more before it leaves.
"""
from __future__ import annotations

import ipaddress
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import urlsplit

from . import connectionuse, labmap
from . import markdown as md
from .engine.modules import base_id
from .integrations import provider_types
from .models import VM, App, Host, Integration, JobDef, Machine, Network, Subnet
from .pagesecrets import SecretCheck
from .pipelines import SCOPED, resolve_hosts
from .whatruns import WhatRuns

if TYPE_CHECKING:
    from .store import Store

log = logging.getLogger(__name__)
TOP = "Homelab"  # everything Proxer writes is in here
OWN = "Homelab notes"  # where a page looks for a note of the user's own; Proxer never writes there
OVERVIEW = f"{TOP}/Overview.md"
Part = tuple[str, str]  # (kind, id)


class Kind(NamedTuple):
    folder: str
    one: str
    many: str


KINDS = {"machine": Kind("Machines", "machine", "Machines"), "app": Kind("Apps", "app", "Apps"),
         "service": Kind("External services", "external service", "External services"),
         "network": Kind("Networks", "network", "Networks"), "job": Kind("Jobs", "job", "Jobs")}
MACHINE = {"vm": "Virtual machine", "container": "LXC container", "host": "Physical host"}
# The words of the web UI (frontend/src/jobActions.json, a test compares them)
ACTIONS = {
    "deploy": "Roll out", "apply": "Infrastructure only", "plan": "Plan", "power": "Power",
    "image-build": "Image build", "drift": "Drift check", "configure": "Software only", "check": "Check",
    "service-check": "Service check", "updates": "Update check", "upgrade": "Upgrade", "dns-record": "DNS record",
    "dns-machines": "DNS records of machines", "dns-check": "DNS check", "dns-apply": "DNS apply",
    "proxy-host": "Proxy host", "proxy-check": "Proxy check", "proxy-apply": "Proxy apply",
    "certificate": "Certificate", "space-check": "Space check", "vm-backup": "Machine backup",
    "restore-test": "Restore test", "pbs-check": "Backup server check", "pbs-apply": "Backup server apply",
    "nas-share": "NAS share", "nas-check": "NAS check", "nas-apply": "NAS apply", "backup": "Proxer’s own backup",
    "command": "Own commands", "http": "Call a URL", "wait": "Wait for a service"}
FOLDERS = {"nfs": "NFS", "smb": "SMB", "folder": "not shared", "volume": "volume"}
# What a part needs the other one for, by the kind of a connection of the map (labmap.KINDS). A backup is not needed.
MEANS = {"runs-on": "to run on", "database": "its database", "proxy": "its address", "dns": "its DNS name",
         "nas": "its folders"}
DRAWN = ("runs-on", "database", "proxy", "nas")  # DNS and backups concern almost every machine: they are in the tables
MAX_LINES = 300  # more is no picture any more, and Obsidian stops drawing at 500
DAYS = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
PRESETS = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@weekly": "0 0 * * 0",
           "@monthly": "0 0 1 * *"}


@dataclass
class Held:
    """A page that is not given out. ``leak``: it holds a value of the secret store, ``secrets``: of which entries, as
    far as the caller may list them. Without ``leak`` the page could not be made."""
    path: str
    kind: str
    id: str
    leak: bool
    secrets: list[str]


@dataclass
class Built:
    files: dict[str, str]  # path -> text, sorted by path
    pages: list[dict[str, str]]  # path, kind, id, title; the overview first
    held: list[Held] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)  # files of the workspace that do not load
    # the held pages: real path -> ``Held.path``. Not for an answer: a name can be what is secret
    withheld: dict[str, str] = field(default_factory=dict)


def when(expr: str) -> str:
    """A schedule in words; one that is not plain stays as it is written."""
    f = PRESETS.get(expr.strip(), expr).split()
    if len(f) != 5:
        return expr
    m, h, d, mo, w = f
    if mo != "*" or not m.removeprefix("*/").isdigit():
        return expr
    if d == w == "*":
        if m.startswith("*/"):
            return f"every {m[2:]} minutes" if h == "*" else expr
        if h == "*":
            return f"every hour at :{m:0>2}"
        if h.startswith("*/") and h[2:].isdigit():
            return f"every {h[2:]} hours at :{m:0>2}"
    if not m.isdigit() or not h.isdigit():
        return expr
    at = f"at {h:0>2}:{m:0>2}"
    if d == "*":
        return f"daily {at}" if w == "*" else f"weekdays {at}" if w == "1-5" else \
            f"every {DAYS[int(w)]} {at}" if w.isdigit() and int(w) < 8 else expr
    return f"monthly on day {d} {at}" if w == "*" and d.isdigit() else expr


def _size(mb: int) -> str:
    return f"{mb // 1024} GB" if mb % 1024 == 0 else f"{mb} MB"


def _place(endpoint: str) -> str:
    """Scheme, host and port of an address. The path is left out: it can carry a token."""
    try:
        u = urlsplit(endpoint)
        host = f"[{u.hostname}]" if ":" in (u.hostname or "") else u.hostname
        return f"{u.scheme}://{host}" + (f":{u.port}" if u.port else "") if host else ""
    except ValueError:
        return ""


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(i for i in items if i))


class Documentation:
    """``open_changes``: OpenChanges.report(), what is saved but not rolled out; None = that is not known.
    ``check``: the values no page may hold."""

    def __init__(self, store: Store, check: SecretCheck, open_changes: dict[str, Any] | None = None):
        self.store, self.check = store, check
        self.settings = store.load_settings()
        self.runs = WhatRuns(store, without_baseline=True)
        self.uses = connectionuse.uses_or_none(store)
        self.modules = store.modules()
        self.open = {m["name"]: m["kind"] for m in (open_changes or {}).get("machines", [])}
        self.things: dict[str, dict[str, Any]] = {
            "machine": {m.name: m for m in self.runs.machines}, "app": self.runs.apps,
            "service": {i.id: i for i in store.list_integrations()},
            "network": {s.id: s for s in store.list_subnets()}, "job": self.runs.jobs}
        self.compared = open_changes is not None
        self.unread = sorted({*store.broken_vms(), *store.broken_hosts(), *store.broken_apps(),
                              *store.broken_integrations(), *store.broken_subnets(), *store.broken_jobdefs(),
                              *(["baseline.yaml"] if self.runs.baseline_error else [])})
        self.lines = self._lines()
        self.now: Part | None = None  # whose page is being written
        self.names = {k: md.file_names(v) for k, v in self.things.items()}
        self.found: dict[Part | None, set[str]] = {}  # whose own words hold a value, and of which entries
        self.failed: set[Part] = set()

    # --- the set ---------------------------------------------------------------------------------------
    def build(self, shows: Callable[[str], bool] = lambda _: False) -> Built:
        """``shows``: whether the caller may know that an entry of the store exists."""
        makers: dict[str, Callable[[Any], list[str]]] = {
            "machine": self._machine, "app": self._app, "service": self._service, "network": self._network,
            "job": self._job}
        parts = [(k, i) for k in KINDS for i in sorted(self.things[k])]
        for part in parts:  # an id is on the pages of others too: known before the first of them is made
            if hits := self.check.name(part[1]):
                self.found[part] = hits
        while True:  # a page that is held back changes the ones that link to it; each round holds back at least one
            before = len(self.found) + len(self.failed)
            made: dict[Part | None, str] = {}
            for part in parts:
                if self._written(part) and (page := self._page(part, makers[part[0]])) is not None:
                    made[part] = page
            for part, page in made.items():
                if hits := self._look(page):
                    self.found.setdefault(part, set()).update(hits)
            if len(self.found) + len(self.failed) == before:
                break
        self.now = None
        made[None] = self._overview()  # last, without the words of everything that is held back
        if hits := self._look(made[None]):
            self.found[None] = hits
        good = {part: page for part, page in made.items() if part not in self.found}
        pages = [{"path": OVERVIEW, "kind": "overview", "id": "", "title": "Overview"}] if None in good else []
        pages += [{"path": self.path(p), "kind": self._kind(p), "id": p[1], "title": md.tidy(self._title(p)) or p[1]}
                  for p in parts if p in good]
        held = [Held(self._hidden(self.path(p) if p else OVERVIEW), self._kind(p) if p else "overview",
                     p[1] if p and self._hidden(p[1]) == p[1] else "", p in self.found,
                     sorted(s for s in self.found.get(p, ()) if shows(s)))
                for p in [None, *parts] if p in self.found or p in self.failed]
        for h in held:
            log.info("documentation: %s is held back", h.path)
        files = {(self.path(p) if p else OVERVIEW): md.bare(page) for p, page in good.items()}
        withheld = {(self.path(p) if p else OVERVIEW): self._hidden(self.path(p) if p else OVERVIEW)
                    for p in [None, *parts] if p in self.found or p in self.failed}
        return Built(dict(sorted(files.items())), pages, held, self.unread, withheld)

    def _page(self, part: Part, make: Callable[[Any], list[str]]) -> str | None:
        """One broken thing costs its own page and no other."""
        self.now = part
        try:
            return "\n".join(make(self.things[part[0]][part[1]])).rstrip("\n") + "\n"
        except Exception as e:  # noqa: BLE001 - its text can hold what is not to be logged
            self.failed.add(part)
            log.warning("documentation: the page %s could not be made: %s", self._hidden(self.path(part)),
                        type(e).__name__)
            return None

    def _look(self, page: str) -> set[str]:
        hits = self.check.page(md.ours(page))
        for free, value in md.spans(page):
            hits |= self.check.text(value) if free else self.check.name(value)
        return hits

    def _written(self, part: Part) -> bool:
        return part[1] in self.things[part[0]] and part not in self.found and part not in self.failed

    def _hidden(self, path: str) -> str:
        """A path for the answer and the log: a file whose name holds a value is not named."""
        ident = path.rsplit("/", 1)[-1].removesuffix(".md")
        return path.replace(ident, "••••") if self.check.name(ident) else path

    def _kind(self, part: Part) -> str:
        """For the answer: a physical host has a page of its own kind in the web UI."""
        return "host" if isinstance(self.things[part[0]][part[1]], Host) else part[0]

    def path(self, part: Part) -> str:
        return f"{TOP}/{KINDS[part[0]].folder}/{self.names[part[0]][part[1]]}.md"

    # --- words about a thing -----------------------------------------------------------------------------
    def _title(self, part: Part) -> str:
        kind, ident = part
        thing = self.things[kind].get(ident)
        return ident if thing is None or kind == "machine" else self.runs.app_name(ident) if kind == "app" else \
            thing.name or ident

    def words(self, part: Part, value: str) -> str:
        """Words somebody wrote about a thing. With a secret in them they are left out everywhere, and the thing gets
        no page."""
        if part in self.found:
            return ""
        if hits := self.check.text(md.tidy(value)):
            self.found[part] = hits
            return ""
        return md.text(value)

    def to(self, kind: str, ident: str) -> str:
        """A link to its page, or its id and why there is no page."""
        part = (kind, ident)
        if self._written(part):
            title = self._title(part)
            if title == ident or self.words(part, title):
                return md.link(self.path(part).removesuffix(".md"), title, free=title != ident)
        files = {"machine": ("vms", "hosts"), "app": ("apps",), "service": ("integrations",),
                 "network": ("subnets",), "job": ("jobs",)}[kind]
        why = "no page" if ident in self.things[kind] else "its file does not load" if any(
            f == f"{d}/{ident}.yaml" or (PurePath(f).stem == ident and f.startswith(f"{d}/")) for d in files
            for f in self.unread) else "not in Proxer"
        return "one that is held back" if self.check.name(ident) else f"{md.name(ident)} ({why})"

    def many(self, kind: str, idents: Iterable[str]) -> str:
        return ", ".join(self.to(kind, i) for i in _unique(idents))

    # --- what depends on what (labmap.py, the same as on the map) -------------------------------------------
    def _lines(self) -> list[tuple[Part, Part, str]]:
        """(needs, is needed, kind). A database server is no page of its own: it stands for the machine it is on."""
        servers = {p["id"]: p["machine"] for p in labmap.parts(self.store, self.runs) if p["kind"] == "database"}

        def part(ident: str) -> Part:
            kind, _, name = ident.partition(":")
            return ("machine", servers[ident]) if kind == "database" else (kind, name)

        lines = [(part(e["from"]), part(e["to"]), e["kind"]) for e in labmap.connections(self.store, self.runs)]
        return list(dict.fromkeys(x for x in lines if x[0] != x[1]))

    def _depends(self, part: Part) -> list[str]:
        def rows(at: int) -> list[tuple[str, str]]:
            found: dict[Part, list[str]] = {}
            for line in self.lines:
                if line[at] == part and line[2] in MEANS:
                    found.setdefault(line[1 - at], []).append(MEANS[line[2]])
            return [(self.to(*p), ", ".join(why)) for p, why in found.items()]

        return [*self._part("Needs", md.table(("What", "For"), rows(0))),
                *self._part("Needed by", md.table(("What", "For"), rows(1)))]

    def _diagram(self) -> list[str]:
        """Without the parts that hang on nothing, and without those that have no page."""
        lines = [x for x in self.lines if x[2] in DRAWN and self._written(x[0]) and self._written(x[1])]
        if not lines or len(lines) > MAX_LINES:
            return []
        parts = sorted({p for x in lines for p in x[:2]}, key=lambda p: (list(KINDS).index(p[0]), p[1]))
        ids = {p: f"n{i}" for i, p in enumerate(parts)}
        shape = {"machine": "[{}]", "app": "({})", "service": "{{{{{}}}}}"}
        boxes = [f"  {ids[p]}" + shape[p[0]].format(md.label(title, free=title != p[1]))
                 for p in parts for title in [self._title(p)]]
        words = {"runs-on": "-->", "database": "-->|database|", "proxy": "-->|proxy|", "nas": "-->|folders|"}
        return ["```mermaid", "graph LR", *boxes, *(f"  {ids[a]} {words[k]} {ids[b]}" for a, b, k in lines), "```", "",
                "DNS and backups are not drawn: they concern almost every machine.", ""]

    def _by(self, by: dict[str, str]) -> str:
        """Where an entry is written down."""
        kind = {"job": "job", "app": "app", "connection": "service"}.get(by["kind"])
        if (kind, by["id"]) == self.now:
            return "" if kind == "job" else "here"  # a job has nothing else on its page
        return self.to(kind, by["id"]) if kind else {"baseline": "the baseline"}.get(by["kind"], "the machine")

    # --- parts of a page ---------------------------------------------------------------------------------
    def _head(self, part: Part, properties: dict[str, object], note: str = "") -> list[str]:
        kind, ident = part
        title = self._title(part)
        shown = md.name(title) if title == ident else self.words(part, title) or md.name(ident)
        own = md.link(f"{OWN}/{KINDS[kind].folder}/{self.names[kind][ident]}", "your own note")
        return [*md.front_matter({"type": KINDS[kind].one, "id": ident,
                                  "aliases": [title] if title != self.names[kind][ident] else [], **properties}),
                f"# {shown}", "", "> [!info] Generated by Proxer",
                f"> Changes to this page are overwritten. Write in {own} instead.", "",
                *(["> [!warning] Not rolled out", f"> {note}", ""] if note else [])]

    @staticmethod
    def _facts(rows: Iterable[tuple[str, str]]) -> list[str]:
        return md.table(("Property", "Value"), [r for r in rows if r[1]])

    @staticmethod
    def _part(title: str, lines: list[str]) -> list[str]:
        return [f"## {title}", "", *lines] if lines else []

    def _dns(self, entries: list[dict], where: bool, leads: bool = True) -> list[str]:
        """``where``: say which connection; ``leads``: say where a record leads."""
        return md.table(("Name", "Type", "Leads to", "On", "Set by"), [
            (md.name(e["name"]), md.name(e["type"]),
             self._leads(e, e["value"]) if leads or e["type"] == "CNAME" else "",
             self.to("service", e["connection"]) if where else "", self._by(e["by"])) for e in entries])

    def _proxy(self, entries: list[dict], where: bool, leads: bool = True) -> list[str]:
        return md.table(("Domains", "Leads to", "Port", "On", "Set by"), [
            (", ".join(md.name(d) for d in e["domains"]),
             self._leads(e, e["target"].rpartition(":")[0]) if leads else "", md.name(e["target"].rpartition(":")[2]),
             self.to("service", e["connection"]) if where else "", self._by(e["by"])) for e in entries])

    def _leads(self, e: dict, other: str) -> str:
        """The machine an entry leads to. Its address is on its own page: one from DHCP would change this one."""
        return self.to("machine", e["machine"]) if e.get("machine") and e.get("type") != "CNAME" else md.name(other)

    def _nas(self, entries: list[dict], where: bool) -> list[str]:
        """A folder stands once, with everybody who may use it."""
        rows: dict[tuple, tuple[dict, list[str], list[str]]] = {}
        for e in entries:
            _, machines, others = rows.setdefault((e["path"], e["kind"], e["connection"]), (e, [], []))
            machines += [e["machine"]] if e.get("machine") else []
            others += e["open_to"]
        return md.table(("Folder", "Shared", "For", "On", "Set by"), [
            (md.code(e["path"]), FOLDERS[e["kind"]] + (", read-only" if e.get("readonly") else ""),
             ", ".join([*(self.to("machine", m) for m in _unique(machines)), *map(md.name, _unique(others))]),
             self.to("service", e["connection"]) if where else "", self._by(e["by"]))
            for e, machines, others in rows.values()])

    def _entries(self, kind: str, wanted: Callable[[dict], bool]) -> list[dict]:
        """The records, proxy hosts or folders of all machines and of none, each with its machine."""
        found = [{**e, "machine": n} for n, row in self.runs.rows.items() for e in row[kind]]
        return [e for e in [*found, *({**e, "machine": ""} for e in self.runs.elsewhere[kind])] if wanted(e)]

    def _jobs(self, jobs: Iterable[dict]) -> list[str]:
        return md.table(("Job", "Does", "Runs"), [
            (self.to("job", j["id"]), ", ".join(ACTIONS.get(a, a) for a in j["actions"]),
             self._runs(j["enabled"], j["schedules"])) for j in jobs])

    @staticmethod
    def _runs(enabled: bool, schedules: list[str]) -> str:
        return "switched off" if not enabled else ", ".join(
            md.name(when(s)) for s in schedules) or "when started"

    # --- the pages ---------------------------------------------------------------------------------------
    def _machine(self, m: Machine) -> list[str]:
        part, row = ("machine", m.name), self.runs.rows[m.name]
        vm = m if isinstance(m, VM) else None
        address = self._address(m)
        node = (vm.node or self.settings.default_node) if vm else ""
        note = {"new": "This machine is saved in Proxer and does not exist yet.",
                "changed": "Changes to this machine are saved in Proxer, but not on the machine yet."
                }.get(self.open.get(m.name, ""), "")
        c = vm.container if vm else None
        facts = [("Kind", MACHINE[row["kind"]]), ("Address", md.name(address) or "from DHCP"),
                 ("Proxmox node", md.name(node)), ("VM ID", md.name(vm.vmid or "") if vm else ""),
                 ("Processor", f"{vm.cores} {'core' if vm.cores == 1 else 'cores'}" if vm else ""),
                 ("Memory", _size(vm.memory_mb) + (f", {_size(c.swap_mb)} swap" if c and c.swap_mb else "")
                  if vm else ""),
                 ("Disk", f"{vm.disk.size_gb} GB{self._on(vm.disk.storage)}" if vm else ""),
                 ("Image", md.name(vm.image) if vm and not vm.imported else ""),
                 ("Taken over from Proxmox", "yes" if vm and vm.imported else ""),
                 ("Tags", ", ".join(md.name(t) for t in sorted(m.tags))),
                 ("Should run", "" if m.started else "no"),
                 ("Starts with the node", ("yes" if vm.on_boot else "no") if vm else "")]
        disks = [(f"{d.size_gb} GB{self._on(d.storage)}", ", ".join(md.code(p.mount) for p in d.partitions if p.mount))
                 for d in (vm.disks if vm else None) or []]
        disks += [(f"{v.size_gb} GB{self._on(v.storage)}", md.code(v.mount)) for v in (c.volumes if c else [])]
        backed = [j for j in row["jobs"] if "vm-backup" in j["actions"]]
        backup = ["Proxmox does not know this machine, so Proxer has no backup of it."] if not vm else [
            f"- {self.to('job', j['id'])}, {self._runs(j['enabled'], j['schedules'])}" for j in backed] or [
            "No job backs it up."]
        backup += [f"- Kept on {self.to(*b)}" for a, b, k in self.lines if a == part and k == "backup"]
        return [*self._head(part, {"kind": MACHINE[row["kind"]], "address": address, "node": node,
                                   "labels": sorted(m.tags)}, note),
                *self._purpose(part, m.description), *self._facts(facts),
                *self._depends(part),
                *self._part("Network cards", self._cards(vm) if vm else []),
                *self._part("More disks", md.table(("Size", "Mounted at"), disks)),
                *self._part("Software", md.table(("Module", "Version", "Set by"), [
                    (self._module(e["id"], e["name"]), self._version(e["id"]), self._by(e["by"]))
                    for e in row["modules"]])),
                *self._part("DNS names", self._dns([{**e, "machine": m.name} for e in row["dns"]], True, False)),
                *self._part("Proxy hosts", self._proxy(row["proxy"], True, False)),
                *self._part("NAS folders", self._nas(row["nas"], True)),
                *self._part("Jobs", self._jobs(row["jobs"])),
                *self._part("Backup", [*backup, ""])]

    def _purpose(self, part: Part, description: str) -> list[str]:
        words = self.words(part, description)
        return [words, ""] if words else []

    @staticmethod
    def _on(storage: str | None) -> str:
        return f" on {md.name(storage)}" if storage else ""

    def _module(self, key: str, name: str) -> str:
        copy = key.partition("@")[2]
        return md.text(name) + (f" ({md.name(copy)})" if copy else "")

    def _version(self, key: str) -> str:
        mod = self.modules.get(base_id(key))
        return md.name(mod.version) if mod and isinstance(mod.version, str) else ""

    @staticmethod
    def _address(m: Machine) -> str:
        """As it is written down. One from DHCP is left out: it changes without anybody changing something."""
        return m.address if isinstance(m, Host) else (m.network.address or "").split("/")[0] \
            if m.network.mode == "static" else ""

    def _net(self, n: Network) -> str:
        """The network of a card: by its address, or the only one on its bridge and VLAN."""
        nets: list[Subnet] = list(self.things["network"].values())
        if n.mode == "static" and n.address:
            ip = ipaddress.ip_interface(n.address).ip
            hit = [s.id for s in nets if ip in ipaddress.ip_network(s.cidr, strict=False)]
        else:
            bridge = self.settings.default_bridge
            hit = [s.id for s in nets if (s.bridge or bridge, s.vlan) == (n.bridge or bridge, n.vlan)]
        return hit[0] if len(hit) == 1 or (hit and n.mode == "static") else ""

    def _cards(self, vm: VM) -> list[str]:
        return md.table(("Card", "Address", "Gateway", "Network", "Bridge", "VLAN"), [
            (f"net{i}", md.name(n.address) if n.mode == "static" else "from DHCP", md.name(n.gateway or ""),
             self.to("network", net) if (net := self._net(n)) else "",
             md.name(n.bridge or self.settings.default_bridge), md.name(n.vlan or ""))
            for i, n in enumerate(vm.networks)])

    def _app(self, a: App) -> list[str]:
        part, found = ("app", a.id), self.store.get_set(a.set, a.version)
        spec, db, name = found.spec if found else None, a.needs.database, a.address.name
        hosts = self._entries("proxy", lambda e: name in e["domains"]) if name else []
        web = md.url(f"https://{name}", md.name(name)) if name and a.address.certificate else md.name(name)
        base = ""
        if db:
            base = {"bundled": "comes with the app", "existing": "a server that was there before",
                    "new": "a server of its own"}[db.use]
            base += f", on {self.to('machine', db.machine or a.machine)}" if db.use != "bundled" else ""
            base += f" ({md.name(db.engine)})" if db.engine else ""
        modules = [(e, n) for n, row in self.runs.rows.items() for e in row["modules"]
                   if e["by"]["kind"] == "app" and e["by"]["id"] == a.id]
        title = spec.name if spec else a.set
        return [*self._head(part, {"machine": a.machine, "address": name}),
                *self._purpose(part, spec.description if spec else ""),
                *self._facts([
                    ("Runs on", self.to("machine", a.machine)),
                    ("Application", (md.url(spec.homepage, md.text(title)) if spec else md.name(title)) +
                     (f" {md.name(a.version)}" if a.version else "")),
                    ("Address", web), ("Database", base),
                    ("DNS record on", self.to("service", a.address.dns) if a.address.dns else ""),
                    ("Proxy host on", self.to("service", a.address.proxy) if a.address.proxy else ""),
                    ("HTTPS", "with a certificate on the proxy" if a.address.certificate else "")]),
                *self._depends(part),
                *self._part("Software", md.table(("Module", "Version", "On"), [
                    (self._module(e["id"], e["name"]), self._version(e["id"]), self.to("machine", n))
                    for e, n in modules])),
                *self._part("Proxy hosts", self._proxy(hosts, True))]

    def _service(self, i: Integration) -> list[str]:
        part, cls = ("service", i.id), provider_types().get(i.type)
        use = self.uses.get(i.id) or {}
        unread = i.enabled and any(u["id"] == i.id for u in self.runs.unread)

        def mine(e: dict) -> bool:
            return e["connection"] == i.id

        lines = [*self._head(part, {"product": cls.label if cls else i.type, "address": _place(i.endpoint)}),
                 *self._facts([("Product", cls.label if cls else md.name(i.type)),
                               ("Address", md.code(_place(i.endpoint))),
                               ("Used by Proxer", "" if i.enabled else "no, the connection is switched off")])]
        if unread:
            lines += ["The settings of this connection do not load, so what it holds is not listed.", ""]
        kept = [f"- {self.to(*a)}" for a, b, k in self.lines if b == part and k == "backup"]
        return [*lines, *self._depends(part), *self._part("Keeps the backups of", [*kept, ""] if kept else []),
                *self._part("Used by", self._facts([
                    ("Apps", self.many("app", (a["id"] for a in use.get("apps", [])))),
                    ("Jobs", self.many("job", (j["id"] for j in use.get("jobs", [])))),
                    ("Certificates", ", ".join(md.name(c["name"]) for c in use.get("certificates", []))),
                    ("Proxer", "copies its own backups here" if use.get("backups") else "")])),
                *self._part("DNS records", self._dns(self._entries("dns", mine), False)),
                *self._part("Proxy hosts", self._proxy(self._entries("proxy", mine), False)),
                *self._part("Folders", self._nas(self._entries("nas", mine), False))]

    def _network(self, s: Subnet) -> list[str]:
        part, net = ("network", s.id), ipaddress.ip_network(s.cidr, strict=False)
        used: list[tuple[Any, str, str]] = [(ipaddress.ip_address(r.address), self.words(part, r.note), "reserved")
                                            for r in s.reserved]
        dhcp = []
        for m in self.runs.machines:
            cards = [(n.address or "").split("/")[0] if n.mode == "static" else "" for n in m.networks] \
                if isinstance(m, VM) else [m.address]
            for i, address in enumerate(cards):
                try:
                    if address and (ip := ipaddress.ip_address(address)) in net:
                        used.append((ip, self.to("machine", m.name), "machine"))
                except ValueError:  # a host by its DNS name
                    continue
                if not address and isinstance(m, VM) and self._net(m.networks[i]) == s.id:
                    dhcp.append(m.name)
        for i in self.things["service"].values():
            try:
                if (ip := ipaddress.ip_address(urlsplit(i.endpoint).hostname or "")) in net:
                    used.append((ip, self.to("service", i.id), "external service"))
            except ValueError:
                continue
        return [*self._head(part, {"cidr": s.cidr, "gateway": s.gateway or ""}),
                *self._purpose(part, s.description),
                *self._facts([("Network", md.name(s.cidr)), ("Gateway", md.name(s.gateway or "")),
                              ("Bridge", md.name(s.bridge or self.settings.default_bridge)),
                              ("VLAN", md.name(s.vlan or "")),
                              ("Proxer assigns", ", ".join(md.name(r) for r in s.ranges)),
                              ("DHCP", ", ".join(md.name(r) for r in s.dhcp))]),
                *self._part("Addresses", md.table(("Address", "Used by", "Kind"), [
                    (md.name(ip), who, kind)
                    for ip, who, kind in sorted(used, key=lambda u: (u[0].version, u[0], u[2], u[1]))])),
                *self._part("Machines with DHCP", [*(f"- {self.to('machine', n)}" for n in _unique(dhcp)), ""]
                            if dhcp else [])]

    def _job(self, j: JobDef) -> list[str]:
        part = ("job", j.id)

        def mine(e: dict) -> bool:
            return e["by"]["kind"] == "job" and e["by"]["id"] == j.id

        rows = []
        for stage in j.stages:
            for n, step in enumerate(stage.steps):
                on = ""
                if step.action in SCOPED:
                    known = resolve_hosts(step.hosts, self.runs.machines)
                    gone = [x for x in step.hosts.names if x not in known and x not in step.hosts.exclude]
                    on = "every machine" if step.hosts.all and not step.hosts.exclude else \
                        self.many("machine", [*known, *gone]) or "no machine"
                elif step.target:
                    on = self.to("service", step.target) if step.action.split("-")[0] in connectionuse.NEEDS else \
                        md.name(step.target)
                rows.append((self.words(part, stage.name) if n == 0 else "", self.words(part, step.name),
                             ACTIONS.get(step.action, step.action), on,
                             ", ".join(self._selected(s.id, s.key) for s in step.modules or [])))
        return [*self._head(part, {"enabled": j.enabled, "schedules": list(j.triggers.schedules)}),
                *self._purpose(part, j.description),
                *self._facts([("Runs", self._runs(j.enabled, j.triggers.schedules)),
                              ("Other systems can start it", "yes" if j.triggers.api else "")]),
                *self._part("Steps", md.table(("Stage", "Step", "Does", "On", "Modules"), rows)),
                *self._part("DNS records", self._dns(self._entries("dns", mine), True)),
                *self._part("Proxy hosts", self._proxy(self._entries("proxy", mine), True)),
                *self._part("NAS folders", self._nas(self._entries("nas", mine), True))]

    def _selected(self, ident: str, key: str) -> str:
        mod = self.modules.get(ident)
        return self._module(key, mod.name if mod else ident)

    def _overview(self) -> str:
        def lines_of(kind: str, columns: Callable[[Any], tuple[str, ...]]) -> list[tuple[str, ...]]:
            """A thing without a page is named, and nothing else is said about it."""
            out = []
            for ident, thing in ((i, self.things[kind][i]) for i in sorted(self.things[kind])):
                first, more = self.to(kind, ident), columns(thing)
                out.append((first, *(more if self._written((kind, ident)) else ("",) * len(more))))
            return out

        rows, types = self.runs.rows, provider_types()
        parts = [
            ("Machines", md.table(("Machine", "Purpose", "Kind", "Address", "Apps"), lines_of("machine", lambda m: (
                self.words(("machine", m.name), m.description), MACHINE[rows[m.name]["kind"]],
                md.name(self._address(m)) or "from DHCP", self.many("app", (a["id"] for a in rows[m.name]["apps"])))))),
            ("Apps", md.table(("App", "Runs on", "Address"), lines_of("app", lambda a: (
                self.to("machine", a.machine), md.name(a.address.name))))),
            ("External services", md.table(("Service", "Product", "Address"), lines_of("service", lambda i: (
                types[i.type].label if i.type in types else md.name(i.type), md.code(_place(i.endpoint)))))),
            ("Networks", md.table(("Network", "Range", "Purpose"), lines_of("network", lambda s: (
                md.name(s.cidr), self.words(("network", s.id), s.description))))),
            ("Jobs", md.table(("Job", "Purpose", "Runs"), lines_of("job", lambda j: (
                self.words(("job", j.id), j.description), self._runs(j.enabled, j.triggers.schedules))))),
            ("What depends on what", self._diagram()),
            ("Files that do not load", [*(f"- {md.code(f)}" for f in self.unread), ""] if self.unread else [])]
        lines = [*md.front_matter({"type": "overview"}), "# Homelab", "", "> [!info] Generated by Proxer",
                 f"> Changes to this page are overwritten. Write in {md.link(f'{OWN}/Overview', 'your own note')} "
                 "instead.", ""]
        for title, body in parts:
            lines += self._part(title, body)
        if self.unread and not self.compared:
            lines += ["So it is not known what is not rolled out yet, and the pages do not say it.", ""]
        if not any(self.things.values()):
            lines += ["Nothing is set up in Proxer yet.", ""]
        return "\n".join(lines).rstrip("\n") + "\n"
