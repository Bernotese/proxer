"""DNS records for VMs: what a DNS connection should hold, how that differs from what it holds, and
the apply.

The desired state is in the connection (``integrations/<id>.yaml``, ``config``): explicit ``records``
and, with ``machines.enabled``, one name per VM in the host scope plus each VM's ``dns_names``, all
pointing at the VM's address (the first card's static address, else the address Proxer last saw; a VM
without a known address is reported, never guessed).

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

from ..integrations import DnsProvider, IntegrationError, open_provider, provider_class
from ..integrations.dns import DnsConfig, Record, check_record, in_zone, norm_name
from ..models import Host, Integration, Machine
from . import Reporter, publish

log = logging.getLogger(__name__)
MAX_FOREIGN = 500  # foreign records kept in a report


@dataclass(frozen=True)
class Wanted:
    record: Record
    source: str  # "record" (explicit), "vm:<name>" or "app:<id>"


def full_name(name: str, zone: str) -> str:
    """A configured name as a full name: "@" is the zone, a name outside the zone is relative to it."""
    name = norm_name(name)
    if name == "@":
        return zone
    return name if in_zone(name, zone) else f"{name}.{zone}"


def vm_names(vm: Machine, cfg: DnsConfig) -> list[str]:
    """The names a VM gets on this connection: the pattern, then its dns_names (a single label gets the
    zone; a full name counts only when it lies in this zone)."""
    zone = cfg.zone
    out = [full_name(cfg.machines.pattern.replace("{name}", vm.name).replace("{zone}", zone), zone)]
    for n in vm.dns_names:
        fq = f"{n}.{zone}" if "." not in n else n
        if in_zone(fq, zone) and fq not in out:
            out.append(fq)
    return out


def desired_records(cfg: DnsConfig, vms: list[Machine],
                    address: Callable[[Machine], str | None],
                    apps: list[publish.AppRecord] | None = None) -> tuple[list[Wanted], list[dict]]:
    """The records a connection should hold and notes about what could not be worked out
    ([{name?, vm?, keep?, note}]; ``keep``: what is there for the name stays). Explicit records win over machine
    records with the same name, and both over those of ``apps`` (publish.records)."""
    from ..pipelines import resolve_hosts

    zone = cfg.zone
    wanted: list[Wanted] = []
    notes: list[dict] = []

    def add(rec: Record, source: str) -> None:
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
        wanted.append(Wanted(rec, source))

    for r in cfg.records:
        add(Record(full_name(r.name, zone), r.type, r.value, r.ttl), "record")
    if cfg.machines.enabled:
        by_name = {v.name: v for v in vms}
        for name in resolve_hosts(cfg.machines.hosts, vms):
            vm = by_name[name]
            ip = address(vm)
            if not ip:
                notes.append({"vm": name, "note": "no known address yet (no static address in the spec and Proxer "
                                                  "has not seen one): no record"})
                continue
            if isinstance(vm, Host) and not _is_ip(ip):
                notes.append({"vm": name, "note": f"its address is a name ({ip}), not an IP address: no record"})
                continue
            for fq in vm_names(vm, cfg):
                add(Record(fq, "AAAA" if ":" in ip else "A", ip, cfg.machines.ttl), f"vm:{name}")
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
                      "have": None, "have_ttl": None, "owned": False, "source": w.source, "note": "", **extra})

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
                "source": None, "note": ""}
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

    def __init__(self, store: Any, address: Callable[[Machine], str | None], actor: str):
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

    def one(self, r: Reporter, integ: Integration, apply: bool, delete: bool = True, only: set[str] | None = None,
            without: str = "") -> dict:
        """Check (and apply) one connection; the report is saved and returned. Never raises for a
        problem of the connection: that is the report's ``error``. ``only``: change nothing but the records with
        these names; ``without``: as if this app had no address."""
        report: dict[str, Any] = {"checked": time.time(), "mode": "apply" if apply else "check", "ok": False,
                                  "error": None, "zone": None, "items": [], "notes": [], "counts": _counts([]),
                                  "changed": 0, "failed": 0}
        provider = None
        try:
            cls = provider_class(integ)
            r.log(f"── DNS {integ.id} ({cls.label})")
            provider = open_provider(self.store, self.store.vault, integ.id, self.actor)
            if not isinstance(provider, DnsProvider):
                raise IntegrationError(f"connection '{integ.id}' is not a DNS connection", kind="config")
            cfg: DnsConfig = provider.config
            report["zone"] = cfg.zone
            wanted, notes = desired_records(cfg, self.store.list_machines(), self.address,
                                            publish.records(self.store, integ.id, self.address, without))
            report["notes"] = notes
            for n in notes:
                r.log(f"  ! {n.get('vm') or n.get('name')}: {n['note']}")
            keep = {n["name"] for n in notes if n.get("keep")}
            if broken := self.store.broken_apps():
                r.log(f"  ! {', '.join(broken)} does not load: no record is removed")
            state = self.store.integration_state(integ.id)
            owned = owned_set(state)
            actual = provider.list_records(cfg.zone)
            items, steps = diff(wanted, actual, owned, provider.ttl_types)
            if apply:
                steps = [s for s in steps if (rec := s.new or s.old) and (only is None or rec.name in only)
                         and not (s.kind == "delete" and only is None and (broken or rec.name in keep))]
                changed, failed = self._apply(r, provider, steps, owned, delete)
                # records with the wanted value that carry the marker are Proxer's: remember them, and
                # forget what is gone
                actual = provider.list_records(cfg.zone)
                present = {(x.name, x.type, x.value) for x in actual}
                owned = {o for o in owned if o in present} | {(x.name, x.type, x.value) for x in actual if x.owned}
                self.store.update_integration_state(integ.id, owned=_owned_list(owned))
                items, steps = diff(wanted, actual, owned, provider.ttl_types)
                report.update(changed=changed, failed=failed)
                if failed:
                    report["error"] = f"{failed} record(s) could not be changed (see the run's log)"
            report["items"] = items
            report["counts"] = _counts(items)
            self._log_items(r, items, apply)
            report["ok"] = report["error"] is None
        except IntegrationError as e:
            report["error"] = str(e)
            r.log(f"  ✘ {integ.id}: {e}")
            log.warning("DNS %s of connection %s failed: %s", report["mode"], integ.id, e)
        finally:
            if provider is not None:
                try:
                    provider.close()
                except Exception as e:  # noqa: BLE001 - closing must not change the result
                    log.debug("connection %s: close failed: %s", integ.id, type(e).__name__)
        self.store.update_integration_state(
            integ.id, dns=report,
            status={"ok": report["ok"], "checked": report["checked"],
                    "message": report["error"] or _summary(report["counts"])})
        r.event("dns", integration=integ.id, mode=report["mode"], ok=report["ok"], error=report["error"],
                zone=report["zone"], counts=report["counts"], notes=report["notes"],
                items=[it for it in report["items"] if it["status"] not in ("ok", "foreign")])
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
                      "(left alone; take it over on the Integrations page)")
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
        wanted, _ = desired_records(cfg, store.list_machines(), address, publish.records(store, integ.id, address))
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
