"""Proxer HTTP API + static web UI."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .auth import COOKIE, MIN_PASSWORD, SESSION_TTL, Auth, LoginLimiter
from .catalog import load_catalog
from .config import (
    AUTH_DISABLED,
    PASSWORD_FILE,
    SECRETS_ENV,
    SESSION_KEY_FILE,
    SSH_KEY,
    STATIC_DIR,
    WORKSPACE,
    proxer_public_key,
)
from .doctor import run_checks
from .jobs import Action, JobRunner
from .models import VM, Settings
from .proxmox import ProxmoxError, StatusReport, StatusService
from .render import UnknownTemplate, preview_vm, render_workspace
from .store import Store

store = Store(WORKSPACE)
status = StatusService(SECRETS_ENV)
auth = Auth(PASSWORD_FILE, SESSION_KEY_FILE)
limiter = LoginLimiter()


def rerender() -> list[str]:
    return render_workspace(store.root, store.load_settings(), store.list_vms(),
                            store.load_outputs(), store.load_secrets(), proxer_key=proxer_public_key())


def after_apply(outputs: dict) -> None:
    store.save_outputs(outputs)
    status.clear()
    rerender()
    store.commit("proxer: update inventory after apply")


def after_destroy() -> None:
    store.save_outputs({})
    status.clear()
    rerender()
    store.commit("proxer: clear inventory after destroy")


runner = JobRunner(WORKSPACE, prepare=rerender, after_apply=after_apply, secrets_env=SECRETS_ENV,
                   after_destroy=after_destroy)


@asynccontextmanager
async def lifespan(_: FastAPI):
    store.init()
    rerender()
    store.commit("proxer: render workspace")
    runner.load()
    yield


app = FastAPI(title="Proxer", version=__version__, lifespan=lifespan)

PUBLIC_API = {"/api/auth/login", "/api/auth/status", "/api/health"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _same_origin(request: Request) -> bool:
    """Reject cross-site writes (CSRF). Browsers always send Origin on POST/PUT/DELETE."""
    origin = request.headers.get("origin")
    if origin is None or request.method in SAFE_METHODS:
        return True
    host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    return origin.split("://", 1)[-1].rstrip("/") == host


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/"):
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


def _save_and_commit(message: str) -> None:
    try:
        rerender()
    except UnknownTemplate as e:
        raise HTTPException(422, str(e)) from e
    store.commit(message)


# --- meta ----------------------------------------------------------------------
@app.get("/api/info")
def info() -> dict:
    return {"version": __version__, "workspace": str(WORKSPACE),
            "secrets_file": str(SECRETS_ENV), "secrets_present": SECRETS_ENV.exists(),
            "ssh_public_key": proxer_public_key()}


@app.get("/api/catalog")
def catalog() -> list[dict]:
    return [a.model_dump() for a in load_catalog().values()]


# --- settings ------------------------------------------------------------------
@app.get("/api/settings")
def get_settings() -> Settings:
    return store.load_settings()


@app.put("/api/settings")
def put_settings(s: Settings) -> Settings:
    store.save_settings(s, commit=False)
    status.clear()
    _save_and_commit("proxer: update settings")
    return s


# --- vms -----------------------------------------------------------------------
class VMOut(BaseModel):
    vm: VM
    secrets_set: list[str]
    address: str | None


def _vm_out(vm: VM) -> VMOut:
    out = store.load_outputs().get(vm.name) or {}
    addr = vm.network.address.split("/")[0] if vm.network.mode == "static" and vm.network.address else out.get("ipv4")
    return VMOut(vm=vm, secrets_set=store.secret_keys(vm.name), address=addr)


@app.get("/api/vms")
def list_vms() -> list[VMOut]:
    return [_vm_out(vm) for vm in store.list_vms()]


@app.get("/api/vms/{name}")
def get_vm(name: str) -> VMOut:
    vm = store.get_vm(name)
    if not vm:
        raise HTTPException(404, "VM not found")
    return _vm_out(vm)


@app.put("/api/vms/{name}")
def put_vm(name: str, vm: VM) -> VMOut:
    if vm.name != name:
        raise HTTPException(400, "name in path and body differ (renaming is not supported yet)")
    if vm.template not in store.load_settings().templates:
        raise HTTPException(422, f"unknown template '{vm.template}'")
    if vm.network.mode == "static" and not vm.network.address:
        raise HTTPException(422, "static network needs an address in CIDR form")
    for other in store.list_vms():
        if other.name == name:
            continue
        if vm.vmid and other.vmid == vm.vmid:
            raise HTTPException(422, f"VM ID {vm.vmid} is already used by {other.name}")
        if vm.network.mode == "static" and other.network.mode == "static" and \
                (other.network.address or "").split("/")[0] == vm.network.address.split("/")[0]:  # type: ignore[union-attr]
            raise HTTPException(422, f"address {vm.network.address} is already used by {other.name}")
    existed = store.get_vm(name) is not None
    store.save_vm(vm)
    _save_and_commit(f"proxer: {'update' if existed else 'add'} vm {name}")
    return _vm_out(store.get_vm(name))  # type: ignore[arg-type]


@app.delete("/api/vms/{name}")
def delete_vm(name: str) -> dict:
    if not store.delete_vm(name):
        raise HTTPException(404, "VM not found")
    _save_and_commit(f"proxer: remove vm {name}")
    return {"ok": True}


@app.post("/api/preview")
def preview(vm: VM) -> dict[str, str]:
    try:
        return preview_vm(vm, store.load_settings(), proxer_public_key())
    except UnknownTemplate as e:
        raise HTTPException(422, str(e)) from e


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


# --- IaC files & history ---------------------------------------------------------
@app.get("/api/files")
def list_files() -> list[str]:
    skip = {".git", ".proxer", ".terraform"}
    out = []
    for p in sorted(WORKSPACE.rglob("*")):
        rel = p.relative_to(WORKSPACE)
        if p.is_file() and not (set(rel.parts) & skip) and p.name != "secrets.yml" and not p.name.endswith(".tfstate"):
            out.append(rel.as_posix())
    return out


@app.get("/api/files/content")
def file_content(path: str) -> dict:
    p = (WORKSPACE / path).resolve()
    if WORKSPACE not in p.parents or not p.is_file() or p.name == "secrets.yml" or ".git" in p.parts:
        raise HTTPException(404, "file not found")
    return {"path": path, "content": p.read_text(errors="replace")}


@app.get("/api/history")
def history() -> list[dict]:
    return store.history()


# --- jobs ----------------------------------------------------------------------
class JobIn(BaseModel):
    action: Action


@app.post("/api/jobs")
def start_job(body: JobIn) -> dict:
    try:
        return runner.submit(body.action).summary()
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
    return {**job.summary(), "log": job.lines}


@app.get("/api/jobs/{job_id}/stream")
async def stream_job(job_id: str) -> StreamingResponse:
    job = runner.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")

    async def events():
        sent = 0
        while True:
            while sent < len(job.lines):
                yield f"data: {job.lines[sent]}\n\n"
                sent += 1
            if job.status in ("succeeded", "failed") and sent >= len(job.lines):
                yield f"event: done\ndata: {job.status}\n\n"
                return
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
