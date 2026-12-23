"""Routes of the physical hosts (/api/hosts): the inventory, the bootstrap package, the connection check.
Registered by main.py. Software, updates and drift of a host run through the same jobs as a VM's."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import PurePath
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from . import auditlog
from .engine import EngineError
from .engine import analyze as engine_analyze
from .engine import hosts as engine_hosts
from .engine.modules import dump_module
from .engine.service import Engine
from .models import Host, ModuleSelection
from .store import Change, Store
from .vault import DEFAULT_ENV, Principal, Vault, VaultError, access_level, allows

log = logging.getLogger(__name__)


class ForgetKeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool = False


class ImportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    modules: list[str] = Field(default_factory=list, max_length=50)
    stacks: list[str] = Field(default_factory=list, max_length=50)
    confirm: StrictBool = False


def register(app: FastAPI, *, store: Store, engine: Engine, vault: Vault, principal: Callable[[Request], Principal],
             proxer_key: Callable[[], str | None],
             commit: Callable[[Request, str], AbstractContextManager[Change]], actor: Callable[[Request], str],
             approvals: Callable[..., AbstractContextManager[None]],
             describe: Callable[[Host], dict[str, Any]], preview: Callable[[Host], dict[str, str]],
             validate: Callable[[Request, Host, Host | None], None],
             sees: Callable[[Request], Callable[[str], bool]],
             forget: Callable[[str], None]) -> Callable[..., dict]:
    """``describe``: secrets, effective modules, warnings and drift of a machine (shared with the VMs);
    Returns the handler that saves a host.
    ``approvals``: around a save, approves the uses of secrets it adds (grants.py); ``validate``: modules,
    inputs and the author's rights on referenced secrets; ``sees``: which machines a request may see;
    ``forget``: takes a deleted host out of the machine groups."""

    def _known_hosts(name: str):
        return store.state_dir / "ssh" / "known_hosts" / f"{name}-0"

    def _out(host: Host, states: dict | None = None) -> dict:
        st = (states if states is not None else store.load_host_states()).get(host.name) or {}
        current = st.get("endpoint") == host.endpoint  # checked with this address, port and user
        connected = bool(st.get("connected")) and current
        conn = {"connected": connected, "checked": st.get("checked") if current else None,
                "ok": st.get("ok") if current else None, "error": st.get("error") if current else None,
                "last_ok": st.get("last_ok") if current else None, "facts": st.get("facts") if current else None,
                "note": st.get("note") if current else None,
                "fingerprints": engine_hosts.fingerprints(_known_hosts(host.name))}
        return {"host": host.model_dump(mode="json"), "connection": conn, **describe(host)}

    def _get(name: str) -> Host:
        try:
            host = store.get_host(name)
        except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
            raise HTTPException(422, f"hosts/{name}.yaml does not load: {str(e).splitlines()[0][:300]}") from None
        if host is None:
            raise HTTPException(404, "host not found")
        return host

    def _check(request: Request, host: Host, old: Host | None) -> None:
        if store.name_taken(host.name) == "vm":
            raise HTTPException(422, f"name: there is a VM named {host.name}; every machine needs its own name")
        for other in store.list_hosts():
            if other.name != host.name and (other.address, other.ssh_port) == (host.address, host.ssh_port):
                raise HTTPException(422, f"address: {host.address} port {host.ssh_port} is already the host "
                                         f"{other.name}")
        for vm in store.list_vms():
            if any(n.address and n.address.split("/")[0] == host.address for n in vm.networks):
                raise HTTPException(422, f"address: {host.address} belongs to the VM {vm.name}")
        validate(request, host, old)

    @app.get("/api/hosts")
    def list_hosts(request: Request) -> dict:
        """Every physical host with its ``connection`` (result of the last check), effective modules and
        drift; ``support``: distributions and architectures the bootstrap and the modules are made for;
        ``broken``: files that do not load."""
        states, shown = store.load_host_states(), sees(request)
        return {"hosts": [_out(h, states) for h in store.list_hosts() if shown(h.name)],
                "broken": {k: v for k, v in store.broken_hosts().items() if shown(PurePath(k).stem)},
                "support": engine_hosts.support()}

    @app.get("/api/hosts/{name}")
    def get_host(name: str) -> dict:
        return _out(_get(name))

    @app.post("/api/hosts", status_code=201)
    def create_host(host: Host, request: Request) -> dict:
        """Add a host to the inventory (hosts/<name>.yaml). Nothing happens on the machine: the next steps
        are its bootstrap package and the connection check."""
        auditlog.note(host.name)
        if taken := store.name_taken(host.name):
            raise HTTPException(409, f"a {'VM' if taken == 'vm' else 'host'} named {host.name} already exists")
        return _save(host, request, None)

    @app.put("/api/hosts/{name}")
    def put_host(name: str, host: Host, request: Request) -> dict:
        """Create or replace a host. Another address, port or user needs a new connection check."""
        if host.name != name:
            raise HTTPException(400, "name in path and body differ (renaming is not supported yet)")
        return _save(host, request, store.try_host(name))

    def _save(host: Host, request: Request, old: Host | None) -> dict:
        _check(request, host, old)
        with commit(request, f"proxer: {'update' if old else 'add'} host {host.name}"), \
                approvals(request, host.name, host.modules):
            store.save_host(host, actor=actor(request))
        return _out(_get(host.name))

    @app.delete("/api/hosts/{name}")
    def delete_host(name: str, request: Request) -> dict:
        """Remove a host from the inventory, with its stored secrets and check results. The machine itself
        is not touched: `bootstrap.sh --remove` on it takes Proxer's login away."""
        host = store.try_host(name)
        stacks = (store.load_analysis(name) or {}).get("stacks", [])
        mods = store.modules()
        kept = [s["module"] for s in stacks if s["module"] in mods] + \
               [k for s in stacks if vault.exists(k := f"hosts/{name}/{s['name']}-env")]
        if host:
            engine.forget_host_key(name, None)
        with commit(request, f"proxer: remove host {name}"), approvals(request, name):
            if not store.delete_host(name, actor=actor(request)):
                raise HTTPException(404, "host not found")
        forget(name)
        note = ("Nothing was changed on the machine. Proxer's login stays there until you run "
                "`sudo bash bootstrap.sh --remove` on it.")
        if kept:
            note += (f" Its imported stacks stay as modules and secrets: {', '.join(kept)}. Delete them yourself if "
                     "you no longer need them.")
        return {"ok": True, "kept": kept, "note": note}

    @app.post("/api/hosts/{name}/preview")
    def preview_host(name: str, host: Host) -> dict[str, str]:
        """What saving this host means: the spec file and the module steps. Read-only."""
        if host.name != name:
            raise HTTPException(400, "name in path and body differ")
        return preview(host)

    @app.get("/api/hosts/{name}/bootstrap")
    def bootstrap(name: str) -> Response:
        """The bootstrap package of this host (.tar.gz with bootstrap.sh and README.txt): run it there as
        root. It holds Proxer's public SSH key and no secret."""
        host = _get(name)
        try:
            data = engine_hosts.bootstrap_archive(host, proxer_key() or "")
        except EngineError as e:
            raise HTTPException(503, str(e)) from e
        return Response(data, media_type="application/gzip", headers={
            "Content-Disposition": f'attachment; filename="proxer-bootstrap-{name}.tar.gz"',
            "Cache-Control": "no-store"})

    @app.post("/api/hosts/{name}/check")
    def check_host(name: str, request: Request) -> dict:
        """Log in once and read distribution, architecture and hardware. Changes nothing on the machine and
        looks at no application. The first success connects the host: from then on runs include it."""
        host = _get(name)
        conn = engine.connect(host, host.address)
        res = engine_hosts.check_connection(conn, host)
        now = time.time()
        with store.lock:
            old = store.load_host_states().get(name) or {}
            if old.get("endpoint") != host.endpoint:
                old = {}
            state = {**old, "endpoint": host.endpoint, "checked": now, "ok": res["ok"], "error": res["error"]}
            if res["ok"]:
                state.update(connected=True, last_ok=now, facts=res["facts"], note=res["note"])
            store.save_host_state(name, state)
        log.info("host %s: connection check by %s: %s", name, actor(request), "ok" if res["ok"] else "failed")
        return _out(host)

    @app.post("/api/hosts/{name}/forget-key")
    def forget_key(name: str, body: ForgetKeyIn, request: Request) -> dict:
        """Forget the remembered SSH host key, after the machine was reinstalled. The next login trusts the
        key it finds, so compare the fingerprint. The host counts as not connected until the next check."""
        host = _get(name)
        if not body.confirm:
            raise HTTPException(400, "confirm: true is needed: the next login trusts whatever key answers")
        engine.forget_host_key(name, None)
        with store.lock:
            st = store.load_host_states().get(name)
            if st:
                store.save_host_state(name, {**st, "connected": False})
        log.info("host %s: host key forgotten by %s", name, actor(request))
        return _out(host)

    # --- application analysis and import: only when a person asks ----------------------------
    @app.get("/api/hosts/{name}/analysis")
    def get_analysis(name: str) -> dict:
        """The last application analysis of this host, or ``analyzed: null``. Starts nothing."""
        host = _get(name)
        rep = store.load_analysis(name)
        if not rep:
            return {"analyzed": None}
        have = {m.id for m in host.modules}  # the spec may have changed since the analysis
        for m in rep["modules"]:
            m["in_spec"] = m["id"] in have
        for s in rep["stacks"]:
            s["in_spec"] = s["module"] in have
            s["importable"] = s["importable"] and not s["in_spec"]
        return rep

    @app.post("/api/hosts/{name}/analyze")
    def analyze_host(name: str, request: Request) -> dict:
        """Look at what runs on the host: known software, Docker Compose stacks, containers, open ports,
        enabled services. Read-only, and only on this call: no run, schedule or connection check does it."""
        host = _connected(name)
        rep = engine_analyze.analyze(engine.connect(host, host.address), host, store.modules())
        rep = {"analyzed": time.time(), "by": actor(request), **rep}
        if rep["error"]:  # says nothing about the host: keep the last result
            return {**(store.load_analysis(name) or rep), "error": rep["error"]}
        store.save_analysis(name, rep)
        log.info("host %s: applications analysed by %s", name, actor(request))
        return rep

    def _connected(name: str) -> Host:
        host = _get(name)
        if not store.host_connected(host):
            raise HTTPException(409, f"{name} is not connected yet: run its bootstrap package, then the connection "
                                     "check")
        return host

    @app.post("/api/hosts/{name}/import")
    def import_apps(name: str, body: ImportIn, request: Request) -> Any:
        """Take what the analysis found into the spec (one commit): modules with their default inputs, and
        Docker Compose stacks as workspace modules, each .env in the secret store. The host itself does not
        change until a configure run. The stacks are read again; with a conflict in any, nothing is written."""
        if not body.confirm:
            raise HTTPException(400, "confirm: true is needed")
        host = _connected(name)
        rep = store.load_analysis(name)
        if not rep:
            raise HTTPException(409, "analyse the host first")
        mods = store.modules()
        have = {m.id for m in host.modules}
        found = {m["id"] for m in rep["modules"]}
        stacks = {s["name"]: s for s in rep["stacks"]}
        want_mods = [m for m in dict.fromkeys(body.modules) if m not in have]
        want_stacks = [s for s in dict.fromkeys(body.stacks)
                       if engine_analyze.module_id(name, s) not in have]
        errors = [f"{m}: not found on the host" for m in want_mods if m not in found] + \
                 [f"{m}: the module is not installed: install it from the hub first"
                  for m in want_mods if m in found and m not in mods] + \
                 [f"{s}: no such stack on the host" for s in want_stacks if s not in stacks]
        missing = engine_analyze.stack_module_missing(mods) if want_stacks else ""
        if missing:
            raise HTTPException(409, f"nothing was imported: {missing}")
        conn = engine.connect(host, host.address)
        files: dict[str, str] = {}
        secrets: dict[str, str] = {}
        for s in [s for s in want_stacks if s in stacks]:
            mid = engine_analyze.module_id(name, s)
            conflicts, compose, env = engine_analyze.inspect_stack(conn, s, stacks[s])
            if mid in mods or mid in files:
                conflicts.append(f"there is already a module '{mid}'")
            secret = f"hosts/{name}/{s}-env" if env and env.strip() else None
            if secret and vault.exists(secret):
                conflicts.append(f"there is already a secret '{secret}'")
            if conflicts or compose is None:
                errors += [f"{s}: {c}" for c in conflicts]
                continue
            if secret:
                secrets[secret] = env or ""
            base = mods[engine_analyze.STACK_MODULE]
            files[mid] = dump_module(engine_analyze.stack_module(base, mid, name, s, compose, secret))
        if errors:
            raise HTTPException(409, "nothing was imported: " + "; ".join(errors))
        if not want_mods and not files:
            raise HTTPException(409, "nothing to import: it is all in the spec already")
        if secrets:
            _may_store(request)
        new = host.model_copy(deep=True)
        new.modules += [ModuleSelection(id=m) for m in [*want_mods, *files]]
        with commit(request, f"proxer: import {', '.join([*want_mods, *want_stacks])} from host {name}"), \
                approvals(request, provided=set(secrets)):
            try:
                for mid, text in files.items():
                    store.save_module(mid, text, None, None)
                bad = [f"{mid}: {e}" for mid in files for e in store.modules()[mid].errors]
                if bad:
                    raise ValueError("; ".join(bad))
                for k, v in secrets.items():
                    vault.put(k, v, "text", f".env of a stack imported from {name}", actor(request), env=DEFAULT_ENV)
                validate(request, new, host)
                store.save_host(new, actor=actor(request))
            except (ValueError, VaultError, HTTPException) as e:
                for mid in files:
                    store.delete_module(mid)
                for k in secrets:
                    vault.delete(k, actor(request))
                detail = e.detail if isinstance(e, HTTPException) else str(e)
                raise HTTPException(409, f"nothing was imported: {detail}") from None
            for m in rep["modules"]:
                m["in_spec"] = m["in_spec"] or m["id"] in want_mods
            for s in rep["stacks"]:
                if s["module"] in files:
                    s.update(in_spec=True, importable=False)
            store.save_analysis(name, rep)
        return {**_out(_get(name)), "imported": {"modules": want_mods, "stacks": want_stacks,
                                                 "secrets": sorted(secrets)}}

    def _may_store(request: Request) -> None:
        env = vault.env(DEFAULT_ENV) or {}
        who = principal(request)
        if not who.admin and not allows(access_level(env, who), "write"):
            raise HTTPException(403, f"the .env files go to the secret environment '{DEFAULT_ENV}', where you may "
                                     "not write")
        if not env.get("jobs"):
            raise HTTPException(409, f"jobs may not use the secret environment '{DEFAULT_ENV}', so a run could not "
                                     "read the .env files there")

    return put_host
