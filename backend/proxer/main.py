"""Proxer HTTP API + static web UI."""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .catalog import load_catalog
from .jobs import Action, JobRunner
from .models import VM, Settings
from .proxmox import ProxmoxError, StatusReport, StatusService
from .render import UnknownTemplate, preview_vm, render_workspace
from .store import Store

WORKSPACE = Path(os.environ.get("PROXER_WORKSPACE", "./workspace")).resolve()
SECRETS_ENV = Path(os.environ.get("PROXER_SECRETS", "/etc/proxer/secrets.env"))
STATIC_DIR = Path(os.environ.get("PROXER_STATIC", Path(__file__).parent / "static"))

store = Store(WORKSPACE)
status = StatusService(SECRETS_ENV)


def rerender() -> list[str]:
    return render_workspace(store.root, store.load_settings(), store.list_vms(),
                            store.load_outputs(), store.load_secrets())


def after_apply(outputs: dict) -> None:
    store.save_outputs(outputs)
    status.clear()
    rerender()
    store.commit("proxer: update inventory after apply")


runner = JobRunner(WORKSPACE, prepare=rerender, after_apply=after_apply, secrets_env=SECRETS_ENV)


@asynccontextmanager
async def lifespan(_: FastAPI):
    store.init()
    rerender()
    store.commit("proxer: render workspace")
    yield


app = FastAPI(title="Proxer", version=__version__, lifespan=lifespan)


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
            "secrets_file": str(SECRETS_ENV), "secrets_present": SECRETS_ENV.exists()}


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
        return preview_vm(vm, store.load_settings())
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
    import uvicorn

    uvicorn.run("proxer.main:app", host=os.environ.get("PROXER_HOST", "0.0.0.0"),
                port=int(os.environ.get("PROXER_PORT", "8080")))
