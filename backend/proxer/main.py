"""Proxer HTTP API + static web UI. The UI uses only this API; so can scripts and AIs."""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .auth import COOKIE, MIN_PASSWORD, SESSION_TTL, Auth, LoginLimiter, TokenStore
from .config import (
    AUTH_DISABLED,
    PASSWORD_FILE,
    SECRETS_ENV,
    SESSION_KEY_FILE,
    SSH_KEY,
    STATIC_DIR,
    TOKENS_FILE,
    WORKSPACE,
    proxer_public_key,
)
from .doctor import run_checks
from .engine import EngineError
from .engine.cron import validate as validate_cron
from .engine.modules import Module, plan_lines, resolve_inputs
from .engine.service import Engine
from .engine.vms import adopt, desired_state
from .jobs import Action, JobRunner
from .models import VM, Image, Schedules, Settings
from .proxmox import ProxmoxError, StatusReport, StatusService
from .scheduler import Scheduler
from .store import Store

store = Store(WORKSPACE)
status = StatusService(SECRETS_ENV)
auth = Auth(PASSWORD_FILE, SESSION_KEY_FILE)
tokens = TokenStore(TOKENS_FILE)
limiter = LoginLimiter()
engine = Engine(store, status, SSH_KEY, proxer_public_key)


def after_job(job) -> None:
    status.clear()
    store.commit(f"proxer: after {job.action}" + (f" {job.target}" if job.target else ""))


runner = JobRunner(WORKSPACE, engine, after=after_job)
scheduler = Scheduler(store, runner)


@asynccontextmanager
async def lifespan(_: FastAPI):
    store.init()
    store.commit("proxer: update workspace")
    runner.load()
    scheduler.start()
    yield
    scheduler.stop()


app = FastAPI(title="Proxer", version=__version__, lifespan=lifespan,
              description="Everything the Proxer UI does. Authenticate with the session cookie or "
                          "`Authorization: Bearer <token>` (create one with `proxer token create NAME`).")

PUBLIC_API = {"/api/auth/login", "/api/auth/status", "/api/health"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _same_origin(request: Request) -> bool:
    """Reject cross-site writes (CSRF). Browsers always send Origin on POST/PUT/DELETE."""
    origin = request.headers.get("origin")
    if origin is None or request.method in SAFE_METHODS:
        return True
    host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    return origin.split("://", 1)[-1].rstrip("/") == host


def _bearer(request: Request) -> str | None:
    h = request.headers.get("authorization", "")
    return h[7:].strip() if h.lower().startswith("bearer ") else None


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    request.state.actor = None
    if path.startswith("/api/"):
        bearer = _bearer(request)
        if bearer is not None:
            name = tokens.check(bearer)
            if not name:
                return JSONResponse({"detail": "invalid API token"}, status_code=401)
            request.state.actor = f"token:{name}"
            return await call_next(request)  # no cookie involved, so no CSRF check needed
        if not _same_origin(request):
            return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        if not AUTH_DISABLED and path not in PUBLIC_API and not auth.valid(request.cookies.get(COOKIE)):
            return JSONResponse({"detail": "login required"}, status_code=401)
    return await call_next(request)


def _set_session(response: Response, request: Request) -> None:
    response.set_cookie(COOKIE, auth.issue(), max_age=SESSION_TTL, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https", path="/")


# --- auth ----------------------------------------------------------------------
class LoginIn(BaseModel):
    password: str


class PasswordIn(BaseModel):
    current: str
    new: str


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/auth/status")
def auth_status(request: Request) -> dict:
    return {"auth_enabled": not AUTH_DISABLED, "configured": auth.configured,
            "logged_in": AUTH_DISABLED or auth.valid(request.cookies.get(COOKIE)),
            "min_password": MIN_PASSWORD}


@app.post("/api/auth/login")
async def login(body: LoginIn, request: Request, response: Response) -> dict:
    if not auth.configured:
        raise HTTPException(409, "No admin password set yet. Run `proxer passwd` inside the container.")
    client = request.client.host if request.client else "?"
    wait = limiter.retry_after(client)
    if wait:
        raise HTTPException(429, f"Too many failed logins. Try again in {wait // 60 + 1} min.",
                            headers={"Retry-After": str(wait)})
    if not await asyncio.to_thread(auth.check_password, body.password):
        limiter.failed(client)
        await asyncio.sleep(1)  # slow down guessing
        raise HTTPException(401, "Wrong password.")
    limiter.succeeded(client)
    _set_session(response, request)
    return {"ok": True}


@app.post("/api/auth/logout")
def logout(response: Response) -> dict:
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.post("/api/auth/password")
async def change_password(body: PasswordIn, request: Request, response: Response) -> dict:
    """Change the admin password. Logs out every other session; this one gets a fresh cookie."""
    if not await asyncio.to_thread(auth.check_password, body.current):
        raise HTTPException(403, "Current password is wrong.")
    try:
        auth.set_password(body.new)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    _set_session(response, request)
    return {"ok": True}


def _commit(request: Request | None, message: str) -> None:
    actor = getattr(request.state, "actor", None) if request else None
    store.commit(message, author=actor.replace(":", "-") if actor else None)


# --- meta ----------------------------------------------------------------------
@app.get("/api/info")
def info() -> dict:
    return {"version": __version__, "workspace": str(WORKSPACE), "engine": "native",
            "secrets_file": str(SECRETS_ENV), "secrets_present": SECRETS_ENV.exists(),
            "ssh_public_key": proxer_public_key()}


SCHEMAS: dict[str, type[BaseModel]] = {"vm": VM, "image": Image, "module": Module, "settings": Settings,
                                       "schedules": Schedules}


@app.get("/api/schema/{kind}")
def schema(kind: str) -> dict:
    """JSON Schema of a workspace file type: vm, image, module, settings, schedules."""
    model = SCHEMAS.get(kind)
    if not model:
        raise HTTPException(404, f"unknown kind; one of {', '.join(SCHEMAS)}")
    return model.model_json_schema()


# --- modules -------------------------------------------------------------------
@app.get("/api/modules")
def list_modules() -> list[dict]:
    return [m.public() for m in store.modules().values()]


@app.get("/api/modules/{module_id}")
def get_module(module_id: str) -> dict:
    m = store.modules().get(module_id)
    if not m:
        raise HTTPException(404, "module not found")
    from pathlib import Path

    folder = Path(m.path)
    files = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    return {**m.public(), "yaml": (folder / "module.yaml").read_text(), "files": files}


@app.get("/api/catalog")
def catalog() -> list[dict]:
    """Kept for 0.1 clients: the modules."""
    return list_modules()


# --- settings ------------------------------------------------------------------
@app.get("/api/settings")
def get_settings() -> Settings:
    return store.load_settings()


@app.put("/api/settings")
def put_settings(s: Settings, request: Request) -> Settings:
    store.save_settings(s, commit=False)
    status.clear()
    _commit(request, "proxer: update settings")
    return s


# --- vms -----------------------------------------------------------------------
class VMOut(BaseModel):
    vm: VM
    secrets_set: list[str]
    address: str | None
    drift: int = 0


def _vm_out(vm: VM) -> VMOut:
    out = store.load_outputs().get(vm.name) or {}
    addr = vm.network.address.split("/")[0] if vm.network.mode == "static" and vm.network.address else out.get("ipv4")
    drift = sum(1 for i in store.load_drift().get("items", []) if i.get("vm") == vm.name)
    return VMOut(vm=vm, secrets_set=store.secret_keys(vm.name), address=addr, drift=drift)


@app.get("/api/vms")
def list_vms() -> list[VMOut]:
    return [_vm_out(vm) for vm in store.list_vms()]


@app.get("/api/vms/{name}")
def get_vm(name: str) -> VMOut:
    vm = store.get_vm(name)
    if not vm:
        raise HTTPException(404, "VM not found")
    return _vm_out(vm)


def _validate_vm(name: str, vm: VM) -> None:
    if vm.name != name:
        raise HTTPException(400, "name in path and body differ (renaming is not supported yet)")
    s = store.load_settings()
    if not store.get_image(vm.image) and vm.image not in s.templates:
        raise HTTPException(422, f"unknown image '{vm.image}' (add it under Images or as a static template)")
    if vm.network.mode == "static" and not vm.network.address:
        raise HTTPException(422, "static network needs an address in CIDR form")
    mods = store.modules()
    for sel in vm.modules:
        if sel.id not in mods:
            raise HTTPException(422, f"unknown module '{sel.id}'")
    for other in store.list_vms():
        if other.name == name:
            continue
        if vm.vmid and other.vmid == vm.vmid:
            raise HTTPException(422, f"VM ID {vm.vmid} is already used by {other.name}")
        if vm.network.mode == "static" and other.network.mode == "static" and \
                (other.network.address or "").split("/")[0] == vm.network.address.split("/")[0]:  # type: ignore[union-attr]
            raise HTTPException(422, f"address {vm.network.address} is already used by {other.name}")


@app.put("/api/vms/{name}")
def put_vm(name: str, vm: VM, request: Request) -> VMOut:
    _validate_vm(name, vm)
    old = store.get_vm(name)
    if old and old.vmid and not vm.vmid:
        vm = vm.model_copy(update={"vmid": old.vmid})  # keep the ID Proxmox gave it
    store.save_vm(vm)
    _commit(request, f"proxer: {'update' if old else 'add'} vm {name}")
    return _vm_out(store.get_vm(name))  # type: ignore[arg-type]


@app.delete("/api/vms/{name}")
def delete_vm(name: str, request: Request) -> dict:
    if not store.delete_vm(name):
        raise HTTPException(404, "VM not found")
    _commit(request, f"proxer: remove vm {name}")
    return {"ok": True, "note": "The VM still exists on Proxmox until an apply with 'allow destroy'."}


@app.post("/api/preview")
def preview(vm: VM) -> dict[str, str]:
    """What saving this VM means: the spec file, the Proxmox settings and the module steps."""
    s = store.load_settings()
    want = desired_state(vm, s, proxer_public_key())
    mods = store.modules()
    secrets = store.load_secrets().get(vm.name, {})
    lines = []
    for sel in vm.modules:
        mod = mods.get(sel.id)
        if not mod:
            lines.append(f"{sel.id}: unknown module")
            continue
        try:
            steps = plan_lines(mod, resolve_inputs(mod, sel.inputs, secrets), vm.model_dump(mode="json"))
        except (ValueError, TypeError) as e:
            steps = [f"  ! {e}"]
        lines += [f"{mod.name} ({mod.id})", *steps]
    data = vm.model_dump(mode="json", exclude_none=True)
    for sel in data.get("modules", []):
        mod = mods.get(sel["id"])
        for k, spec in (mod.inputs.items() if mod else []):
            if spec.type == "secret":
                sel.get("inputs", {}).pop(k, None)
    pve = dict(want)
    pve["sshkeys"] = [k.split(" ")[-1] if len(k) > 40 else k for k in want["sshkeys"]]
    return {
        f"vms/{vm.name}.yaml": yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
        "proxmox (desired)": "\n".join(f"{k}: {json.dumps(v)}" for k, v in pve.items()) + "\n",
        "modules (run order)": "\n".join(lines or ["no modules"]) + "\n",
    }


# --- plan & drift ------------------------------------------------------------------
@app.get("/api/plan")
def get_plan() -> dict:
    """What an apply would change right now (read-only, straight from Proxmox)."""
    try:
        return engine.plan().to_dict()
    except ProxmoxError as e:
        raise HTTPException(502, str(e)) from e


@app.get("/api/drift")
def get_drift() -> dict:
    return store.load_drift() or {"checked": None, "items": [], "ok": True}


class AdoptIn(BaseModel):
    vm: str
    field: str


@app.post("/api/drift/adopt")
def adopt_drift(body: AdoptIn, request: Request) -> VMOut:
    """Make the spec match Proxmox for one drifted field (instead of reverting Proxmox)."""
    vm = store.get_vm(body.vm)
    if not vm:
        raise HTTPException(404, "VM not found")
    item = next((i for i in store.load_drift().get("items", [])
                 if i.get("vm") == body.vm and i.get("field") == body.field), None)
    if not item:
        raise HTTPException(404, "no such drift item; run a drift check first")
    try:
        new = adopt(vm, item)
    except EngineError as e:
        raise HTTPException(422, str(e)) from e
    store.save_vm(new)
    d = store.load_drift()
    d["items"] = [i for i in d.get("items", []) if i is not item and not (i.get("vm") == body.vm
                                                                            and i.get("field") == body.field)]
    store.save_drift(d)
    _commit(request, f"proxer: adopt {item.get('spec_field')} of {body.vm} from Proxmox")
    return _vm_out(new)


# --- updates (read-only; checking and applying are the jobs `updates` and `upgrade`) -----
@app.get("/api/updates")
def get_updates() -> dict:
    """Last update check per VM in the spec: apt packages, reboot, docker stacks and images."""
    data = store.load_updates()
    return {"vms": {vm.name: data[vm.name] for vm in store.list_vms() if vm.name in data}}


@app.get("/api/vms/{name}/updates")
def get_vm_updates(name: str) -> dict:
    if not store.get_vm(name):
        raise HTTPException(404, "VM not found")
    return store.load_updates().get(name) or {"vm": name, "checked": None}


# --- images --------------------------------------------------------------------------
@app.get("/api/images")
def list_images() -> dict:
    versions: dict[str, list[dict]] = {}
    error = None
    try:
        versions = engine.image_versions()
    except (ProxmoxError, EngineError) as e:
        error = str(e)
    return {"error": error, "images": [{**i.model_dump(), "versions": versions.get(i.id, [])}
                                       for i in store.list_images()]}


@app.put("/api/images/{image_id}")
def put_image(image_id: str, img: Image, request: Request) -> Image:
    if img.id != image_id:
        raise HTTPException(400, "id in path and body differ")
    if img.schedule and (err := validate_cron(img.schedule)):
        raise HTTPException(422, f"schedule: {err}")
    existed = store.get_image(image_id) is not None
    store.save_image(img)
    _commit(request, f"proxer: {'update' if existed else 'add'} image {image_id}")
    return img


@app.delete("/api/images/{image_id}")
def delete_image(image_id: str, request: Request) -> dict:
    if not store.delete_image(image_id):
        raise HTTPException(404, "image not found")
    _commit(request, f"proxer: remove image {image_id}")
    return {"ok": True, "note": "Templates already built stay on Proxmox."}


# --- schedules ------------------------------------------------------------------------
@app.get("/api/schedules")
def get_schedules() -> list[dict]:
    """All schedules (yours, image rebuilds, the drift interval) with their next and last run."""
    return scheduler.overview()


@app.put("/api/schedules")
def put_schedules(body: Schedules, request: Request) -> list[dict]:
    seen = set()
    for sc in body.schedules:
        if err := validate_cron(sc.cron):
            raise HTTPException(422, f"{sc.id}: {err}")
        if sc.id in seen or sc.id == "drift" or sc.id.startswith("image:"):
            raise HTTPException(422, f"schedule id '{sc.id}' is taken")
        seen.add(sc.id)
    store.save_schedules(body)
    _commit(request, "proxer: update schedules")
    return scheduler.overview()


# --- live status (read-only, from the Proxmox API) --------------------------------
@app.get("/api/status")
def vm_status() -> StatusReport:
    """What is actually running on Proxmox for each VM in the spec."""
    return status.report(store.load_settings(), store.list_vms(), store.load_outputs())


@app.get("/api/vms/{name}/status")
def one_vm_status(name: str) -> StatusReport:
    vm = store.get_vm(name)
    if not vm:
        raise HTTPException(404, "VM not found")
    return status.report(store.load_settings(), [vm], store.load_outputs(), only=name)


@app.get("/api/nodes")
def nodes() -> dict:
    """Node usage plus the storages and bridges of the default node (for pickers and the dashboard)."""
    s = store.load_settings()
    try:
        c = status.client(s, timeout=10)
    except ProxmoxError as e:
        return {"ok": False, "error": str(e)}
    try:
        rows = c.get("/cluster/resources") or []
        node_rows = [r for r in rows if r.get("type") == "node"]
        storages = [r for r in rows if r.get("type") == "storage" and r.get("node") == s.default_node]
        try:
            bridges = [b.get("iface") for b in (c.get(f"/nodes/{s.default_node}/network", type="any_bridge") or [])]
        except ProxmoxError:
            bridges = []
        return {"ok": True, "nodes": node_rows, "storages": storages, "bridges": sorted(b for b in bridges if b)}
    except ProxmoxError as e:
        return {"ok": False, "error": str(e)}
    finally:
        c.close()


@app.get("/api/proxmox/check")
def proxmox_check() -> dict:
    """Connection test for the Settings page."""
    try:
        v = status.version(store.load_settings())
    except ProxmoxError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "version": v.get("version"), "release": v.get("release")}


@app.get("/api/doctor")
def doctor() -> list[dict]:
    """Preflight checks for the Settings page (same as `proxer doctor`)."""
    return [c.model_dump() for c in run_checks(store.load_settings(), status, SSH_KEY,
                                                AUTH_DISABLED or auth.configured, WORKSPACE)]


# --- API tokens ---------------------------------------------------------------------
class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)


@app.get("/api/tokens")
def list_tokens() -> list[dict]:
    return tokens.list()


@app.post("/api/tokens")
def create_token(body: TokenIn) -> dict:
    try:
        return {"name": body.name, "token": tokens.create(body.name)}
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


@app.delete("/api/tokens/{name}")
def revoke_token(name: str) -> dict:
    if not tokens.revoke(name):
        raise HTTPException(404, "token not found")
    return {"ok": True}


# --- workspace files & history -------------------------------------------------------
@app.get("/api/files")
def list_files() -> list[str]:
    skip = {".git", ".proxer", ".terraform"}
    out = []
    for p in sorted(WORKSPACE.rglob("*")):
        rel = p.relative_to(WORKSPACE)
        if p.is_file() and not (set(rel.parts) & skip) and p.name != "secrets.yml" and ".tfstate" not in p.name:
            out.append(rel.as_posix())
    return out


@app.get("/api/files/content")
def file_content(path: str) -> dict:
    p = (WORKSPACE / path).resolve()
    if WORKSPACE not in p.parents or not p.is_file() or p.name == "secrets.yml" or ".git" in p.parts \
            or ".proxer" in p.parts:
        raise HTTPException(404, "file not found")
    return {"path": path, "content": p.read_text(errors="replace")}


@app.get("/api/history")
def history() -> list[dict]:
    return store.history()


# --- jobs ----------------------------------------------------------------------
class JobIn(BaseModel):
    action: Action
    target: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)


@app.post("/api/jobs")
def start_job(body: JobIn, request: Request) -> dict:
    """Start a run. Actions: plan, apply, deploy (apply + configure), configure, check (modules in
    check mode), destroy, drift, image-build (target = image id), power (target = VM,
    options.action = start|stop|shutdown|reboot|reset), updates (check pending apt/docker updates;
    target = VM or all), upgrade (target = VM, or options.all = true; options: apt, docker,
    stacks = [names] or null for all, prune, reboot). apply options: allow_destroy, allow_replace."""
    source = "api" if getattr(request.state, "actor", None) else "ui"
    try:
        return runner.submit(body.action, body.target, body.options, source=source).summary()
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e


@app.get("/api/jobs")
def list_jobs() -> list[dict]:
    return sorted((j.summary() for j in runner.jobs.values()), key=lambda j: -j["created"])


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = runner.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return job.to_json()


@app.get("/api/jobs/{job_id}/stream")
async def stream_job(job_id: str) -> StreamingResponse:
    """Server-Sent Events: `data:` log lines, `event: ev` structured events, `event: done` at the end."""
    job = runner.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")

    async def events():
        sent = evs = 0
        last = time.monotonic()
        while True:
            while sent < len(job.lines):
                yield f"data: {job.lines[sent]}\n\n"
                sent += 1
            while evs < len(job.events):
                yield f"event: ev\ndata: {json.dumps(job.events[evs])}\n\n"
                evs += 1
            if job.status in ("succeeded", "failed") and sent >= len(job.lines):
                yield f"event: done\ndata: {job.status}\n\n"
                return
            if time.monotonic() - last > 15:
                yield ": keep-alive\n\n"
                last = time.monotonic()
            await asyncio.sleep(0.25)

    return StreamingResponse(events(), media_type="text/event-stream")

# --- web UI --------------------------------------------------------------------
if STATIC_DIR.exists():
    app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> FileResponse:
        if full_path.startswith("api/"):
            raise HTTPException(404)
        return FileResponse(STATIC_DIR / "index.html")


def run() -> None:
    """Kept for older entry points; `proxer` now goes through proxer.cli."""
    from .cli import main

    raise SystemExit(main(["serve"]))
