"""Routes that work on machines as a whole: rename one (/api/machines/{name}/rename), a draft for a copy of a VM or
container (/api/vms/{name}/copy) and tags of several at once (/api/machines/tags). Registered by main.py.

None of them is open to an account that is limited to some machines: a name and a tag say which jobs reach a
machine, and only somebody who reaches all of them adds one.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from ipaddress import IPv4Interface
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, field_validator

from . import auditlog
from .access import Access
from .engine.service import Engine
from .grants import names_in_inputs
from .jobs import JobBusy, JobRunner
from .models import NAME_RE, VM, Host, Machine, _clean_tags
from .pipelines import SCOPED, resolve_hosts
from .rename import RenameError, Renamer
from .store import INPUTS_PREFIX, Change, Store

log = logging.getLogger(__name__)


class RenameIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(description="The new name.")
    run: StrictBool = Field(True, description="Start the run that brings the name to Proxmox and the DNS servers.")


class TagsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    machines: list[str] = Field(min_length=1, max_length=500)
    add: list[str] = Field(default_factory=list, max_length=50)
    remove: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("add", "remove")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        return _clean_tags(v)


def free_name(store: Store, name: str) -> str:
    """The first of web02, web03, ... (or web-2, web-3, ...) that no machine has."""
    stem = name.rstrip("0123456789")
    digits = name[len(stem):]
    n = int(digits) if digits and len(digits) <= 4 else 1
    width = len(digits) if digits and len(digits) <= 4 else 0
    stem = stem if width else name[:58].rstrip("-") + "-"
    while store.name_taken(found := f"{stem}{(n := n + 1):0{width}d}"):
        pass
    return found if NAME_RE.match(found) else ""


def register(app: FastAPI, *, store: Store, engine: Engine, runner: JobRunner, access: Access,
             commit: Callable[[Request, str], AbstractContextManager[Change]],
             actor: Callable[[Request], str]) -> Renamer:
    renamer = Renamer(store, engine, runner, access)

    @app.post("/api/machines/{name}/rename")
    def rename_machine(name: str, body: RenameIn, request: Request) -> dict:
        """Give a VM, a container or a physical host another name: its file, everything in the workspace that names
        it (jobs, apps, connections, the baseline), its secrets with their approvals, the machine groups and what
        Proxer remembers of it, in one commit. Then the run ``vm-rename`` brings the name to Proxmox and moves the
        DNS records made from it (``run`` false: leave that to a later one). Refused while a run is going. If it is
        cut off, send the same request again, or restart Proxer: it goes on where it stopped.

        ``files``: what changed; ``mentions``: where a free text still has the old name (an address, an input), as
        ``file: field``; ``run``: the run, null when none was started."""
        new = body.name.strip()
        auditlog.note(f"{name} to {new}")
        try:
            with store.lock, runner.quiet():
                out = renamer.rename(name, new, actor(request), lambda message: commit(request, message), body.run,
                                     "api" if getattr(request.state, "token", None) else "ui")
                job = out.pop("job")
        except RenameError as e:
            raise HTTPException(e.status, str(e)) from None
        except JobBusy:
            raise  # 409 with the run that is going
        except Exception as e:  # whatever it was: say how to go on
            log.exception("the rename of %s to %s was cut off", name, new)
            raise HTTPException(500, f"the rename was cut off ({type(e).__name__}): send it again, or restart Proxer, "
                                     "and it goes on where it stopped") from None
        engine.status.clear()
        return {**out, "run": job.summary() if job else None}

    @app.get("/api/vms/{name}/copy")
    def copy_vm(name: str) -> dict:
        """A draft for another machine like this one: ``vm`` is a spec for POST /api/vms with a free name and without
        what only one machine can have (VM ID, MAC addresses, fixed addresses, further DNS names). A card with an
        address of a known subnet gets the next free one there when it is saved; any other fixed address is left
        open. ``notes`` says what is not copied and what to look at. Saves nothing."""
        vm = store.try_vm(name)
        if vm is None:
            raise HTTPException(404, "VM not found")
        draft = _draft(vm)
        return {"vm": draft, "notes": _notes(vm, draft["name"])}

    def _draft(vm: VM) -> dict[str, Any]:
        out = vm.model_dump(mode="json", exclude_none=True)
        out.update(name=free_name(store, vm.name), dns_names=[], imported=False)
        out.pop("vmid", None)
        if vm.imported:  # it has no image of its own
            out.pop("image", None)
            out.pop("appliance", None)
        if "{address}" not in str(out.get("web") or ""):  # the page of this one machine
            out.pop("web", None)
        subnets = store.list_subnets()
        for card in out["networks"]:
            card.pop("mac", None)
            address = card.pop("address", None)
            if card["mode"] != "static":
                continue
            ip = IPv4Interface(address).ip if address else None
            if ip and (s := next((s for s in subnets if s.ranges and ip in s.network), None)):
                card["subnet"] = s.id
        return out

    def _notes(vm: VM, name: str) -> list[str]:
        out = ["The copy starts with empty disks: it gets the settings of the machine, not its data."]
        if vm.imported:
            out.append("The machine was imported from Proxmox: choose the image the copy is made from.")
        if any(n.mode == "static" for n in vm.networks):
            out.append("Every machine needs an address of its own: the fixed one is not copied.")
        if vm.dns_names:
            out.append(f"Further DNS names are not copied: {', '.join(vm.dns_names)}.")
        if stored := sorted(k for k in store.secret_keys(vm.name) if "/" in k):
            out.append(f"Secret inputs are not copied, enter them for the copy: {', '.join(stored)}.")
        mods = store.modules()
        if refs := sorted({n for m in vm.modules if m.key in mods for n in names_in_inputs(mods[m.key], m.inputs)}):
            own = [n for n in refs if n.startswith(f"{INPUTS_PREFIX}{vm.name}/")]
            out.append(f"The copy names the same secrets, and saving it approves them for the copy as far as your own "
                       f"rights go: {', '.join(refs)}." + (f" {', '.join(own)} belongs to {vm.name}." if own else ""))
        if apps := [a.name or a.id for a in store.list_apps(vm.name)]:
            out.append(f"Apps are not copied: {', '.join(apps)}.")
        if vm.name in store.load_baseline().exclude:
            out.append(f"{vm.name} is left out of the baseline by name; the copy gets it.")
        by_name, by_tag = _jobs(vm, name)
        if by_tag:
            out.append(f"These jobs run on the copy too, because of its tags or because they run on every machine: "
                       f"{', '.join(by_tag)}.")
        if by_name:
            out.append(f"These jobs name {vm.name} and do not run on the copy: {', '.join(by_name)}.")
        return out

    def _jobs(vm: Machine, name: str) -> tuple[list[str], list[str]]:
        """(jobs that reach the machine by its name only, jobs that would reach one like it)."""
        twin = vm.model_copy(update={"name": name or "a-copy"})
        named, reached = [], []
        for jd in store.list_jobdefs():
            scopes = [s.hosts for stage in jd.stages for s in stage.steps
                      if s.action in SCOPED or s.action == "dns-machines"]
            if any(resolve_hosts(s, [twin]) for s in scopes):
                reached.append(jd.id)
            elif any(resolve_hosts(s, [vm]) for s in scopes):
                named.append(jd.id)
        return named, reached

    @app.post("/api/machines/tags")
    def tag_machines(body: TagsIn, request: Request) -> dict:
        """Add and remove tags on several machines, in one commit. ``changed``: the machines whose tags are different
        now. All or none: a machine that is not there changes nothing. Proxmox gets the tags with the next apply."""
        names = list(dict.fromkeys(body.machines))
        signs = [*(f"+{t}" for t in body.add), *(f"-{t}" for t in body.remove)]
        auditlog.note(f"{', '.join(names)} ({' '.join(signs)})")
        if not body.add and not body.remove:
            raise HTTPException(422, "name the tags to add or to remove")
        if both := set(body.add) & set(body.remove):
            raise HTTPException(422, f"add and remove both name {sorted(both)[0]}")
        with store.lock:
            found: list[Machine] = []
            for n in names:
                if (m := store.try_machine(n)) is None:
                    raise HTTPException(404, f"no machine named {n} (or its file does not load)")
                tags = [t for t in m.tags if t not in body.remove]
                tags += [t for t in body.add if t not in tags]
                if tags != m.tags:
                    try:
                        found.append(type(m)(**{**m.model_dump(mode="json", exclude_none=True), "tags": tags}))
                    except ValidationError as e:
                        raise HTTPException(422, f"{n}: {e.errors()[0]['msg']}") from None
            if found:
                with commit(request, f"proxer: tags of {', '.join(m.name for m in found)}"[:200]):
                    for m in found:
                        if isinstance(m, Host):
                            store.save_host(m, actor=actor(request))
                        else:
                            store.save_vm(m, actor=actor(request))
        return {"changed": [m.name for m in found]}

    return renamer
