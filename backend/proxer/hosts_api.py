"""Routes of the physical hosts (/api/hosts): the inventory, the bootstrap package, the connection check.
Registered by main.py. Software, updates and drift of a host run through the same jobs as a VM's."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError

from .engine import EngineError
from .engine import hosts as engine_hosts
from .engine.service import Engine
from .models import Host
from .store import Store

log = logging.getLogger(__name__)


class ForgetKeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool = False


def register(app: FastAPI, *, store: Store, engine: Engine, proxer_key: Callable[[], str | None],
             commit: Callable[[Request, str], None], actor: Callable[[Request], str],
             describe: Callable[[Host], dict[str, Any]], preview: Callable[[Host], dict[str, str]],
             validate: Callable[[Request, Host, Host | None], None]) -> None:
    """``describe``: secrets, effective modules, warnings and drift of a machine (shared with the VMs);
    ``validate``: modules, inputs and the author's rights on referenced secrets."""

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
    def list_hosts() -> dict:
        """Every physical host with its ``connection`` (result of the last check), effective modules and
        drift; ``support``: distributions and architectures the bootstrap and the modules are made for;
        ``broken``: files that do not load."""
        states = store.load_host_states()
        return {"hosts": [_out(h, states) for h in store.list_hosts()], "broken": store.broken_hosts(),
                "support": engine_hosts.support()}

    @app.get("/api/hosts/{name}")
    def get_host(name: str) -> dict:
        return _out(_get(name))

    @app.post("/api/hosts", status_code=201)
    def create_host(host: Host, request: Request) -> dict:
        """Add a host to the inventory (hosts/<name>.yaml). Nothing happens on the machine: the next steps
        are its bootstrap package and the connection check."""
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
        store.save_host(host, actor=actor(request))
        commit(request, f"proxer: {'update' if old else 'add'} host {host.name}")
        return _out(_get(host.name))

    @app.delete("/api/hosts/{name}")
    def delete_host(name: str, request: Request) -> dict:
        """Remove a host from the inventory, with its stored secrets and check results. The machine itself
        is not touched: `bootstrap.sh --remove` on it takes Proxer's login away."""
        host = store.try_host(name)
        if host:
            engine.forget_host_key(name, None)
        if not store.delete_host(name, actor=actor(request)):
            raise HTTPException(404, "host not found")
        commit(request, f"proxer: remove host {name}")
        return {"ok": True, "note": "Nothing was changed on the machine. Proxer's login stays there until you run "
                                    "`sudo bash bootstrap.sh --remove` on it."}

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
