"""DNS records for VMs: what a DNS connection should hold, how that differs from what it holds, and
the apply.

The desired state has two places: steps of job definitions, ``dns-record`` (one record) and ``dns-machines`` (a record
for every machine in the step's host scope), and the connection (``integrations/<id>.yaml``, ``config``: ``records``
and ``machines``), where everything was before there were such steps. ``wanted_records`` joins the two; a step wins. A
machine's records are its name after the pattern plus its ``dns_names``, all pointing at its address (the first card's
static address, else the address Proxer last saw; a machine without a known address is reported, never guessed). A
record that nothing wants any more goes with the next ``dns-apply``, also when its job was deleted.

Ownership. Proxer changes and deletes only records it owns: those it created or took over, kept in
``.proxer/integrations.json`` (``owned``), and those that carry its marker in the product's comment
field. For every wanted record the diff says:

    ok        the record exists with the wanted value (it may be a foreign one: it then stays foreign)
    create    there is no record with this name and type
    update    a record Proxer owns has another value or TTL
    conflict  a record Proxer does not own has another value (or a CNAME stands in the way); it is left
              alone until the user takes it over (adopt)
    delete    a record Proxer owns that is no longer wanted
    foreign   any other record in the zone (shown for orientation, never touched)

A repeated apply changes nothing: an existing record with the wanted value is ``ok``.
"""
from __future__ import annotations

import ipaddress
import logging
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..connectionchecks import heard_by_run, target_of
from ..integrations import DnsProvider, IntegrationError, open_provider, parse_config, provider_class
from ..integrations.dns import (
    DnsConfig,
    DnsMachinesOpts,
    DnsRecordOpts,
    MachineRecords,
    Record,
    check_record,
    in_zone,
    norm_name,
    type_for,
)
from ..models import App, Host, HostScope, Integration, JobDef, Machine, PipelineStep
from . import Reporter, publish
from .declared import Found, Home, is_there, job_steps, steps_of, targets

log = logging.getLogger(__name__)
MAX_FOREIGN = 500  # foreign records kept in a report
RECORD_STEP, MACHINES_STEP = "dns-record", "dns-machines"
RECORDS_JOB = "dns-records"  # where a record goes that is made on a page
RECORDS = Home(RECORDS_JOB, "DNS records", "One step per record. Can run again at any time.", "DNS records",
               (RECORD_STEP, MACHINES_STEP))


@dataclass(frozen=True)
class Wanted:
    record: Record
    source: str  # "record" (explicit), "vm:<name>" or "app:<id>"
    job: str | None = None  # the job whose step wants it; None: the connection or an app
    opts: DnsRecordOpts | None = None  # what that step says, for a step `dns-record`


def full_name(name: str, zone: str) -> str:
    """A configured name as a full name: "@" is the zone, a name outside the zone is relative to it."""
    name = norm_name(name)
    if name == "@":
        return zone
    return name if in_zone(name, zone) else f"{name}.{zone}"


# --- what jobs want ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class JobRecord:
    """A step ``dns-record``."""
    job: str
    step: str
    opts: DnsRecordOpts


@dataclass
class JobDns:
    """What the steps of jobs want on one DNS connection."""
    records: list[JobRecord]
    rules: list[tuple[str, MachineRecords]]  # (job, rule) of the steps ``dns-machines``; the first one counts


def _of(records: list[Found], rules: list[Found]) -> JobDns:
    return JobDns([JobRecord(j, st.name, DnsRecordOpts.model_validate(st.options)) for j, st in records],
                  [(j, DnsMachinesOpts.model_validate(st.options).rule(st.hosts)) for j, st in rules])


def job_dns(store: Any, connection: str) -> JobDns:
    return _of(job_steps(store, RECORD_STEP, connection), job_steps(store, MACHINES_STEP, connection))


def _same_place(a: tuple[str, str | None], b: tuple[str, str | None]) -> bool:
    """Whether two records (full name, type) cannot stand next to each other. Type None: the address of a machine
    decides, so it could be either."""
    return a[0] == b[0] and (a[1] == b[1] or None in (a[1], b[1]) or "CNAME" in (a[1], b[1]))


def _listed(cfg: DnsConfig) -> list[tuple[str, str | None]]:
    return [(full_name(r.name, cfg.zone), r.type) for r in cfg.records]


def step_clashes(store: Any, jd: JobDef) -> list[str]:
    """Why the DNS steps of a job to save cannot stand next to what is wanted already: two places that describe one
    record would undo each other."""
    out = []
    for conn in targets(jd, RECORD_STEP, MACHINES_STEP):
        integ = store.get_integration(conn)
        if integ is None:
            continue
        try:
            cfg = parse_config(provider_class(integ), integ.config)
        except IntegrationError as e:
            out.append(str(e))
            continue
        if not isinstance(cfg, DnsConfig):
            out.append(f"connection '{conn}' is not a DNS connection")
            continue
        others = [job_dns_of(j, conn) for j in store.list_jobdefs() if j.id != jd.id]
        mine = job_dns_of(jd, conn)
        seen = [(k, f"the connection {conn}") for k in _listed(cfg)]
        seen += [((full_name(r.opts.name, cfg.zone), r.opts.record_type), f"the job {r.job}")
                 for o in others for r in o.records]
        seen += [((a.address.name, None), f"the app {a.id}") for a in store.list_apps()
                 if a.address.name and a.address.dns == conn]
        for r in mine.records:
            key = (full_name(r.opts.name, cfg.zone), r.opts.record_type)
            if where := next((w for k, w in seen if _same_place(k, key)), None):
                out.append(f"{r.step}: {where} has a record for {key[0]} already")
            seen.append((key, f"the step {r.step}"))
        if mine.rules:
            where = "the connection" if cfg.machines.enabled else \
                next((f"the job {j}" for o in others for j, _ in o.rules), None) or \
                ("another step of this job" if len(mine.rules) > 1 else None)
            if where:
                out.append(f"the records for machines on {conn} are in {where} already")
            for rule in mine.rules:
                names = rule_names(store, cfg, rule[1])
                out += [f"{a.address.name} is the address of the app {a.id}, and the machine {names[a.address.name]} "
                        "would get the same name: leave that machine out" for a in store.list_apps()
                        if a.address.dns == conn and other_place(a, names)]
    return out


def rule_names(store: Any, cfg: DnsConfig, rule: MachineRecords) -> dict[str, str]:
    """The names a rule gives to the machines there are now: {full name: machine}."""
    from ..pipelines import resolve_hosts

    vms = {v.name: v for v in store.list_machines()}
    return {n: m for m in resolve_hosts(rule.hosts, list(vms.values())) for n in vm_names(vms[m], cfg, rule.pattern)}


def names_after_rename(store: Any, integ: Integration, vm: Machine, old: str) -> set[str]:
    """The names a connection's rules make from the name of this machine, now and when it was named ``old``."""
    from ..pipelines import resolve_hosts

    cfg = parse_config(provider_class(integ), integ.config)
    if not isinstance(cfg, DnsConfig):
        return set()
    rules = ([cfg.machines] if cfg.machines.enabled else []) + [rule for _, rule in job_dns(store, integ.id).rules]
    machines = store.list_machines()
    return {vm_names(m, cfg, rule.pattern)[0] for rule in rules if vm.name in resolve_hosts(rule.hosts, machines)
            for m in ([vm, vm.model_copy(update={"name": old})] if old else [vm])}


def other_place(app: App, names: dict[str, str]) -> bool:
    """Whether one of these names of machines is the app's, and would point somewhere else than the app does."""
    a = app.address
    return a.name in names and bool(names[a.name] != app.machine or a.proxy or a.target)


def job_dns_of(jd: JobDef, connection: str) -> JobDns:
    return _of(steps_of(jd, RECORD_STEP, connection), steps_of(jd, MACHINES_STEP, connection))


def config_clashes(store: Any, connection: str, cfg: DnsConfig) -> list[str]:
    """The same for a connection to save: what of it a job wants already."""
    jobs = job_dns(store, connection)
    out = [f"the job {r.job} has a record for {k[0]} already" for r in jobs.records for k in _listed(cfg)
           if _same_place(k, (full_name(r.opts.name, cfg.zone), r.opts.record_type))]
    if cfg.machines.enabled and jobs.rules:
        out.append(f"the records for machines are in the job {jobs.rules[0][0]} already")
    return out


def record_step(connection: str, opts: DnsRecordOpts) -> PipelineStep:
    return PipelineStep(name=opts.name[-80:], action=RECORD_STEP, target=connection,
                        options=opts.model_dump(mode="json", exclude_defaults=True))


def machines_step(connection: str, hosts: HostScope, opts: DnsMachinesOpts) -> PipelineStep:
    return PipelineStep(name="Records for machines", action=MACHINES_STEP, target=connection, hosts=hosts,
                        options=opts.model_dump(mode="json", exclude_defaults=True))


def move_to_job(cfg: DnsConfig, jd: JobDef | None, connection: str) -> tuple[DnsConfig, JobDef | None, int]:
    """The records and the rule of a connection as steps of the job ``dns-records``: (what stays in the connection,
    the job, how many entries moved)."""
    moved = 0
    if cfg.machines.enabled:
        m = cfg.machines
        jd = RECORDS.add(jd, machines_step(connection, m.hosts, DnsMachinesOpts(pattern=m.pattern, ttl=m.ttl)))
        moved += 1
    for r in cfg.records:
        # the type of an entry that says what its value says anyway is left out
        kind = None if type_for(r.value) == r.type else r.type
        jd = RECORDS.add(jd, record_step(connection, DnsRecordOpts(name=r.name, type=kind, value=r.value, ttl=r.ttl)))
        moved += 1
    return cfg.model_copy(update={"records": [], "machines": MachineRecords()}), jd, moved


# --- wanted ------------------------------------------------------------------------------------------
def wanted_records(store: Any, connection: str, cfg: DnsConfig, address: Callable[[Machine], str | None],
                   without: str = "") -> tuple[list[Wanted], list[dict]]:
    """Everything that is wanted on a connection: by jobs, by its own settings and by apps (but ``without``)."""
    return desired_records(cfg, store.list_machines(), address, publish.records(store, connection, address, without),
                           job_dns(store, connection))


def vm_names(vm: Machine, cfg: DnsConfig, pattern: str | None = None) -> list[str]:
    """The names a VM gets on this connection: the pattern, then its dns_names (a single label gets the
    zone; a full name counts only when it lies in this zone)."""
    zone = cfg.zone
    out = [full_name((pattern or cfg.machines.pattern).replace("{name}", vm.name).replace("{zone}", zone), zone)]
    for n in vm.dns_names:
        fq = f"{n}.{zone}" if "." not in n else n
        if in_zone(fq, zone) and fq not in out:
            out.append(fq)
    return out


def desired_records(cfg: DnsConfig, vms: list[Machine],
                    address: Callable[[Machine], str | None],
                    apps: list[publish.AppRecord] | None = None,
                    jobs: JobDns | None = None) -> tuple[list[Wanted], list[dict]]:
    """The records a connection should hold and notes about what could not be worked out
    ([{name?, vm?, keep?, note}]; ``keep``: what is there for the name stays). Explicit records win over machine
    records with the same name, and both over those of ``apps`` (publish.records); what ``jobs`` want wins over the
    connection's own."""
    from ..pipelines import resolve_hosts

    zone = cfg.zone
    wanted: list[Wanted] = []
    notes: list[dict] = []
    by_name = {v.name: v for v in vms}
    jobs = jobs or JobDns([], [])

    def ip_of(vm: Machine) -> tuple[str, str]:
        """(its address, why there is none)."""
        ip = address(vm)
        if not ip:
            return "", "no known address yet (no static address in the spec and Proxer has not seen one): no record"
        if isinstance(vm, Host) and not _is_ip(ip):
            return "", f"its address is a name ({ip}), not an IP address: no record"
        return ip, ""

    def add(rec: Record, source: str, job: str | None = None, opts: DnsRecordOpts | None = None) -> None:
        rec = rec.normalized()
        if err := check_record(rec.name, rec.type, rec.value):
            notes.append({"name": rec.name, "note": err})
            return
        for other in (w for w in wanted if w.record.name == rec.name):
            o = other.record
            if o.type == rec.type or "CNAME" in (o.type, rec.type):
                if o != rec or other.source != source:
                    notes.append({"name": rec.name, "note": f"{rec.type} {rec.value} ({_src(source)}) is left out: "
                                                            f"{o.type} {o.value} ({_src(other.source)}) already "
                                                            "uses this name"})
                return
        wanted.append(Wanted(rec, source, job, opts))

    for j in jobs.records:
        o, name = j.opts, full_name(j.opts.name, zone)
        value, why = o.value or "", ""
        if o.vm:
            vm = by_name.get(o.vm)
            value, why = ip_of(vm) if vm else ("", "there is no such machine")
        if why:
            notes.append({"name": name, "keep": True, "note": f"job {j.job}: {o.vm}: {why}"})
        else:
            add(Record(name, o.record_type or type_for(value), value, o.ttl), "record", j.job, o)
    for r in cfg.records:
        add(Record(full_name(r.name, zone), r.type, r.value, r.ttl), "record")
    job, rule = jobs.rules[0] if jobs.rules else (None, cfg.machines)
    if rule.enabled:
        for name in resolve_hosts(rule.hosts, vms):
            ip, why = ip_of(by_name[name])
            if why:
                notes.append({"vm": name, "note": why})
                continue
            for fq in vm_names(by_name[name], cfg, rule.pattern):
                add(Record(fq, "AAAA" if ":" in ip else "A", ip, rule.ttl), f"vm:{name}", job)
    for a in apps or []:
        if a.record is None or not in_zone(a.name, zone):
            notes.append({"name": a.name, "keep": True, "note": f"app {a.app}: "
                          + (a.error or f"the name is not in the zone {zone}")})
        else:
            add(a.record, f"app:{a.app}")
    return wanted, notes


def _is_ip(v: str) -> bool:
    try:
        ipaddress.ip_address(v)
    except ValueError:
        return False
    return True


def _src(source: str) -> str:
    kind, _, name = source.partition(":")
    return "explicit record" if kind == "record" else f"{'app' if kind == 'app' else 'machine'} {name}"


def owned_set(state: dict) -> set[tuple[str, str, str]]:
    out = set()
    for o in state.get("owned") or []:
        if isinstance(o, dict) and o.get("name") and o.get("type"):
            out.add((str(o["name"]), str(o["type"]), str(o.get("value") or "")))
    return out


def _owned_list(owned: set[tuple[str, str, str]]) -> list[dict]:
    return [{"name": n, "type": t, "value": v} for n, t, v in sorted(owned)]


@dataclass
class Step:
    """One change an apply makes."""
    kind: str  # create | update | delete
    new: Record | None = None
    old: Record | None = None


def diff(wanted: list[Wanted], actual: list[Record], owned: set[tuple[str, str, str]],
         ttl_types: frozenset[str] = frozenset({"A", "AAAA", "CNAME"})) -> tuple[list[dict], list[Step]]:
    """Compare wanted and actual records. Returns the items for the report and the steps of an apply
    (deletes first, then updates, then creates)."""
    def mine(r: Record) -> bool:
        return r.owned or (r.name, r.type, r.value) in owned

    by_key: dict[tuple[str, str], list[Record]] = defaultdict(list)
    by_name: dict[str, list[Record]] = defaultdict(list)
    for r in actual:
        by_key[r.key].append(r)
        by_name[r.name].append(r)
    handled: set[int] = set()
    items: list[dict] = []
    creates: list[Step] = []
    updates: list[Step] = []

    def item(w: Wanted, status: str, **extra: Any) -> None:
        r = w.record
        items.append({"name": r.name, "type": r.type, "status": status, "want": r.value, "want_ttl": r.ttl,
                      "have": None, "have_ttl": None, "owned": False, "source": w.source, "job": w.job,
                      "note": "", **extra})

    for w in wanted:
        r = w.record
        same = by_key.get(r.key, [])
        match = next((x for x in same if x.value == r.value), None)
        ours = [x for x in same if mine(x)]
        clash = [x for x in by_name.get(r.name, []) if x.type != r.type and "CNAME" in (x.type, r.type)
                 and not mine(x)]
        if match is not None:
            handled.add(id(match))
            ttl_off = r.ttl is not None and r.type in ttl_types and match.ttl != r.ttl
            if ttl_off and mine(match):
                updates.append(Step("update", r, match))
                item(w, "update", have=match.value, have_ttl=match.ttl, owned=True, note="the TTL differs")
            else:
                item(w, "ok", have=match.value, have_ttl=match.ttl, owned=mine(match),
                     note="the TTL differs, but the record is not Proxer's" if ttl_off else "")
        elif ours:
            handled.add(id(ours[0]))
            updates.append(Step("update", r, ours[0]))
            item(w, "update", have=ours[0].value, have_ttl=ours[0].ttl, owned=True)
        elif same or clash:
            other = same or clash
            handled.update(id(x) for x in other)
            item(w, "conflict", have=", ".join(x.value for x in other), have_type=other[0].type,
                 have_ttl=other[0].ttl,
                 note="a record that Proxer does not manage has another value" if same else
                      f"a {other[0].type} record that Proxer does not manage uses this name")
        else:
            creates.append(Step("create", r))
            item(w, "create")
    deletes: list[Step] = []
    foreign = 0
    for x in actual:
        if id(x) in handled:
            continue
        base = {"name": x.name, "type": x.type, "want": None, "want_ttl": None, "have": x.value, "have_ttl": x.ttl,
                "source": None, "job": None, "note": ""}
        if mine(x):
            deletes.append(Step("delete", None, x))
            items.append({**base, "status": "delete", "owned": True, "note": "no longer wanted"})
        elif foreign < MAX_FOREIGN:
            foreign += 1
            items.append({**base, "status": "foreign", "owned": False})
    return items, deletes + updates + creates


def _counts(items: list[dict]) -> dict[str, int]:
    out = {k: 0 for k in ("ok", "create", "update", "conflict", "delete", "foreign")}
    for it in items:
        out[it["status"]] = out.get(it["status"], 0) + 1
    return out


class DnsRunner:
    """Check or apply the DNS records of connections. One broken connection does not stop the others."""

    def __init__(self, store: Any, address: Callable[[Machine], str | None], actor: str | None):
        self.store, self.address, self.actor = store, address, actor

    def targets(self, ids: list[str] | None) -> list[Integration]:
        """The connections a run covers: the named ones, else every enabled DNS connection."""
        if ids:
            out = []
            for i in ids:
                integ = self.store.get_integration(i)
                if integ is None:
                    raise IntegrationError(f"no connection '{i}' (integrations/{i}.yaml)", kind="config")
                if "dns" not in provider_class(integ).capabilities:
                    raise IntegrationError(f"connection '{i}' is not a DNS connection", kind="config")
                out.append(integ)
            return out
        out = []
        for integ in self.store.list_integrations():
            try:
                if integ.enabled and "dns" in provider_class(integ).capabilities:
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
            r.log("No enabled DNS connection")
            return True
        ok = True
        for integ in targets:
            report = self.one(r, integ, apply, delete)
            ok = ok and report["ok"]
        return ok

    def step(self, r: Reporter, step: PipelineStep) -> bool:
        """A job step ``dns-record`` or ``dns-machines``: its records, nothing else on the DNS server. Unlike
        ``dns-apply`` it fails when something is in the way (a conflict): what comes after it needs the name."""
        try:
            integ = self.targets([str(step.target)])[0]
            cfg = parse_config(provider_class(integ), integ.config)
        except IntegrationError as e:
            r.log(f"✘ {e}")
            return False
        if not is_there(self.store, step):
            r.log(f"✘ {step.name}: the job was changed while it was started; start it again")
            return False
        wanted, notes = wanted_records(self.store, integ.id, cfg, self.address)
        if step.action == RECORD_STEP:
            opts = DnsRecordOpts.model_validate(step.options)
            name = full_name(opts.name, cfg.zone)
            mine = [w for w in wanted if w.opts == opts]  # not what another step wants for this name
            if not mine:
                why = next((n["note"] for n in notes if n.get("name") == name), "it is not wanted on this connection")
                r.log(f"✘ {name}: {why}")
                return False
        else:
            rule = DnsMachinesOpts.model_validate(step.options).rule(step.hosts)
            if job_dns(self.store, integ.id).rules[0][1] != rule:
                r.log(f"✘ {step.name}: another job has the records for machines on this connection")
                return False
            mine = [w for w in wanted if w.job and w.source.startswith("vm:")]
            for n in notes:
                if n.get("vm"):
                    r.log(f"  ! {n['vm']}: {n['note']}")
            if not mine:
                r.log("No machine in the host scope has a known address")
                return True
        report = self.one(r, integ, apply=True, keys={w.record.key for w in mine})
        found = {(it["name"], it["type"]): it for it in report["items"] if it["want"] is not None}
        bad = [w.record for w in mine if (found.get(w.record.key) or {}).get("status") != "ok"]
        for rec in bad if report["error"] is None else []:
            r.log(f"✘ {rec.name}: {(found.get(rec.key) or {}).get('note') or 'not set up'}")
        return report["error"] is None and not bad

    def one(self, r: Reporter, integ: Integration, apply: bool, delete: bool = True, only: set[str] | None = None,
            without: str = "", keys: set[tuple[str, str]] | None = None, whole: bool = False,
            save: bool = True) -> dict:
        """Check (and apply) one connection; the report is returned and, with ``save``, kept. Never raises for a
        problem of the connection: that is the report's ``error``. ``only``: change nothing but the records with
        these names; ``keys``: nothing but these records (name, type), and remove only what is in their way;
        ``without``: as if this app had no address; ``whole``: change nothing when a foreign record is in the way of
        one of them, so that a renamed machine keeps its old name until the new one can be had."""
        report: dict[str, Any] = {"checked": time.time(), "mode": "apply" if apply else "check", "ok": False,
                                  "error": None, "zone": None, "items": [], "notes": [], "counts": _counts([]),
                                  "changed": 0, "failed": 0}
        provider = None
        failure: IntegrationError | None = None
        target = target_of(self.store, integ)

        def about(items: list[dict]) -> list[dict]:
            # the log and the event of a step are about its names; the saved report has everything
            return [it for it in items if (only is None or it["name"] in only)
                    and (keys is None or (it["name"], it["type"]) in keys)]

        def about_note(n: dict) -> bool:
            return (only is None or n.get("name") in only) and (
                keys is None or n.get("name") in {name for name, _ in keys})

        def covers(s: Step) -> bool:
            rec = s.new or s.old
            if rec is None or only is not None and rec.name not in only:
                return False
            if keys is None or s.kind != "delete":
                return keys is None or rec.key in keys
            # nothing can stand next to a CNAME: Proxer's own old record makes room for the new one
            return not broken and any(n == rec.name and t != rec.type and "CNAME" in (t, rec.type) for n, t in keys)

        try:
            cls = provider_class(integ)
            r.log(f"── DNS {integ.id} ({cls.label})")
            provider = open_provider(self.store, self.store.vault, integ.id, self.actor)
            if not isinstance(provider, DnsProvider):
                raise IntegrationError(f"connection '{integ.id}' is not a DNS connection", kind="config")
            cfg: DnsConfig = provider.config
            report["zone"] = cfg.zone
            wanted, notes = wanted_records(self.store, integ.id, cfg, self.address, without)
            report["notes"] = notes
            for n in filter(about_note, notes):
                r.log(f"  ! {n.get('vm') or n.get('name')}: {n['note']}")
            keep = {n["name"] for n in notes if n.get("keep")}
            if broken := [*self.store.broken_apps(), *self.store.broken_jobdefs()]:
                r.log(f"  ! {', '.join(broken)} does not load: no record is removed")
            state = self.store.integration_state(integ.id)
            owned = owned_set(state)
            actual = provider.list_records(cfg.zone)
            items, steps = diff(wanted, actual, owned, provider.ttl_types)
            if apply:
                # `only` with a delete is an app that goes: its name is its own, whatever else does not load
                steps = [s for s in steps if covers(s) and not (
                    s.kind == "delete" and s.old and (s.old.name in keep or broken and only is None))]
                taken = [it["name"] for it in about(items) if it["status"] == "conflict"] if whole else []
                if taken:
                    steps = []
                changed, failed = self._apply(r, provider, steps, owned, delete)
                # records with the wanted value that carry the marker are Proxer's: remember them, and
                # forget what is gone
                actual = provider.list_records(cfg.zone)
                present = {(x.name, x.type, x.value) for x in actual}
                owned = {o for o in owned if o in present} | {(x.name, x.type, x.value) for x in actual if x.owned}
                self.store.update_integration_state(integ.id, owned=_owned_list(owned))
                items, steps = diff(wanted, actual, owned, provider.ttl_types)
                report.update(changed=changed, failed=failed)
                if taken:
                    report["error"] = (f"{', '.join(taken)}: a record that is not Proxer's is in the way, "
                                       "nothing changed")
                    r.log(f"  ✘ {report['error']}")
                if failed:
                    report["error"] = f"{failed} record(s) could not be changed (see the run's log)"
            report["items"] = items
            report["counts"] = _counts(items)
            self._log_items(r, about(items), apply)
            report["ok"] = report["error"] is None
        except IntegrationError as e:
            report["error"], failure = str(e), e
            r.log(f"  ✘ {integ.id}: {e}")
            log.warning("DNS %s of connection %s failed: %s", report["mode"], integ.id, e)
        finally:
            if provider is not None:
                try:
                    provider.close()
                except Exception as e:  # noqa: BLE001 - closing must not change the result
                    log.debug("connection %s: close failed: %s", integ.id, type(e).__name__)
        if save:
            self.store.update_integration_state(
                integ.id, dns=report,
                status={"ok": report["ok"], "checked": report["checked"],
                        "message": report["error"] or _summary(report["counts"])})
            heard_by_run(self.store, integ, failure, target)
        r.event("dns", integration=integ.id, mode=report["mode"], ok=report["ok"], error=report["error"],
                zone=report["zone"], counts=_counts(about(report["items"])),
                notes=[n for n in report["notes"] if about_note(n)],
                items=[it for it in about(report["items"]) if it["status"] not in ("ok", "foreign")])
        return report

    def _apply(self, r: Reporter, p: DnsProvider, steps: list[Step], owned: set[tuple[str, str, str]],
               delete: bool) -> tuple[int, int]:
        changed = failed = 0
        for s in steps:
            try:
                if s.kind == "delete" and s.old is not None:
                    if not delete:
                        continue
                    p.delete(s.old)
                    owned.discard((s.old.name, s.old.type, s.old.value))
                    r.log(f"  - {s.old} removed")
                elif s.kind == "update" and s.old is not None and s.new is not None:
                    p.update(s.old, s.new)
                    owned.discard((s.old.name, s.old.type, s.old.value))
                    owned.add((s.new.name, s.new.type, s.new.value))
                    r.log(f"  ~ {s.new.name} {s.new.type} {s.old.value} → {s.new.value}"
                          + (f" (TTL {s.new.ttl})" if s.new.ttl else ""))
                elif s.kind == "create" and s.new is not None:
                    p.create(s.new)
                    owned.add((s.new.name, s.new.type, s.new.value))
                    r.log(f"  + {s.new} created")
                changed += 1
            except IntegrationError as e:
                failed += 1
                r.log(f"  ✘ {s.new or s.old}: {e}")
            finally:
                # after every step: a run that dies half way must not forget what it created
                self.store.update_integration_state(p.integration.id, owned=_owned_list(owned))
        return changed, failed

    @staticmethod
    def _log_items(r: Reporter, items: list[dict], applied: bool) -> None:
        for it in items:
            st, name = it["status"], f"{it['name']} {it['type']}"
            if st == "create":
                r.log(f"  + {name} {it['want']}: missing")
            elif st == "update":
                r.log(f"  ~ {name}: is {it['have']}, wanted {it['want']}" + (f" ({it['note']})" if it["note"] else ""))
            elif st == "conflict":
                r.log(f"  ! {name}: conflict: {it['have']} exists and is not Proxer's, wanted {it['want']} "
                      "(left alone; take it over on the DNS records page)")
            elif st == "delete":
                r.log(f"  - {name} {it['have']}: Proxer's, no longer wanted")
        r.log(f"  = {_summary(_counts(items))}" + (" after the apply" if applied else ""))


def _summary(c: dict[str, int]) -> str:
    parts = [f"{c.get('ok', 0)} as wanted"]
    for key, word in (("create", "missing"), ("update", "different"), ("conflict", "in conflict"),
                      ("delete", "to remove")):
        if c.get(key):
            parts.append(f"{c[key]} {word}")
    return ", ".join(parts)


def adopt(store: Any, address: Callable[[Machine], str | None], integration_id: str, name: str, rtype: str,
          expected: str, actor: str) -> dict:
    """Take over a record Proxer does not own: after this Proxer may change it. The record must exist
    with ``expected`` as its value right now (IntegrationError with kind "conflict" otherwise) and be
    one Proxer wants (same name; a CNAME in the way of a wanted address record counts). Nothing is
    changed on the DNS server; the next apply does that. Returns the new report."""
    runner = DnsRunner(store, address, actor)
    integ = runner.targets([integration_id])[0]
    name, rtype = norm_name(name), rtype.upper()
    provider = open_provider(store, store.vault, integ.id, actor)
    try:
        if not isinstance(provider, DnsProvider):
            raise IntegrationError(f"connection '{integ.id}' is not a DNS connection", kind="config")
        cfg: DnsConfig = provider.config
        wanted, _ = wanted_records(store, integ.id, cfg, address)
        if not any(w.record.name == name for w in wanted):
            raise IntegrationError(f"{name} is not a record Proxer wants on this connection: nothing to take over",
                                   kind="config")
        actual = [x for x in provider.list_records(cfg.zone) if x.name == name and x.type == rtype]
        values = {v.strip() for v in expected.split(",")}
        hits = [x for x in actual if x.value in values]
        if not hits or len(hits) != len(values):
            raise IntegrationError(f"{name} {rtype} is now {', '.join(x.value for x in actual) or 'gone'}, not "
                                   f"{expected}: check again", kind="conflict")
    finally:
        provider.close()
    with store.lock:
        owned = owned_set(store.integration_state(integ.id)) | {(x.name, x.type, x.value) for x in hits}
        store.update_integration_state(integ.id, owned=_owned_list(owned))
    log.info("connection %s: %s took over %s %s", integ.id, actor, name, rtype)
    from . import NullReporter

    return runner.one(NullReporter(), integ, apply=False)
