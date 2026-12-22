"""Routes of the apps (/api/apps) and of the app sets of the workspace (/api/app-sets). Registered by main.py.
An app is an app set on a machine (engine/appsets.py): saving one changes the workspace only, the runs
``app-install`` and ``app-remove`` work on the machine."""
from __future__ import annotations

import tempfile
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .access import Machines, need
from .engine.appsets import (
    APP_SECRETS,
    FILE_NAME_RE,
    MAX_FILE,
    MAX_FILES,
    SET_FILE,
    AppSet,
    AppSetError,
    LoadedSet,
    check_answers,
    compose_services,
    derive,
    load_set,
    secret_name,
    set_files,
)
from .engine.modules import (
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
)
from .engine.service import Engine
from .hub import Hub
from .models import App, Host, Machine, ModuleSelection
from .store import Change, Store


class AppIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app: App
    install_modules: bool = Field(True, description="Install modules the set needs and the workspace does not have "
                                                    "from the hub. Without it they are an error.")


class SetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    yaml: str = Field("", description="set.yaml as text")
    spec: dict[str, Any] | None = Field(None, description="Instead of yaml: its content")
    files: dict[str, str] = Field(default_factory=dict, description="The other files, {name: text}")


class Plan(BaseModel):
    """What saving an app means. ``errors`` keep it from being saved."""
    app: App
    found: LoadedSet
    own: list[ModuleSelection] = Field(default_factory=list)
    add: list[ModuleSelection] = Field(default_factory=list)  # shared modules the machine does not have yet
    shared: list[str] = Field(default_factory=list)
    install: list[str] = Field(default_factory=list)  # modules that come from the hub first
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def register(app: FastAPI, *, store: Store, engine: Engine, hub: Hub, runs: Callable[[], list[Any]],
             commit: Callable[[Request, str], AbstractContextManager[Change]], actor: Callable[[Request], str],
             author: Callable[[Request], str | None], machines: Callable[[Request], Machines],
             approvals: Callable[..., AbstractContextManager[None]],
             check_rights: Callable[..., None],
             secret_names: Callable[[list[ModuleSelection]], dict[str, dict]]) -> None:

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
            raise HTTPException(404, f"no app set '{set_id}'{f' {version}' if version else ''} in the workspace")
        return found

    def stored_keys(app_id: str) -> set[str]:
        prefix = secret_name(app_id, "")
        return {e["name"][len(prefix):] for e in store.vault.list(prefix)}

    def prepare(spec: App, old: App | None) -> Plan:
        found = store.get_set(spec.set, spec.version)
        if found is None:
            what = f"{spec.set} {spec.version}".rstrip()
            raise HTTPException(422, f"set: there is no app set {what} in the workspace")
        spec = spec.model_copy(update={"version": found.version})
        out = Plan(app=spec, found=found)
        if found.spec is None or found.errors:
            out.errors = [f"the set {spec.set} {found.version}: {e}" for e in found.errors]
            return out
        if old and old.machine != spec.machine:
            out.errors.append(f"machine: the app is on {old.machine}. Remove it there and make a new one; Proxer does "
                              "not move its data")
            return out
        vm = store.try_machine(spec.machine)
        if vm is None:
            out.errors.append(f"machine: there is no machine '{spec.machine}'")
            return out
        if not hub.compatible(found.spec.min_proxer):
            out.errors.append(f"the set needs Proxer {found.spec.min_proxer} or newer")
        out.errors += check_answers(found.spec, spec, stored_keys(spec.id))
        if out.errors:
            return out
        have = [(k, i, o) for k, i, o in store.selections(vm) if o != f"app:{spec.id}"]
        typed = {k for k, v in spec.values.items() if v not in (None, "")}
        try:
            out.own, shared = derive(found.spec, Path(found.path), spec, stored_keys(spec.id) | typed)
        except AppSetError as e:
            out.errors.append(str(e))
            return out
        there = {base_id(k) for k, _, _ in have}
        out.shared = [m.id for m in shared]
        out.add = [m for m in shared if m.id not in there]
        for m in out.own:
            for key, _, origin in have:
                if key == m.key and origin != "baseline":
                    whose = f" (app {origin[4:]})" if origin.startswith("app:") else " in its module list"
                    out.errors.append(f"{spec.machine} has '{key}' already{whose}")
        mods = store.modules()
        lacking = [m.id for m in [*out.add, *out.own] if m.id not in mods]
        offered = {m["id"]: m for m in hub.catalog()["modules"]} if lacking else {}
        for mid in lacking:
            if mid in offered and offered[mid]["compatible"]:
                out.install.append(mid)
            else:
                out.errors.append(f"the module '{mid}' is neither in the workspace nor in the hub")
        for m in [*out.add, *out.own]:
            mod = mods.get(m.key)
            if mod is None:
                continue
            if mod.errors:
                hint = " (a newer version from the hub may have it)" if m.instance and not mods[m.id].instances else ""
                out.errors.append(f"module '{m.key}': {'; '.join(mod.errors)}{hint}")
                continue
            out.errors += check_inputs(mod, m.inputs)
        every = [*((k, i) for k, i, _ in have), *((m.key, m.inputs) for m in [*out.add, *out.own])]
        out.errors += same_copies(every, mods)
        out.warnings += [w for w in order_modules([k for k, _ in every if k in mods], mods)[1]
                         if not any(f"'{i}'" in w for i in out.install)]
        if old and old.version != spec.version:
            try:
                gone = [m.key for m in store.app_modules(old)[0] if m.key not in {x.key for x in out.own}]
            except AppSetError:
                gone = []
            if gone:
                out.warnings.append(f"version {spec.version} no longer has {', '.join(gone)}: what it set up stays on "
                                    f"{spec.machine}")
        return out

    def names_of(spec: App) -> set[str]:
        """The app's own secrets: whoever may save the app may have it use them."""
        found = store.get_set(spec.set, spec.version)
        keys = [*found.spec.secrets, *found.spec.ask] if found and found.spec else []
        return {secret_name(spec.id, k) for k in keys}

    def foreign(sels: list[ModuleSelection], spec: App) -> dict[str, dict]:
        return {k: v for k, v in secret_names(sels).items() if k not in names_of(spec)}

    def modules_of(spec: App | None) -> list[ModuleSelection]:
        try:
            return store.app_modules(spec)[0] if spec else []
        except AppSetError:
            return []

    def shown(p: Plan) -> dict[str, Any]:
        """The preview: what the app sets up, before anything is saved."""
        mods, vm = store.modules(), store.try_machine(p.app.machine)
        rows = []
        for m, state in [*((m, "add") for m in p.add), *((m, "app") for m in p.own)]:
            mod = mods.get(m.key)
            row: dict[str, Any] = {"module": m.key, "name": mod.name if mod else m.id, "state": state,
                                   "from_hub": m.id in p.install, "inputs": m.inputs, "steps": []}
            if mod and not mod.errors and vm:
                try:
                    ctx = vm_context(vm, None, {}, [m.key])
                    row["steps"] = plan_lines(mod, resolve_inputs(mod, m.inputs, {}), ctx) + \
                        check_lines(mod, m.inputs, ctx)
                except (ValueError, TypeError) as e:
                    row["steps"] = [f"! {e}"]
            rows.append(row)
        rows += [{"module": i, "name": mods[i].name if i in mods else i, "state": "present", "from_hub": False,
                  "inputs": {}, "steps": []} for i in p.shared if i not in {m.id for m in p.add}]
        refs: dict[str, dict] = {r["name"]: r for m in p.own for r in secret_refs(m.inputs)}
        data = p.app.model_dump(mode="json", exclude_defaults=True)
        questions = p.found.spec.ask if p.found.spec else {}
        for key in list(data.get("values") or {}):
            v = data["values"][key]
            if key in questions and questions[key].type == "secret" and not str(v).startswith((VAULT_REF, SECRET_REF)):
                data["values"].pop(key)  # typed in: it goes to the secret store
        return {"app": data, "set": {"id": p.app.set, "version": p.found.version,
                                     "name": p.found.spec.name if p.found.spec else p.app.set},
                "ok": not p.errors, "errors": p.errors, "warnings": p.warnings, "modules": rows,
                "install_from_hub": p.install, "services": compose_services(p.own),
                "secrets": [{"name": n, "generate": r["generate"], "exists": store.vault.exists(n)
                             if n.startswith(f"inputs/{APP_SECRETS}{p.app.id}/") else None}
                            for n, r in sorted(refs.items())],
                "file": yaml.safe_dump(data, sort_keys=False, allow_unicode=True)}

    def describe(spec: App) -> dict[str, Any]:
        found = store.get_set(spec.set, spec.version)
        problem, own, shared = "", [], []
        if store.try_machine(spec.machine) is None:
            problem = f"the machine '{spec.machine}' is not in the spec"
        try:
            mine, others = store.app_modules(spec)
            own, shared = [m.key for m in mine], [m.id for m in others]
        except AppSetError as e:
            problem = problem or str(e)
        mark = f"app '{spec.id}': "
        problem = problem or "; ".join(p.removeprefix(mark) for p in store.app_problems(spec.machine)
                                       if p.startswith(mark))
        checks = [c for c in engine.service_state.view(spec.machine, False)["checks"]
                  if not c["source"] and c["module"] in own]
        states = {c["status"] for c in checks}
        last = max((j for j in runs() if j.action in ("app-install", "app-remove") and j.target == spec.id),
                   key=lambda j: j.created, default=None)
        newest = store.get_set(spec.set)
        update = newest.version if newest and newest.spec and not newest.errors and found and \
            version_tuple(newest.version) > version_tuple(found.version) else None
        return {"app": spec.model_dump(mode="json"), "name": spec.name or (found.spec.name if found and found.spec
                                                                         else spec.id),
                "problem": problem, "modules": own, "shared": shared, "update": update,
                "secrets_set": sorted(stored_keys(spec.id)),
                "status": "failed" if "failed" in states else "unknown" if "unknown" in states else
                "ok" if states else "none", "checks": checks,
                "last_run": {"id": last.id, "action": last.action, "status": last.status, "created": last.created}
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
    def preview_app(spec: App, request: Request) -> dict:
        """What saving and installing this app means, without changing anything: its modules with inputs and steps
        (``state``: app = its own, add = goes into the machine's module list, present = is there already),
        modules that come from the hub first, the containers its compose file starts with their ``risks``, the secrets,
        and ``errors`` that keep it from being saved."""
        need(machines(request), [spec.machine], "read")
        old = store.try_app(spec.id)
        if old:
            the_app(spec.id, request)
        return shown(prepare(spec, old))

    def save(body: AppIn, old: App | None, request: Request) -> dict:
        need(machines(request), [body.app.machine], "run")
        with store.lock:
            p = prepare(body.app, old)
            if p.errors:
                raise HTTPException(422, "; ".join(p.errors))
            if p.install:
                if not body.install_modules:
                    raise HTTPException(409, "the set needs modules that are not in the workspace: "
                                             + ", ".join(p.install))
                if machines(request) is not None:
                    raise HTTPException(403, f"the set needs {', '.join(p.install)} from the hub: only somebody with "
                                             "access to every machine installs modules")
            check_rights(request, foreign(p.own + p.add, p.app), foreign(modules_of(old), old) if old else None)
            from_hub = p.install
            for mid in from_hub:
                if mid not in store.modules():  # another one may have brought it along
                    with approvals(request, trusted=True):
                        hub.install(mid, author=author(request))
            if from_hub:  # the inputs are checked against what came
                p = prepare(body.app, old)
                if p.errors:
                    raise HTTPException(422, "; ".join(p.errors))
            vm: Machine | None = store.get_machine(p.app.machine)
            assert vm is not None  # prepare checked it
            place = APP_SECRETS + p.app.id
            with commit(request, f"proxer: {'update' if old else 'add'} app {p.app.id}"), \
                    approvals(request, place, provided=names_of(p.app)), \
                    approvals(request, vm.name, p.add):
                if p.add:
                    vm.modules = [*vm.modules, *p.add]
                    (store.save_host if isinstance(vm, Host) else store.save_vm)(vm, actor(request))
                store.save_app(p.app, actor(request))
        return {**describe(store.get_app(p.app.id)), "warnings": p.warnings,  # type: ignore[arg-type]
                "installed": from_hub, "added": [m.id for m in p.add]}

    @app.post("/api/apps", status_code=201)
    def create_app(body: AppIn, request: Request) -> dict:
        """Save a new app (apps/<id>.yaml). Missing modules are installed from the hub, shared ones are added to
        the machine's list. Nothing happens on the machine before the run ``app-install``."""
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

    # --- app sets ----------------------------------------------------------------------------------
    def set_out(s: LoadedSet, full: bool = False) -> dict[str, Any]:
        used = sorted(a.id for a in store.list_apps() if (a.set, a.version) == (s.id, s.version))
        out: dict[str, Any] = {"id": s.id, "version": s.version, "errors": s.errors, "used_by": used,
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
        """Whether a set is written correctly. Saves nothing."""
        found, _ = checked(body)
        return {"ok": not found.errors, "id": found.id, "version": found.version, "errors": found.errors,
                "set": found.spec.model_dump(mode="json") if found.spec else None}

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
            raise HTTPException(409, f"the set {set_id} {found.version} exists already; pick a higher version")
        with store.lock:
            users = [a for a in store.list_apps() if (a.set, a.version) == (set_id, found.version)]
            assert found.spec is not None  # it has no errors
            own = {secret_name(a.id, k) for a in users for k in [*found.spec.secrets, *found.spec.ask]}
            with commit(request, f"proxer: {'update' if exists else 'add'} app set {set_id} {found.version}"), \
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
        with commit(request, f"proxer: remove app set {set_id} {version}"):
            store.delete_set(set_id, version)
        return {"ok": True}
