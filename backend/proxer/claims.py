"""What a run claims while it is going, and which runs may go at the same time (jobs.JobRunner).

Two runs go together only when it is certain that they do not meet:

* Runs that only read go together, whatever they look at.
* Runs that change machines go together when they name different machines. A run that changes a machine never goes with
  one that reads it.
* Everything else goes alone: what is not in the tables below, a run that names no machines, one that may destroy or
  replace something, and one on a machine others rely on (a physical host, the machine behind a connection).

A machine is not only itself: the other machine of an app, and a machine that is named in the module inputs, count as
read. In doubt a run goes alone. A new action does so until somebody puts it into a table.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from . import yamlcache
from .models import Host, Integration, JobDef, Machine
from .store import Store

log = logging.getLogger(__name__)

# Reads the machines it names; without names, or when it is not about machines, all of them.
READS = {"plan", "check", "drift", "updates", "service-check", "space-check", "dns-check", "proxy-check", "nas-check",
         "pbs-check", "wait"}
OF_MACHINES = {"check", "updates", "service-check", "space-check"}  # the readers whose target is a machine
# Changes the machines it names and nothing else.
WRITES = {"apply", "deploy", "configure", "power", "upgrade", "command", "vm-backup", "service-user"}


@dataclass(frozen=True)
class Claim:
    alone: bool = False
    writes: frozenset[str] = frozenset()
    reads: frozenset[str] | None = frozenset()  # None: every machine
    holds: frozenset[str] = frozenset()  # things only one run at a time may have
    shares: frozenset[str] = frozenset()  # used together with others, but not while a run holds them

    def __or__(self, other: Claim) -> Claim:
        return Claim(self.alone or other.alone, self.writes | other.writes,
                     None if self.reads is None or other.reads is None else self.reads | other.reads,
                     self.holds | other.holds, self.shares | other.shares)

    def covers(self, other: Claim) -> bool:
        """Whether a run that has this claim may do what the other one is for."""
        if self.alone:
            return True
        reads = self.reads is None or other.reads is not None and other.reads <= self.reads | self.writes
        return not other.alone and other.writes <= self.writes and reads and other.holds <= self.holds \
            and other.shares <= self.shares | self.holds


ALONE = Claim(alone=True)
WORDS = {"change": "a backup and a run that changes something do not go together",
         "drift": "one drift check goes at a time"}


def conflict(a: Claim, b: Claim) -> str | None:
    """Why these two may not go at the same time, or None when they may. Names only machines both runs name."""
    if a.alone or b.alone:
        return "one of the two goes alone"
    if both := a.writes & b.writes:
        return f"both work on {', '.join(sorted(both))}"
    for x, y in ((a, b), (b, a)):
        if x.writes and y.reads is None:
            return "one changes machines, the other looks at all of them"
        if y.reads is not None and x.writes & y.reads:
            return "one changes a machine the other looks at or relies on"
    if held := (a.holds & (b.holds | b.shares)) | (b.holds & a.shares):
        return next((WORDS[h] for h in sorted(held) if h in WORDS), "one update check goes at a time on a machine")
    return None


def of_run(store: Store, action: str, target: str | None, options: dict[str, Any], jobdef: JobDef | None = None,
           params: dict[str, Any] | None = None) -> Claim:
    """The claim of a run as the workspace is now. Whatever cannot be worked out goes alone."""
    try:
        machines = store.list_machines()
        if action == "pipeline":
            return of_job(store, jobdef, params or {}, machines) if jobdef else ALONE
        names = [target] if target else options.get("machines")
        return _one(store, action, names, options, machines, "")
    except Exception as e:  # noqa: BLE001 - a hand-edited file can raise anything
        log.warning("what the run %s %s works on is not clear (%s): it goes alone", action, target or "-",
                    type(e).__name__)
        return ALONE


def of_job(store: Store, jd: JobDef, params: dict[str, Any], machines: list[Machine]) -> Claim:
    from .pipelines import SCOPED, _structure

    out = Claim()
    for stage, done in zip(jd.stages, _structure(jd, machines), strict=True):
        for step, info in zip(stage.steps, done["steps"], strict=True):
            names = [*info["hosts"], *info["skipped_hosts"]] if step.action in SCOPED else None
            if step.action in ("apply", "deploy") and step.hosts.all and not step.hosts.exclude:
                return ALONE  # the whole spec as it is when the step begins, with machines nobody knows yet
            if names == []:
                continue  # it matches no machine and does nothing
            text = json.dumps([step.options, [_inputs(store, m.key, m.inputs) for m in step.modules or []], params],
                              default=str)
            out |= _one(store, step.action, names, step.options, machines, text)
    return out


def _one(store: Store, action: str, names: Iterable[str] | None, options: dict[str, Any], machines: list[Machine],
         text: str) -> Claim:
    known = {m.name: m for m in machines}
    if action in READS:
        mine = frozenset(names) if names is not None and action in OF_MACHINES and not store.broken_apps() else None
        # apt keeps one list of packages per machine, and only one process may load it
        holds = {f"updates:{n}" for n in (known if mine is None else mine)} if action == "updates" else \
            {"drift"} if action == "drift" else set()
        # a check may ask another machine too, and must not find it in the middle of a change
        return Claim(reads=mine and mine | _near(store, mine, known, text), holds=frozenset(holds))
    if action not in WRITES or names is None or options.get("allow_destroy") or options.get("allow_replace"):
        return ALONE
    if store.broken_integrations() or store.broken_apps():
        return ALONE  # what is written there about these machines is not known
    mine = frozenset(names)
    if not mine <= known.keys() or any(isinstance(known[n], Host) for n in mine) or mine & _relied_on(store, machines):
        return ALONE
    # where a backup goes may be on a machine that another run restarts: it goes with what reads only
    kind = {"holds": frozenset({"change"})} if action == "vm-backup" else {"shares": frozenset({"change"})}
    return Claim(writes=mine, reads=_near(store, mine, known, text), **kind)


def outside(claim: Claim | None, store: Store, name: str, selections: list[tuple[str, dict]]) -> str | None:
    """Why a run with this claim may not set up these modules on the machine now: their inputs were changed after it
    started, and they name a machine it was not compared with. Asked right before, with the inputs that are used."""
    if claim is None or claim.alone or claim.reads is None:
        return None
    text = json.dumps([_inputs(store, key, inputs) for key, inputs in selections], default=str)
    more = _near(store, frozenset({name}), {m.name: m for m in store.list_machines()}, text)
    if more <= claim.reads | claim.writes:
        return None
    return "its modules, their inputs or its apps were changed while this run was going; start it again"


def _inputs(store: Store, key: str, given: dict[str, Any]) -> dict[str, Any]:
    """The inputs of a module as it gets them: what is not given has the module's default."""
    file = store.modules_dir / key.split("@")[0] / "module.yaml"
    specs = (yamlcache.load(file.read_text()) or {}).get("inputs") or {} if file.exists() else {}
    return {**{k: s.get("default") for k, s in specs.items() if s.get("type") != "secret"}, **given}


def _addresses(store: Store, m: Machine) -> set[str]:
    out = {m.name.lower(), *(d.lower() for d in getattr(m, "dns_names", None) or [])}
    if isinstance(m, Host):
        return out | {m.address.lower()}
    out |= {n.address.split("/")[0] for n in m.networks if n.address}
    return out | ({a} if (a := store.vm_address(m)) else set())


def _relied_on(store: Store, machines: list[Machine]) -> set[str]:
    """The machines behind the connections: name servers, the proxy, the NAS, the backup server. What is only
    watched (``web``) or read (``deployz``) carries nothing."""
    addresses = {m.name: _addresses(store, m) for m in machines}
    return {n for i in store.list_integrations() if i.type not in ("web", "deployz")
            for n in _behind(i, addresses)}


def _behind(i: Integration, addresses: dict[str, set[str]]) -> set[str]:
    host = (urlsplit(i.endpoint).hostname or "").lower()
    out = {n for n, known in addresses.items() if known & {host, host.split(".")[0]}}
    return out | ({str(name)} if (name := i.config.get("machine")) else set())


def behind(store: Store, i: Integration, machines: list[Machine]) -> set[str]:
    """The machines of the workspace a connection leads to: usually one, none for a service outside of it."""
    return _behind(i, {m.name: _addresses(store, m) for m in machines})


def _near(store: Store, names: frozenset[str], known: dict[str, Machine], text: str) -> frozenset[str]:
    """The machines these ones may talk to while they are worked on."""
    out: set[str] = set()
    for app in store.list_apps():
        if names & set(app.machines):
            out |= set(app.machines)
    baseline = store.load_baseline()
    text += json.dumps([_inputs(store, key, inputs) for n in names if n in known
                        for key, inputs, _ in store.selections(known[n], baseline)], default=str)
    text = text.lower()
    for m in known.values():
        if m.name not in names and any(re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9])", text)
                                       for a in _addresses(store, m)):
            out.add(m.name)
    return frozenset(out - names)
