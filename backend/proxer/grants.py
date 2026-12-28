"""Approvals: which module may use which secret, and where.

A run reads secrets with the rights of a job, not with those of the person who wrote the spec. So every
secret a module uses needs an approval, bound to three things:

* the **place** the module is selected in: a machine, the baseline (``_baseline``: every machine that
  gets it) or the own module list of a job (``_job.<id>``),
* the **secret** by name (``*``: any secret jobs may use, for a module that computes the name),
* the **version** of the module: the hash of all its files.

``Grants.saving`` wraps every save: what the save adds is approved when whoever saves could read the
secret themselves (or typed it in just now); what was approved before stays approved. When the files of a
module change, its approvals hold for the old version only: the person who saves it carries over those
they have the rights for, the others wait for somebody who has. A version from a hub (an admin chose the
source, the hash is checked) carries all of them over.

``Grants.checker`` is asked by a run before a secret is read or generated (engine/modules.py:
SecretAccess), whoever or whatever started it. Schedules and webhooks need no identity of their own: the
approval is the identity of the run. Withdrawing one takes effect with the next secret a run asks for,
and a later save does not bring it back; only an explicit approval does.

A job's own steps ``command`` and ``http`` (engine/freesteps.py) use secrets without a module: they stand here as
``step:<name>``, and their version is the hash of what the step does.

Stored in the vault file (``Vault.edit_grants``), encrypted and out of reach of the workspace's git
repository: a hand edit in ``vms/`` or ``modules/`` cannot approve itself. A vault without the list (from
before approvals, or restored from such a backup) gets one for everything the workspace holds, once.
"""
from __future__ import annotations

import hashlib
import logging
import shutil
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jinja2 import TemplateError, nodes

from .engine.modules import VAULT_REF, Module, ModuleMap, base_id, load_module, make_env, secret_refs

if TYPE_CHECKING:
    from .models import JobDef, ModuleSelection, PipelineStep
    from .store import Store

log = logging.getLogger(__name__)

ANY = "*"  # a computed secret name: every secret jobs may use
BUILTIN = "builtin"  # version of an approval from when modules were part of Proxer; see adopt_builtin()
# place -> module id -> secret name -> {"version", "by", "at", "revoked"}
Table = dict[str, dict[str, dict[str, dict[str, Any]]]]
# module id -> secret name -> how it is referred to ({"generate", "env"})
Needs = dict[str, dict[str, dict[str, Any]]]
May = Callable[[str, dict[str, Any]], bool]


# --- what a module reads ---------------------------------------------------------------------------
def _sources(mod: Module) -> list[str]:
    """Every template a run renders for this module. ``when`` is a bare expression, so it gets braces."""
    out: list[str] = []

    def walk(v: Any, bare: bool = False) -> None:
        if isinstance(v, str):
            out.append("{{ " + v + " }}" if bare else v)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, dict):
            for k, x in v.items():
                walk(x, bare=k == "when")

    walk(mod.steps)
    walk(mod.handlers)
    walk(mod.remove)
    folder = Path(mod.path) / "templates" if mod.path else None
    for p in sorted(folder.rglob("*")) if folder and folder.is_dir() else []:
        try:
            if p.is_file():
                out.append(p.read_text())
        except (OSError, UnicodeDecodeError):
            continue  # cannot be rendered either
    return out


def secret_calls(mod: Module) -> tuple[set[str], set[str], bool]:
    """What the module passes to ``secret()``: (names given as text, inputs that hold a name, whether any
    name is computed in another way). Read from the parsed templates, so spacing, quoting or another
    name for the function do not hide a call."""
    literal: set[str] = set()
    inputs: set[str] = set()
    computed = False
    env = make_env(None)
    for text in _sources(mod):
        if "secret" not in text:
            continue
        try:
            tree = env.parse(text)
        except TemplateError:
            continue  # a run cannot render it either
        uses = sum(1 for n in tree.find_all(nodes.Name) if n.name == "secret" and n.ctx == "load")
        for call in tree.find_all(nodes.Call):
            if not (isinstance(call.node, nodes.Name) and call.node.name == "secret"):
                continue
            arg = call.args[0] if call.args else next((k.value for k in call.kwargs if k.key == "name"), None)
            if isinstance(arg, nodes.Const) and isinstance(arg.value, str):
                literal.add(arg.value)
            elif isinstance(arg, nodes.Getattr) and isinstance(arg.node, nodes.Name) and arg.node.name == "inputs":
                inputs.add(arg.attr)
            elif isinstance(arg, nodes.Getitem) and isinstance(arg.node, nodes.Name) and arg.node.name == "inputs" \
                    and isinstance(arg.arg, nodes.Const):
                inputs.add(str(arg.arg.value))
            else:
                computed = True
            uses -= 1
        computed = computed or uses > 0  # the function itself is passed on, e.g. {% set s = secret %}
    return literal, inputs, computed


def names_in_inputs(mod: Module, given: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The secrets a selection names in its inputs: ``${secret:...}``, ``vault:<name>`` and plain inputs
    the module hands to ``secret()``."""
    out: dict[str, dict[str, Any]] = {}
    for ref in secret_refs(given):
        if ref["name"] not in out or not ref["generate"]:
            out[ref["name"]] = {"generate": ref["generate"], "env": ref["env"]}
    for key, spec in mod.inputs.items():
        v = given.get(key)
        if spec.type == "secret" and isinstance(v, str) and v.startswith(VAULT_REF):
            out[v[len(VAULT_REF):]] = {"generate": False, "env": None}
    for key in secret_calls(mod)[1]:
        v = given.get(key, mod.inputs[key].default if key in mod.inputs else None)
        if isinstance(v, str) and v and "${" not in v:
            out.setdefault(v, {"generate": False, "env": None})
    return out


def version_of(mod: Module) -> str:
    """What an approval is bound to: the content of every file of the module."""
    folder, h = Path(mod.path), hashlib.sha256()
    for p in sorted((p for p in folder.rglob("*") if p.is_file()), key=lambda p: p.relative_to(folder).as_posix()):
        h.update(f"{p.relative_to(folder).as_posix()}\0".encode())
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def freeze(mods: dict[str, Module], ids: set[str], folder: Path) -> ModuleMap:
    """``mods`` with the workspace modules in ``ids`` read from a copy below ``folder``: a run uses the
    files whose version was checked, also when somebody saves the module meanwhile."""
    out = ModuleMap(mods)
    for mid in {base_id(i) for i in ids}:
        mod = mods.get(mid)
        if mod is None:
            continue
        shutil.copytree(mod.path, folder / mid, symlinks=True)
        out[mid] = load_module(folder / mid, mod.source)
    return out


# --- the approvals -----------------------------------------------------------------------------------
class Grants:
    def __init__(self, store: Store):
        self.store = store

    # what the workspace holds
    def places(self) -> list[str]:
        from .engine.appsets import APP_SECRETS
        from .store import BASELINE_SECRETS, JOB_SECRETS

        return [m.name for m in self.store.list_machines()] + [BASELINE_SECRETS] + \
            [JOB_SECRETS + jd.id for jd in self.store.list_jobdefs()] + \
            [APP_SECRETS + a.id for a in self.store.list_apps()]

    def _selections(self, place: str) -> list[tuple[str, dict[str, Any]]]:
        from .engine.appsets import APP_SECRETS, AppSetError
        from .pipelines import substitute
        from .store import BASELINE_SECRETS, JOB_SECRETS

        sels: list[ModuleSelection]
        if place == BASELINE_SECRETS:
            sels = self.store.load_baseline().modules
        elif place.startswith(JOB_SECRETS):
            jd = next((j for j in self.store.list_jobdefs() if j.id == place[len(JOB_SECRETS):]), None)
            if jd is None:
                return []
            defaults = {k: p.default for k, p in jd.params.items()}
            return [(m.key, substitute(m.inputs, defaults)) for st in jd.stages for step in st.steps
                    for m in step.modules or []]
        elif place.startswith(APP_SECRETS):
            app = self.store.try_app(place[len(APP_SECRETS):])
            try:
                # what is switched off keeps its approvals until its `remove` steps have run
                sels = [*self.store.app_modules(app).modules,
                        *(p.module for p in self.store.app_leftovers(app))] if app else []
            except AppSetError:
                return []
        else:
            vm = next((m for m in self.store.list_machines() if m.name == place), None)
            sels = vm.modules if vm else []
        return [(m.key, m.inputs) for m in sels]

    def _steps(self, place: str) -> dict[str, list[PipelineStep]]:
        """The free steps (command, http) of a job: they use secrets themselves, without a module."""
        from .engine.freesteps import steps_named
        from .store import JOB_SECRETS

        if not place.startswith(JOB_SECRETS):
            return {}
        jd = next((j for j in self.store.list_jobdefs() if j.id == place[len(JOB_SECRETS):]), None)
        return steps_named(jd) if jd else {}

    def _version(self, place: str, key: str, mods: dict[str, Module]) -> str:
        """The version of what uses a secret there: a module, or a step of a job. Empty: it is gone."""
        from .engine.freesteps import STEP, version_of_step

        if key.startswith(STEP):
            steps = self._steps(place).get(key)
            return version_of_step(steps) if steps else ""
        return version_of(mods[key]) if key in mods else ""

    def needs(self, place: str, mods: dict[str, Module]) -> Needs:
        """Every secret the modules of a place use, by module."""
        from .store import input_secret_name

        out: Needs = {}
        for mid, given in self._selections(place):
            mod = mods.get(mid)
            if mod is None:
                continue
            mine = out.setdefault(mid, {})
            literal, _, computed = secret_calls(mod)
            mine.update({n: {"generate": True, "env": None} for n in literal})
            mine.update(names_in_inputs(mod, given))
            if computed:
                mine[ANY] = {"generate": False, "env": None}
            prefix = input_secret_name(place, mid, "")
            mine.update({e["name"]: {"generate": False, "env": None} for e in self.store.vault.list(prefix)
                         if e["name"][len(prefix):] in mod.inputs})
        for key, steps in self._steps(place).items():
            out[key] = {r["name"]: {"generate": r["generate"], "env": r["env"]}
                        for r in secret_refs([s.options for s in steps])}
        return {mid: names for mid, names in out.items() if names}

    def load(self) -> Table:
        table = self.store.vault.grants()
        return table if table is not None else self._first_list()

    def _first_list(self) -> Table:
        mods = self.store.modules()
        now = time.time()
        found: Table = {}
        for place in self.places():
            for mid, names in self.needs(place, mods).items():
                version = self._version(place, mid, mods)
                found.setdefault(place, {})[mid] = {
                    n: {"version": version, "by": "migration", "at": now} for n in names}
        with self.store.vault.edit_grants() as table:
            if table.pop("", None) is not None:  # still without a list (another process may have been faster)
                table.update(found)
        count = sum(len(n) for m in found.values() for n in m.values())
        if count:
            log.info("secrets: %d use(s) of a secret by a module in this workspace are approved from now on", count)
        return self.store.vault.grants() or {}

    def adopt_builtin(self, ids: set[str]) -> int:
        """Approvals for modules that were part of Proxer hold for the copies ``Store.migrate_hub`` made of them.
        ``ids``: the modules whose files are the ones Proxer brings along (the caller checked that). Approvals
        for another version, and withdrawn ones, stay as they are. Returns how many moved."""
        if not (self.store.vault.path.exists() or self.store.vault.key_file.exists()):
            return 0
        table = self.store.vault.grants()
        if table is None:  # no list yet: load() makes the first one from what the workspace holds
            return 0

        def old(t: Table) -> list[tuple[str, dict[str, Any]]]:
            return [(mid, e) for mods in t.values() for mid, names in mods.items() if mid in ids
                    for e in names.values() if e.get("version") == BUILTIN and not e.get("revoked")]

        if not old(table):
            return 0
        mods = self.store.modules()
        with self.store.vault.edit_grants() as table:
            moved = [e.update(version=version_of(mods[mid])) for mid, e in old(table) if mid in mods]
        return len(moved)

    @staticmethod
    def _state(entry: dict[str, Any] | None, version: str) -> str:
        """approved, missing (never approved), changed (the module is another version) or revoked."""
        if entry is None:
            return "missing"
        if entry.get("revoked"):
            return "revoked"
        return "approved" if entry.get("version") == version else "changed"

    @contextmanager
    def saving(self, may: May, actor: str, places: list[str] | None = None, *, provided: set[str] | None = None,
               trusted: bool = False) -> Iterator[None]:
        """Around the write of a spec or a module (see above). ``may(name, ref)``: could the author read this
        secret (or create it)? ``places`` None = all, for a module. ``provided``: secrets whose value came with
        this save. ``trusted``: the new files come from a hub. Nothing changes when the block raises."""
        self.load()
        mods = self.store.modules()
        before: dict[tuple[str, str], tuple[set[str], str]] = {}
        for place in places if places is not None else self.places():
            for mid, names in self.needs(place, mods).items():
                before[place, mid] = (set(names), self._version(place, mid, mods))
        yield
        mods = self.store.modules()
        exist = set(self.places())
        with self.store.vault.edit_grants() as table:
            for place in sorted({*(places if places is not None else exist), *(table.keys() - exist)}):
                old = table.pop(place, {})
                mine = {mid: self._renew(old.get(mid, {}), names, before.get((place, mid), (set(), "")),
                                         self._version(place, mid, mods), may, actor, provided or set(), trusted)
                        for mid, names in self.needs(place, mods).items()} if place in exist else {}
                # a withdrawn approval outlives the reference: removing and adding it again is no way around
                for mid, names in old.items() if place in exist else []:
                    for name, entry in names.items():
                        if entry.get("revoked"):
                            mine.setdefault(mid, {}).setdefault(name, entry)
                if mine := {mid: names for mid, names in mine.items() if names}:
                    table[place] = mine

    def _renew(self, old: dict[str, dict[str, Any]], names: dict[str, dict[str, Any]], before: tuple[set[str], str],
               version: str, may: May, actor: str, provided: set[str], trusted: bool) -> dict[str, dict[str, Any]]:
        """The approvals of one module in one place after a save (see ``saving``)."""
        known, was = before
        out: dict[str, dict[str, Any]] = {}
        for name, ref in names.items():
            entry = old.get(name)
            if entry and self._state(entry, version) in ("approved", "revoked"):
                out[name] = entry
                continue
            held = bool(was) and self._state(entry, was) == "approved"
            # a stored input whose value this person typed in themselves is theirs to pass on
            own = bool(entry) and entry.get("by") == actor and name.startswith("inputs/")
            if entry and held and (trusted or own):
                out[name] = {**entry, "version": version}
            elif (held or name not in known or name in provided) and (name in provided or may(name, ref)):
                out[name] = {"version": version, "by": actor, "at": time.time()}
            elif entry:
                out[name] = entry  # kept, so the list can say that the module changed
        return out

    def listing(self) -> list[dict[str, Any]]:
        """Every use of a secret by a module, with the state of its approval."""
        table, mods = self.load(), self.store.modules()
        out = []
        for place in self.places():
            for mid, names in sorted(self.needs(place, mods).items()):
                version = self._version(place, mid, mods)
                for name, ref in sorted(names.items()):
                    entry = table.get(place, {}).get(mid, {}).get(name)
                    out.append({"place": place, "module": mid, "secret": name, "generate": ref["generate"],
                                "env": ref["env"], "version": version, "state": self._state(entry, version),
                                "by": (entry or {}).get("by"), "at": (entry or {}).get("at")})
        return out

    def find(self, place: str, module: str, secret: str) -> dict[str, Any] | None:
        return next((r for r in self.listing() if (r["place"], r["module"], r["secret"]) == (place, module, secret)),
                    None)

    def approve(self, place: str, module: str, secret: str, actor: str, version: str) -> bool:
        """Approve one use for ``version`` of the module. False when the module is another version by now."""
        mods = self.store.modules()
        if not version or self._version(place, module, mods) != version:
            return False
        self.load()
        with self.store.vault.edit_grants() as table:
            table.setdefault(place, {}).setdefault(module, {})[secret] = {
                "version": version, "by": actor, "at": time.time()}
        self.store.vault.audit("approve", secret, actor, module=module, place=place)
        return True

    def revoke(self, place: str, module: str, secret: str, actor: str) -> None:
        self.load()
        with self.store.vault.edit_grants() as table:
            table.setdefault(place, {}).setdefault(module, {})[secret] = {
                "version": "", "by": actor, "at": time.time(), "revoked": True}
        self.store.vault.audit("revoke", secret, actor, module=module, place=place)

    # what a run asks
    def checker(self, places: dict[str, str], mods: dict[str, Module]) -> Callable[[str, str], str | None]:
        """``check(module, secret)`` for one run: None, or why the module may not use the secret.
        ``places``: the place each module was selected in."""
        versions: dict[str, str] = {}

        def check(module: str, secret: str) -> str | None:
            place = places.get(module, "")
            if module not in versions:
                versions[module] = version_of(mods[module])
            mine = self.load().get(place, {}).get(module, {})
            entry = mine.get(secret)
            state = self._state(entry, versions[module])
            if state in ("missing", "changed") and self._state(mine.get(ANY), versions[module]) == "approved":
                return None
            if state == "approved":
                return None
            why = {"missing": "this use was never approved", "revoked": "the approval was withdrawn",
                   "changed": "the module changed since the approval"}[state]
            return (f"module '{module}' may not use the secret '{secret}' for {describe(place)}: {why} "
                    "(Secrets > Approvals)")

        return check

    def step_checker(self, jd: JobDef, key: str) -> Callable[[str, str], str | None]:
        """The same for a free step of a job, as this run has it (the file may have changed meanwhile)."""
        from .engine.freesteps import STEP, steps_named, version_of_step
        from .store import JOB_SECRETS

        version = version_of_step(steps_named(jd).get(key, []))

        def check(_: str, secret: str) -> str | None:
            state = self._state(self.load().get(JOB_SECRETS + jd.id, {}).get(key, {}).get(secret), version)
            why = {"missing": "this use was never approved", "revoked": "the approval was withdrawn",
                   "changed": "the step changed since the approval"}.get(state)
            return why and (f"the step '{key.removeprefix(STEP)}' of the job {jd.id} may not use the secret "
                            f"'{secret}': {why} (Secrets > Approvals)")

        return check


def describe(place: str) -> str:
    from .engine.appsets import APP_SECRETS
    from .store import BASELINE_SECRETS, JOB_SECRETS

    if place == BASELINE_SECRETS:
        return "the baseline"
    if place.startswith(APP_SECRETS):
        return f"the app {place[len(APP_SECRETS):]}"
    return f"the job {place[len(JOB_SECRETS):]}" if place.startswith(JOB_SECRETS) else place
