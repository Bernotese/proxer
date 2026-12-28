"""Routes for the first import of Proxmox VMs (/api/import/...), the hand-over of an imported VM
(/api/vms/{name}/manage) and the plan of an unsaved VM (/api/plan/preview). Registered by main.py."""
from __future__ import annotations

import ipaddress
import logging
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError, field_validator

from . import auditlog
from .engine import EngineError, importer
from .engine.service import Engine
from .engine.vms import Plan
from .engine.vms import plan as plan_vms
from .models import VM
from .proxmox import ProxmoxClient, ProxmoxError
from .store import Change, Store

log = logging.getLogger(__name__)

RIGHTS_TTL = 30.0  # seconds; somebody who has just run the command sees it soon


class ImportPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vmids: list[StrictInt] = Field(min_length=1, max_length=200)
    names: dict[int, str] = Field(default_factory=dict)  # VM ID -> machine name, where the Proxmox name is not used


class ImportIn(ImportPreviewIn):
    confirm: StrictBool = False


class ApplianceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    address: str | None = Field(None, description="Its IPv4 address, when Proxer cannot find it out.")
    web: str | None = Field(None, description="Its web interface: http://{address}:8123 or https://cloud.lab.example")

    @field_validator("address")
    @classmethod
    def _address(cls, v: str | None) -> str | None:
        try:
            return str(ipaddress.IPv4Address((v or "").strip())) if v and v.strip() else None
        except ValueError:
            raise ValueError("an IPv4 address, such as 192.0.2.10") from None


class ManageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vmid: StrictInt  # the VM ID the user saw: the tag never lands on another VM
    confirm: StrictBool = False


def register(app: FastAPI, *, store: Store, engine: Engine, proxer_key: Callable[[], str | None],
             commit: Callable[[Request, str], AbstractContextManager[Change]], actor: Callable[[Request], str],
             clear_status: Callable[[], None], may_preview: Callable[[Request, VM], None],
             warnings: Callable[[Request, Plan], list[dict]], token: Callable[[], str | None],
             prefix_of: Callable[[str], int]) -> None:
    """``may_preview``: refuses the plan of a machine the request may not see (access.py) and gives cards
    that name a subnet their address (ipam.py). ``warnings``: whether what a plan makes fits (capacity.py).
    ``token``: Proxer's own API token, for the command that lets it see every machine; ``prefix_of``: how large the
    network of an address is, as far as a subnet says so."""
    rights: dict[str, tuple[float, bool | None]] = {}  # endpoint -> (asked at, whether the token sees every machine)
    rights_lock = threading.Lock()

    def _sees_all(c: ProxmoxClient) -> bool | None:
        endpoint, now = store.load_settings().proxmox_endpoint, time.monotonic()
        with rights_lock:
            kept = rights.get(endpoint)
        if kept and now - kept[0] < RIGHTS_TTL:
            return kept[1]
        found = importer.sees_all(c)
        with rights_lock:
            rights.clear()
            rights[endpoint] = (now, found)
        return found

    def _taken() -> set[str]:
        return {p.stem for d in (store.vms_dir, store.hosts_dir) for p in d.glob("*.yaml")}

    def _preview(body: ImportPreviewIn) -> list[dict]:
        c = engine.client()
        try:
            return importer.preview(c, store.load_settings(), store.list_vms(), engine.known_vmids(), _taken(),
                                    list(body.vmids), body.names)
        finally:
            c.close()

    @app.get("/api/import/vms")
    def import_candidates() -> dict:
        """VMs Proxmox shows to Proxer's API token (templates left out): already in the spec (matched by
        VM ID, ``managed_by``) or ``importable``. Read-only."""
        try:
            c = engine.client()
            try:
                return {"vms": importer.candidates(c, store.load_settings(), store.list_vms(), engine.known_vmids())}
            finally:
                c.close()
        except ProxmoxError as e:
            raise HTTPException(502, str(e)) from e

    @app.get("/api/guests")
    def foreign_guests() -> dict:
        """The VMs and containers on Proxmox that are not in the workspace (templates left out), to look at only: Proxer
        never changes, starts or deletes one. ``linkable``: it can become a machine of the workspace (import, or
        POST /api/guests/{vmid}/appliance), ``reason`` = why not. ``sees_all``: whether Proxmox shows Proxer every
        machine or only its pool (null: it does not say); ``command`` is then what root runs on the Proxmox host for
        that."""
        try:
            c = engine.client()
            try:
                found = importer.candidates(c, store.load_settings(), store.list_vms(), engine.known_vmids())
                all_of_them = _sees_all(c)
            finally:
                c.close()
        except ProxmoxError as e:
            return {"ok": False, "error": str(e), "sees_all": None, "command": "", "guests": []}
        gone = engine.open.vmids() if found else set()  # not in the spec any more: GET /api/states has it as leftover
        return {"ok": True, "error": None, "sees_all": all_of_them,
                "command": "" if all_of_them else importer.read_command(token()),
                "guests": [{**{k: v for k, v in g.items() if k not in ("managed_by", "importable")},
                            "linkable": g["importable"]}
                           for g in found if not g["managed_by"] and not (g["tagged"] and g["vmid"] in gone)]}

    @app.post("/api/guests/{vmid}/appliance", status_code=201)
    def link_appliance(vmid: int, body: ApplianceIn, request: Request) -> dict:
        """Take a machine that is on Proxmox into the workspace as an appliance: vms/<name>.yaml, one commit. Proxer
        knows its name, address and web interface then, so DNS records, proxy hosts and checks can use them, and never
        logs in to it. Nothing on Proxmox changes, and it stays read-only until somebody hands it over
        (POST /api/vms/{name}/manage); a backup by Proxer needs that too."""
        auditlog.note(body.name)
        try:
            with commit(request, f"proxer: link {body.name} (VM {vmid} on Proxmox) as an appliance"):
                entry = _preview(ImportPreviewIn(vmids=[vmid], names={vmid: body.name}))[0]
                if entry["conflicts"] or not entry["vm"]:
                    return _conflict("; ".join(entry["conflicts"]) or f"VM {vmid} cannot be read", [entry])
                try:
                    vm = importer.as_appliance(entry["vm"], body.address, body.web,
                                               prefix_of(body.address) if body.address else 24)
                except ValidationError as e:
                    raise HTTPException(422, "; ".join(f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}"
                                                       for err in e.errors())) from None
                taken = {n.address.split("/")[0]: other.name for other in store.list_vms() for n in other.networks
                         if n.mode == "static" and n.address}
                if body.address in taken:
                    raise HTTPException(422, f"address {body.address} is already used by {taken[body.address]}")
                store.save_vm(vm, actor=actor(request))
                store.record_address(vm.name, vmid, [body.address] if body.address and vm.is_container else [])
        except ProxmoxError as e:
            raise HTTPException(502, str(e)) from e
        engine.open.imported([vm.name])
        clear_status()
        log.info("import: %s linked VM %d as the appliance %s", actor(request), vmid, vm.name)
        return {"vm": vm.model_dump(mode="json"), "tagged": entry["tagged"]}

    @app.post("/api/import/vms/preview")
    def import_preview(body: ImportPreviewIn) -> dict:
        """What an import of these VM IDs would write, per VM: ``vm`` (the spec), ``unmapped`` (what a spec
        cannot hold or what is missing) and ``conflicts`` (why it cannot be imported as it is). Read-only."""
        try:
            return {"vms": _preview(body)}
        except ProxmoxError as e:
            raise HTTPException(502, str(e)) from e

    @app.post("/api/import/vms")
    def import_vms(body: ImportIn, request: Request) -> dict:
        """Write vms/<name>.yaml for these VM IDs (one commit) and link each to its VM by VM ID. Nothing on
        Proxmox changes: an imported VM without the ``proxer`` tag stays read-only until
        POST /api/vms/{name}/manage. All or nothing: with a conflict in any of them, nothing is written."""
        if not body.confirm:
            raise HTTPException(400, "confirm: true is needed (review POST /api/import/vms/preview first)")
        try:
            with commit(request, "proxer: import from Proxmox") as change:
                entries = _preview(body)
                bad = [e for e in entries if e["conflicts"]]
                if bad:
                    return _conflict(f"{len(bad)} VM(s) cannot be imported; nothing was written", entries)
                vms = [VM(**e["vm"]) for e in entries]
                names = ", ".join(vm.name for vm in vms)
                change.message = f"proxer: import {names} from Proxmox"
                auditlog.note(names=[vm.name for vm in vms])
                for vm in vms:
                    store.save_vm(vm, actor=actor(request))
                    store.record_address(vm.name, vm.vmid or 0, [])
        except ProxmoxError as e:
            raise HTTPException(502, str(e)) from e
        engine.open.imported(vm.name for vm in vms)
        clear_status()
        log.info("import: %s wrote %d machine(s) from Proxmox: %s", actor(request), len(vms), names)
        return {"imported": [vm.name for vm in vms], "vms": entries}

    @app.post("/api/vms/{name}/manage")
    def manage_vm(name: str, body: ManageIn, request: Request) -> dict:
        """The explicit hand-over of an imported VM (admins only, see main._admin_only): adds the ``proxer``
        tag to the VM on Proxmox (nothing else). From then on apply, configure, power and destroy work on it
        like on any other VM."""
        vm = store.try_vm(name)
        if not vm:
            raise HTTPException(404, "VM not found")
        if not body.confirm:
            raise HTTPException(400, "confirm: true is needed: from then on Proxer changes this VM")
        try:
            c = engine.client()
            try:
                tags = importer.manage(c, vm, body.vmid)
            finally:
                c.close()
        except EngineError as e:
            raise HTTPException(409, str(e)) from e
        except ProxmoxError as e:
            raise HTTPException(502, f"{e} (Proxer's API token must be allowed to change this VM: is it in "
                                     f"Proxer's pool?)") from e
        engine.open.managed(name)
        clear_status()
        log.info("import: %s handed VM %s (%s) over to Proxer", actor(request), body.vmid, name)
        return {"ok": True, "vmid": body.vmid, "tags": tags}

    @app.post("/api/plan/preview")
    def plan_preview(vm: VM, request: Request) -> dict:
        """The Proxmox plan for one VM as given (unsaved): ``changes`` like GET /api/plan, ``replace`` = the
        ones that destroy and rebuild it, ``unmanaged`` = imported and not handed over, ``warnings`` = what
        does not fit (memory, cores, disk, address; they stop nothing). Read-only."""
        may_preview(request, vm)
        s = store.load_settings()
        if vm.uses_default_image:  # as a save would write it into the spec
            vm.image = s.default_image
        store.settle_appliance(vm).with_layout(s.default_layout)
        try:
            c = engine.client()
            try:
                p = plan_vms(c, s, [vm], proxer_key(), engine.known_vmids(),
                             images={i.id for i in store.list_images()})
            finally:
                c.close()
        except ProxmoxError as e:
            raise HTTPException(502, str(e)) from e
        changes = [ch.to_dict() for vp in p.vms for ch in vp.changes]
        return {"exists": bool(p.vms and p.vms[0].exists), "vmid": p.vms[0].vmid if p.vms else None,
                "changes": changes, "replace": [ch for ch in changes if ch["kind"] == "replace"],
                "unmanaged": any(ch["kind"] == "unmanaged" for ch in changes),
                "warnings": warnings(request, p)}


def _conflict(message: str, entries: list[dict]):
    from fastapi.responses import JSONResponse

    return JSONResponse({"detail": message, "vms": entries}, status_code=409)
