"""Making modules of a machine's own list part of a new app, without installing anything again.

An app refuses a module its machine has in its own list already. When it is exactly the module the app would bring
(the same key), the app can take it over: the entry leaves the machine's list, what was entered there answers the
questions of the app, and stored secrets move along. That works where the set hands an input on as it is
(``{{ values.x }}`` or ``{{ secrets.x }}``). Everything else is compared: ``changes`` says which inputs get another
value, and those a person had set by hand need a yes of their own (``confirm``). Secret values are never shown.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, NamedTuple

from pydantic import BaseModel, Field

from ..models import App, ModuleSelection
from ..vault import MIN_PASSWORD, Vault
from .appsets import DB_MODULES, DB_PASSWORD, AppSet, Placed, is_on, secret_name
from .modules import SECRET_REF_RE, VAULT_REF, Module, base_id, check_inputs, resolve_inputs

HANDED_ON = re.compile(r"\{\{\s*(values|secrets)\.([a-z_][a-z0-9_]*)\s*\}\}")


class Change(BaseModel):
    """An input that has another value once the module belongs to the app."""
    name: str = Field(description="<module>/<input>: what `drop_values` names")
    module: str
    input: str
    label: str = ""
    old: Any = None  # both None for a secret
    new: Any = None
    secret: bool = False
    confirm: bool = Field(False, description="Set by hand, and the app does not keep it")


class Kept(BaseModel):
    """What becomes of a secret the app has. ``state``: kept, new (generated), earlier (of an app with this id)."""
    name: str
    module: str
    input: str
    state: str


class Move(NamedTuple):
    value: str
    entry: str  # where it is stored now; "" = it stands in the machine's file


class TakeOver(BaseModel):
    modules: list[dict[str, str]] = Field(default_factory=list)  # [{module, machine}]
    values: dict[str, Any] = Field(default_factory=dict)  # answers that come from the modules
    changes: list[Change] = Field(default_factory=list)
    secrets: list[Kept] = Field(default_factory=list)

    @property
    def confirm(self) -> list[str]:
        return [c.name for c in self.changes if c.confirm]


class Entry(NamedTuple):
    """A module of the machine's list the app would bring, and what the set gives each of its inputs."""
    machine: str
    old: ModuleSelection
    given: dict[str, Any]


class Answers:
    """What the entries say about the app before its modules are worked out."""

    def __init__(self, entries: list[Entry], aset: AppSet, app: App, mods: dict[str, Module], vault: Vault,
                 input_name: Callable[[str, str, str], str], refused: Callable[[str], str]):
        self.entries, self.aset, self.app, self.mods, self.vault = entries, aset, app, mods, vault
        self.input_name = input_name  # store.input_secret_name
        self.refused = refused  # why whoever saves the app may not read this secret; "" = they may
        self.values: dict[str, Any] = _switches(entries, aset, app)
        self.moves: dict[str, Move] = {}  # key of the app's secret -> its value
        self.secrets: list[Kept] = []
        self.errors: list[str] = []
        self._settled: set[tuple[str, str]] = set()  # (module, input) whose value stays as it is
        self._typed: set[tuple[str, str]] = set()  # ... that got an answer of its own
        for e in entries:
            for key, template in e.given.items():
                m = HANDED_ON.fullmatch(template.strip()) if isinstance(template, str) else None
                if m is None:
                    continue
                if m[1] == "secrets" or aset.ask[m[2]].type == "secret":
                    self._secret(e, key, m[2], asked=m[1] == "values")
                else:
                    self._value(e, key, m[2])

    def _value(self, e: Entry, key: str, question: str) -> None:
        if question in self.app.values:
            self._typed.add((e.old.key, key))
            return
        old = _effective(self.mods.get(e.old.key), e.old.inputs).get(key)
        if question in self.values or old in (None, "", []):
            return
        questions = self.aset.questions
        if check_inputs(questions, {question: old}):
            return  # it stays a difference that needs a yes
        if old != resolve_inputs(questions, {}, {}).get(question):
            self.values[question] = old

    def _secret(self, e: Entry, key: str, name: str, asked: bool) -> None:
        here = (e.old.key, key)
        if asked and self.app.values.get(name) not in (None, ""):
            self._typed.add(here)
            return
        given = e.old.inputs.get(key)
        stored = self.input_name(e.machine, e.old.key, key)
        entry, value = "", None
        if isinstance(given, str) and given.startswith(VAULT_REF):
            entry = given[len(VAULT_REF):]
        elif isinstance(given, str) and (ref := SECRET_REF_RE.fullmatch(given)):
            if ref[2]:
                return  # one field of an entry: the app has no place for that
            entry = ref[1]
        elif self.vault.exists(stored):
            entry = stored
        elif isinstance(given, str) and given:
            value = given
        target = secret_name(self.app.id, name)
        if entry and self.vault.exists(entry) and (why := self.refused(entry)):
            self.errors.append(f"{e.old.key}, {key}: {why}")
            return
        if entry and asked and entry != stored:
            if self.values.setdefault(name, f"{VAULT_REF}{entry}") == f"{VAULT_REF}{entry}":
                self._settled.add(here)
            return
        if entry:
            value = self.vault.get(entry)
        if value is None:
            if not asked and not any(k.name == target for k in self.secrets):
                self.secrets.append(Kept(name=target, module=e.old.key, input=key,
                                         state="earlier" if self.vault.exists(target) else "new"))
            return
        if name in self.moves:
            if self.moves[name].value == value:
                self._settled.add(here)
            return
        if len(value) < MIN_PASSWORD:
            self.errors.append(f"{e.old.key}: its {key} is shorter than {MIN_PASSWORD} characters, so the secret store "
                               "does not take it")
            return
        if self.vault.exists(target) and self.vault.get(target) != value:
            self.errors.append(f"the secret store still has {target} of an earlier app '{self.app.id}', and it is not "
                               f"the {key} {e.old.key} uses now. Delete that entry when nothing needs it any more")
            return
        self.moves[name] = Move(value, entry)
        self.secrets = [k for k in self.secrets if k.name != target]
        self.secrets.append(Kept(name=target, module=e.old.key, input=key, state="kept"))
        self._settled.add(here)

    def compare(self, own: list[Placed]) -> TakeOver:
        """What the modules get from the app (``own``), next to what they have now."""
        new = {(p.machine, p.module.key): p.module.inputs for p in own}
        out = TakeOver(values=self.values, secrets=self.secrets)
        for e in self.entries:
            key = e.old.key
            if (e.machine, key) not in new:
                continue
            out.modules.append({"module": key, "machine": e.machine})
            mod = self.mods.get(key)
            before, after = _effective(mod, e.old.inputs), _effective(mod, new[e.machine, key])
            default = _effective(mod, {})
            for name in dict.fromkeys([*before, *after]):
                spec = mod.inputs.get(name) if mod else None
                if (key, name) in self._settled:
                    continue
                row = Change(name=f"{key}/{name}", module=key, input=name, label=(spec.label if spec else "") or name)
                chosen = (key, name) in self._typed
                if spec and spec.type == "secret":
                    if e.old.inputs.get(name) or self.vault.exists(self.input_name(e.machine, key, name)):
                        out.changes.append(row.model_copy(update={"secret": True, "confirm": not chosen}))
                elif before.get(name) != after.get(name):
                    by_hand = name in e.old.inputs and before.get(name) != default.get(name)
                    out.changes.append(row.model_copy(update={
                        "old": before.get(name), "new": after.get(name), "confirm": by_hand and not chosen}))
        return out


def _switches(found: list[Entry], aset: AppSet, app: App) -> dict[str, Any]:
    """A yes for each question that is just whether the app has a module: the machine has it."""
    have = {base_id(e.old.key) for e in found}
    return {k: True for m in aset.modules if m.id in have and isinstance(m.when, str)
            and (k := m.when.strip().removeprefix("values.")) in aset.ask and m.when.strip() != k
            and aset.ask[k].type == "bool" and k not in app.values}


def entries(aset: AppSet, app: App, lists: dict[str, list[ModuleSelection]]) -> list[Entry]:
    """Which modules of these machines' own lists the app would bring. ``lists``: {machine: its modules}. One the
    answers switch off stays the machine's; one nobody has answered about is brought (``_switches``)."""
    found = _entries(aset, app, lists)
    app = app.model_copy(update={"values": _switches(found, aset, app) | app.values})
    off = {m.id for m in aset.modules if not m.shared and not is_on(aset, app, m)}
    return [e for e in found if base_id(e.old.key) not in off]


def _entries(aset: AppSet, app: App, lists: dict[str, list[ModuleSelection]]) -> list[Entry]:
    wanted: list[tuple[str, str, dict[str, Any]]] = [
        (app.machine, m.id if m.once else f"{m.id}@{app.id}", m.inputs) for m in aset.modules if not m.shared]
    wanted.append((app.machine, f"nfs@{app.id}", {}))
    if (db := app.needs.database) and db.use != "bundled":
        wanted += [(db.machine or app.machine, f"{mid}@{app.id}", {"password": f"{{{{ secrets.{DB_PASSWORD} }}}}"})
                   for mid in dict.fromkeys(DB_MODULES.values())]
    return [Entry(machine, sel, given) for machine, key, given in wanted
            for sel in lists.get(machine, []) if sel.key == key]


def _effective(mod: Module | None, given: dict[str, Any]) -> dict[str, Any]:
    """The inputs as the module gets them, with its defaults."""
    if mod is None or mod.errors:
        return dict(given)
    try:
        return resolve_inputs(mod, given, {})
    except (TypeError, ValueError):
        return {k: s.default for k, s in mod.inputs.items()} | given
