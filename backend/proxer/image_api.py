"""Routes for newer versions of container images (/api/image-updates). The update check finds them
(engine/imageversions.py); here one is written to where the workspace has the image: an app, a module of the machine,
or a step of a job. The run that brings it to the machine is started afterwards by the caller (``run`` in the
answer)."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import auditlog
from .engine.imageversions import images_in, parse_ref, raise_inputs
from .models import App, Host, JobDef, Machine
from .pipelines import resolve_hosts
from .store import Store

Wanted = dict[str, tuple[str, str]]  # image -> (its tag now, the new one)


class ImageUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    machine: str
    container: str = Field(description="Name of a container of the last update check (GET /api/updates)")
    tag: str = Field(max_length=128, description="One of the versions in `newer` of that container")


class Place(BaseModel):
    """Where an image is written, with the inputs that have it raised."""
    kind: str  # app | machine | job
    id: str
    module: str
    changes: list[dict[str, str]]
    also: list[str] = Field(default_factory=list)  # other machines the job sets this up on


def _family(image: str) -> tuple[str, str] | None:
    """Images of one publisher; those of an application are released together."""
    ref = parse_ref(image)
    if ref is None or ref.repo.startswith("library/"):
        return None
    return ref.registry, ref.repo.split("/")[0]


def wanted_of(containers: list[dict[str, Any]], c: dict[str, Any], tag: str) -> Wanted:
    """The image of this container, and those of its stack that come in the same version from the same publisher."""
    ref = parse_ref(c["image"])
    assert ref is not None
    out = {ref.name: (ref.tag, tag)}
    for o in containers:
        other = parse_ref(o["image"])
        if other and c.get("project") and o.get("project") == c["project"] and other.tag == ref.tag \
                and _family(o["image"]) and _family(o["image"]) == _family(c["image"]) \
                and any(n["tag"] == tag for n in o.get("newer") or []):
            out[other.name] = (other.tag, tag)
    return out


def find(store: Store, vm: Machine, project: str | None, wanted: Wanted) -> tuple[Place | None, str]:
    """(where the image is written, why it cannot be changed there)."""
    spots: list[tuple[bool, Place]] = []
    why = "Proxer does not manage this container's version: it is not in a compose file or image field of the " \
          "workspace. Change it where the container was set up."
    ahead = set()

    def look(kind: str, ident: str, key: str, inputs: dict[str, Any], also: list[str]) -> None:
        nonlocal why
        _, changes = raise_inputs(inputs, wanted)
        if changes and kind == "baseline":
            why = f"The version is in the baseline (module {key}), which every machine gets. " \
                  "Change it on the Baseline page."
        elif changes:
            mine = project is not None and (inputs.get("name") == project or key.partition("@")[2] == project)
            spots.append((mine, Place(kind=kind, id=ident, module=key, changes=changes, also=also)))
        for v in inputs.values():
            for image in images_in(v, str(inputs.get("env") or "")) if isinstance(v, str) and "services:" in v else []:
                ref = parse_ref(image)
                if ref and ref.name in wanted and ref.tag == wanted[ref.name][1]:
                    ahead.add(f"app {ident}" if kind == "app" else vm.name if kind == "machine" else kind)

    for key, inputs, origin in store.selections(vm):
        kind, _, ident = origin.partition(":")
        look({"vm": "machine"}.get(kind, kind), ident or vm.name, key, inputs, [])
    machines = store.list_machines()
    for jd in store.list_jobdefs():
        steps = [(st, resolve_hosts(st.hosts, machines)) for stage in jd.stages for st in stage.steps if st.modules]
        for step, on in steps:
            for m in (step.modules or []) if vm.name in on else []:
                # ``write`` raises the module in every step of the job that has it
                also = {n for st, names in steps if any(x.key == m.key for x in st.modules or []) for n in names}
                look("job", jd.id, m.key, m.inputs, sorted(also - {vm.name}))
    if not spots:
        if ahead:
            why = f"This version is already saved ({', '.join(sorted(ahead))}) and waits for its run."
        return None, why
    return max(spots, key=lambda s: s[0])[1], ""


def raised(module: Any, wanted: Wanted) -> Any:
    return module.model_copy(update={"inputs": raise_inputs(module.inputs, wanted)[0]})


def register(app: FastAPI, *, store: Store, put_app: Callable[[App, Request], Any],
             put_vm: Callable[..., Any], put_host: Callable[..., Any], put_jobdef: Callable[..., Any]) -> None:

    @app.post("/api/image-updates/preview")
    def preview_image_update(body: ImageUpdateIn) -> dict:
        """What POST /api/image-updates would change, and where. Saves nothing."""
        return answer(body, None)

    @app.post("/api/image-updates")
    def image_update(body: ImageUpdateIn, request: Request) -> dict:
        """Take over a newer version of a container's image, as the last update check found it. It is written to where
        the workspace has the image (``place``: an app, a module of the machine or a step of a job; one commit),
        together with the images of the same stack that are released with it. Nothing happens on the machine before the
        run in ``run`` is started: app-install backs up first, configure and a job do not."""
        auditlog.note(f"{body.machine}: {body.container}", body.tag)
        return answer(body, request)

    def answer(body: ImageUpdateIn, request: Request | None) -> dict:
        """``request``: the one that saves; without it nothing is saved."""
        vm = store.try_machine(body.machine)
        containers = (store.load_updates().get(body.machine) or {}).get("containers") or []
        c = next((x for x in containers if x.get("name") == body.container), None)
        if vm is None or c is None:
            raise HTTPException(404, "the last update check of this machine has no such container")
        if body.tag not in [n["tag"] for n in c.get("newer") or []]:
            raise HTTPException(422, "tag: not one of the newer versions the last update check found")
        wanted = wanted_of(containers, c, body.tag)
        with store.lock:
            place, why = find(store, vm, c.get("project"), wanted)
            if place is None:
                raise HTTPException(409, why)
            if request is not None:
                write(vm, place, wanted, request)
        run = {"app": {"action": "app-install", "target": place.id},
               "machine": {"action": "configure", "target": vm.name}}.get(place.kind, {"job": place.id})
        return {"saved": request is not None, "place": place.model_dump(), "run": run,
                "backup": place.kind == "app" and not isinstance(vm, Host)}

    def write(vm: Machine, place: Place, wanted: Wanted, request: Request) -> None:
        if place.kind == "app":
            spec = store.get_app(place.id)
            assert spec is not None
            images = {**spec.images, **{ch["image"]: ch["to"] for ch in place.changes}}
            put_app(spec.model_copy(update={"images": images}), request)
        elif place.kind == "machine":
            modules = [raised(m, wanted) if m.key == place.module else m for m in vm.modules]
            new = vm.model_copy(update={"modules": modules})
            (put_host if isinstance(vm, Host) else put_vm)(vm.name, new, request)
        else:
            jd = store.get_jobdef(place.id)
            assert isinstance(jd, JobDef)
            jd = jd.model_copy(deep=True)
            for step in (st for stage in jd.stages for st in stage.steps if st.modules):
                step.modules = [raised(m, wanted) if m.key == place.module else m for m in step.modules or []]
            put_jobdef(jd.id, jd, request)
