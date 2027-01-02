"""Proxer HTTP API + static web UI. The UI uses only this API; so can scripts and AIs."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, asynccontextmanager, closing, contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any

import yaml
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import ClientDisconnect

from . import __version__, auditlog, connectionchecks, deployedapps, labmap, logs
from .access import Access, AccessDenied, Machines, changed_fields, check_request, check_run, need, run_machines
from .access_api import register as register_access
from .ai import intro
from .ai.api import register as register_ai
from .ai.chat import Chats
from .ai.here import Here
from .ai.model import Model
from .ai.switch import Switch as AiSwitch
from .apps_api import AppIn
from .apps_api import register as register_apps
from .audit_api import register as register_audit
from .auth import (
    COOKIE,
    MAX_PASSWORD,
    MIN_PASSWORD,
    OWNER,
    ROLE_SCOPE,
    ROLES,
    SESSION_TTL,
    Auth,
    LoginLimiter,
    LoginRefused,
    TokenStore,
    validate_password,
)
from .backup import lock_workspace
from .backups_api import register as register_backups
from .capacity import Capacity
from .certificates_api import register as register_certificates
from .checks import Checks
from .config import (
    AUTH_DISABLED,
    BACKUP_PASSPHRASE_FILE,
    CONFIG_DIR,
    GIT_SYNC_DIR,
    MACHINE_GROUPS_FILE,
    NOTES_GIT_COPY,
    NOTES_GIT_DIR,
    OIDC_FILE,
    PASSWORD_FILE,
    SECRETS_ENV,
    SESSION_KEY_FILE,
    SSH_KEY,
    STATIC_DIR,
    TOKENS_FILE,
    VAULT_KEY_FILE,
    WORKSPACE,
    proxer_public_key,
)
from .connectionchecks import ConnectionMonitor
from .dashboard import register as register_dashboard
from .deletions import FILE_NAME as DELETIONS_FILE
from .deletions import Approved, Deletions, Judge, approved
from .deletions_api import register as register_deletions
from .dns_api import register as register_dns
from .doctor import run_checks
from .documentation_api import Pages
from .documentation_api import register as register_documentation
from .drafts import register as register_drafts
from .energy import Energy
from .energy_api import register as register_energy
from .energy_api import users_of as energy_users
from .engine import EngineError, containers, restore
from .engine import dns as dns_engine
from .engine import nas as nas_engine
from .engine import proxy as proxy_engine
from .engine.appsets import APP_SECRETS, AppSet, AppSetError, helper_info
from .engine.backupjobs import BackupJobs
from .engine.backups import rule_clashes, rules_of
from .engine.certs import deploy_again, start_pending_deploys
from .engine.cron import validate as validate_cron
from .engine.declared import change_step
from .engine.hosts import bootstrap_script
from .engine.modules import (
    Module,
    base_id,
    check_inputs,
    check_lines,
    dump_module,
    load_module,
    order_modules,
    place_warnings,
    plan_lines,
    resolve_inputs,
    same_copies,
    vm_context,
)
from .engine.service import Engine
from .engine.steps import STEP_SCHEMA
from .engine.vms import adopt, desired_state, spec_field
from .gitsync import GitSync
from .gitsync_api import register as register_gitsync
from .grants import ANY, names_in_inputs, secret_calls
from .history_api import register as register_history
from .hosts_api import register as register_hosts
from .hub import Hub, needed_by
from .hub_api import register as register_hub
from .image_api import register as register_images
from .import_api import register as register_import
from .integrations import IntegrationError
from .ipam import Ipam, IpamError
from .ipam_api import register as register_ipam
from .jobs import DONE, Action, Job, JobBusy, JobRunner
from .kiosk import Link as KioskLink
from .kiosk import register as register_kiosk
from .logos import Logos
from .machines_api import register as register_machines
from .mcp import McpServer, asgi_call
from .mcp import _error as mcp_error
from .models import (
    DECLARING,
    DEFAULT_CONTAINER_TEMPLATE,
    GONE_JOB_FIELDS,
    GONE_SETTINGS,
    ID_RE,
    INTEGRATION_ACTIONS,
    NODE_RE,
    RESERVED_NAMES,
    SERVICE_USER,
    VM,
    App,
    Baseline,
    Certificate,
    Dashboard,
    DiscordChannel,
    EnergyConfig,
    Host,
    HostScope,
    Image,
    Integration,
    JobDef,
    Machine,
    ModuleSelection,
    PipelineStep,
    Settings,
    Subnet,
    gone_fields,
)
from .nas_api import register as register_nas
from .needs import Needs
from .notesfolder import NotesFolderWriter
from .notesgit import NotesRepo
from .notifications import Message, Notifier, channel_secrets
from .notifications_api import check_channels, check_removed
from .notifications_api import register as register_notifications
from .notify import (
    NotifyError,
    check_webhook,
)
from .oidc import Oidc
from .oidc_api import register as register_oidc
from .onepassword import Sync as OnePasswordSync
from .onepassword_api import register as register_onepassword
from .onepassword_looks import Looks
from .own_backup_api import register as register_own_backup
from .ownconfig import FILE_NAME as OWN_CONFIG
from .ownconfig import OwnConfig
from .ownconfig_api import register as register_own_config
from .pagesecrets import SecretCheck
from .pipelines import HookLimiter, TriggerTokens, resolve_params, scope_preview, substitute
from .proxmox import ProxmoxError, StatusReport, StatusService
from .proxy_api import register as register_proxy
from .proxy_api import store_certificates
from .restart import Restarter
from .restore_api import register as register_restore
from .rollout import rollout_preview
from .scheduler import Scheduler, next_runs
from .selfupdate import CannotUpdate, ReleaseWatch, SelfUpdate
from .servicechecks import ServiceMonitor
from .sizing import Sizing, SizingMonitor
from .sizing import register as register_sizing
from .states import States
from .store import (
    BASELINE_SECRETS,
    FILE_NAME_RE,
    INPUTS_PREFIX,
    JOB_SECRETS,
    Change,
    Store,
    editable_file,
    input_secret_name,
    visible_path,
)
from .summary import Collector, DailySummaries
from .summary import register as register_summary
from .updatecheck import ASKED_SECONDS, UpdateCheck
from .updatecheck import Paths as UpdatePaths
from .usage import SUBJECTS, Node, Usage
from .variables import collect as collect_variables
from .variables import module_texts, yaml_strings
from .variables import vault_refs as module_vault_refs
from .vault import (
    CHARSETS,
    DEFAULT_ENV,
    KINDS,
    MODULES_ENV,
    Principal,
    Vault,
    VaultError,
    access_level,
    allows,
    entry_level,
    generate_password,
    generate_ssh_key,
    owner_of,
    valid_name,
)
from .webcert import WebCert
from .whatruns import WhatRuns
from .widgets import Widgets

log = logging.getLogger(__name__)
INSTANCE = secrets.token_hex(8)  # of this process

vault = Vault(WORKSPACE / ".proxer" / "vault.enc", VAULT_KEY_FILE)
store = Store(WORKSPACE, vault=vault)
status = StatusService(SECRETS_ENV)
auth = Auth(PASSWORD_FILE, SESSION_KEY_FILE)
tokens = TokenStore(TOKENS_FILE)
limiter = LoginLimiter()


def _is_admin(subject: str) -> bool:
    kind, _, name = subject.partition(":")
    return auth.role(name) == "admin" if kind == "user" else \
        any(t["name"] == name and t["scope"] == "admin" for t in tokens.list())


access = Access(MACHINE_GROUPS_FILE, _is_admin)
oidc = Oidc(OIDC_FILE, auth._sign)
auth.sso_issuer = oidc.issuer
engine = Engine(store, status, SSH_KEY, proxer_public_key)
needs = Needs(engine, BACKUP_PASSPHRASE_FILE)
ipam = Ipam(store, lambda: status.client(store.load_settings()), engine.known_vmids)
capacity = Capacity(store, engine, ipam)
# The workspace's mirror in a private git repository: pushed in the background after every commit.
gitsync = GitSync(WORKSPACE, GIT_SYNC_DIR, WORKSPACE / ".proxer" / "git-sync.json",
                  lambda: store.load_settings().git_remote)
audit = auditlog.AuditLog(WORKSPACE / ".proxer" / auditlog.FILE_NAME)


def _on_commit() -> None:
    gitsync.notify()
    notes_folder.notify()
    # Made for a request: its line in the audit log names the commit.
    if auditlog.origin.get() is not None and not store.catching_up:
        auditlog.committed(store.head())


store.on_commit = _on_commit
trigger_tokens = TriggerTokens(WORKSPACE / ".proxer" / "job-tokens.json")
hook_limiter = HookLimiter()


def after_job(job) -> None:
    status.clear()
    store.commit(f"proxer: after {job.action}" + (f" {job.target}" if job.target else ""))
    notes_folder.notify()  # what is not rolled out any more is in no commit


DISCORD_TRANSPORT = None  # tests put an httpx.MockTransport here
runner = JobRunner(WORKSPACE, engine, after=after_job, notify=lambda *run: notifier.run_ended(*run))
runner.access = access.machines
runner.allowed = lambda actor: _may_start_runs(actor)
runner.on_started, runner.on_ended = audit.run_started, audit.run_ended
scheduler = Scheduler(store, runner)
hub = Hub(store)
notifier = Notifier(store, vault, runs=runner.all, discord_transport=lambda: DISCORD_TRANSPORT)
engine.on_drift = notifier.drift_checked
engine.on_updates = notifier.updates_checked
engine.on_new_findings = notifier.new_findings
engine.on_services = notifier.services_changed
monitor = ServiceMonitor(store, engine, runner)
monitor.on_changes = notifier.services_changed
# The documentation in a folder on a machine or in a git repository, written in the background after every commit
# and every run.
documentation_pages = Pages(store, engine.open, status.token)
notes_folder = NotesFolderWriter(store, engine, documentation_pages.build, NotesRepo(NOTES_GIT_COPY, NOTES_GIT_DIR),
                                 busy=monitor.worked_on)
notes_folder.on_failure = notifier.documentation_failed
onepassword = OnePasswordSync(vault, WORKSPACE / ".proxer" / "onepassword.json")
onepassword.looks = Looks(store)
onepassword.on_pulled = notes_folder.notify
onepassword.on_failure = notifier.onepassword_failed


def _on_secret() -> None:
    notes_folder.notify()  # a page may hold the value of a new entry
    onepassword.notify()


vault.on_change = _on_secret
connection_monitor = ConnectionMonitor(store, engine, runner)
sizing_monitor = SizingMonitor(store, engine, monitor.worked_on)
connection_monitor.on_changes = notifier.connections_changed
scheduler.on_missed = notifier.schedule_missed
gitsync.on_failure = notifier.git_failed


def _certificate_deploys() -> None:
    """The deploy job of certificates that were issued or renewed (engine/certs.py)."""
    start_pending_deploys(store, runner)


def _runner_free() -> None:
    """A run has ended: what follows from it, then a schedule that waits longer than the runs in the queue."""
    _certificate_deploys()
    scheduler.run_ended()


runner.idle = _runner_free
runner.still_due = scheduler.still_due
scheduler.idle_hooks.append(_certificate_deploys)
scheduler.idle_hooks.append(runner.look_again)  # the limit in the settings may be higher by now
backup_jobs = BackupJobs(engine)
scheduler.idle_hooks.append(backup_jobs.tick)  # the backup jobs in Proxmox follow the job definitions
scheduler.idle_hooks.append(lambda: hub.refresh_if_due())  # the hub indexes, every hub.refresh_hours


def _pin_endpoint() -> None:
    """Installs from before 0.3 have no endpoint next to the token: bind it to today's endpoint once."""
    try:
        if status.token() and not status.pinned_endpoint() and SECRETS_ENV.exists():
            status.pin(endpoint=store.load_settings().proxmox_endpoint)
    except (OSError, ValueError) as e:
        log.warning("could not bind the Proxmox token to its endpoint: %s", e)


def _apply_log_level() -> None:
    """The workspace setting wins over PROXER_LOG_LEVEL; an unreadable proxer.yaml keeps the default."""
    try:
        logs.set_level(store.load_settings().log_level)
    except Exception as e:  # noqa: BLE001 - logging must come up whatever the workspace looks like
        log.warning("cannot read the log level from the settings: %s", type(e).__name__)


def _resume_rename() -> None:
    """Finish a rename that was cut off, before anything reads the workspace or can run."""
    try:
        renamer.resume()
    except Exception:  # Proxer must start: until it is finished it only reads (renamer.blocked)
        log.exception("the interrupted rename of a machine is not finished: %s", renamer.blocked())


def _resume_restores() -> None:
    """Finish the restores Proxmox went on with while Proxer was stopped, before anything else can run."""
    for note in restore.interrupted(store.state_dir):
        name, volid = note["machine"], note["backup"]["volid"]
        if store.try_machine(name) is None:
            log.warning("the interrupted restore of %s is not finished: it is not in the spec any more", name)
            continue
        try:
            runner.submit("vm-restore", name, {"backup": volid, "allow_overwrite": True}, source=restore.RESUME)
            log.warning("the restore of %s was interrupted by a restart: going on with it", name)
        except (JobBusy, ValueError) as e:  # one at a time; the next one has its turn at the next start
            log.warning("the interrupted restore of %s is not finished now: %s", name, e)


@asynccontextmanager
async def lifespan(_: FastAPI):
    if not logs.configured():  # started without `proxer serve` (uvicorn proxer.main:app, tests)
        logs.setup()
    in_use = lock_workspace(WORKSPACE)  # `proxer restore` refuses to replace it under a running service
    vault.init()
    store.init()
    _apply_log_level()
    log.info("Proxer %s starting: workspace %s, log level %s", __version__, WORKSPACE, logs.current_level())
    if AUTH_DISABLED:
        log.warning("PROXER_AUTH is off: every request is treated as the admin. Only safe behind a "
                    "reverse proxy that does the login.")
    if not auth.configured and not AUTH_DISABLED:
        log.warning("no admin password set yet: run `proxer passwd`")
    runner.load()
    _resume_rename()
    if not renamer.blocked():  # half of a rename is no state to keep
        store.commit("proxer: update workspace")
    _pin_endpoint()
    for kind, broken in (("vms", store.broken_vms()), ("hosts", store.broken_hosts()),
                         ("images", store.broken_images()),
                         ("jobs", store.broken_jobdefs()), ("integrations", store.broken_integrations()),
                         ("certificates", store.broken_certificates()), ("subnets", store.broken_subnets()),
                         ("apps", store.broken_apps())):
        for name, why in broken.items():  # the name already carries its folder (vms/x.yaml)
            log.warning("%s: %s does not load and is ignored: %s", kind, name, str(why)[:300])
    _resume_restores()
    if engine.open.half_made():  # a run was interrupted while Proxmox made a machine
        threading.Thread(target=engine.tidy_half_made, daemon=True).start()
    for job in runner.all():  # by the run the certificate waits for, whoever started that first
        if job.interrupted_in_queue:
            deploy_again(store, job)
    scheduler.start()
    monitor.start()
    connection_monitor.start()
    sizing_monitor.start()
    engine.restores.start()
    gitsync.start()
    onepassword.start()
    notes_folder.start()
    logos.start()
    for job in runner.interrupted:  # failed while nobody was there to say so
        if not (job.never_started and job.source in ("schedule", "certificate")):  # those start again
            notifier.run_ended(job, None, "failed")
    audit.close_open(runner.jobs)
    deletions.start()
    ai = store.load_settings().ai
    threading.Thread(target=ai_switch.here.start, args=(ai.enabled and not ai.machine, ai.keep_loaded),
                     daemon=True).start()
    log.info("ready: %d VMs, %d hosts, %d images, %d job definitions, %d saved runs", len(store.list_vms()),
             len(store.list_hosts()),
             len(store.list_images()), len(store.list_jobdefs()), len(runner.jobs))
    yield
    scheduler.stop()
    monitor.stop()
    connection_monitor.stop()
    sizing_monitor.stop()
    engine.restores.stop()
    gitsync.stop()
    onepassword.stop()
    notes_folder.stop()
    logos.stop()
    notifier.flush(5)
    if in_use is not None:
        os.close(in_use)
    log.info("Proxer stopped")


app = FastAPI(title="Proxer", version=__version__, lifespan=lifespan,
              docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None,
              description="Everything the Proxer UI does. Authenticate with the session cookie or "
                          "`Authorization: Bearer <token>` (create one with `proxer token create NAME`).")

MAX_BODY = 8 * 2**20  # the largest real request is a module with its files
PUBLIC_API = {"/api/auth/login", "/api/auth/status", "/api/health", "/api/auth/oidc/login",
              "/api/auth/oidc/callback", "/api/kiosk"}  # the last one checks the key of the lasting link itself
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# POSTs that change nothing: a read-only token may use them.
READ_ONLY_POSTS = {"/api/preview", "/api/plan/preview", "/api/secrets/generate", "/api/job-defs/preview-hosts",
                   "/api/cron/preview", "/api/images/preview", "/api/hub/refresh", "/api/apps/preview",
                   "/api/app-sets/check", "/api/image-updates/preview", "/api/ai/chat", "/api/ai/chat/new",
                   "/api/ai/chat/warm"}
# Authenticated by the job's own trigger token, not a session (see hook_job).
HOOKS = "/api/hooks/"
KIOSK_LOGOS = "/api/kiosk/logos/"  # they check the key of the lasting link, like /api/kiosk
# The UI's own security headers. Swagger UI (/api/docs) loads its JS and CSS from a CDN, so it gets none.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                               "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
}


def _admin_only(method: str, path: str) -> bool:
    """Endpoints that can hand out or redirect credentials: admins (role or token scope) only."""
    # .../manage puts a VM that Proxer did not build under its control (the `proxer` tag): from then on
    # it can be changed, stopped and destroyed through Proxer.
    return path.startswith(("/api/tokens", "/api/users", "/api/logs", "/api/audit", "/api/notifications",
                            "/api/machine-groups", "/api/oidc", "/api/onepassword", "/api/own-config", "/api/update/",
                            "/api/dashboard/link", "/api/ai/on", "/api/ai/off", "/api/ai/keep")) or \
        (path.startswith("/api/vms/") and path.endswith("/manage") and path.count("/") == 4) or \
        (path == "/api/settings" and method not in SAFE_METHODS) or \
        (path.startswith(("/api/git-remote", "/api/documentation/folder")) and method not in SAFE_METHODS) or \
        path in ("/api/own-backup/target", "/api/summary/send") or \
        (path == "/api/backups/proxmox-jobs" and method not in SAFE_METHODS) or \
        (path.startswith("/api/app-sets/") and path.endswith("/submit")) or \
        (path.startswith("/api/secret-envs") and (method not in SAFE_METHODS or path.endswith(("/subjects", "/uses"))))


def _persons_only(method: str, path: str) -> bool:
    """What no API token may do, whatever its scope. Who decides what agents may read is not an agent; and while two
    vaults are in use, a token must not make itself a login that reads the other one."""
    if method in SAFE_METHODS:
        return False
    return path.startswith("/api/onepassword") and path != "/api/onepassword/sync" or \
        path.startswith(("/api/users", "/api/oidc")) and vault.split


# The secret store decides itself, per environment, who may list, read or write (see vault.access_level). Only a
# token with scope "read" is held to reading here, whatever an environment grants it.
SECRET_PATHS = ("/api/secrets", "/api/secret-envs", "/api/secret-approvals")
# A token with scope "secrets" (AI agents, CI) reaches only these.
SECRETS_SCOPE_PATHS = (*SECRET_PATHS, "/api/auth/me", "/api/deletions")
# The MCP server: every scope may talk to it; each tool call is checked again as the REST call it is.
MCP_PATH = "/api/mcp"


def _scope_allows(scope: str, method: str, path: str, token: bool = True) -> bool:
    """``scope``: a token's scope, or the scope of a user's role (admin, write, read)."""
    if scope == "admin" or path == MCP_PATH:
        return True
    if scope == "secrets":
        return token and path.startswith(SECRETS_SCOPE_PATHS) and not _admin_only(method, path)
    if _admin_only(method, path):
        return False
    if token and scope == "read" and path.startswith(SECRET_PATHS) and method not in SAFE_METHODS:
        return path in READ_ONLY_POSTS or method == "POST" and path.endswith("/reveal")
    if path.startswith(SECRET_PATHS) or path in ("/api/auth/password", "/api/auth/me", "/api/auth/logout"):
        return True
    if path.startswith("/api/deletions/") and not token:
        return True  # it asks for the right to do what waits (deletions_api.py)
    if path.startswith("/api/import"):  # shows VMs that are not in the spec: not for read-only accounts
        return scope == "write"
    if path.startswith("/api/integrations/") and "/proxy/" in path:  # they log in at the proxy and read it
        return scope == "write"
    return scope == "write" or method in SAFE_METHODS or path in READ_ONLY_POSTS


def _may_start_runs(actor: str | None) -> bool:
    """Whether an account exists and may start runs now, by the rule for its requests. Anything that is not an
    account (a schedule, a trigger token) was let in by its own rule."""
    kind, _, name = (actor or "").partition(":")
    if AUTH_DISABLED or kind not in ("user", "token"):
        return True
    if kind == "user":
        role = auth.role(name)
        return role is not None and _scope_allows(ROLE_SCOPE[role], "POST", "/api/jobs", token=False)
    found = next((t for t in tokens.list() if t["name"] == name), None)
    return found is not None and not (found["expires"] and float(found["expires"]) < time.time()) \
        and _scope_allows(found["scope"], "POST", "/api/jobs")


def _same_origin(request: Request) -> bool:
    """Reject cross-site writes (CSRF). Browsers always send Origin on POST/PUT/DELETE."""
    origin = request.headers.get("origin")
    if origin is None or request.method in SAFE_METHODS:
        return True
    hosts = {request.headers.get("host", "")}
    # X-Forwarded-Host counts only when a reverse proxy was configured: anyone can send the header.
    if os.environ.get("PROXER_FORWARDED_ALLOW_IPS"):
        hosts.add(request.headers.get("x-forwarded-host", ""))
    return origin.split("://", 1)[-1].rstrip("/") in hosts - {""}


def _bearer(request: Request) -> str | None:
    h = request.headers.get("authorization", "")
    return h[7:].strip() if h.lower().startswith("bearer ") else None


@app.exception_handler(JobBusy)
async def _job_busy(request: Request, exc: JobBusy) -> JSONResponse:
    """409 like before, plus the job that is in the way, so a client can link to it."""
    j = exc.job
    running = {"id": j.id, "action": j.action, "target": j.target} if j and _shows_run(request, j) else None
    return JSONResponse({"detail": str(exc), "job": running}, status_code=409)


@app.exception_handler(IpamError)
async def _ipam_error(request: Request, exc: IpamError) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=exc.status)


@app.exception_handler(AccessDenied)
async def _access_denied(request: Request, exc: AccessDenied) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=403)


def _machines(request: Request) -> Machines:
    """The machines this request is limited to, with its rights on them; None: not limited (access.py)."""
    return getattr(request.state, "machines", None)


def _sees(request: Request) -> Callable[[str | None], bool]:
    """Whether this request may see a machine: for every answer that lists or names machines."""
    machines = _machines(request)
    return lambda name: machines is None or name in machines


def _shows_run(request: Request, job: Job) -> bool:
    """A run is visible to whoever may see every machine it works on."""
    machines = _machines(request)
    return machines is None or (job.machines is not None and all(n in machines for n in job.machines))


def _run_out(request: Request, job: Job, full: bool = False) -> dict:
    """A run as the API shows it. While it waits: its ``position`` in the queue (1 = first), ``waits_for``, the run it
    waits for (None: only for room), and ``waits_why`` (both None when this account may not see that run)."""
    place = runner.place(job)
    front = place[1] if place else None
    return {**(job.to_json() if full else job.summary()), "position": place[0] if place else None,
            "waits_for": {"id": front.id, "action": front.action, "target": front.target}
            if front and _shows_run(request, front) else None,
            "waits_why": place[2] if place and (front is None or _shows_run(request, front)) else None}


def _run(request: Request, job_id: str) -> Job:
    job = runner.jobs.get(job_id)
    if not job or not _shows_run(request, job):
        raise HTTPException(404, "job not found")
    return job


@app.middleware("http")
async def require_login(request: Request, call_next):
    response = await _guard(request, call_next)
    if not request.url.path.startswith(("/api/docs", "/api/openapi.json")):
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
    if request.url.scheme == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    change: Change | None = getattr(request.state, "change", None)
    if change is not None and response.status_code < 400:
        response.headers[COMMIT_HEADER] = "pending" if change.pending else change.commit or "unchanged"
    return response


@app.middleware("http")
async def log_requests(request: Request, call_next):
    """The audit log's line for the request, around everything else that answers it (see auditlog.py)."""
    outer = auditlog.origin.get()
    if (sent := approved.get()) is not None:
        o = auditlog.Origin(sent.via, outer.client if outer else None, approved=f"approved by {sent.by}")
    elif outer is not None and outer.via in ("mcp", "chat"):  # a tool call, or a card of the chat
        o = auditlog.Origin(outer.via, outer.client)
    else:
        via = "hook" if request.url.path.startswith(HOOKS) else "api" if _bearer(request) is not None else "ui"
        o = auditlog.Origin(via, request.client.host if request.client else None)
    reset = auditlog.origin.set(o)
    try:
        response = await _logged(request, call_next)
    finally:
        auditlog.origin.reset(reset)
    actor = getattr(request.state, "actor", None)
    if actor is None and AUTH_DISABLED and _same_origin(request):
        actor = f"user:{OWNER}"  # a reverse proxy did the login
    audit.request(o, request.method, request.url.path, response.status_code, actor)
    return response


async def _logged(request: Request, call_next) -> Response:
    """One line per API request (outermost, so it also sees what the login guard refuses): who, what,
    status, how long. Never the query string, headers or bodies. Reads that succeed are debug (the UI
    polls a lot), changes are info, refusals and server errors are warnings or errors."""
    path = request.url.path
    t0 = time.monotonic()
    try:
        response = await call_next(request)
    except ClientDisconnect:  # gone (or cut off by BodyLimit) while an endpoint read the body itself
        log.debug("%s %s: the request body ended early", request.method, path)
        return Response(status_code=400)
    except Exception:  # nothing may leave without a trace and a clean answer
        log.exception("%s %s failed with an unhandled error (%s)", request.method, path,
                      getattr(request.state, "actor", None) or "-")
        return JSONResponse({"detail": "Internal error. The Proxer log has the details "
                                       "(System log in the UI, or `journalctl -u proxer`)."}, status_code=500)
    code = response.status_code
    # static files, the health probe and the log page's own polling would only bury the rest
    if not path.startswith("/api/") or (code < 400 and path in ("/api/health", "/api/logs")):
        return response
    if code >= 500:
        level = logging.ERROR if code == 500 else logging.WARNING
    elif code in (401, 403, 429):
        # the UI asks /api/auth/me and friends before the login: that is not a finding
        level = logging.WARNING if request.method not in SAFE_METHODS or code != 401 else logging.DEBUG
    elif code >= 400 or request.method not in SAFE_METHODS:
        level = logging.INFO
    else:
        level = logging.DEBUG
    if log.isEnabledFor(level):
        client = request.client.host if request.client else "-"
        log.log(level, "%s %s -> %d in %.0f ms (%s, %s)", request.method, path, code,
                (time.monotonic() - t0) * 1000, getattr(request.state, "actor", None) or "anonymous", client)
    return response


class BodyLimit:
    """At most MAX_BODY bytes of request body, whatever the transfer looks like (outermost, plain ASGI).

    A declared length above the limit is refused before anything is read. Without one (or with a wrong one)
    the bytes are counted as they arrive: past the limit the answer is 413, the rest is not read, and the
    endpoint never runs, because the body it waits for ends like one of a client that went away. Nothing is
    buffered here and responses pass through untouched, so streams (SSE) behave as before."""

    def __init__(self, app, max_body: int | None = None) -> None:
        self.app = app
        self.max_body = max_body

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = MAX_BODY if self.max_body is None else self.max_body
        detail = f"request body too large (max {limit // 2**20} MiB)"
        where = f"{scope.get('method', '-')} {scope.get('path', '-')}"

        async def refuse() -> None:
            await JSONResponse({"detail": detail}, status_code=413, headers=SECURITY_HEADERS)(scope, receive, send)

        declared = next((v for k, v in scope.get("headers", []) if k == b"content-length"), b"")
        if declared.isdigit() and int(declared) > limit:
            log.warning("%s refused: body of %s bytes (max %d)", where, declared.decode(), limit)
            await refuse()
            return
        received = 0
        started = refused = False

        async def counted_receive() -> dict:
            nonlocal received, refused
            if refused:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    refused = True
                    log.warning("%s refused: body of more than %d bytes", where, limit)
                    if not started:
                        await refuse()
                    return {"type": "http.disconnect"}  # for the app the request ends here, like a lost client
            return message

        async def guarded_send(message: dict) -> None:
            nonlocal started
            if refused:
                return  # the 413 is out; whatever the app still says about the aborted request is dropped
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        await self.app(scope, counted_receive, guarded_send)


class Compress(GZipMiddleware):
    """Starlette compresses for everybody who names gzip, also in ``gzip;q=0``, which means "not that"."""

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        wants = dict(scope.get("headers") or []).get(b"accept-encoding", b"").decode("latin-1").lower()
        if re.search(r"\bgzip\s*;\s*q=0(\.0*)?\s*(,|$)", wants):
            await self.app(scope, receive, send)
        else:
            await super().__call__(scope, receive, send)


# The UI is 1 MB of text and most of it travels over a home network: a tenth of the time with gzip. Live logs (SSE)
# are left alone by the middleware.
app.add_middleware(Compress, minimum_size=1000, compresslevel=5)
app.add_middleware(BodyLimit)  # added last = outermost: it also covers what the login guard refuses


RENAME_PATH = re.compile(r"/api/machines/[^/]+/rename")


async def _guard(request: Request, call_next):
    path = request.url.path
    request.state.actor = None
    request.state.scope = "admin"
    request.state.user, request.state.role, request.state.token = OWNER, "admin", None
    request.state.machines = None
    if request.method not in ("GET", "HEAD", "OPTIONS") and path.startswith("/api/") and path != "/api/mcp" \
            and not path.startswith("/api/auth/") and not RENAME_PATH.fullmatch(path) and (why := renamer.blocked()):
        return JSONResponse({"detail": why}, status_code=409)
    if path.startswith(HOOKS):
        return await call_next(request)  # the endpoint checks the job's trigger token itself
    if path.startswith("/api/") and (sent := approved.get()) is not None:
        return _as_token(request, sent) or await call_next(request)
    if path.startswith("/api/"):
        bearer = _bearer(request)
        if bearer is not None:
            found = tokens.lookup(bearer)
            if not found:
                return JSONResponse({"detail": "invalid or expired API token"}, status_code=401)
            name, scope = found
            request.state.actor = f"token:{name}"  # known from here on, so a refusal has a name in the logs
            if not _scope_allows(scope, request.method, path):
                return JSONResponse({"detail": f"the token '{name}' has scope '{scope}', which does not allow "
                                               f"{request.method} {path}"}, status_code=403)
            if _persons_only(request.method, path):
                return JSONResponse({"detail": "only a person who is logged in may do this, no API token"},
                                    status_code=403)
            request.state.scope = scope
            request.state.user, request.state.role, request.state.token = None, None, name
            # no cookie involved, so no CSRF check needed
            return _limit(request) or await _hold_deletion(request) or await call_next(request)
        if not _same_origin(request):
            return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        if not AUTH_DISABLED and path not in PUBLIC_API and not path.startswith(KIOSK_LOGOS):
            user = auth.session_user(request.cookies.get(COOKIE))
            role = auth.role(user)
            if not user or not role:
                return JSONResponse({"detail": "login required"}, status_code=401)
            request.state.actor = f"user:{user}"
            scope = ROLE_SCOPE[role]
            if not _scope_allows(scope, request.method, path, token=False):
                return JSONResponse({"detail": f"your role '{role}' does not allow {request.method} {path}"},
                                    status_code=403)
            request.state.scope = scope
            request.state.user, request.state.role = user, role
            if (refused := _limit(request)) is not None:
                return refused
    return await call_next(request)


def _as_token(request: Request, sent: Approved) -> JSONResponse | None:
    """A deletion somebody approved (deletions.py): it runs with the rights its token has now."""
    token = tokens.get(sent.token)
    if token is None or token["created"] != sent.token_created \
            or (request.method, request.scope["path"]) != (sent.method, sent.path) \
            or not _scope_allows(token["scope"], sent.method, sent.path):
        return JSONResponse({"detail": f"the token '{sent.token}' may not do this any more"}, status_code=403)
    st = request.state
    st.actor, st.scope = f"token:{sent.token}", token["scope"]
    st.user, st.role, st.token = None, None, sent.token
    return _limit(request)


def _limit(request: Request) -> JSONResponse | None:
    """The machine groups of whoever sent the request; the answer when they do not allow it."""
    request.state.machines = access.machines(request.state.actor)
    try:
        check_request(request.state.machines, request.method, request.url.path)
    except AccessDenied as e:
        return JSONResponse({"detail": str(e)}, status_code=403)
    return None


def _set_session(response: Response, request: Request, user: str = OWNER, ttl: int = SESSION_TTL) -> None:
    response.set_cookie(COOKIE, auth.issue(user, ttl), max_age=ttl, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https", path="/")


def _principal(request: Request) -> Principal:
    """Who asks, for the secret store's environment rules."""
    st = request.state
    if getattr(st, "token", None):
        return Principal("token", st.token, st.scope)
    return Principal("user", getattr(st, "user", None) or OWNER, getattr(st, "role", None) or "admin")


# --- auth ----------------------------------------------------------------------
class LoginIn(BaseModel):
    username: str = OWNER
    password: str


class PasswordIn(BaseModel):
    current: str
    new: str
    revoke_tokens: bool = False


@app.get("/api/health")
def health() -> dict:
    """The liveness probe. ``instance`` is another one after every start: a page that waits for a restart sees it."""
    return {"ok": True, "instance": INSTANCE}


@app.get("/api/auth/status")
def auth_status(request: Request) -> dict:
    """What the login page needs. ``sso``: the name of the login provider, null when there is none."""
    provider = None if AUTH_DISABLED else oidc.active()
    user = auth.session_user(request.cookies.get(COOKIE))
    return {"auth_enabled": not AUTH_DISABLED, "configured": auth.configured,
            "logged_in": AUTH_DISABLED or user is not None, "user": user,
            "sso": provider.name if provider else None, "min_password": MIN_PASSWORD, "max_password": MAX_PASSWORD}


@app.get("/api/auth/me")
def auth_me(request: Request) -> dict:
    """Who this request is: a user (name, role) or an API token (name, scope). ``machines``: the machines it
    is limited to with its rights on them (read, run, delete), null when it reaches every machine."""
    st = request.state
    limited = _machines(request)
    machines = None if limited is None else {k: sorted(v) for k, v in sorted(limited.items())}
    if getattr(st, "token", None):
        return {"kind": "token", "name": st.token, "role": None, "scope": st.scope, "admin": st.scope == "admin",
                "machines": machines, "approve_deletes": bool((tokens.get(st.token) or {}).get("approve_deletes"))}
    u = auth.user(st.user or OWNER) or {}
    return {"kind": "user", "name": st.user or OWNER, "role": st.role or "admin", "scope": st.scope,
            "admin": (st.role or "admin") == "admin", "display_name": u.get("display_name", ""),
            "owner": (st.user or OWNER) == OWNER, "sso": u.get("sso", False), "machines": machines}


@app.post("/api/auth/login")
async def login(body: LoginIn, request: Request, response: Response) -> dict:
    if not auth.configured:
        raise HTTPException(409, "No admin password set yet. Run `proxer passwd` inside the container.")
    client = request.client.host if request.client else "?"
    limiter.new_password(auth.password_mark())
    try:
        slot = limiter.reserve(client)
    except LoginRefused as e:
        if e.locked:
            log.warning("login refused for %s: too many failed logins, locked for %d s", client, e.wait)
            detail = f"Too many failed logins. Try again in {-(-e.wait // 60)} min."
        else:
            log.warning("login refused for %s: too many logins are being checked", client)
            detail = "Too many logins at the same time. Try again in a moment."
        raise HTTPException(429, detail, headers={"Retry-After": str(e.wait)}) from None
    user = (body.username or OWNER).strip().lower()

    def check() -> bool:
        # The slot goes back in the thread that does the work, so it is held exactly as long as the
        # check waits and runs, also when this request is cancelled meanwhile.
        ok = None
        try:
            ok = auth.check_password(body.password, user)
            return ok
        finally:
            if limiter.release(slot, ok):
                notifier.login_locked(client, limiter.max_failures, limiter.window)

    if not await asyncio.to_thread(check):
        log.warning("failed login for user %r from %s", user[:64], client)
        # not what was typed when there is no such account: it may be a password in the wrong field
        auditlog.note(actor=f"user:{user}" if auth.role(user) else "unknown", outcome="refused",
                      detail="wrong user name or password")
        await asyncio.sleep(1)  # slow down guessing
        raise HTTPException(401, "Wrong user name or password.")
    try:
        _set_session(response, request, user)
    except KeyError:  # the account was removed while its password was checked
        raise HTTPException(401, "Wrong user name or password.") from None
    log.info("login: user %s from %s", user, client)
    auditlog.note(actor=f"user:{user}")
    return {"ok": True, "user": user}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response) -> dict:
    """End this session on the server too, so a copied cookie stops working."""
    auth.revoke(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.post("/api/auth/password")
async def change_password(body: PasswordIn, request: Request, response: Response) -> dict:
    """Change your own password. Logs out your other sessions (the owner's change logs out everyone);
    this one gets a fresh cookie. With ``revoke_tokens`` (admins only) every API token is revoked as
    well (the CLI's own token is kept)."""
    if getattr(request.state, "token", None):
        raise HTTPException(403, "an API token has no password; log in to change yours")
    user = request.state.user or OWNER
    if not await asyncio.to_thread(auth.check_password, body.current, user):
        raise HTTPException(403, "Current password is wrong.")
    try:
        auth.set_password(body.new, user)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    revoked = tokens.revoke_all(keep={"cli"}) if body.revoke_tokens and request.state.role == "admin" else 0
    log.info("password changed for user %s (%d API tokens revoked)", user, revoked)
    _set_session(response, request, user)
    return {"ok": True, "tokens_revoked": revoked}


# --- users -------------------------------------------------------------------------
class UserIn(BaseModel):
    name: str | None = None  # POST only
    password: str | None = None  # POST: required; PUT: sets a new password (logs the user out)
    role: str | None = None
    display_name: str | None = None
    disabled: bool | None = None


@app.get("/api/users")
def list_users() -> list[dict]:
    """Every account with its role (admins only). Never password hashes."""
    return auth.users()


@app.post("/api/users")
def create_user(body: UserIn, request: Request) -> dict:
    auditlog.note(body.name, f"role {body.role or 'viewer'}")
    try:
        auth.create_user((body.name or "").strip(), body.password or "", body.role or "viewer",
                         body.display_name or "")
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    vault.audit("user-create", f"user:{body.name}", _actor(request), role=body.role or "viewer")
    return auth.user(body.name or "") or {}


@app.put("/api/users/{name}")
def update_user(name: str, body: UserIn, request: Request) -> dict:
    """Change role, display name, disabled, or set a new password. A new role, a new password or
    disabling logs the user out everywhere."""
    if name == request.state.user and (body.disabled or (body.role and body.role != "admin")):
        raise HTTPException(422, "you cannot disable yourself or take your own admin role")
    if name == OWNER and body.password and (request.state.user != OWNER or getattr(request.state, "token", None)):
        # A leaked admin token or a second admin must not be able to take over the owner account.
        raise HTTPException(403, "only the owner can change the owner's password (log in as 'admin' and use "
                                 "Settings, or run `proxer passwd` in the container)")
    auditlog.note(detail=", ".join(filter(None, (
        f"role {body.role}" if body.role else "", "new password" if body.password else "",
        {True: "disabled", False: "enabled", None: ""}[body.disabled]))))
    try:
        if body.password:
            validate_password(body.password)  # before the role or anything else changes
        if name != OWNER or body.role not in (None, "admin") or body.disabled:
            auth.update_user(name, role=body.role, disabled=body.disabled, display_name=body.display_name)
            if (body.role, body.disabled, body.display_name) != (None, None, None):
                auditlog.changed()  # the password can still be refused
        if body.password:
            auth.set_password(body.password, name)
    except KeyError:
        raise HTTPException(404, "user not found") from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    vault.audit("user-update", f"user:{name}", _actor(request),
                **{k: v for k, v in {"role": body.role, "disabled": body.disabled,
                                     "password": "changed" if body.password else None}.items() if v is not None})
    return auth.user(name) or {}


@app.delete("/api/users/{name}")
def delete_user(name: str, request: Request) -> dict:
    if name == request.state.user:
        raise HTTPException(422, "you cannot delete yourself")
    try:
        if not auth.delete_user(name):
            raise HTTPException(404, "user not found")
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    _drop_grants(f"user:{name}", _actor(request))
    vault.audit("user-delete", f"user:{name}", _actor(request))
    return {"ok": True}


def _drop_grants(subject: str, actor: str) -> None:
    """Remove a deleted user's or revoked token's access from every environment and machine group, so a new
    account or token with the same name does not inherit it."""
    access.forget(subject=subject)
    for env in vault.envs():
        if any(g["subject"] == subject for g in env.get("access", [])):
            vault.save_env(env["id"], name=env["name"], description=env.get("description", ""),
                           color=env.get("color", "blue"), jobs=env.get("jobs", True),
                           access=[g for g in env["access"] if g["subject"] != subject], source=actor)


def _actor(request: Request | None) -> str:
    """Who did it, for the vault: token:<name> for API tokens, user:<name> for logins."""
    return (getattr(request.state, "actor", None) if request else None) or f"user:{OWNER}"


# On the answer of every route that saves to the workspace: the short hash of the commit that holds the
# change, "unchanged" (nothing differed) or "pending" (saved, but git could not commit it yet).
COMMIT_HEADER = "X-Proxer-Commit"


# Another message for the commit of a save that happens inside the block (history_api: a restored version).
COMMIT_AS: ContextVar[str | None] = ContextVar("proxer_commit_as", default=None)


@contextmanager
def _commit(request: Request | None, message: str) -> Iterator[Change]:
    """Write and commit what a request saves: ``with _commit(request, "proxer: ..."): store.save_...``.
    The store's lock is held from the write to the commit and the commit holds only the files written
    in the block, under the name of who sent the request (Store.change). A git failure (logged with
    git's message by the store) is not an error of the request: the files are written and the change is
    committed, still under that name, before the next commit."""
    actor = getattr(request.state, "actor", None) if request else None
    message = COMMIT_AS.get() or message
    with store.change(message, author=actor.replace(":", "-") if actor else None) as change:
        if request is not None:
            request.state.change = change  # the answer says what became of the commit: COMMIT_HEADER
        yield change


# --- meta ----------------------------------------------------------------------
@app.get("/api/info")
def info() -> dict:
    return {"version": __version__, "workspace": str(WORKSPACE), "engine": "native",
            "secrets_file": str(SECRETS_ENV), "secrets_present": SECRETS_ENV.exists(),
            "token_present": bool(status.token()),
            "ssh_public_key": proxer_public_key()}


SCHEMAS: dict[str, type[BaseModel]] = {"vm": VM, "image": Image, "module": Module, "settings": Settings,
                                       "baseline": Baseline, "job": JobDef, "integration": Integration,
                                       "certificate": Certificate, "host": Host, "subnet": Subnet,
                                       "app": App, "app-set": AppSet, "dashboard": Dashboard,
                                       "energy": EnergyConfig}


@app.get("/api/schema/{kind}")
def schema(kind: str) -> dict:
    """JSON Schema of a workspace file type: vm, host, image, module, settings, baseline, job, certificate, subnet,
    app, app-set (sets/<id>/<version>/set.yaml), dashboard, energy,
    integration (the provider-specific ``config`` of a connection: GET /api/integrations/types)."""
    model = SCHEMAS.get(kind)
    if not model:
        raise HTTPException(404, f"unknown kind; one of {', '.join(SCHEMAS)}")
    return model.model_json_schema()


# --- modules -------------------------------------------------------------------
def _usage(sees: Callable[[str | None], bool]) -> tuple[dict[str, list[str]], set[str], dict[str, list[str]]]:
    """Which VMs run each module (baseline included), the baseline ids, and VMs with guest drift per module."""
    baseline = store.load_baseline()
    used: dict[str, list[str]] = {}
    for vm in store.list_machines():
        if not sees(vm.name):
            continue
        for mid, _, _ in store.selections(vm, baseline):
            if vm.name not in used.setdefault(base_id(mid), []):
                used[base_id(mid)].append(vm.name)
    for app_ in store.list_apps():
        for p in store.switched_off(app_) if sees(app_.machine) else []:  # its `remove` steps are still to run
            if p.machine not in used.setdefault(p.module.id, []):
                used[p.module.id].append(p.machine)
    drift: dict[str, list[str]] = {}
    for it in store.load_drift().get("items", []):
        mid = base_id(it.get("module") or "")
        if it.get("level") == "guest" and mid and sees(it.get("vm")) and it.get("vm") not in drift.get(mid, []):
            drift.setdefault(mid, []).append(it["vm"])
    ids = {m.id for m in baseline.modules} if baseline.enabled else set()
    return used, ids, drift


NOT_FROM_HUB = {"state": "own", "version": None, "source": None, "update": None}


def _module_out(m: Module, used: dict, base_ids: set, drift: dict, from_hub: dict[str, dict] | None = None,
                explain: bool = False) -> dict:
    if from_hub is None:
        from_hub = hub.modules_info()
    return {**m.public(explain), **helper_info(m.id), "used_by": used.get(m.id, []), "in_baseline": m.id in base_ids,
            "drift_on": drift.get(m.id, []),
            "overrides": False,  # up to 0.12: a workspace copy of a module that shipped inside Proxer
            "hub": from_hub.get(m.id) or NOT_FROM_HUB}  # where the module came from (docs/hub.md)


@app.get("/api/modules")
def list_modules(request: Request) -> list[dict]:
    used, base_ids, drift = _usage(_sees(request))
    from_hub = hub.modules_info()
    return [_module_out(m, used, base_ids, drift, from_hub) for m in store.modules().values()]


def _read_folder(folder, sub: str) -> dict[str, str]:
    """The files of templates/ or files/ the editor can edit: plain names, UTF-8 text, up to 256 KiB.
    Everything else (binary, large, nested) is kept as it is when the module is saved (store.editable_file)."""
    d = folder / sub
    out: dict[str, str] = {}
    for f in sorted(d.iterdir()) if d.is_dir() else []:
        text = editable_file(f)
        if text is not None:
            out[f.name] = text
    return out


@app.get("/api/modules/{module_id}")
def get_module(module_id: str, request: Request) -> dict:
    """A module with its file, its spec as data (what the editor edits) and its templates."""
    m = store.modules().get(module_id)
    if not m:
        raise HTTPException(404, "module not found")
    from pathlib import Path

    folder = Path(m.path)
    files = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    used, base_ids, drift = _usage(_sees(request))
    templates, static = _read_folder(folder, "templates"), _read_folder(folder, "files")
    editable = {f"templates/{k}" for k in templates} | {f"files/{k}" for k in static} | {"module.yaml"}
    return {**_module_out(m, used, base_ids, drift, explain=True),
            "yaml": (folder / "module.yaml").read_text(), "files": files, "spec": m.spec(),
            "templates": templates, "static_files": static,
            "kept_files": [f for f in files if f not in editable]}


@app.get("/api/step-types")
def step_types() -> dict:
    """The step types and their parameters (the module editor builds its forms from this)."""
    return STEP_SCHEMA


class ModuleIn(BaseModel):
    """A module to validate or save: either ``spec`` (data) or ``yaml`` (the file as text)."""
    spec: dict[str, Any] | None = None
    yaml: str | None = None
    templates: dict[str, str] | None = None
    files: dict[str, str] | None = None


def _check_module(body: ModuleIn, module_id: str | None = None) -> tuple[Module, str, list[str], dict]:
    """Lint a module without saving it: written to a scratch folder and loaded like any other. Also gives it as the UI
    shows it, read while its templates are still there."""
    import tempfile
    from pathlib import Path

    if body.yaml is not None:
        try:
            data = yaml.safe_load(body.yaml) or {}
        except yaml.YAMLError as e:
            raise HTTPException(422, f"module.yaml: {e}") from e
        if not isinstance(data, dict):
            raise HTTPException(422, "module.yaml must be a mapping")
        text = body.yaml
    elif body.spec is not None:
        data = dict(body.spec)
        text = dump_module(data)
    else:
        raise HTTPException(422, "send spec or yaml")
    mid = str(data.get("id") or module_id or "")
    if not ID_RE.match(mid):
        raise HTTPException(422, "id: lowercase letters, digits, dots and dashes (max 42)")
    if mid in RESERVED_NAMES and mid not in store.modules():
        raise HTTPException(422, f"id: '{mid}' is reserved, pick another id")
    if module_id and mid != module_id:
        raise HTTPException(400, "id in path and module differ (to rename, save under the new id and delete the old)")
    existing = store.modules().get(mid)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / mid
        folder.mkdir()
        (folder / "module.yaml").write_text(text)
        for sub, given in (("templates", body.templates), ("files", body.files)):
            content = given if given is not None else (_read_folder(Path(existing.path), sub) if existing else {})
            if content:
                (folder / sub).mkdir()
            for fname, t in content.items():
                if not FILE_NAME_RE.match(fname):
                    raise HTTPException(422, f"{sub}/{fname}: plain file names only (letters, digits, . _ -)")
                (folder / sub / fname).write_text(t)
            if existing:  # files the editor cannot show (binary, large) are kept on save, so lint sees them too
                src = Path(existing.path) / sub
                for f in (src.iterdir() if src.is_dir() else []):
                    # a link that leads out of the module is not followed: what it points to is no part of it
                    if f.is_file() and f.resolve().is_relative_to(Path(existing.path).resolve()) and \
                            not (folder / sub / f.name).exists() and \
                            (given is None or editable_file(f) is None):
                        (folder / sub).mkdir(exist_ok=True)
                        (folder / sub / f.name).write_bytes(f.read_bytes())
        mod = load_module(folder, "workspace")
        public = mod.public(explain=True)
    mods = store.modules()
    warnings = [f"requires unknown module '{r}'" for r in mod.requires if r not in mods and r != mid] + mod.warnings
    return mod, text, warnings, public


@app.post("/api/modules/validate")
def validate_module(body: ModuleIn) -> dict:
    """Lint a module draft: errors, warnings, the normalized spec and YAML, and the steps as the UI shows them."""
    mod, text, warnings, public = _check_module(body)
    data = body.spec if body.spec is not None else (yaml.safe_load(text) or {})
    try:
        Module(**{**data, "id": mod.id, "name": data.get("name") or mod.id})
        parsed = True
    except (ValidationError, TypeError):
        parsed = False  # the file does not even fit the format: the editor keeps its own draft
    return {"ok": not mod.errors, "parsed": parsed, "errors": mod.errors, "warnings": warnings, "yaml": text,
            "spec": mod.spec() if parsed else (body.spec or {}), "module": public}


@app.put("/api/modules/{module_id}")
def put_module(module_id: str, body: ModuleIn, request: Request, create: bool = False) -> dict:
    """Create or replace a workspace module (modules/<id>/).
    ``?create=true`` (new module, duplicate): 409 when a module with this id exists."""
    if create and module_id in store.modules():
        raise HTTPException(409, f"a module with the id '{module_id}' already exists; pick another id")
    mod, text, *_ = _check_module(body, module_id)
    if mod.errors:
        raise HTTPException(422, "; ".join(mod.errors))
    existed = (store.modules_dir / module_id / "module.yaml").exists()
    now, dynamic = _module_secret_names([*yaml_strings(text), *(body.templates or {}).values()])
    dynamic = dynamic or _computes_secret_names(mod, body.templates)
    current = store.modules().get(module_id)
    before, was_dynamic = _module_secret_names(module_texts(current)) if current else ({}, False)
    was_dynamic = was_dynamic or (current is not None and _computes_secret_names(current, None))
    if dynamic and not was_dynamic and not Levels(request).admin:
        raise HTTPException(403, "secret(...) with a computed name can read any secret jobs may use: only an "
                                 "admin may save that; give the name as text, secret('name')")
    _check_secret_rights(request, now, before)
    try:
        with _commit(request, f"proxer: {'update' if existed else 'add'} module {module_id}"), \
                _approvals(request):
            store.save_module(module_id, text, body.templates, body.files)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return get_module(module_id, request)


@app.delete("/api/modules/{module_id}")
def delete_module(module_id: str, request: Request) -> dict:
    """Remove a module from the workspace. Refused while a machine uses it. ``warnings``: the modules that need it."""
    if not (store.modules_dir / module_id / "module.yaml").exists():
        raise HTTPException(404, "no module with this id in the workspace")
    used, _, _ = _usage(lambda _: True)
    if used.get(module_id):
        raise HTTPException(409, f"still used by {', '.join(used[module_id])}; remove it there first")
    warnings = needed_by(store, module_id)
    with _commit(request, f"proxer: remove module {module_id}"), _approvals(request):
        store.delete_module(module_id)
        hub.drop_lock_entries()  # hub.lock.yaml no longer names it
    return {"ok": True, "note": "", "warnings": warnings}


# --- baseline ------------------------------------------------------------------
class BaselineOut(BaseModel):
    baseline: Baseline
    secrets_set: list[str]


def _validate_selections(sels: list[ModuleSelection], secrets_set: set[str]) -> None:
    mods = store.modules()
    errors: list[str] = []
    keys = [sel.key for sel in sels]
    errors.extend(f"'{k}' is in the list more than once" for k in dict.fromkeys(keys) if keys.count(k) > 1)
    errors.extend(same_copies([(sel.key, sel.inputs) for sel in sels], mods))
    for sel in sels:
        mod = mods.get(sel.key)
        if not mod:
            errors.append(f"unknown module '{sel.id}'")
            continue
        if sel.instance and not mod.instances:
            errors.append(f"'{sel.id}' can be on a machine only once: leave out `instance`")
        errors.extend(check_inputs(mod, sel.inputs, secrets_set))
    if errors:
        raise HTTPException(422, "; ".join(errors))


@app.get("/api/baseline")
def get_baseline() -> BaselineOut:
    """The modules every machine gets (baseline.yaml)."""
    return BaselineOut(baseline=store.load_baseline(), secrets_set=store.secret_keys(BASELINE_SECRETS))


@app.put("/api/baseline")
def put_baseline(b: Baseline, request: Request) -> BaselineOut:
    ids = [m.key for m in b.modules]
    if len(ids) != len(set(ids)):
        raise HTTPException(422, "a module can be in the baseline only once")
    _validate_selections(b.modules, set(store.secret_keys(BASELINE_SECRETS)))
    if "users" not in b.model_fields_set:  # a client that does not know the area takes nobody's account away
        b.users = store.load_baseline().users
    _check_secret_rights(request, _selection_secrets(b.modules), _selection_secrets(store.load_baseline().modules))
    with _commit(request, "proxer: update baseline"), _approvals(request, BASELINE_SECRETS, b.modules):
        store.save_baseline(b, actor=_actor(request))
    return get_baseline()


# --- variables -----------------------------------------------------------------
@app.get("/api/variables")
def variables() -> dict:
    """Every variable in one place (read-only): settings, baseline inputs, the effective module inputs per
    machine with their source, and what templates can read. Secrets only as set/unset, never their values."""
    return collect_variables(store)


# --- settings ------------------------------------------------------------------
@app.get("/api/settings")
def get_settings() -> Settings:
    return store.load_settings()


@app.get("/api/settings/connection")
def settings_connection() -> dict:
    """Where the Proxmox token is bound to and how the certificate is checked (for the Settings page)."""
    s = store.load_settings()
    ca = status.ca_file()
    return {"pinned_endpoint": status.pinned_endpoint(), "tls": status.tls_mode(s),
            "ca_file": str(ca) if ca else None}


def _refuse_gone(gone: dict[str, str]) -> Any:
    """A value in a field that is no longer read is an error (422), not something to drop without a word."""
    async def check(request: Request) -> None:
        try:
            body = await request.json()
        except ValueError:  # sent as something else than JSON: the model of the route refuses it
            return
        if found := gone_fields(body, gone):
            raise HTTPException(422, "; ".join(found))
    return Depends(check)


@app.put("/api/settings", dependencies=[_refuse_gone(GONE_SETTINGS)])
def put_settings(s: Settings, request: Request) -> Settings:
    cur = store.load_settings()
    if "hub" not in s.model_fields_set:  # a client from before the hub: its settings form does not know the key
        s.hub = cur.hub
    if s.hub.sources != cur.hub.sources and _agent(request):  # modules from there keep their approvals
        raise HTTPException(403, "while agents have a vault of their own, only a person who is logged in changes the "
                                 "addresses of the hubs")
    if "own_backup" not in s.model_fields_set:
        s.own_backup = cur.own_backup
    if "documentation" not in s.model_fields_set:
        s.documentation = cur.documentation
    if "summary" not in s.model_fields_set:
        s.summary = cur.summary
    if "proxmox_backup_jobs" not in s.model_fields_set:
        s.proxmox_backup_jobs = cur.proxmox_backup_jobs
    s.ai = cur.ai  # it has a switch of its own (/api/ai), and an open settings form must not turn it back
    if s.storage_mount != cur.storage_mount:
        raise HTTPException(422, "storage_mount is set by the installer (the container's bind mount); change it in "
                                 "proxer.yaml from the shell")
    try:
        status.check_endpoint(s.proxmox_endpoint)
    except ProxmoxError as e:
        raise HTTPException(422, str(e)) from e
    check_channels(s.notifications, cur.notifications, lambda name: _need(request, name, "read"))
    check_removed(s.notifications, cur.notifications, store.list_jobdefs())
    if s.default_image and s.default_image not in s.templates and not store.get_image(s.default_image):
        raise HTTPException(422, f"default_image: unknown image '{s.default_image}' (pick an image from Images or "
                                 "a static template, or leave it empty)")
    with _commit(request, "proxer: update settings"):
        store.save_settings(s, commit=False)
    status.clear()
    gitsync.notify()
    if s.log_level != cur.log_level:
        log.info("log level set to %s by %s", logs.set_level(s.log_level), _actor(request))
    return s


@app.get("/api/logs")
def get_logs(limit: int = 200, level: str = "info", after: int = 0, q: str = "") -> dict:
    """The service's own log (admins only): the newest ``limit`` lines at ``level`` or above, oldest
    first. ``after`` = the ``seq`` of the last line you have (for polling), ``q`` filters by text.
    Kept in memory (the last 2000 lines since the start); the full log is in the journal
    (``journalctl -u proxer``). Lines never contain secrets: see logs.redact."""
    return {"level": logs.current_level(), "levels": list(logs.LEVELS), "size": logs.BUFFER_SIZE,
            "lines": logs.buffer.tail(limit=limit, level=level, after=after, query=q)}


# --- vms -----------------------------------------------------------------------
class EffectiveModule(BaseModel):
    id: str
    source: str  # baseline | vm | app:<id>


class VMOut(BaseModel):
    vm: VM
    secrets_set: list[str]
    address: str | None
    drift: int = 0
    # What actually runs on the VM: baseline modules (unless the VM is excluded or opted out) and its own,
    # in run order, plus dependency and conflict warnings for that set.
    modules_effective: list[EffectiveModule] = Field(default_factory=list)
    module_warnings: list[str] = Field(default_factory=list)
    login_fixed: bool = False  # Proxer's login user is settled: a save with another one is refused


def _vm_out(vm: VM, baseline: Baseline | None = None, mods: dict[str, Module] | None = None) -> VMOut:
    out = store.load_outputs().get(vm.name) or {}
    addr = vm.network.address.split("/")[0] if vm.network.mode == "static" and vm.network.address else out.get("ipv4")
    return VMOut(vm=vm, address=addr, **_machine_out(vm, baseline, mods))


def _place_warnings(vm: Machine, sels: list[tuple[str, dict, str]]) -> list[str]:
    return place_warnings([(m, i) for m, i, _ in sels], isinstance(vm, VM) and vm.made_unprivileged)


def _machine_out(vm: Machine, baseline: Baseline | None = None, mods: dict[str, Module] | None = None) -> dict:
    """What the API says about a VM and a physical host alike."""
    drift = sum(1 for i in store.load_drift().get("items", []) if i.get("vm") == vm.name)
    sels = store.selections(vm, baseline)
    order, warnings = order_modules([m for m, _, _ in sels], mods if mods is not None else store.modules())
    src = {m: s for m, _, s in sels}
    eff = [EffectiveModule(id=m, source=src[m]) for m in order] + \
        [EffectiveModule(id=m, source=s) for m, _, s in sels if m not in order]
    if any(d.partitions for d in getattr(vm, "disks", None) or []) and "disks" not in src:
        have = "disks" in (mods if mods is not None else store.modules())
        warnings = [*warnings, "the disk layout has partitions, but the module 'disks' that sets them up on the "
                               "guest is not assigned (add it to the machine or to the baseline)" if have else
                    "the disk layout has partitions, but the module 'disks' that sets them up on the guest is "
                    "not installed (install it from the hub, then add it to the machine or to the baseline)"]
    warnings = [*warnings, *_place_warnings(vm, sels), *store.app_problems(vm.name)]
    return {"secrets_set": store.secret_keys(vm.name), "drift": drift, "modules_effective": eff,
            "module_warnings": warnings, "login_fixed": engine.open.login_fixed(vm)[0]}


@app.get("/api/vms")
def list_vms(request: Request) -> list[VMOut]:
    baseline, mods, sees = store.load_baseline(), store.modules(), _sees(request)
    return [_vm_out(vm, baseline, mods) for vm in store.list_vms() if sees(vm.name)]


@app.get("/api/vms/{name}")
def get_vm(name: str, live: bool = False) -> VMOut:
    """`live`: ask Proxmox for the address first, instead of the one that was recorded last."""
    try:
        vm = store.get_vm(name)
    except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
        # A hand-edited file that does not load: say why, so it can be fixed (PUT replaces it).
        raise HTTPException(422, f"vms/{name}.yaml does not load: {str(e).splitlines()[0][:300]}") from None
    if not vm:
        raise HTTPException(404, "VM not found")
    if live and (c := engine._client_or_none()):
        try:
            engine.address(vm, c)  # records what it finds
        finally:
            c.close()
    return _vm_out(vm)


@app.get("/api/vms/{name}/login-script")
def login_script(name: str) -> Response:
    """The script that sets up Proxer's login on a machine Proxer cannot get into, such as an imported one: run it there
    as root (`sudo bash`). It holds Proxer's public key and no secret. A VM Proxer makes needs none."""
    vm = store.try_vm(name)
    if vm is None:
        raise HTTPException(404, "VM not found")
    if vm.appliance:
        raise HTTPException(409, f"{name} is an appliance: Proxer never logs in to it")
    who = Host(name=vm.name, address="0.0.0.0", user=SERVICE_USER, ssh_port=vm.ssh_port)
    try:
        text = bootstrap_script(who, engine.proxer_key() or "")
    except EngineError as e:
        raise HTTPException(503, str(e)) from None
    return Response(text, media_type="text/x-shellscript", headers={
        "Content-Disposition": f'attachment; filename="proxer-login-{name}.sh"'})


def _keep_login(old: Machine | None, new: Machine) -> None:
    """The user Proxer logs in with is not a choice: SERVICE_USER on every machine it sets up. One from before 0.26
    keeps its name until the run `service-user` has moved it: another name in the spec makes no account, it only locks
    Proxer out. Free is only what nobody has worked on yet: an imported machine, whose user may be the wrong one."""
    if old is not None and isinstance(old, Host) and isinstance(new, Host) and old.address != new.address:
        old = None  # another machine; runs leave it alone until its connection check works
    settled, known = engine.open.login_fixed(old) if old else (False, None)
    if (old and new.user in (old.user, known)) or not settled and (
            new.user == SERVICE_USER or getattr(new, "imported", False)):
        return
    own = "For accounts of your own use the list 'users' of the machine or of the baseline"
    if settled and old:
        raise HTTPException(422, f"user: Proxer logs in to {old.name} as '{old.user}', and that cannot be changed on a "
                                 f"machine that is set up. The run 'service-user' moves it to '{SERVICE_USER}'. {own}")
    raise HTTPException(422, f"user: Proxer logs in as '{SERVICE_USER}' on every machine it sets up. {own}")


def _validate_vm(name: str, vm: VM) -> None:
    if vm.name != name:
        raise HTTPException(400, "name in path and body differ (renaming is not supported yet)")
    if store.name_taken(name) == "host":
        raise HTTPException(422, f"name: there is a physical host named {name}; every machine needs its own name")
    s = store.load_settings()
    if vm.uses_default_image:  # the default image, written into the spec
        if not s.default_image:
            raise HTTPException(422, "image: the machine names no image and no default image is set (Settings)")
        vm.image = s.default_image
    store.settle_appliance(vm).with_layout(s.default_layout)  # the default layout, written into the spec
    old = store.try_vm(name)
    if old and old.vmid and old.type != vm.type:
        raise HTTPException(422, f"type: {name} exists as a {old.type}; a machine cannot change between VM and "
                                 f"container. Make a new one")
    _keep_login(old, vm)
    if vm.is_container:
        if not vm.imported and not containers.TEMPLATE_ID_RE.match(vm.image):
            raise HTTPException(422, f"image: '{vm.image}' is not a system template for containers (such as "
                                     f"debian-13-standard, see GET /api/container-templates)")
    elif not vm.imported and not store.get_image(vm.image) and vm.image not in s.templates:
        raise HTTPException(422, f"unknown image '{vm.image}' (add it under Images or as a static template)")
    if vm.appliance:
        _validate_appliance(vm)

    def statics(v: VM) -> list[str]:
        return [n.address.split("/")[0] for n in v.networks if n.mode == "static" and n.address]

    for i, n in enumerate(vm.networks):
        if n.mode == "static" and not n.address:
            raise HTTPException(422, f"network card {i}: static needs an address in CIDR form")
        if problem := n.gateway_problem():
            raise HTTPException(422, f"network card {i}: {problem}")
    mine = statics(vm)
    if len(set(mine)) != len(mine):
        raise HTTPException(422, "two network cards have the same address")
    ipam.check(vm, old)
    macs = [n.mac for n in vm.networks if n.mac]
    if len(set(macs)) != len(macs):
        raise HTTPException(422, "two network cards have the same MAC address")
    _validate_selections(vm.modules, set(store.secret_keys(name)))
    for other in store.list_vms():
        if other.name == name:
            continue
        if vm.vmid and other.vmid == vm.vmid:
            raise HTTPException(422, f"VM ID {vm.vmid} is already used by {other.name}")
        taken = set(mine) & set(statics(other))
        if taken:
            raise HTTPException(422, f"address {sorted(taken)[0]} is already used by {other.name}")
        clash = set(macs) & {n.mac for n in other.networks if n.mac}
        if clash:
            raise HTTPException(422, f"MAC address {sorted(clash)[0]} is already used by {other.name}")


def _validate_appliance(vm: VM) -> None:
    """What would have no effect in a finished system is refused, not silently ignored."""
    if vm.modules:
        raise HTTPException(422, f"modules: {vm.name} is an appliance, Proxer does not configure it")
    if vm.imported:
        return  # its disks and addresses are what Proxmox and its owner made them
    if vm.disks:
        raise HTTPException(422, f"disks: {vm.name} is an appliance, Proxer cannot set up data disks in it. Make the "
                                 "boot disk larger instead")
    if any(n.mode == "static" for n in vm.networks):
        raise HTTPException(422, f"networks: {vm.name} is an appliance, Proxer cannot give it a fixed address. Use "
                                 "DHCP, and set the address in the system itself or in your router")


def _check_changes(request: Request, old: Machine | None, new: Machine) -> None:
    """A limited account changes machines that are there, and not what makes them that machine."""
    if _machines(request) is None:
        return
    if old is None:
        raise HTTPException(403, "your access is limited to some machines: somebody with access to every machine "
                                 "adds new ones")
    if fields := changed_fields(old, new):
        raise HTTPException(403, f"{', '.join(fields)}: only somebody with access to every machine changes this")


def _check_new_vm(vm: VM, request: Request) -> None:
    """A machine that is not there yet as a save would check it; it gets its address. Hold ipam.lock to save it."""
    if store.name_taken(vm.name):
        raise HTTPException(409, f"a machine named {vm.name} already exists")
    ipam.fill(vm)
    _validate_vm(vm.name, vm)
    _check_secret_rights(request, _selection_secrets(vm.modules))


@app.post("/api/vms", status_code=201)
def create_vm(vm: VM, request: Request) -> VMOut:
    """Create a new VM spec; 409 when one with this name exists (PUT would replace it)."""
    auditlog.note(vm.name)
    with ipam.lock:  # from picking a free address until it is saved
        _check_new_vm(vm, request)
        with _commit(request, f"proxer: add vm {vm.name}"), _approvals(request, vm.name, vm.modules):
            store.save_vm(vm, actor=_actor(request))
    return _vm_out(store.try_vm(vm.name))  # type: ignore[arg-type]


@app.put("/api/vms/{name}")
def put_vm(name: str, vm: VM, request: Request) -> VMOut:
    old = store.try_vm(name)  # a file that does not load is replaced by this save
    store.settle_appliance(vm)
    _check_changes(request, old, vm)
    with ipam.lock:  # from picking a free address until it is saved
        ipam.fill(vm, old)
        _validate_vm(name, vm)
        _check_secret_rights(request, _selection_secrets(vm.modules),
                             _selection_secrets(old.modules) if old else None)
        if old and old.vmid and not vm.vmid:
            vm = vm.model_copy(update={"vmid": old.vmid})  # keep the ID Proxmox gave it
        with _commit(request, f"proxer: {'update' if old else 'add'} vm {name}"), \
                _approvals(request, name, vm.modules):
            store.save_vm(vm, actor=_actor(request))
    return _vm_out(store.try_vm(name))  # type: ignore[arg-type]


def _forget_machine(name: str) -> None:
    access.forget(machine=name)
    notes_folder.forget(name)


@app.delete("/api/vms/{name}")
def delete_vm(name: str, request: Request) -> dict:
    vm = store.try_vm(name)
    known = None
    if vm:
        try:
            st = status.report(store.load_settings(), [vm], store.load_outputs(), only=name).vms.get(name)
            known = st.vmid if st and st.found else None
        except Exception:  # noqa: BLE001 - only a hint
            known = vm.vmid
    with _commit(request, f"proxer: remove vm {name}"), _approvals(request, name):
        if not store.delete_vm(name, actor=_actor(request)):
            raise HTTPException(404, "VM not found")
        ai_switch.forget(name)
    _forget_machine(name)
    note = (f"VM {known} still exists on Proxmox until a rollout that may destroy it "
            "(“Allow destroying”, allow_destroy).") if known else ""
    return {"ok": True, "note": note}


@app.post("/api/preview")
def preview(vm: VM, request: Request) -> dict[str, str]:
    """What saving this VM means: the spec file, the Proxmox settings and the module steps."""
    need(_machines(request), [vm.name], "read")
    if _machines(request) is None:
        ipam.fill(vm, store.try_vm(vm.name))
    s = store.load_settings()
    if vm.uses_default_image:
        vm.image = s.default_image
    store.settle_appliance(vm).with_layout(s.default_layout)
    want = desired_state(vm, s, proxer_public_key())
    pve = dict(want)
    if "sshkeys" in want:
        pve["sshkeys"] = [k.split(" ")[-1] if len(k) > 40 else k for k in want["sshkeys"]]
    files = _machine_preview(vm)
    spec = next(iter(files))
    return {spec: files[spec],
            "proxmox (desired)": "\n".join(f"{k}: {json.dumps(v)}" for k, v in pve.items()) + "\n",
            **{k: v for k, v in files.items() if k != spec}}


def _machine_preview(vm: Machine) -> dict[str, str]:
    mods = store.modules()
    secrets = store.run_secrets(vm)
    lines = []
    sels = store.selections(vm)
    order, warnings = order_modules([i for i, _, _ in sels], mods)
    given = {i: (inp, src) for i, inp, src in sels}
    lines += [f"! {w}" for w in [*warnings, *_place_warnings(vm, sels)]]
    for mid in order:
        mod = mods[mid]
        inputs, src = given[mid]
        try:
            ctx = vm_context(vm, None, {}, order)
            steps = plan_lines(mod, resolve_inputs(mod, inputs, secrets.get(mid) or {}), ctx) + \
                check_lines(mod, inputs, ctx)
        except (ValueError, TypeError) as e:
            steps = [f"  ! {e}"]
        origin = "  [baseline]" if src == "baseline" else f"  [app {src[4:]}]" if src.startswith("app:") else ""
        lines += [f"{mod.name} ({mod.id}){origin}", *steps]
    data = vm.model_dump(mode="json", exclude_none=True)
    for sel in data.get("modules", []):
        mod = mods.get(ModuleSelection(**sel).key)
        for k, spec in (mod.inputs.items() if mod else []):
            if spec.type == "secret":
                sel.get("inputs", {}).pop(k, None)
    folder = "hosts" if isinstance(vm, Host) else "vms"
    return {
        f"{folder}/{vm.name}.yaml": yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
        "modules (run order)": "\n".join(lines or ["no modules"]) + "\n",
    }


# --- plan & drift ------------------------------------------------------------------
@app.get("/api/plan")
def get_plan(request: Request) -> dict:
    """What an apply would change right now (read-only, straight from Proxmox)."""
    try:
        return engine.plan().to_dict(_machines(request))
    except ProxmoxError as e:
        raise HTTPException(502, str(e)) from e


@app.get("/api/rollout")
def get_rollout(request: Request, vm: str | None = None) -> dict:
    """The rollout preview, stage by stage: spec (git) → Proxmox (VMs) → guests (modules) → verify
    (drift). Read-only; ``actions`` says which stages apply, configure, check, deploy and drift run."""
    if vm is not None:
        need(_machines(request), [vm], "read")
        if not store.try_machine(vm):
            raise HTTPException(404, "VM not found")
    return rollout_preview(engine, store, [j for j in runner.all() if _shows_run(request, j)], vm,
                           only=_machines(request),
                           fits=lambda p, shown: capacity.check(p, shown, _sees(request)))


@app.get("/api/open-changes")
def get_open_changes(request: Request) -> dict:
    """What is saved but not rolled out yet, per machine. Asks neither Proxmox nor a guest (openchanges.py), so it
    is cheap enough for every page; what a rollout would really do is ``/api/rollout``."""
    return engine.open.report(_machines(request))


def _app_states(found: States) -> list[dict]:
    return [found.app(a, describe_app(a)) for a in store.list_apps() if found.only is None or a.machine in found.only]


def _states(request: Request) -> States:
    return States(store, engine, status.cluster(store.load_settings()),
                  [j for j in runner.all() if _shows_run(request, j)], _machines(request))


@app.get("/api/states")
def get_states(request: Request) -> dict:
    """The one state of every machine and every app, as each page shows it (states.py): ``state`` (new, incomplete,
    changes, restart, no_access, ready, unmanaged, leftover), ``reason``, ``next`` (what to do about it), ``power``,
    ``busy`` (the run that works on it), ``run`` (the one that did not finish) and, for a machine in any state,
    ``restart`` (why it has to be rebooted: ``reason``, and ``updates`` = the part from installed updates). Asks no
    machine. ``proxmox``: whether Proxmox answered, without it nothing is said about ``power``."""
    found = _states(request)
    return {"proxmox": found.live.ok, "machines": found.report(), "apps": _app_states(found)}


@app.get("/api/drift")
def get_drift(request: Request) -> dict:
    d = store.load_drift() or {"checked": None, "items": [], "ok": True}
    if _machines(request) is None:
        return d
    sees = _sees(request)
    items = [i for i in d.get("items", []) if sees(i.get("vm"))]
    return {"checked": d.get("checked"), "items": items, "ok": not items and not d.get("error"),
            "error": d.get("error")}


class AdoptIn(BaseModel):
    vm: str
    field: str
    # The value on Proxmox the user saw (``current`` of the drift item or plan change). Required, may be
    # null (e.g. a network card that is gone): what is adopted is this value and nothing else.
    expected: Any


def _same_value(a: Any, b: Any) -> bool:
    if isinstance(a, list) and isinstance(b, list):
        return sorted(map(str, a)) == sorted(map(str, b))
    return a == b


@app.post("/api/drift/adopt")
def adopt_drift(body: AdoptIn, request: Request) -> Any:
    """Make the spec match Proxmox for one drifted field (instead of reverting Proxmox). Proxmox is read
    again: when the value there is no longer ``expected`` (or the field no longer differs), the answer is
    409 with ``current`` (the value now) and nothing is written."""
    auditlog.note(f"{body.vm}: {body.field}")
    need(_machines(request), [body.vm], "run")
    vm = store.try_vm(body.vm)
    if not vm:
        raise HTTPException(404, "VM not found")
    try:
        vp = next((x for x in engine.plan().vms if x.vm.name == body.vm), None)
    except ProxmoxError as e:
        raise HTTPException(502, str(e)) from e
    item = next((c.to_dict() for c in (vp.changes if vp else []) if c.field == body.field), None)
    if not item:
        cur = vp.actual.get(body.field) if vp else None
        return JSONResponse({"detail": f"{spec_field(body.field)} of {body.vm} no longer differs from the spec; "
                                       f"nothing was adopted", "field": body.field, "current": cur,
                             "expected": body.expected, "drifted": False}, status_code=409)
    if not _same_value(item.get("current"), body.expected):
        return JSONResponse({"detail": f"{spec_field(body.field)} of {body.vm} changed on Proxmox since you looked: "
                                       f"it is now {json.dumps(item.get('current'))}; nothing was adopted",
                             "field": body.field, "current": item.get("current"), "expected": body.expected,
                             "drifted": True}, status_code=409)
    try:
        new = adopt(vm, item)
    except EngineError as e:
        raise HTTPException(422, str(e)) from e
    _check_changes(request, vm, new)
    with _commit(request, f"proxer: adopt {item.get('spec_field')} of {body.vm} from Proxmox"):
        store.save_vm(new, actor=_actor(request))
    d = store.load_drift()
    d["items"] = [i for i in d.get("items", []) if i is not item and not (i.get("vm") == body.vm
                                                                            and i.get("field") == body.field)]
    store.save_drift(d)
    return _vm_out(new)


def _may_preview(request: Request, vm: VM) -> None:
    """The plan names what is on Proxmox: a limited account asks for its machines, and as they are there.
    Cards that name a subnet get their address, as the save would give it."""
    old = store.try_vm(vm.name)
    store.settle_appliance(vm)
    if _machines(request) is not None:
        need(_machines(request), [vm.name], "read")
        _check_changes(request, old, vm)
    ipam.fill(vm, old)


register_import(app, store=store, engine=engine, proxer_key=proxer_public_key, commit=_commit, actor=_actor,
                clear_status=status.clear, may_preview=_may_preview,
                warnings=lambda request, p: capacity.check(p, names=_sees(request)), token=status.token,
                prefix_of=lambda ip: next((s.network.prefixlen for s in store.list_subnets()
                                           if ipaddress.IPv4Address(ip) in s.network), 24))


def _validate_host(request: Request, host: Host, old: Host | None) -> None:
    _check_changes(request, old, host)
    _keep_login(old, host)
    _validate_selections(host.modules, set(store.secret_keys(host.name)))
    _check_secret_rights(request, _selection_secrets(host.modules), _selection_secrets(old.modules) if old else None)


put_host = register_hosts(
    app, store=store, engine=engine, vault=vault, principal=_principal, proxer_key=proxer_public_key,
    commit=_commit, actor=_actor, approvals=lambda *a, **kw: _approvals(*a, **kw),
    describe=_machine_out, preview=_machine_preview, validate=_validate_host, sees=_sees,
    forget=lambda name: _forget_machine(name))


renamer = register_machines(app, store=store, engine=engine, runner=runner, access=access, commit=_commit,
                            actor=_actor)
runner.blocked = renamer.blocked
register_sizing(app, store=store, sizes=Sizing(store, engine), sees=_sees, machines=_machines, commit=_commit,
                actor=_actor)
register_drafts(app, store=store, actor=_actor)
renamer.notes = notes_folder
register_oidc(app, oidc=oidc, auth=auth, set_session=_set_session, actor=_actor, audit=vault.audit,
              off=AUTH_DISABLED)
register_access(app, access=access, actor=_actor, audit=lambda *a, **kw: vault.audit(*a, **kw),
                known=lambda s: s in {f"user:{u['name']}" for u in auth.users()} |
                {f"token:{t['name']}" for t in tokens.list()})
register_certificates(app, store=store, vault=vault, commit=_commit, principal=_principal)
register_ipam(app, store=store, ipam=ipam, commit=_commit)
register_gitsync(app, sync=gitsync, actor=_actor)
register_onepassword(app, sync=onepassword, vault=vault, actor=_actor)


# --- updates (read-only; checking and applying are the jobs `updates` and `upgrade`) -----
@app.get("/api/updates")
def get_updates(request: Request) -> dict:
    """Last update check per VM in the spec: apt packages, reboot, docker stacks and images."""
    data, sees = store.load_updates(), _sees(request)
    return {"vms": {vm.name: data[vm.name] for vm in store.list_machines() if vm.name in data and sees(vm.name)}}


@app.get("/api/service-checks")
def get_service_checks(request: Request, history: bool = False) -> dict:
    """Whether the services on the machines answer: the last result of every service check, per machine (name,
    module, type, target, status ok | failed | unknown, reason, ms, checked, since). ``history``: also the last 24
    hours in steps of 15 minutes, [start, ok, failed, unknown, mean ms]. ``waiting``: modules that have checks
    the machine does not know yet, because no run has applied them since. The action ``service-check`` asks now."""
    baseline, mods, sees = store.load_baseline(), store.modules(), _sees(request)
    rows = []
    for vm in store.list_machines():
        if not sees(vm.name):
            continue
        row = engine.service_state.view(vm.name, history)
        known = {c["module"] for c in row["checks"] if not c["source"]}
        row["waiting"] = [i for i, _, _ in store.selections(vm, baseline)
                          if i in mods and mods[i].checks and i not in known]
        if row["checks"] or row["waiting"]:
            rows.append(row)
    states = [c["status"] for r in rows for c in r["checks"]]
    return {"interval_min": store.load_settings().service_check_interval_min, "machines": rows,
            "summary": {s: states.count(s) for s in ("ok", "failed", "unknown")}}


@app.get("/api/space")
def get_space(request: Request) -> dict:
    """How full the disks of the machines and the storages of Proxmox were at the last space check: per disk name,
    type, size, used, free, percent, limit and low; ``read``: when, ``checked``: when it was last tried. ``jobs``: the
    jobs that check it (step ``space-check``). The action ``space-check`` asks now."""
    data, sees = engine.space_state.load(), _sees(request)
    names = [m.name for m in store.list_machines() if m.name in data["machines"] and sees(m.name)]
    return {"machines": [{"name": n, **data["machines"][n]} for n in names], "storages": data["storages"],
            "jobs": [{"id": j.id, "name": j.name or j.id, "enabled": j.enabled, "schedules": j.triggers.schedules}
                     for j in store.list_jobdefs()
                     if any(st.action == "space-check" for s in j.stages for st in s.steps) and _shows_def(request, j)]}


@app.get("/api/what-runs")
def get_what_runs(request: Request, machine: str | None = None) -> dict:
    """What runs where, as the workspace wants it; nothing outside is asked. Per machine: ``apps``, ``modules``, ``dns``
    (records that lead to it), ``proxy`` (hosts that forward to it), ``nas`` (folders it may mount) and ``jobs`` (that
    work on it, with their actions). ``by`` = where an entry is written down: {kind: job, app, connection, machine or
    baseline, id, name}. ``elsewhere``: records, proxy hosts and folders that lead to no machine of the workspace.
    ``machine``: only this one, and nothing under ``elsewhere``. Limited accounts see their machines only."""
    out = WhatRuns(store).report(_sees(request), lambda j: _shows_def(request, j), _machines(request) is not None)
    if machine is None:
        return out
    if not (row := [m for m in out["machines"] if m["name"] == machine]):
        raise HTTPException(404, "machine not found")
    return {**out, "machines": row, "elsewhere": {k: [] for k in out["elsewhere"]}}


@app.get("/api/map")
def get_map(request: Request) -> dict:
    """The lab as a map: ``parts`` (kind node, machine, app, database or service = an external service; ``id``,
    ``name``, and what belongs to the kind, like the ``node`` and ``type`` of a machine or the ``machine`` of an
    app), ``connections`` between them ({from, to, kind: runs-on, database, proxy, dns, nas or backup, reason};
    ``from`` needs ``to``, except for a backup) and ``states`` per id ({state: ok, busy, warn, bad, off or none =
    not known or not there yet, text, and what is known: since, checked, ms, uptime, run, detail}). The connections
    are what the workspace wants. The states come from results that are there already: this starts no check, it only
    reads the list of Proxmox (``proxmox``: whether it answered). ``unread``: what is missing because its file does
    not load. Limited accounts get their machines with what is on them, and no external services."""
    return _map(request, describe_app)


def _map(request: Request, describe: Callable[[App], dict]) -> dict:
    return labmap.report(store, engine, status.cluster(store.load_settings()), describe,
                         [j for j in runner.all() if _shows_run(request, j)],
                         _sees(request), _machines(request) is not None)


def _map_with_urls(request: Request) -> tuple[dict, dict[str, str]]:
    urls: dict[str, str] = {}

    def describe(a: App) -> dict:
        out = describe_app(a)
        urls[a.id] = out["url"]
        return out

    return _map(request, describe), urls


def _widgets(request: Request, report: dict, kinds: set[str]) -> dict[str, dict]:
    runs = [j for j in runner.all() if _shows_run(request, j)]
    machines = [{**p, "state": report["states"][p["id"]]} for p in report["parts"] if p["kind"] == "machine"]
    return Widgets(store, engine, status.cluster(store.load_settings()), runs,
                   lambda: Checks(store, engine, scheduler.overview(), runner.all(), release_watch).report(),
                   machines, lambda: _states(request).report(), energy).report(kinds)


energy = Energy(store)
logos = Logos(WORKSPACE / ".proxer" / "logos")
register_kiosk(app, link=KioskLink(WORKSPACE / ".proxer" / "kiosk.json"), instance=INSTANCE, logos=logos,
               report=register_dashboard(app, store=store, look=_map_with_urls, logos=logos, widgets=_widgets,
                                         limited=lambda r: _machines(r) is not None, commit=_commit))


@app.get("/api/needs")
def get_needs(request: Request, fresh: bool = False) -> dict:
    """What each function of Proxer needs before it works. Per function: ``needs`` (``state`` ok, missing or unknown;
    ``required`` false = it works without, but less well; ``href`` and ``action`` = where to set it up in the UI),
    ``without`` (what happens while a required one is missing), ``notes`` (good to know) and ``doc``. ``state``: ready,
    partly (something optional is missing), missing (it is in use and cannot work), unused (not set up, nothing waits
    for it) or unknown (Proxmox did not answer). Proxmox' part is at most 15 seconds old; ``fresh`` asks again. Limited
    accounts see the functions they can use, without names."""
    return {"features": needs.report(_sees(request), _machines(request) is not None, fresh)}


@app.get("/api/vulns")
def get_vulns(request: Request, severity: str | None = None, fixable: bool = False) -> dict:
    """Last vulnerability scan per VM in the spec (it runs with the ``updates`` job): findings per
    advisory and package with severity, installed and fixed version and whether an update fixes it
    (``fix``: fixable, pending, none, image-update, rebuild). ``severity`` = minimum level,
    ``fixable`` = only what an update can fix now."""
    from .engine.vulns import SEVERITIES

    data, sees = store.load_vulns(), _sees(request)
    cut = SEVERITIES.index(severity) if severity in SEVERITIES else len(SEVERITIES)
    out = {}
    for vm in store.list_machines():
        rep = data.get(vm.name)
        if not rep or not sees(vm.name):
            continue
        if severity or fixable:
            rep = {**rep, "findings": [f for f in rep.get("findings", [])
                                       if SEVERITIES.index(f["severity"]) <= cut
                                       and (not fixable or f.get("fix") in ("fixable", "image-update"))]}
        out[vm.name] = rep
    return {"vms": out}


@app.get("/api/vms/{name}/updates")
def get_vm_updates(name: str) -> dict:
    if not store.try_machine(name):
        raise HTTPException(404, "machine not found")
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
    from_hub = hub.images_info()  # where each image came from (docs/hub.md), like the modules' hub field
    return {"error": error, "images": [{**i.model_dump(), "versions": versions.get(i.id, []),
                                        "hub": from_hub.get(i.id) or NOT_FROM_HUB}
                                       for i in store.list_images()]}


@app.get("/api/images/catalog")
def image_catalog() -> list[dict]:
    """The images of the hub, to add with one click (and to start your own from): each one a full image
    definition plus ``version``, ``source`` and ``added``."""
    return hub.image_catalog()


@app.post("/api/images/preview")
def image_preview(img: Image) -> dict:
    """The cloud-init vendor data a build of this image would use (nothing is saved)."""
    from .engine.images import vendor_data

    if img.appliance:
        return {"vendor_data": ""}
    return {"vendor_data": vendor_data(img)}


@app.put("/api/images/{image_id}")
def put_image(image_id: str, img: Image, request: Request) -> Image:
    if img.id != image_id:
        raise HTTPException(400, "id in path and body differ")
    if img.schedule and (err := validate_cron(img.schedule)):
        raise HTTPException(422, f"schedule: {err}")
    existed = store.get_image(image_id) is not None
    with _commit(request, f"proxer: {'update' if existed else 'add'} image {image_id}"):
        store.save_image(img)
    return img


@app.delete("/api/images/{image_id}")
def delete_image(image_id: str, request: Request) -> dict:
    users = sorted(vm.name for vm in store.list_vms() if vm.image == image_id)
    if users:
        raise HTTPException(409, f"image {image_id} is used by {', '.join(users)}; "
                                 "move those machines to another image first")
    if store.default_image() == image_id and store.get_image(image_id):
        raise HTTPException(409, f"image {image_id} is the default image for new machines; "
                                 "pick another default image under Settings first")
    with _commit(request, f"proxer: remove image {image_id}"):
        if not store.delete_image(image_id):
            raise HTTPException(404, "image not found")
        hub.drop_lock_entries()  # hub.lock.yaml no longer names it
    return {"ok": True, "note": "Templates already built stay on Proxmox."}


# --- schedules ------------------------------------------------------------------------
@app.get("/api/checks")
def get_checks() -> dict:
    """What Proxer checks again and again: drift, updates and vulnerabilities, service checks, disk space,
    certificates, backups, restore tests and new releases of Proxer. Per check: ``on``, where that is set
    (``setting``: key in the settings with its value, 0 = off; ``jobs``: the jobs with a step for it (one of
    ``actions``), ``also`` = what else such a job does; ``automatic``: nothing to switch), ``next``, ``last``
    ({at, run, status}), ``result`` of the last one ({state: ok, warn or bad, text}, null = none yet) and
    ``channels``: the notification channels that hear of a finding. Asks nobody."""
    return {"checks": Checks(store, engine, scheduler.overview(), runner.all(), release_watch).report()}


@app.get("/api/schedules")
def get_schedules() -> list[dict]:
    """Every cron trigger (job definitions, image rebuilds, the drift interval) with its next and last
    run. Read-only: a schedule is edited where it lives (the job, the image, the settings)."""
    return scheduler.overview()


# --- live status (read-only, from the Proxmox API) --------------------------------
@app.get("/api/status")
def vm_status(request: Request) -> StatusReport:
    """What is actually running on Proxmox for each VM in the spec."""
    rep, sees = status.report(store.load_settings(), store.list_vms(), store.load_outputs()), _sees(request)
    return rep.model_copy(update={"vms": {k: v for k, v in rep.vms.items() if sees(k)}})


@app.get("/api/vms/{name}/status")
def one_vm_status(name: str) -> StatusReport:
    vm = store.try_vm(name)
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


@app.get("/api/container-templates")
def container_templates(node: str | None = None) -> dict:
    """The system templates of Proxmox a container can be made from (its ``image``), read live: the newest
    version of each. ``downloaded`` tells whether the file is on the node already; if not, the first container
    made from it downloads it."""
    s = store.load_settings()
    if node and not NODE_RE.match(node):
        raise HTTPException(422, "node: not a node name")
    try:
        c = status.client(s, timeout=15)
        try:
            found = containers.system_templates(c, node or s.default_node)
        finally:
            c.close()
    except ProxmoxError as e:
        return {"ok": False, "error": str(e), "default": DEFAULT_CONTAINER_TEMPLATE, "templates": []}
    return {"ok": True, "default": DEFAULT_CONTAINER_TEMPLATE, "templates": [
        {"id": t.id, "os": t.os, "os_version": t.os_version, "version": t.version, "file": t.file,
         "downloaded": bool(t.volid)} for t in found]}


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
                                                AUTH_DISABLED or auth.configured, WORKSPACE, vault=vault,
                                                backup_passphrase=BACKUP_PASSPHRASE_FILE, store=store)]


# --- API tokens ---------------------------------------------------------------------
class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    scope: str = "write"  # read | write | admin | secrets
    expires_days: float | None = Field(None, gt=0, le=3650)
    # What deletes waits until somebody who is logged in approves it. Left out: yes, unless the token only reads.
    approve_deletes: bool | None = None


class TokenChange(BaseModel):
    approve_deletes: bool


@app.get("/api/tokens")
def list_tokens() -> list[dict]:
    """Every token with its scope and the secret environments it was granted, with what it may do there."""
    grants: dict[str, list[dict]] = {}
    found = tokens.list()
    scopes = {t["name"]: t["scope"] for t in found}
    for e in vault.envs():
        for g in e.get("access", []):
            if g["subject"].startswith("token:"):
                name = g["subject"][6:]
                level = access_level(e, Principal("token", name, scopes[name])) if name in scopes else g["level"]
                grants.setdefault(name, []).append({"env": e["id"], "name": e["name"], "level": level})
    return [t | {"envs": grants.get(t["name"], [])} for t in found]


@app.post("/api/tokens")
def create_token(body: TokenIn) -> dict:
    asks = body.scope != "read" if body.approve_deletes is None else body.approve_deletes
    alone = "" if asks or body.scope == "read" else ", deletes without approval"
    auditlog.note(body.name, f"scope {body.scope}{alone}")
    try:
        return {"name": body.name, "scope": body.scope, "approve_deletes": asks,
                "token": tokens.create(body.name, body.scope, body.expires_days, asks)}
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


@app.put("/api/tokens/{name}")
def change_token(name: str, body: TokenChange) -> dict:
    """Whether what this token deletes waits for a person's approval. What waits already keeps waiting."""
    auditlog.note(name, "its deletions need approval" if body.approve_deletes else "it deletes without approval")
    if not tokens.set_approve_deletes(name, body.approve_deletes):
        raise HTTPException(404, "token not found")
    return {"ok": True, "approve_deletes": body.approve_deletes}


@app.delete("/api/tokens/{name}")
def revoke_token(name: str, request: Request) -> dict:
    if not tokens.revoke(name):
        raise HTTPException(404, "token not found")
    _drop_grants(f"token:{name}", _actor(request))
    return {"ok": True}


# --- secret store ---------------------------------------------------------------------
# Every entry is in an environment; the environment says who may list (metadata), read (values, through
# POST .../reveal) and write. Admins may do everything. "audit", "generate" and "usage" are routes, not
# entry names.
RESERVED_SECRET_NAMES = {"audit", "generate", "usage"}


class SecretIn(BaseModel):
    name: str | None = None  # POST /api/secrets only
    kind: str = "text"
    value: str | None = None  # PUT: None keeps the stored value
    fields: dict[str, str] | None = None  # PUT: None keeps the stored fields
    description: str | None = None
    tags: list[str] | None = None
    env: str | None = None  # POST: default "default"; PUT: a different one moves the entry
    shared: bool | None = None  # with two vaults in 1Password: may agents read it (None: what its environment says)
    generate: bool = False  # no value: generate one (password, token, ssh-key)
    length: int = Field(32, ge=8, le=256)
    charset: str = "alnum"


class GenerateIn(BaseModel):
    length: int = Field(32, ge=8, le=256)
    charset: str = "alnum"
    kind: str = "password"


def _vault_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    except VaultError as e:
        raise HTTPException(500, str(e)) from None


def _env_levels(request: Request) -> dict[str, str]:
    """environment id -> what this request may do there (none, list, read, write)."""
    who = _principal(request)
    return {e["id"]: access_level(e, who) for e in _vault_call(vault.envs)}


class Levels:
    """What a request may do with the entries of the store (vault.py: none, list, put, read, write)."""

    def __init__(self, request: Request):
        self.who = _principal(request)
        self.envs = {e["id"]: e for e in _vault_call(vault.envs)}
        self.split = self.who.kind == "token" and _vault_call(lambda: vault.split)
        self.sharing = _vault_call(vault.sharing) if self.split else None
        self.limited = _machines(request) is not None

    def _level(self, env: str, shared: bool, own: bool = False) -> str:
        if not self.split:
            return access_level(self.envs.get(env), self.who)
        # a token of a machine group gets the inputs of its machines; for anything else its environments let it in
        return entry_level(self.envs.get(env), self.who, shared, automatic=own or not self.limited)

    def of(self, meta: dict | None) -> str:
        return "none" if meta is None else \
            self._level(meta["env"], bool(meta.get("shared")), owner_of(meta["name"]) is not None)

    def new(self, env: str) -> str:
        """For an entry that is not there yet."""
        return self._level(env, bool(self.sharing and self.sharing["envs"].get(env)))

    def uses(self, meta: dict | None) -> bool:
        """Whether a spec of theirs may refer to the entry: who may read it. A token also to one whose value it put
        there itself."""
        return allows(self.of(meta), "read") or bool(
            self.split and meta and meta.get("value_by") == self.who.actor and allows(self.of(meta), "put"))

    @property
    def admin(self) -> bool:
        """Reads every entry there is."""
        return self.who.admin and not self.split


def _sees_secret(request: Request) -> Callable[[str], bool]:
    """A stored module input belongs to its machine (or the baseline, a job): a limited account reaches only
    those of its machines, whatever its environments grant."""
    machines = _machines(request)
    return lambda name: machines is None or not name.startswith(INPUTS_PREFIX) or \
        name[len(INPUTS_PREFIX):].split("/")[0] in machines


def _lists_secret(request: Request) -> Callable[[str], bool]:
    """Whether this request may know that an entry exists."""
    levels, sees = Levels(request), _sees_secret(request)
    metas = {e["name"]: e for e in _vault_call(vault.list)}
    return lambda name: sees(name) and allows(levels.of(metas.get(name)), "list")


def _need(request: Request, name: str, level: str) -> dict:
    """The entry's metadata if the request may ``level`` it; 404 when it may not even list it."""
    m = _vault_call(vault.meta, name) if _sees_secret(request)(name) else None
    have = Levels(request).of(m)
    if m is None or not allows(have, "list"):
        raise HTTPException(404, "secret not found")
    if not allows(have, level):
        raise HTTPException(403, NOT_SHARED.format(name) if have == "put" else
                            f"you may only {have} secrets in the environment '{m['env']}'")
    if level in ("put", "write") and name.startswith(INPUTS_PREFIX):
        need(_machines(request), [name[len(INPUTS_PREFIX):].split("/")[0]], "run")
    return m


NOT_SHARED = "'{}' is not shared with agents: an API token may give it a new value, but not read, move or delete it"


def _need_env(request: Request, env_id: str, level: str = "put") -> None:
    levels = Levels(request)
    if env_id not in levels.envs:
        raise HTTPException(422, f"no environment '{env_id}'")
    if not allows(levels.new(env_id), level):
        raise HTTPException(403, f"you may not {'write' if level == 'put' else level} secrets in the environment "
                                 f"'{env_id}'")


DYNAMIC_SECRET_RE = re.compile(r"\bsecret\(\s*(?!['\"])")


def _secret_names(value: Any) -> dict[str, dict]:
    """Every secret a spec refers to (``${secret:...}`` anywhere, ``vault:<name>`` inputs): {name: ref}."""
    from .engine.modules import VAULT_REF, secret_refs

    out: dict[str, dict] = {}
    for r in secret_refs(value):
        if r["name"] not in out or not r["generate"]:
            out[r["name"]] = r
    for text in _all_strings(value):
        if text.startswith(VAULT_REF):
            out[text[len(VAULT_REF):]] = {"generate": False, "env": None}
    return out


def _reference_error(request: Request, levels: Levels, name: str, ref: dict) -> str | None:
    """Why somebody with these environment levels may not refer to this secret; None when they may."""
    m = _vault_call(vault.meta, name) if _sees_secret(request)(name) else None
    have = levels.of(m)
    if levels.uses(m):
        return None
    if m is not None and have == "put":
        return f"'{name}' is not shared with agents: a person has to put the reference there, or share the secret"
    if m is not None and allows(have, "list"):
        return (f"'{name}' is in the environment '{m['env']}', where you may only {have} "
                "(a reference needs read access)")
    if m is None and ref.get("generate"):
        env = ref.get("env") or DEFAULT_ENV
        return None if allows(levels.new(env), "put") else \
            f"'{name}' would be generated in the environment '{env}', where you may not write"
    return f"no secret '{name}' that you may see (create it first, or let a job create it with |generate)"


def _selection_secrets(sels: list[ModuleSelection]) -> dict[str, dict]:
    """_secret_names of module selections, with the plain inputs a module hands to ``secret()``."""
    mods = store.modules()
    out = _secret_names([m.inputs for m in sels])
    for m in sels:
        if m.key in mods:
            out = names_in_inputs(mods[m.key], m.inputs) | out
    return out


def _agent(request: Request) -> bool:
    """An API token while two vaults are in use: what it brings along itself is not trusted with other secrets."""
    return _principal(request).kind == "token" and vault.split


def _computes_secret_names(mod: Module, templates: dict[str, str] | None) -> bool:
    """Whether ``secret()`` gets a name that is not written out, however the call is written. ``templates``:
    the texts of a draft whose folder is gone; None reads the module's own."""
    if templates is not None:
        mod = mod.model_copy(update={"path": "", "steps": [*mod.steps, *({"template": t} for t in templates.values())]})
    _, inputs, computed = secret_calls(mod)
    return computed or bool(inputs)


def _may_use(request: Request) -> Callable[[str, dict], bool]:
    """Whether this request may approve the use of a secret by a module: who could read it (or create it)."""
    levels = Levels(request)
    admin = levels.admin
    return lambda name, ref: admin or (name != ANY and _reference_error(request, levels, name, ref) is None)


def _approvals(request: Request, place: str | None = None, sels: list[ModuleSelection] | None = None, *,
               provided: set[str] | None = None, trusted: bool = False) -> AbstractContextManager[None]:
    """Around a save: approve the uses of secrets it adds, as far as its author may (grants.py). ``place``
    None: every place, for a change of a module. ``sels``: the saved selections; secret inputs that came with
    a value count as typed in by the author."""
    mods = store.modules()
    typed = {input_secret_name(place or "", m.key, k) for m in sels or [] if m.key in mods
             for k, spec in mods[m.key].inputs.items() if spec.type == "secret" and m.inputs.get(k) not in (None, "")}
    return store.grants.saving(_may_use(request), _actor(request), [place] if place else None,
                               provided=typed | (provided or set()),
                               trusted=trusted and not (request.url.path == "/api/hub/upload" and _agent(request)))


def _check_secret_rights(request: Request, new: dict[str, dict], old: dict[str, dict] | None = None) -> None:
    """A run reads secrets with the job's rights, not the author's. So whoever saves a spec may only add
    references to entries they could read themselves (generate: where they could write). References the
    stored spec already had stay. 403 names what is not allowed; never tells whether a hidden entry exists."""
    levels = Levels(request)
    who = levels.who
    if levels.admin:
        return
    errors = [why for name, ref in new.items() if not (old and name in old)
              and (why := _reference_error(request, levels, name, ref))]
    if errors:
        log.warning("%s: refused secret references: %s", who.actor, ", ".join(sorted(new.keys() - (old or {}).keys())))
        raise HTTPException(403, "secret references: " + "; ".join(errors))


def _module_secret_names(texts: list[str]) -> tuple[dict[str, dict], bool]:
    """Secrets a module's files read with ``secret('name')``, and whether one is read by a computed name."""
    from .variables import SECRET_REF_RE as LITERAL

    names = {n: {"generate": True, "env": None} for t in texts for n in LITERAL.findall(t)}
    return names, any(DYNAMIC_SECRET_RE.search(t) for t in texts)


def _write_secret(name: str, body: SecretIn, request: Request, create: bool) -> dict:
    if name in RESERVED_SECRET_NAMES or not valid_name(name):
        raise HTTPException(422, "name: lowercase letters, digits and . _ / - (up to 128, not 'audit', "
                                 "'generate' or 'usage', no empty or '..' parts)")
    if body.kind not in KINDS:
        raise HTTPException(422, f"kind must be one of {', '.join(KINDS)}")
    actor = _actor(request)
    exists = vault.exists(name)
    if name.startswith(INPUTS_PREFIX) and (create or not exists or (body.env and body.env != MODULES_ENV)):
        # inputs/<vm>/<module>/<key> feeds module runs of that machine: only Proxer creates these (when a
        # machine is saved), and they stay in the "modules" environment.
        raise HTTPException(422, f"names under '{INPUTS_PREFIX}' are managed by Proxer: set the secret input on "
                                 "the machine, the baseline or the job instead")
    if body.env == MODULES_ENV and not name.startswith(INPUTS_PREFIX):
        raise HTTPException(422, f"the environment '{MODULES_ENV}' only holds module inputs")
    if create and exists:
        # Only say so to someone who may see it; others get the same answer as for a free name.
        if allows(Levels(request).of(vault.meta(name)), "list"):
            raise HTTPException(409, f"secret '{name}' exists already")
        raise HTTPException(403, "this name is taken by a secret you cannot see")
    if exists:
        current = _need(request, name, "put")
        if body.env and body.env != current["env"]:
            _need(request, name, "write")
            _need_env(request, body.env, "write")
            _vault_call(vault.move, name, body.env, actor)
        if body.shared is not None and body.shared != current.get("shared", body.shared):
            if not Levels(request).admin:
                raise HTTPException(403, "only an admin who is logged in decides whether agents may read a secret")
            _vault_call(vault.share, "secret", name, body.shared, actor)
    else:
        _need_env(request, body.env or DEFAULT_ENV)
    if body.value is None and body.fields is None and not body.generate and exists:
        if not _vault_call(vault.update_meta, name, actor, description=body.description, tags=body.tags,
                           kind=body.kind):
            raise HTTPException(404, "secret not found")
        return _vault_call(vault.meta, name)
    value, fields, given = body.value, body.fields, True
    if body.generate and not value:
        if body.kind == "ssh-key":
            value, pub = generate_ssh_key(name.rsplit("/", 1)[-1])
            fields = {**(fields or {}), "public_key": pub}
        else:
            value = _vault_call(generate_password, body.length, body.charset)
    old, typed = vault.get_entry(name) if exists else None, set(fields or {})
    if old is not None and fields is not None:
        # PUT merges fields: a given field replaces the stored one, an empty one removes it.
        fields = {k: v for k, v in {**old.get("fields", {}), **fields}.items() if v != ""}
    if value is None:
        if old is None:
            raise HTTPException(422, "a value is needed (or generate: true)")
        value, given = old["value"], False
    # who may not read an entry must not become the one who gave it its value by adding a field to it (Levels.uses)
    kept = {k for k, v in ((old or {}).get("fields") or {}).items() if v != "" and k not in typed}
    _vault_call(vault.put, name, value, body.kind, body.description or "", actor, fields=fields, tags=body.tags,
                env=None if exists else (body.env or DEFAULT_ENV), agents=body.shared, whole=given and not kept,
                blind=exists and not allows(Levels(request).of(vault.meta(name)), "read"))
    return _vault_call(vault.meta, name)


@app.get("/api/secrets")
def list_secrets(request: Request, prefix: str = "", kind: str | None = None, env: str | None = None) -> list[dict]:
    """The metadata of every entry you may list (name, kind, environment, description, tags, who created
    and changed it, version, field names, certificate subject/expiry, where it is used). Never values."""
    levels = Levels(request)
    usage, seen = _shown_usage(request), _sees_secret(request)
    return [{**m, "access": levels.of(m), "used_by": usage.get(m["name"], [])}
            for m in _vault_call(vault.list, prefix, env)
            if (kind is None or m["kind"] == kind) and seen(m["name"]) and allows(levels.of(m), "list")]


@app.get("/api/secret-store")
def secret_store_status(request: Request) -> dict:
    """How the exchange with 1Password goes, when it is the secret store (``on``): the last look (``last_sync``), the
    last error, and how many secrets are not written there yet (``pending``), gone there (``missing``) or not taken
    (``failed``), how many old items are to be removed (``waiting_deletes``) or cannot be (``leftover``), and how many
    items there Proxer does not use. ``missing_names`` and ``failed_names`` hold those you may list. Never a value, a
    token, a vault or an account. Changes nothing and asks 1Password nothing."""
    return _vault_call(onepassword.report, _lists_secret(request))


@app.post("/api/secrets")
def create_secret(body: SecretIn, request: Request) -> dict:
    """Create an entry in ``env`` (default: default): ``value`` (and ``fields``), or ``generate: true``
    with ``length``/``charset``. Needs write access to the environment."""
    if not body.name:
        raise HTTPException(422, "name is required")
    auditlog.note(body.name)
    return _write_secret(body.name, body, request, create=True)


@app.get("/api/secrets/audit")
def secrets_audit(request: Request, name: str | None = None, limit: int = 500) -> list[dict]:
    """Who created, changed, read, revealed or deleted which entry, newest first. Never values. Admins
    see everything, others the entries they may list."""
    rows = vault.audit_log(limit=max(1, min(limit, 5000)), name=name)
    who = _principal(request)
    if who.admin:
        return rows
    levels, seen = Levels(request), _sees_secret(request)
    metas = {m["name"]: m for m in vault.list()}
    return [r for r in rows if seen(name := r.get("name", ""))
            and allows(levels.of(metas.get(name)), "list")]


@app.post("/api/secrets/generate")
def generate_secret(body: GenerateIn) -> dict:
    """A fresh random value to preview in the form; nothing is stored."""
    if body.kind == "ssh-key":
        priv, pub = generate_ssh_key()
        return {"value": priv, "fields": {"public_key": pub}}
    return {"value": _vault_call(generate_password, body.length, body.charset), "charsets": list(CHARSETS)}


def secret_usage() -> dict[str, list[dict]]:
    """Where each entry is referenced: machines, the baseline and job definitions (``${secret:...}`` and
    ``vault:...`` inputs, secret inputs stored for them) and modules (``secret('...')`` in their steps
    and templates). {name: [{kind, id, generate}]}."""
    from .engine.modules import VAULT_REF, secret_refs
    from .store import INPUTS_PREFIX

    out: dict[str, list[dict]] = {}

    def add(name: str, kind: str, ident: str, generate: bool = False) -> None:
        lst = out.setdefault(name, [])
        if not any(x["kind"] == kind and x["id"] == ident for x in lst):
            lst.append({"kind": kind, "id": ident, "generate": generate})

    def scan(value: Any, kind: str, ident: str) -> None:
        for r in secret_refs(value):
            add(r["name"], kind, ident, r["generate"])
        for text in _all_strings(value):
            if text.startswith(VAULT_REF):
                add(text[len(VAULT_REF):], kind, ident)

    for vm in store.list_machines():
        scan([m.inputs for m in vm.modules], "host" if isinstance(vm, Host) else "vm", vm.name)
    scan([m.inputs for m in store.load_baseline().modules], "baseline", "baseline")
    for app_ in store.list_apps():
        try:
            scan([m.inputs for m in store.app_modules(app_).modules], "app", app_.id)
            scan([p.module.inputs for p in store.app_leftovers(app_)], "app", app_.id)
        except AppSetError:
            scan(app_.values, "app", app_.id)
        cert_ = app_.address.certificate
        if cert_ and not cert_.startswith("npm:"):
            add(cert_, "app", app_.id)
    for jd in store.list_jobdefs():
        scan(jd.model_dump(mode="json"), "job", jd.id)
        for _, name in proxy_engine.certificates_of(jd):
            add(name, "job", jd.id)
    for integ in store.list_integrations():
        if integ.credentials.secret:
            add(integ.credentials.secret, "integration", integ.id)
        for cert in store_certificates(integ):  # certificates its proxy hosts use
            add(cert, "integration", integ.id)
    try:
        settings = store.load_settings()
    except Exception as e:  # noqa: BLE001 - a hand-edited proxer.yaml must not hide the secrets
        log.debug("secret usage without the settings: %s", type(e).__name__)
    else:
        for ch in settings.notifications:
            for name in channel_secrets(ch):
                add(name, "settings", ch.name)
    for m in store.modules().values():
        for name in module_vault_refs(m):
            add(name, "module", m.id)
    for e in vault.list(INPUTS_PREFIX):
        parts = e["name"][len(INPUTS_PREFIX):].split("/")
        if len(parts) >= 2:
            scope = parts[0]
            kind, ident = ("baseline", "baseline") if scope == BASELINE_SECRETS else \
                ("job", scope[len(JOB_SECRETS):]) if scope.startswith(JOB_SECRETS) else \
                ("app", scope[len(APP_SECRETS):]) if scope.startswith(APP_SECRETS) else \
                ("host" if store.try_host(scope) else "vm", scope)
            add(e["name"], kind, ident)
    return out


def _shown_usage(request: Request) -> dict[str, list[dict]]:
    """secret_usage without the machines, jobs and connections the request may not see."""
    usage = secret_usage()
    if _machines(request) is None:
        return usage
    sees, runs = _sees(request), {jd.id for jd in store.list_jobdefs() if _shows_def(request, jd)}

    def shown(u: dict) -> bool:
        return sees(u["id"]) if u["kind"] in ("vm", "host") else u["id"] in runs if u["kind"] == "job" \
            else u["kind"] in ("module", "baseline")

    return {k: [u for u in v if shown(u)] for k, v in usage.items()}


@app.get("/api/usage/{kind}/{ident}")
def get_usage(kind: str, ident: str, request: Request) -> dict[str, list[dict]]:
    """What refers to a machine, module or job (``used_by``) and what it refers to (``uses``), each
    ``{kind, id, how, missing}``: kind is vm, host, baseline, module, job, image, certificate, integration,
    documentation (its folder is on the machine) or
    secret (by name, never a value); ``how`` says more ("tag web", "from the baseline"); ``missing`` marks a
    reference that leads nowhere, for a secret also one you may not see. What you may not see is left out."""
    if kind not in SUBJECTS:
        raise HTTPException(404, f"unknown kind; one of {', '.join(SUBJECTS)}")
    levels, seen, sees = Levels(request), _sees_secret(request), _sees(request)
    stored = {m["name"] for m in _vault_call(vault.list)
              if seen(m["name"]) and allows(levels.of(m), "list")}
    limited = _machines(request) is not None
    jobs = {jd.id for jd in store.list_jobdefs() if _shows_def(request, jd)} if limited else set()

    def shown(node: Node) -> bool:
        k, name = node
        return not limited or (sees(name) if k in ("vm", "host") else name in jobs if k == "job"
                               else k not in ("certificate", "integration", "app") or (
                                   k == "app" and sees(getattr(store.try_app(name), "machine", None))))

    found = Usage(store, secret_usage(), stored).of(kind, ident, shown)
    if found is None:
        raise HTTPException(404, f"{kind} not found")
    return found


def _all_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [s for x in value for s in _all_strings(x)]
    if isinstance(value, dict):
        return [s for x in value.values() for s in _all_strings(x)]
    return []


@app.get("/api/secrets/usage")
def secrets_usage(request: Request) -> dict[str, list[dict]]:
    """Where every entry you may list is used (see secret_usage)."""
    levels, seen = Levels(request), _sees_secret(request)
    metas = {m["name"]: m for m in vault.list()}
    return {k: v for k, v in _shown_usage(request).items()
            if v and seen(k) and (k not in metas or allows(levels.of(metas[k]), "list"))}


@app.get("/api/secrets/{name:path}")
def get_secret(name: str, request: Request) -> dict:
    m = _need(request, name, "list")
    return {**m, "access": Levels(request).of(m), "used_by": _shown_usage(request).get(name, [])}


@app.post("/api/secrets/{name:path}/reveal")
def reveal_secret(name: str, request: Request) -> dict:
    """The value and fields of one entry (needs read access to its environment; audited)."""
    _need(request, name, "read")
    e = vault.get_entry(name)
    if e is None:
        raise HTTPException(404, "secret not found")
    vault.audit("reveal", name, _actor(request))
    return {"name": name, "kind": e["kind"], "value": e["value"], "fields": e.get("fields", {}),
            "version": e.get("version", 1), "env": e.get("env")}


@app.put("/api/secrets/{name:path}")
def put_secret(name: str, body: SecretIn, request: Request) -> dict:
    """Create or change an entry. Without ``value``/``fields``/``generate`` only the metadata changes;
    a different ``env`` moves it (needs write access to both)."""
    return _write_secret(name, body, request, create=False)


@app.delete("/api/secrets/{name:path}")
def delete_secret(name: str, request: Request) -> dict:
    _need(request, name, "write")
    if not vault.delete(name, _actor(request)):
        raise HTTPException(404, "secret not found")
    return {"ok": True}


# --- approvals: which module may use which secret, and where (grants.py) -------------------
class ApprovalIn(BaseModel):
    place: str  # a machine, _baseline or _job.<id>
    module: str
    secret: str
    version: str = ""  # of the module, as the list showed it (to approve)


@app.get("/api/secret-approvals")
def list_approvals(request: Request) -> list[dict]:
    """Every use of a secret by a module: ``place`` (machine, ``_baseline``, ``_job.<id>``; ``host``: a
    physical one), ``module``, its ``version``, ``secret`` (``*``: any, the module computes the name) and
    ``state``: approved, missing (never approved), changed (another version of the module was approved) or
    revoked. A run gets a secret only while its use is approved. ``can_approve``: whether you may. Uses of
    secrets you may not list are left out."""
    may, levels, who = _may_use(request), Levels(request), _principal(request)
    admin, decides = who.admin, (who.kind, who.role) != ("token", "read")
    metas = {m["name"]: m for m in _vault_call(vault.list)}
    hosts = {h.name for h in store.list_hosts()}
    out = []
    sees, limited = _sees(request), _machines(request) is not None
    for r in store.grants.listing():
        if limited and not sees(r["place"]):  # the baseline and jobs are not about their machines only
            continue
        have = levels.of(metas[r["secret"]]) if r["secret"] in metas else levels.new(r["env"] or DEFAULT_ENV)
        if admin or (r["secret"] != ANY and allows(have, "list")):
            out.append({k: v for k, v in r.items() if k not in ("generate", "env")} |
                       {"host": r["place"] in hosts, "can_approve": decides and may(r["secret"], r)})
    return out


def _approval(body: ApprovalIn, request: Request) -> dict:
    row = next((r for r in list_approvals(request)
                if (r["place"], r["module"], r["secret"]) == (body.place, body.module, body.secret)), None)
    if row is None:
        raise HTTPException(404, "no such use of a secret")
    if not row["place"].startswith("_"):
        need(_machines(request), [row["place"]], "run")
    if not row["can_approve"]:
        raise HTTPException(403, "only somebody who may read the secret decides about its use")
    return row


@app.post("/api/secret-approvals/approve")
def approve_use(body: ApprovalIn, request: Request) -> dict:
    """Let a module use a secret in one place, for the ``version`` of the module you looked at (409 when it
    changed since). Needs read access to the secret; a computed name (``*``) needs an admin."""
    _approval(body, request)
    auditlog.note(body.secret, f"for {body.module} in {body.place}")
    if not store.grants.approve(body.place, body.module, body.secret, _actor(request), body.version):
        raise HTTPException(409, "the module changed since the list was loaded; look at it again")
    return _approval(body, request)


@app.post("/api/secret-approvals/revoke")
def revoke_use(body: ApprovalIn, request: Request) -> dict:
    """Withdraw an approval: runs get no secret for it any more, until somebody approves it again."""
    _approval(body, request)
    auditlog.note(body.secret, f"for {body.module} in {body.place}")
    store.grants.revoke(body.place, body.module, body.secret, _actor(request))
    return _approval(body, request)


# --- secret environments ---------------------------------------------------------------
class EnvIn(BaseModel):
    id: str | None = None  # POST only
    name: str
    description: str = ""
    color: str = "blue"
    jobs: bool = True  # pipelines and modules may read (and generate) its secrets
    access: list[dict[str, str]] = Field(default_factory=list)  # [{subject: user:x|role:x|token:x, level}]


@app.get("/api/secret-envs")
def list_envs(request: Request) -> list[dict]:
    """The environments you may list secrets in, with your access level and the entry count. Admins
    see every environment and its access list."""
    levels = Levels(request)
    who, out = levels.who, []
    for e in _vault_call(vault.envs):
        level = levels.new(e["id"])
        if not allows(level, "list"):
            continue
        out.append(e | {"level": level} if who.admin else
                   {k: v for k, v in e.items() if k not in ("access", "updated_by")} | {"level": level})
    return out


@app.get("/api/secret-envs/subjects")
def env_subjects() -> dict:
    """Who an environment can grant access to: users, roles and API tokens (for the editor)."""
    return {"users": [{"name": u["name"], "role": u["role"], "display_name": u["display_name"]}
                      for u in auth.users() if u["role"] != "admin"],
            "roles": [r for r in ROLES if r != "admin"],
            "tokens": [{"name": t["name"], "scope": t["scope"]} for t in tokens.list() if t["scope"] != "admin"]}


@app.post("/api/secret-envs")
def create_env(body: EnvIn, request: Request) -> dict:
    if not body.id:
        raise HTTPException(422, "id is required")
    auditlog.note(body.id)
    return _vault_call(vault.save_env, body.id, name=body.name, description=body.description, color=body.color,
                       jobs=body.jobs, access=body.access, source=_actor(request), create=True)


@app.put("/api/secret-envs/{env_id}")
def update_env(env_id: str, body: EnvIn, request: Request) -> dict:
    try:
        return _vault_call(vault.save_env, env_id, name=body.name, description=body.description, color=body.color,
                           jobs=body.jobs, access=body.access, source=_actor(request))
    except KeyError:
        raise HTTPException(404, "environment not found") from None


SECRET_CALL_ENV_RE = re.compile(r"""\benv\s*=\s*(['"])([a-z][a-z0-9-]*)\1""")


def env_uses(env_id: str) -> list[dict]:
    """What names this environment as the place a secret is generated in: ``${secret:...|generate,env=<id>}`` in the
    inputs of machines, the baseline and apps and anywhere in a job, and ``secret(..., env='<id>')`` in a module.
    [{kind, id}], kinds as in secret_usage. Its entries are not meant: those are counted with the environment."""
    from .engine.modules import secret_refs
    from .grants import _sources

    out: list[dict] = []

    def scan(value: Any, kind: str, ident: str) -> None:
        if any(r["env"] == env_id for r in secret_refs(value)) and {"kind": kind, "id": ident} not in out:
            out.append({"kind": kind, "id": ident})

    for vm in store.list_machines():
        scan([m.inputs for m in vm.modules], "host" if isinstance(vm, Host) else "vm", vm.name)
    scan([m.inputs for m in store.load_baseline().modules], "baseline", "baseline")
    for app_ in store.list_apps():
        try:
            scan([app_.values, [m.inputs for m in store.app_modules(app_).modules]], "app", app_.id)
        except AppSetError:
            scan(app_.values, "app", app_.id)
    for jd in store.list_jobdefs():
        scan(jd.model_dump(mode="json"), "job", jd.id)
    for m in store.modules().values():
        if any(hit.group(2) == env_id for text in _sources(m) if "secret" in text
               for hit in SECRET_CALL_ENV_RE.finditer(text)):
            out.append({"kind": "module", "id": m.id})
    return out


@app.get("/api/secret-envs/{env_id}/uses")
def get_env_uses(env_id: str) -> dict:
    """Before an environment is removed: what still names it as the place to generate a secret in (machines, the
    baseline, apps, jobs, modules: [{kind, id}]). Without it those runs fail. Admins only, like the removal."""
    if _vault_call(vault.env, env_id) is None:
        raise HTTPException(404, "environment not found")
    return {"uses": env_uses(env_id)}


@app.delete("/api/secret-envs/{env_id}")
def delete_env(env_id: str, request: Request) -> dict:
    try:
        _vault_call(vault.delete_env, env_id, _actor(request))
    except KeyError:
        raise HTTPException(404, "environment not found") from None
    return {"ok": True}


# --- workspace files & history -------------------------------------------------------
@app.get("/api/files")
def list_files() -> list[str]:
    out = []
    for p in sorted(WORKSPACE.rglob("*")):
        rel = p.relative_to(WORKSPACE)
        if p.is_file() and visible_path(rel.as_posix()):
            out.append(rel.as_posix())
    return out


@app.get("/api/files/content")
def file_content(path: str) -> dict:
    try:
        p = (WORKSPACE / path).resolve()
        known = WORKSPACE in p.parents and p.is_file()
    except (ValueError, OSError):  # a zero byte, or a name no file can have
        known = False
    if not known or p.name == "secrets.yml" or ".git" in p.parts \
            or ".proxer" in p.parts:
        raise HTTPException(404, "file not found")
    return {"path": path, "content": p.read_text(errors="replace")}


@app.get("/api/history")
def history(path: str | None = None) -> list[dict]:
    """The last commits of the workspace; ``path`` keeps it to those that changed one file."""
    if path is not None and (not visible_path(path) or path.startswith(("/", "-")) or ".." in path.split("/")):
        raise HTTPException(404, "file not found")
    return store.history(path=path)


@app.get("/api/history/pending")
def history_pending() -> list[dict]:
    """Changes that are saved in the workspace but that git could not commit yet: message, author, paths
    (oldest first). They are committed, each under its author, before the next commit."""
    return store.pending_commits()


def _scrub_diff(text: str) -> str:
    """A diff as the history may show it: without anything that looks like a credential (the rules of the
    log) and without any value that is in the secret store today, should one ever have been typed into
    a file."""
    for value in vault.values().values():
        for part in {value, *value.splitlines()}:
            if len(part.strip()) >= 8:
                text = text.replace(part.strip(), "***")
    return logs.redact(text)


@app.get("/api/history/{commit}")
def history_commit(commit: str) -> dict:
    """One commit: its files with a bounded diff each (credentials masked, protected paths left out) and
    the runs that started from this state. Read-only: nothing is put back from here."""
    detail = store.commit_detail(commit, scrub=_scrub_diff)
    if detail is None:
        raise HTTPException(404, "no such commit in the workspace")
    runs = sorted((j for j in runner.all() if j.commit == detail["id"]), key=lambda j: j.created)
    detail["runs"] = [{"id": j.id, "action": j.action, "target": j.target, "job_def": j.job_def,
                       "status": j.status, "created": j.created} for j in runs]
    return detail


# --- jobs ----------------------------------------------------------------------
class JobIn(BaseModel):
    action: Action
    target: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)
    queue: bool = False  # wait for the run that is going instead of being refused with 409


def _nothing_goes(request: Request, action: str, options: dict) -> dict:
    """An app-install of a token whose deletions need approval got here because nothing is switched off now. The app may
    be changed while the run waits, so it says itself that it removes nothing."""
    token = tokens.get(getattr(request.state, "token", None) or "") or {}
    if action == "app-install" and token.get("approve_deletes") and approved.get() is None:
        return {**options, "delete": False}
    return options


@app.post("/api/jobs")
def start_job(body: JobIn, request: Request) -> dict:
    """Start a run. Actions: plan, apply, deploy (apply + configure), configure, check (modules in
    check mode), destroy, drift, image-build (target = image id), power (target = VM,
    options.action = start|stop|shutdown|reboot|reset), updates (check pending apt/docker updates;
    target = VM or all), upgrade (target = VM, or options.all = true; options: apt, docker,
    stacks = [names] or null for all, prune, reboot, force_reboot (only with a target);
    pilot = machine name stages the run: that machine first, then a health check of at most
    health_timeout seconds, then the others one by one, and the first failure stops it), dns-check and
    dns-apply (DNS records of a connection; target = connection id or empty for every enabled DNS
    connection; dns-apply option
    delete = false keeps records that are no longer wanted), proxy-check and proxy-apply (proxy hosts and
    certificates of a proxy connection, the same way; proxy-apply option delete = false keeps hosts and
    certificate uploads that are no longer wanted), nas-check and nas-apply (datasets, volumes and shares of a
    NAS connection, the same way; nas-apply option delete = false keeps shares that are no longer wanted),
    pbs-check and pbs-apply (retention, garbage collection and verification of a backup connection), vm-backup
    (back up one machine, or every one without a target; options storage and mode), vm-restore
    (overwrite a machine with one of its backups; target = machine, options backup = volume ID, allow_overwrite = true,
    save = false goes without a backup of the current state, storage), restore-test (restore the newest
    backup of a machine as a copy without a network, check it and delete it; target = machine, or options.count for
    those that have waited longest; the report is in GET /api/restore-tests), certificate (issue or
    renew; target = certificate id,
    or none for every enabled one that is due; options.force renews before it is due), service-check (ask the
    service checks of the modules; target = machine or all; the answers are in GET /api/service-checks),
    space-check (how full are the disks of a machine, target; without one of every machine and the storages of
    Proxmox; options max_used = percent, storages; the answers are in GET /api/space),
    module-remove (take a module off a machine: run its `remove` steps, then drop it from the spec; target =
    machine, options.module = its id, or <id>@<instance> for one of several copies), app-install and app-remove
    (set an app up on its machine, or take it off again; target = app id; app-install takes off what the app's answers
    have switched off, delete = false leaves it), vm-rename (bring the name of a renamed
    machine to Proxmox and the DNS servers; target = the new name, options.old; the rename itself starts it),
    service-user (move Proxer's login on a machine that has another one to the account 'proxer').
    configure, check, power and updates take several machines as options.machines = [names] instead of a target.
    apply options: allow_destroy (+ destroy_vmids, destroy_vms: the disks the plan showed), allow_replace
    (+ replace_vms: the replacements of the
    reviewed plan; without the list a replace needs a target machine).
    Runs go at the same time when they cannot get in each other's way: those that only read, and changes to different
    machines, up to ``parallel_runs`` of the settings. A run that cannot start now is answered with 409, or with
    ``queue: true`` it waits: status ``queued``, ``waiting: true``, ``position``, ``waits_for`` (id, action, target of
    the run it waits for) and ``waits_why``.
    A waiting run that does the same is returned instead of a second one; a full queue answers 409."""
    auditlog.note(f"{body.action} {body.target or ''}".strip())
    source = "api" if getattr(request.state, "token", None) else "ui"
    if body.action == "destroy" and not body.target and not body.options.get("all"):
        raise HTTPException(422, "destroy needs a target VM (or options.all = true to destroy every VM in the spec)")
    try:
        return _run_out(request, runner.submit(body.action, body.target, _nothing_goes(request, body.action,
                                                                                             body.options),
                                               source=source, actor=_actor(request), queue=body.queue))
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    except JobBusy:
        raise  # answered by _job_busy: 409 with the running job
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e


@app.get("/api/jobs")
def list_jobs(request: Request) -> list[dict]:
    return sorted((_run_out(request, j) for j in runner.all() if _shows_run(request, j)), key=lambda j: -j["created"])


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, request: Request) -> dict:
    out = _run_out(request, _run(request, job_id), full=True)
    _run(request, job_id)  # again: a run that starts just now may work on other machines than it was asked for
    return out


@app.get("/api/jobs/{job_id}/output/{n}")
def get_job_output(job_id: str, n: int, request: Request) -> dict:
    """What one step of a run did in full: ``command``, ``output`` (secrets are masked), ``exit`` code, ``seconds`` and
    ``cut`` (it was longer than what is kept). ``n`` is in the events of the run. ``running``: it is still going, this
    is the end of what it has printed so far. 404 when the step has no output or it is not kept any more
    (``keep_output_days``)."""
    job = _run(request, job_id)
    out = runner.output(job, n)
    if out is None:
        raise HTTPException(404, "the output of this step is not there (any more)")
    return out


def _sse_data(line: str, at: float | None = None) -> str:
    """One log entry as one SSE message: every physical line gets its own ``data:`` (the browser joins
    them with newlines again), so a multi-line entry cannot break the framing (review B-17). Its ``id`` is when the
    line was written, 0 when nobody knows."""
    parts = line.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return f"id: {at or 0}\n" + "".join(f"data: {p}\n" for p in parts) + "\n"


@app.get("/api/jobs/{job_id}/stream")
async def stream_job(job_id: str, request: Request) -> StreamingResponse:
    """Server-Sent Events: `data:` log lines (`id:` = when each was written), `event: ev` structured events,
    `event: done` at the end."""
    job = _run(request, job_id)

    async def events():
        sent = evs = 0
        last = time.monotonic()
        while True:
            if not _shows_run(request, job):  # it waited, and works on other machines now than when it was asked for
                return
            while sent < len(job.lines) and _shows_run(request, job):
                yield _sse_data(job.lines[sent], job.times[sent] if sent < len(job.times) else None)
                sent += 1
            while evs < len(job.events) and _shows_run(request, job):
                yield f"event: ev\ndata: {json.dumps(job.events[evs])}\n\n"
                evs += 1
            if job.status in DONE and sent >= len(job.lines) and evs >= len(job.events):
                yield f"event: done\ndata: {job.status}\n\n"
                return
            if time.monotonic() - last > 15:
                yield ": keep-alive\n\n"
                last = time.monotonic()
            await asyncio.sleep(0.25)

    return StreamingResponse(events(), media_type="text/event-stream")


class CancelIn(BaseModel):
    waiting: bool = False  # only take it out of the queue
    now: bool = False  # end the step that is going too


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str, request: Request, body: CancelIn | None = None) -> dict:
    """Stop a running job before its next step (the current one finishes). A run that waits in the
    queue is taken back: it never starts. With ``waiting: true`` only that: 409 when it has started meanwhile.
    ``now: true`` also ends the command that is running on the machine, which may leave it half done; a task on
    Proxmox is always waited for. Can be asked for after a plain cancel. The next rollout goes on where it stopped."""
    waiting = bool(body and body.waiting)
    if job_id in runner.jobs:
        run = _run(request, job_id)
        auditlog.note(f"{run.action} {run.target or ''}".strip(), run=job_id)
        need(_machines(request), run.machines or [], "run")
    if not runner.cancel(job_id, waiting, bool(body and body.now)):
        raise HTTPException(409, "this run does not wait any more: it has started or ended" if waiting
                            else "the job is not running")
    return {"ok": True}


class RerunIn(BaseModel):
    queue: bool = False  # as in POST /api/jobs


@app.post("/api/jobs/{job_id}/rerun")
def rerun_job(job_id: str, request: Request, body: RerunIn | None = None) -> dict:
    """Start the same run again: same action, target and options, or the job definition (as it is now)
    with the same params. ``queue: true`` as in POST /api/jobs."""
    queue = bool(body and body.queue)
    old = _run(request, job_id)
    auditlog.note(f"{old.action} {old.target or ''}".strip(), run=job_id)
    try:
        if old.job_def:
            jd = store.get_jobdef(old.job_def)
            if not jd:
                raise HTTPException(404, f"job definition '{old.job_def}' no longer exists")
            job = runner.submit_pipeline(jd, source="rerun", actor=_actor(request),
                                         params=resolve_params(jd, old.params), rerun_of=old.id, queue=queue)
        elif old.action == "vm-restore":
            raise ValueError("a restore overwrites the machine: start it again from the page Backups")
        else:
            target, options = old.again()  # a machine that was renamed since is still meant
            options = _nothing_goes(request, old.action, options)
            job = runner.submit(old.action, target, options, source="rerun", actor=_actor(request),
                                rerun_of=old.id, queue=queue)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    except JobBusy:
        raise  # answered by _job_busy: 409 with the running job
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e
    return _run_out(request, job)


# --- job definitions (pipelines) ---------------------------------------------------
def _jobdef_out(jd: JobDef) -> dict:
    runs = runner.runs_of(jd.id)
    return {"job": jd.model_dump(mode="json"), "runs": [r.summary() for r in runs[:10]],
            "next": scheduler.next_for(jd.id) if jd.enabled else None,
            "token": trigger_tokens.info(jd.id), "secrets_set": store.secret_keys(JOB_SECRETS + jd.id),
            "running": any(r.status in ("queued", "running") and not r.waiting for r in runs),
            "waiting": any(r.waiting for r in runs)}


def _shows_def(request: Request, jd: JobDef) -> bool:
    """A job definition is visible to whoever may see every machine it works on right now."""
    machines = _machines(request)
    if machines is None:
        return True
    names = run_machines("pipeline", jd.id, jd, store.list_machines)
    return bool(names) and all(n in machines for n in names)


def _get_jobdef(job_id: str, request: Request | None = None) -> JobDef:
    try:
        jd = store.get_jobdef(job_id)
    except ValidationError as e:  # a hand-edited file that does not load: say why
        name = f"jobs/{job_id}.yaml"
        raise HTTPException(422, f"{name} does not load: {store.broken_jobdefs().get(name, 'invalid')}") from e
    if not jd or (request is not None and not _shows_def(request, jd)):
        raise HTTPException(404, "job definition not found")
    return jd


@app.get("/api/job-defs")
def list_jobdefs(request: Request) -> dict:
    """Job definitions with their last 10 runs, next scheduled run and trigger token state."""
    return {"jobs": [_jobdef_out(jd) for jd in store.list_jobdefs() if _shows_def(request, jd)],
            "broken": store.broken_jobdefs() if _machines(request) is None else {}}


@app.get("/api/job-defs/{job_id}")
def get_jobdef(job_id: str, request: Request) -> dict:
    jd = _get_jobdef(job_id, request)
    out = _jobdef_out(jd)
    out["runs"] = [r.summary() for r in runner.runs_of(jd.id)]
    out["schedules"] = [{"cron": c, "error": validate_cron(c), "next": next_runs(c, datetime.now(), 3)}
                        for c in jd.triggers.schedules]
    return out


def _validate_jobdef(jd: JobDef) -> None:
    errors: list[str] = []
    for c in jd.triggers.schedules:
        if err := validate_cron(c):
            errors.append(f"schedule '{c}': {err}")
    mods = store.modules()
    secrets_set = set(store.secret_keys(JOB_SECRETS + jd.id))
    defaults = {k: p.default for k, p in jd.params.items()}
    images = {i.id for i in store.list_images()}
    for stage in jd.stages:
        for st in stage.steps:
            where = f"{stage.name} › {st.name}"
            if st.action in ("configure", "check", "updates", "upgrade", "power", "deploy",
                             "dns-machines") and st.hosts.empty:
                errors.append(f"{where}: pick the hosts (all, names or tags)")
            if st.action == "image-build" and st.target and st.target not in images:
                errors.append(f"{where}: no image '{st.target}'")
            if st.action in INTEGRATION_ACTIONS and st.target and not store.get_integration(st.target):
                errors.append(f"{where}: no connection '{st.target}'")
            if st.modules is not None and st.action not in ("configure", "check", "deploy"):
                errors.append(f"{where}: a module list only works with configure, check or deploy")
            ids = [m.key for m in st.modules or []]
            if len(ids) != len(set(ids)):
                errors.append(f"{where}: a module can be in the list only once")
            errors.extend(f"{where}: {e}" for e in same_copies(
                [(m.key, substitute(m.inputs, defaults)) for m in st.modules or []], mods))
            for sel in st.modules or []:
                mod = mods.get(sel.key)
                if not mod:
                    errors.append(f"{where}: unknown module '{sel.id}'")
                    continue
                if sel.instance and not mod.instances:
                    errors.append(f"{where}: '{sel.id}' can be in the list only once: leave out `instance`")
                errors.extend(f"{where}: {e}" for e in check_inputs(mod, substitute(sel.inputs, defaults), secrets_set))
    for clashes in (nas_engine.share_clashes, rule_clashes, dns_engine.step_clashes, proxy_engine.step_clashes):
        errors += clashes(store, jd)
    if jd.notify.channels:
        there = {c.name for c in store.load_settings().notifications}
        errors.extend(f"notifications: no channel named '{c.channel}' in the settings"
                      for c in jd.notify.channels if c.channel not in there)
    if errors:
        raise HTTPException(422, "; ".join(errors))


def _save_jobdef(jd: JobDef, request: Request) -> None:
    job_id = jd.id
    _validate_jobdef(jd)
    was = store.get_jobdef(job_id)
    new = was is None

    # A channel without events is there only for the jobs that name it: naming it takes the right to read its secrets.
    private = {c.name: channel_secrets(c) for c in store.load_settings().notifications if not c.events}

    def names(d: JobDef) -> dict[str, dict]:
        out = _secret_names(d.model_dump(mode="json"))
        defaults = {k: p.default for k, p in d.params.items()}
        out |= _selection_secrets([m.model_copy(update={"inputs": substitute(m.inputs, defaults)})
                                   for st in d.stages for step in st.steps for m in step.modules or []]) | out
        for secret in [s for c in d.notify.channels for s in private.get(c.channel, [])]:
            out.setdefault(secret, {"generate": False, "env": None})
        return out

    _check_secret_rights(request, names(jd), names(was) if was else None)
    _job_certificate_rights(request, jd, was)
    sels = [m for st in jd.stages for step in st.steps for m in step.modules or []]
    with _commit(request, f"proxer: {'add' if new else 'update'} job {job_id}"), \
            _approvals(request, JOB_SECRETS + job_id, sels):
        _keep_what_jobs_set(store.get_jobdef(job_id), jd)  # first: a write that fails must not lose the rules
        store.save_jobdef(jd, actor=_actor(request))


@app.put("/api/job-defs/{job_id}", dependencies=[_refuse_gone(GONE_JOB_FIELDS)])
def put_jobdef(job_id: str, jd: JobDef, request: Request, create: bool = False) -> dict:
    """Create or replace a job definition. ``?create=true``: 409 when there is one with this id."""
    if jd.id != job_id:
        raise HTTPException(422, "the id in the body must match the URL")
    with store.lock:  # what the checks saw must still be true when the file is written
        if create and store.get_jobdef(job_id) is not None:
            raise HTTPException(409, f"a job with the id '{job_id}' already exists")
        _save_jobdef(jd, request)
    return get_jobdef(job_id, request)


class StepChangeIn(BaseModel):
    step: PipelineStep  # as it is now
    options: dict[str, Any] | None = None  # what it should say instead; null removes the step


@app.post("/api/job-defs/{job_id}/step")
def change_job_step(job_id: str, body: StepChangeIn, request: Request) -> dict:
    """Change the options of one declaring step (dns-record, dns-machines, proxy-host, nas-share) or remove it, and
    leave the rest of the job as it is. 409 when the job does not have the step any more. A stage without steps goes,
    and so does a job without stages (``job``: null)."""
    if body.step.action not in DECLARING:
        raise HTTPException(422, f"only the steps {', '.join(sorted(DECLARING))} can be changed on their own")
    auditlog.note(f"{job_id}: {body.step.name}")
    with store.lock:
        jd = store.get_jobdef(job_id)
        try:
            now = change_step(jd, body.step, body.options) if jd else None
        except KeyError:
            jd = None
        if jd is None:
            raise HTTPException(409, f"the job {job_id} was changed meanwhile and does not have this step any more; "
                                     "reload the page")
        if now is None:
            delete_jobdef(job_id, request)
            return {"job": None}
        return {"job": put_jobdef(job_id, JobDef.model_validate(now.model_dump()), request)["job"]}


def _keep_what_jobs_set(was: JobDef | None, now: JobDef | None) -> None:
    """A job that goes takes nothing with it. How long backups stay must not change: rules a job no longer has go
    into the connection. Its shares are marked, so that no apply removes them from the NAS."""
    for conn in sorted({st.target for stage in (was.stages if was else []) for st in stage.steps
                        if st.action == "nas-share" and st.target}):
        gone = {k for s in nas_engine.shares_of(was, conn) for k in s.shares}
        state = store.integration_state(conn).get("nas_owned")
        if gone and isinstance(state, dict):
            owned = nas_engine.Owned.load({"nas_owned": state}, str(state.get("host") or ""))
            owned.note_shares(gone)
            store.update_integration_state(conn, nas_owned=owned.to_json())
    for conn in sorted({st.target for stage in (was.stages if was else []) for st in stage.steps
                        if st.action == "pbs-apply" and st.target}):
        rules = rules_of(was, conn)
        if not rules or (now and rules_of(now, conn)):
            continue
        try:
            integ = store.get_integration(conn)
        except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
            log.warning("the rules of job %s are not kept, connection %s does not load: %s", was.id, conn,
                        type(e).__name__)
            continue
        if integ:
            store.save_integration(integ.model_copy(update={"config": {**integ.config, **rules}}))


@app.delete("/api/job-defs/{job_id}")
def delete_jobdef(job_id: str, request: Request) -> dict:
    with _commit(request, f"proxer: remove job {job_id}"), _approvals(request, JOB_SECRETS + job_id):
        try:
            was = store.get_jobdef(job_id)
        except (ValidationError, ValueError):
            was = None  # a broken file can be removed as well
        _keep_what_jobs_set(was, None)
        if not store.delete_jobdef(job_id, actor=_actor(request)):
            raise HTTPException(404, "job definition not found")
    trigger_tokens.revoke(job_id)
    return {"ok": True, "note": "Its past runs stay in the run history."}


@app.post("/api/job-defs/preview-hosts")
def preview_hosts(scope: HostScope) -> dict:
    """Which machines a host scope matches right now. ``not_connected``: hosts a run leaves alone until their
    first connection check."""
    machines = store.list_machines()
    res = scope_preview(scope, machines)
    waiting = {m.name for m in machines if isinstance(m, Host) and not store.host_connected(m)}
    return {**res, "not_connected": [n for n in res["hosts"] if n in waiting]}


class CronIn(BaseModel):
    cron: str


@app.post("/api/cron/preview")
def cron_preview(body: CronIn) -> dict:
    """Is a cron expression valid, and when would it run next (the next 3 times)."""
    return {"error": validate_cron(body.cron), "next": next_runs(body.cron, datetime.now(), 3)}


class RunIn(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)
    queue: bool = False  # as in POST /api/jobs


def _start_def(jd: JobDef, params: dict | None, source: str, actor: str, queue: bool = False) -> Job:
    try:
        resolved = resolve_params(jd, params)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    try:
        return runner.submit_pipeline(jd, source=source, actor=actor, params=resolved, queue=queue)
    except JobBusy:
        raise  # answered by _job_busy: 409 with the running job
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e


@app.post("/api/job-defs/{job_id}/run")
def run_jobdef(job_id: str, request: Request, body: RunIn | None = None) -> dict:
    """Start a run of a job definition (session or a write token). Body: ``{"params": {...}}``;
    ``queue: true`` as in POST /api/jobs."""
    jd = _get_jobdef(job_id, request)
    source = "api" if getattr(request.state, "token", None) else "ui"
    body = body or RunIn()
    return _run_out(request, _start_def(jd, body.params, source, _actor(request), body.queue))


@app.post("/api/job-defs/{job_id}/token")
def rotate_trigger_token(job_id: str, request: Request) -> dict:
    """Create or replace the job's trigger token for POST /api/hooks/jobs/<id>. Shown once."""
    _get_jobdef(job_id)
    token = trigger_tokens.rotate(job_id)
    return {"token": token, **(trigger_tokens.info(job_id) or {})}


@app.delete("/api/job-defs/{job_id}/token")
def revoke_trigger_token(job_id: str) -> dict:
    if not trigger_tokens.revoke(job_id):
        raise HTTPException(404, "this job has no trigger token")
    return {"ok": True}


@app.post("/api/hooks/jobs/{job_id}")
async def hook_job(job_id: str, request: Request) -> dict:
    """Start a run with the job's trigger token: header ``X-Proxer-Token`` (or ``?token=``). Needs
    ``triggers.api: true``; no session or API token. Body (optional): ``{"params": {...}}``. A body sent as a
    form (a git server's webhook) is not read: the run starts without params."""
    client = request.client.host if request.client else "?"
    wait = hook_limiter.allow(client)
    if wait:
        raise HTTPException(429, "too many requests", headers={"Retry-After": str(wait)})
    token = request.headers.get("x-proxer-token") or request.query_params.get("token")
    jd = store.get_jobdef(job_id)
    ok = trigger_tokens.check(job_id, token)  # always compared, so timing says nothing about the job
    if not (ok and jd and jd.enabled and jd.triggers.api):
        hook_limiter.failed(client)
        raise HTTPException(401, "invalid trigger token, or the job does not allow API triggers")
    params: dict = {}
    raw = await request.body()
    if raw.strip():
        try:
            data = json.loads(raw)
        except ValueError as e:
            # A git server may send its event as a form. That is no params, and no reason to refuse the token's
            # owner: the run starts without. Whoever says JSON, or nothing, and sends something else gets told.
            kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
            if kind in ("application/x-www-form-urlencoded", "multipart/form-data"):
                return _start_def(jd, {}, "hook", "hook").summary()
            raise HTTPException(422, "the body must be JSON: {\"params\": {...}}") from e
        if not isinstance(data, dict) or not isinstance(data.get("params", {}), dict):
            raise HTTPException(422, "the body must be JSON: {\"params\": {...}}")
        params = data.get("params") or {}
    return _start_def(jd, params, "hook", "hook").summary()


# --- integrations (connections to external applications) -----------------------------------------
def _integration_out(integ: Integration, state: dict | None = None) -> dict:
    from .integrations import provider_types

    cls = provider_types().get(integ.type)
    st = state if state is not None else store.integration_state(integ.id)
    dns = st.get("dns") or {}
    proxy = st.get("proxy") or {}
    nas = st.get("nas") or {}
    pbs = st.get("pbs") or {}

    alerts = connectionchecks.nas_alerts(store, integ, st)
    health = connectionchecks.view(store, integ, st, store.load_settings().connection_check_interval_min)

    def compared(report: dict) -> dict | None:  # one that ended before anything was read counts nothing
        return None if report.get("error") and not report.get("items") else report.get("counts")

    return {**integ.model_dump(mode="json"), "label": cls.label if cls else integ.type,
            "capabilities": sorted(cls.capabilities) if cls else [], "status": st.get("status"),
            "health": health, "deployed": deployedapps.view(integ, st, health),
            "alerts": alerts["items"], "alerts_error": alerts["error"],
            "dns_counts": compared(dns), "dns_checked": dns.get("checked"),
            "proxy_counts": compared(proxy), "proxy_checked": proxy.get("checked"),
            "nas_counts": compared(nas), "nas_checked": nas.get("checked"),
            "pbs_counts": compared(pbs), "pbs_checked": pbs.get("checked")}


def _get_integration(integration_id: str) -> Integration:
    try:
        integ = store.get_integration(integration_id)
    except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
        raise HTTPException(422, f"integrations/{integration_id}.yaml does not load: "
                                 f"{str(e).splitlines()[0][:200]}") from None
    if not integ:
        raise HTTPException(404, "connection not found")
    return integ


def _integration_error(e: IntegrationError) -> HTTPException:
    code = 409 if e.kind == "conflict" else 422 if e.kind == "config" else 502
    return HTTPException(code, str(e))


@app.get("/api/integrations")
def list_integrations(uses: bool = False) -> dict:
    """Connections to external applications, each with its provider's label and capabilities, whether it answers
    (``health``: state ok | failing = one failure so far | down | unknown, kind, message, checked, since, last_ok,
    ``stale`` = not asked for too long, next), the alerts of a NAS or about
    the apps of deployz (``alerts``; ``alerts_error``: why they could not be read last time), those apps (``deployed``:
    checked, version = of deployz, items with id, name, group = prod or dev, url, version, update = the version that is
    ready, deployment, state; null for other connections), and the counts of the last comparison.
    ``status``: how the last run or connection test ended. ``?uses=true`` adds what depends on each (``uses``: how many
    dns records, proxy hosts and nas folders Proxer wants there, machines, jobs, apps, certificates, backups;
    ``unread`` = why the numbers are not known; null when it could not be worked out)."""
    from .connectionuse import uses_or_none as depending

    state, on = store.load_integration_state(), depending(store) if uses else {}
    return {"integrations": [{**_integration_out(i, state.get(i.id) or {}), **({"uses": on.get(i.id)} if uses else {})}
                             for i in store.list_integrations()],
            "broken": store.broken_integrations()}


@app.get("/api/integrations/types")
def integration_types() -> list[dict]:
    """The providers: type, label, capabilities, supported products and versions, what the credentials
    must be, and the JSON Schema of the provider's ``config``."""
    from .integrations import describe_types

    return describe_types()


@app.get("/api/integrations/{integration_id}")
def get_integration(integration_id: str) -> dict:
    """One connection with its last DNS check (``dns``), the records Proxer owns there (``owned``) and
    the records it wants right now (``desired``, worked out from the spec without asking the product; ``job``: the
    job whose step wants it). ``machines_job``: the job with the rule for machines."""
    from .integrations import parse_config, provider_class
    from .integrations.dns import DnsConfig

    integ = _get_integration(integration_id)
    st = store.integration_state(integ.id)
    out = {**_integration_out(integ, st), "dns": st.get("dns"), "owned": st.get("owned") or [], "desired": [],
           "notes": [], "machines_job": None}
    try:
        cfg = parse_config(provider_class(integ), integ.config)
        if isinstance(cfg, DnsConfig):
            wanted, notes = dns_engine.wanted_records(store, integ.id, cfg, engine.address)
            out["desired"] = [{"name": w.record.name, "type": w.record.type, "value": w.record.value,
                               "ttl": w.record.ttl, "source": w.source, "job": w.job} for w in wanted]
            out["notes"] = notes
            out["machines_job"] = next((j for j, _ in dns_engine.job_dns(store, integ.id).rules), None)
    except IntegrationError as e:
        out["notes"] = [{"note": str(e)}]
    return out


def _integration_secret_rights(request: Request, integ: Integration, was: Integration | None) -> None:
    """The author needs read access to the secret a connection sends to its endpoint. A stored reference
    stays allowed only while the target stays the same (type, endpoint and TLS rules, see same_target):
    otherwise someone without access could point the connection (and with it the secret) at a server of
    their own."""
    from .integrations.http import same_target

    name = integ.credentials.secret
    if not name:
        return
    kept = same_target(integ, was) and was is not None and was.credentials.secret == name
    ref = {name: {"generate": False, "env": None}}
    _check_secret_rights(request, ref, ref if kept else None)
    meta = _vault_call(vault.meta, name)
    if meta is None:
        raise HTTPException(422, f"credentials: no secret named '{name}' in the secret store")
    env = _vault_call(vault.env, meta.get("env") or DEFAULT_ENV)
    if env is not None and not env.get("jobs"):
        raise HTTPException(422, f"credentials: the secret '{name}' is in the environment '{env['id']}', which "
                                 "jobs may not use; a connection is used by jobs")


def _proxy_certificate_rights(request: Request, integ: Integration, was: Integration | None) -> None:
    """The certificates a proxy connection's hosts take from the secret store are uploaded to its endpoint
    with their private keys: the author needs read access to each one they add (the same rule as for the
    credentials), and each must be a certificate that jobs may use."""
    from .integrations.http import same_target

    # the apps with a host here send theirs to the same endpoint
    apps = [a.address.certificate for a in store.list_apps() if a.address.proxy == integ.id and a.address.certificate
            and not a.address.certificate.startswith("npm:") and vault.exists(a.address.certificate)]
    # and so do the hosts of jobs
    jobs = [n for jd in store.list_jobdefs() for conn, n in proxy_engine.certificates_of(jd) if conn == integ.id
            and vault.exists(n)]
    names = list(dict.fromkeys([*store_certificates(integ), *apps, *jobs]))
    if not names:
        return
    old = [*store_certificates(was), *apps, *jobs] if was is not None and same_target(integ, was) else []
    _check_secret_rights(request, {n: {"generate": False, "env": None} for n in names},
                         {n: {"generate": False, "env": None} for n in old})
    _usable_certificates(names)


def _job_certificate_rights(request: Request, jd: JobDef, was: JobDef | None) -> None:
    """The same for the hosts a job wants (``proxy-host``). A certificate the job sends to that connection already
    is not asked about again."""
    new = proxy_engine.certificates_of(jd)
    old = set(proxy_engine.certificates_of(was)) if was else set()
    if added := {name for conn, name in new if (conn, name) not in old}:
        _check_secret_rights(request, {n: {"generate": False, "env": None} for n in added})
    _usable_certificates(list(dict.fromkeys(name for _, name in new)))


def _usable_certificates(names: list[str]) -> None:
    for name in names:
        meta = _vault_call(vault.meta, name)
        if meta is None:
            raise HTTPException(422, f"proxy host: no certificate named '{name}' in the secret store (use "
                                     "npm:<id or name> for a certificate the proxy holds itself)")
        if meta.get("kind") != "certificate":
            raise HTTPException(422, f"proxy host: the secret '{name}' is a {meta.get('kind')}, not a certificate")
        env = _vault_call(vault.env, meta.get("env") or DEFAULT_ENV)
        if env is not None and not env.get("jobs"):
            raise HTTPException(422, f"proxy host: the certificate '{name}' is in the environment '{env['id']}', "
                                     "which jobs may not use")


@app.put("/api/integrations/{integration_id}")
def put_integration(integration_id: str, integ: Integration, request: Request, create: bool = False) -> dict:
    """Create or change a connection (integrations/<id>.yaml, one commit). ``config`` is checked by the
    provider. ``?create=true`` answers 409 when the id exists."""
    from .integrations import check_integration, parse_config, provider_class
    from .integrations.dns import DnsConfig
    from .integrations.nas import NasConfig
    from .integrations.proxy import ProxyConfig

    if integ.id != integration_id:
        raise HTTPException(422, "the id in the body must match the URL")
    with store.lock:  # what the checks saw must still be true when the file is written
        try:
            was = store.get_integration(integration_id)
        except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError):
            was = None  # a file that does not load is replaced
        if create and (was is not None or (store.integrations_dir / f"{integration_id}.yaml").exists()):
            raise HTTPException(409, f"a connection '{integration_id}' exists already")
        try:
            integ = check_integration(integ)
        except IntegrationError as e:
            raise HTTPException(422, str(e)) from None
        _integration_secret_rights(request, integ, was)
        _proxy_certificate_rights(request, integ, was)
        with _commit(request, f"proxer: {'update' if was else 'add'} connection {integration_id}"):
            cfg = parse_config(provider_class(integ), integ.config)
            for kind, clashes in ((NasConfig, nas_engine.config_clashes), (DnsConfig, dns_engine.config_clashes),
                                  (ProxyConfig, proxy_engine.config_clashes)):
                if isinstance(cfg, kind) and (found := clashes(store, integration_id, cfg)):
                    raise HTTPException(422, "; ".join(found))
            store.save_integration(integ)
    return get_integration(integration_id)


@app.delete("/api/integrations/{integration_id}")
def delete_integration(integration_id: str, request: Request) -> dict:
    users = sorted({jd.id for jd in store.list_jobdefs() for stage in jd.stages for st in stage.steps
                    if st.action in INTEGRATION_ACTIONS and st.target == integration_id})
    if users:
        raise HTTPException(409, f"connection {integration_id} is used by the job(s) {', '.join(users)}; change "
                                 "those first")
    apps = sorted(a.id for a in store.list_apps() if integration_id in (a.address.dns, a.address.proxy))
    if apps:
        raise HTTPException(409, f"connection {integration_id} has the address of the app(s) {', '.join(apps)}; change "
                                 "those first")
    if plugs := energy_users(store, integration_id):
        raise HTTPException(409, f"connection {integration_id} is used on the page Energy by {', '.join(plugs)}; "
                                 "change that first")
    with _commit(request, f"proxer: remove connection {integration_id}"):
        if not store.delete_integration(integration_id):
            raise HTTPException(404, "connection not found")
    return {"ok": True, "note": "Nothing was changed on the application: what Proxer created stays there."}


@app.post("/api/integrations/{integration_id}/test")
def test_integration(integration_id: str, request: Request, draft: Integration | None = None) -> dict:
    """Connection test: log in and read something cheap. Without a body the saved connection is tested;
    with a connection in the body that draft is (nothing is saved; you need read access to its secret).
    Answers ``{ok, message}``; a failed test is ``ok: false`` with the reason, not an HTTP error."""
    from .integrations import check_integration, instantiate, open_provider

    provider = saved = failure = target = None
    try:
        if draft is None:
            saved = _get_integration(integration_id)
            target = connectionchecks.target_of(store, saved)
            provider = open_provider(store, vault, integration_id, _actor(request))
        else:
            draft = check_integration(draft)
            secret = None
            if draft.credentials.secret:
                _need(request, draft.credentials.secret, "read")  # sending it somewhere is a use of the value
                secret = vault.get(draft.credentials.secret, actor=_actor(request))
            provider = instantiate(draft, secret)
        result = {"ok": True, "message": provider.test(), "kind": None}
    except IntegrationError as e:
        result, failure = {"ok": False, "message": str(e), "kind": e.kind}, e
    finally:
        if provider is not None:
            provider.close()
    result["checked"] = time.time()
    if draft is None:
        store.update_integration_state(integration_id, status={"ok": result["ok"], "message": result["message"],
                                                               "checked": result["checked"]})
        if saved is not None and saved.enabled:
            connectionchecks.heard(store, saved, failure, result["message"], target=target)
    log.info("connection test %s by %s: %s", integration_id, _actor(request), "ok" if result["ok"] else "failed")
    return result


register_documentation(app, store=store, pages=documentation_pages, folder=notes_folder, shows_secret=_lists_secret,
                       commit=_commit, is_admin=lambda request: _principal(request).admin)
register_dns(app, store=store, engine=engine, get_integration=_get_integration, show=get_integration, commit=_commit,
             actor=_actor, error=_integration_error, put_jobdef=put_jobdef)
register_proxy(app, store=store, engine=engine, get_integration=_get_integration, commit=_commit, actor=_actor,
               error=_integration_error, check_rights=_proxy_certificate_rights,
               check_job_rights=_job_certificate_rights, put_jobdef=put_jobdef)
register_nas(app, store=store, engine=engine, get_integration=_get_integration, commit=_commit, actor=_actor,
             error=_integration_error, put_integration=put_integration, put_jobdef=put_jobdef)
register_energy(app, store=store, energy=energy, get_integration=_get_integration, commit=_commit,
                error=_integration_error)
register_own_backup(app, store=store, engine=engine, commit=_commit, actor=_actor, error=_integration_error,
                    put_integration=put_integration, put_jobdef=put_jobdef, notifier=notifier)


# --- Discord -------------------------------------------------------------------------
class WebhookIn(BaseModel):
    name: str
    url: str
    description: str = ""


@app.get("/api/discord/webhooks")
def list_webhooks(request: Request) -> list[dict]:
    """Secret-store entries that can serve as a Discord webhook (kind url) in the environments you may
    list. Names only."""
    levels = Levels(request)
    return [{"name": e["name"], "description": e.get("description") or ""} for e in vault.list()
            if e.get("kind") == "url" and allows(levels.of(e), "list")]


@app.post("/api/discord/webhooks")
def put_webhook(body: WebhookIn, request: Request) -> dict:
    """Store a Discord webhook URL in the secret store (kind url)."""
    auditlog.note(body.name)
    if not valid_name(body.name):
        raise HTTPException(422, "secret name: lowercase letters, digits and . _ / - (max 128)")
    try:
        url = check_webhook(body.url)
    except NotifyError as e:
        raise HTTPException(422, str(e)) from e
    # Same rules as any other write to the secret store (environment access, reserved names), and an
    # existing entry is only replaced when it is a webhook already: never a password by accident.
    if vault.exists(body.name):
        if _need(request, body.name, "put").get("kind") != "url":
            raise HTTPException(409, f"'{body.name}' exists and is not a URL entry; pick another name")
    _write_secret(body.name, SecretIn(kind="url", value=url, description=body.description or "Discord webhook"),
                  request, create=not vault.exists(body.name))
    return {"ok": True, "name": body.name}


class NotifyTestIn(BaseModel):
    webhook_secret: str
    mention: str | None = None


@app.post("/api/discord/test")
def test_webhook(body: NotifyTestIn, request: Request) -> dict:
    """Send a test message to the webhook stored under ``webhook_secret``."""
    if not valid_name(body.webhook_secret) or not vault.exists(body.webhook_secret):
        raise HTTPException(404, f"no secret named '{body.webhook_secret}'")
    _need(request, body.webhook_secret, "read")  # sending it somewhere is a use of the value
    try:
        ch = DiscordChannel(type="discord", name="test", secret=body.webhook_secret, mention=body.mention)
    except ValidationError as e:
        raise HTTPException(422, e.errors()[0]["msg"]) from e
    try:
        notifier.send(ch, Message("Proxer test notification", ["The webhook works."], "settings", "info", "test"),
                      actor=_actor(request))
    except NotifyError as e:
        raise HTTPException(502, str(e)) from e
    return {"ok": True}


register_notifications(app, notifier=notifier, need=_need)


register_audit(app, audit=audit)


def _check_deletion(request: Request, method: str, path: str, raw: bytes) -> None:
    """What the route would say about the rights of a token, before a deletion is looked at for it: a machine or a
    secret it may not see must not be described in the answer."""
    route, parts = auditlog.find(method, path)
    if route == "DELETE /api/secrets/{name:path}":
        _need(request, parts[0], "write")
    limit = _machines(request)
    if limit is None:
        return

    def run(action: str, target: str | None, options: dict, jd: JobDef | None = None) -> None:
        check_run(limit, action, options, run_machines(action, target, jd, store.list_machines, runner._app_machines))

    if route == "POST /api/jobs":
        try:
            body = JobIn.model_validate_json(raw)
        except ValidationError:
            return  # its route says 422
        run(body.action, body.target, body.options)
    elif route == "POST /api/job-defs/{job_id}/run":
        run("pipeline", parts[0], {}, _get_jobdef(parts[0], request))
    elif route == "POST /api/jobs/{job_id}/rerun":
        old = _run(request, parts[0])
        jd = _get_jobdef(old.job_def, request) if old.job_def else None
        target, options = old.again()
        run(old.action, target, options, jd)
    elif route == "DELETE /api/apps/{app_id}":
        names = runner._app_machines(parts[0])
        if not names or any(n not in limit for n in names):
            raise HTTPException(404, "app not found")
        need(limit, names, "run")


deletions = Deletions(store.state_dir / DELETIONS_FILE, vault)
_hold_deletion = register_deletions(
    app, deletions=deletions, judge=Judge(store, engine, vault, lambda i: runner.jobs.get(i), trigger_tokens.info),
    tokens=tokens, notifier=notifier, store=store, actor=_actor, machines=_machines,
    allows=lambda scope, method, path: _scope_allows(scope, method, path, token=False), check=_check_deletion,
    secrets=lambda request, env, level: allows(
        _env_levels(request).get(env, "write" if request.state.scope == "admin" else "none"), level))


def _commit_author(request: Request) -> str | None:
    actor = getattr(request.state, "actor", None)
    return actor.replace(":", "-") if actor else None


register_hub(app, hub=hub, author=_commit_author, approvals=_approvals)
put_app, describe_app = register_apps(app, store=store, engine=engine, hub=hub, runs=runner.all, commit=_commit,
                                      actor=_actor, author=_commit_author, machines=_machines,
                                      approvals=_approvals, check_rights=_check_secret_rights,
                                      secret_names=_selection_secrets, principal=_principal,
                                      new_machine=_check_new_vm, addresses=ipam.lock)
register_images(app, store=store, lock=ipam.lock, machines=_machines, put_vm=put_vm, put_host=put_host,
                put_jobdef=put_jobdef,
                put_app=lambda spec, request: put_app(spec.id, AppIn(app=spec), request))


def _install_for_setup(kind: str, name: str, request: Request) -> None:
    if kind == "image":
        hub.add_image(name, author=_commit_author(request))
        return
    with _approvals(request, trusted=True):
        hub.install(name, author=_commit_author(request))


def _setup_secret(request: Request, name: str, description: str) -> None:
    """A generated password for something a guided setup writes; one that is there already is kept."""
    if not vault.exists(name):
        create_secret(SecretIn(name=name, kind="password", generate=True, description=description), request)


register_backups(app, store=store, engine=engine, machines=_machines, actor=_actor, error=_integration_error,
                 put_integration=put_integration, create_vm=create_vm, put_jobdef=put_jobdef,
                 install=_install_for_setup, new_secret=_setup_secret, token=status.token, jobs=backup_jobs,
                 put_settings=put_settings)
register_restore(app, store=store, engine=engine, machines=_machines, actor=_actor)
register_history(app, store=store, vault=vault, commit_as=COMMIT_AS, scrub=_scrub_diff, principal=_principal,
                 savers={"machine": put_vm, "host": put_host, "job": put_jobdef,
                         "baseline": lambda _id, spec, request: put_baseline(spec, request)},
                 check={"machine": _validate_vm, "job": lambda _id, spec: _validate_jobdef(spec),
                        "baseline": lambda _id, spec: _validate_selections(
                            spec.modules, set(store.secret_keys(BASELINE_SECRETS)))},
                 secret_names=_secret_names)


# --- before an update of Proxer itself (proxer/updatecheck.py) ----------------------------------
update_check = UpdateCheck(paths=UpdatePaths(data=WORKSPACE), installed=__version__,
                           state=WORKSPACE / ".proxer" / "releases.json")
self_update = SelfUpdate(update_check, runner)
release_watch = ReleaseWatch(self_update, store, emit=lambda *a: notifier.emit(*a), audit=audit)
self_update.before = release_watch.ended
scheduler.idle_hooks.append(release_watch.tick)


# --- the daily summary, and messages of an agent (proxer/summary.py) ----------------------------
def _summary(language: str) -> dict:
    live, runs = status.cluster(store.load_settings()), runner.all()
    return Collector(store, engine, live, runs, States(store, engine, live, runs).report, release_watch.newer,
                     language).report()


def _holds_secret(text: str) -> bool:
    try:
        return bool(SecretCheck(vault.entries()).page(text))
    except VaultError as e:
        raise HTTPException(503, "the secret store cannot be read, so the text cannot be checked against it") from e


def _own_container() -> int | None:
    """The ID of the container Proxer runs in: the one with its tag and this host name."""
    try:
        with closing(status.client(store.load_settings(), timeout=5)) as c:
            rows = [int(r["vmid"]) for r in c.get("/cluster/resources", type="vm") or []
                    if r.get("type") == "lxc" and r.get("name") == socket.gethostname()
                    and "proxer" in re.split(r"[;, ]", str(r.get("tags") or ""))]
    except (ProxmoxError, EngineError) as e:
        log.debug("the own container was not looked up: %s", e)
        return None
    return rows[0] if len(rows) == 1 else None


# --- the AI mode: a small language model in Proxer's own container, and the chat (proxer/ai/) ----
ask_model = Model(engine)
ai_switch = AiSwitch(store, runner, ask_model, _commit, Here(_own_container))
needs.ai_blocked = ai_switch.here.blocked
chats = Chats(ask_model)
register_ai(app, switch=ai_switch, chats=chats, runner=runner)


def _opening(facts: dict) -> str:
    """The first sentences of the daily summary, while the AI mode is on."""
    # nobody waits for it longer than for a cold start: the summary goes out without an opening then
    if not store.load_settings().ai.enabled:
        return ""
    return intro.write(Model(engine, within=90), facts, [m.name for m in store.list_machines()])


daily_summary = DailySummaries(store, notifier, _summary, opening=_opening)
scheduler.idle_hooks.append(daily_summary.tick)
register_summary(app, daily=daily_summary, notifier=notifier, actor=_actor, holds_secret=_holds_secret)


@app.get("/api/update")
def update_status(lookup: bool = False) -> dict:
    """What an update of Proxer itself would do, read-only: installed version and source, what the install
    follows, the version an update installs, the releases in between with their notes, free disk space, the rollback
    points and the commands that run the update in a terminal. ``changes.breaking``: the breaking changes of all these
    releases (``state``: none, some, or unknown when notes could not be read). ``start``: whether an admin can start it
    in the web UI now, and why not. ``lookup=true`` also asks the repository for its releases, each time (an answer of
    the last ten seconds is taken again); without it the last answer is shown. Data of the Proxmox host is
    ``available: false`` with the reason."""
    st = update_check.status(lookup=lookup, max_age=ASKED_SECONDS)
    blockers = self_update.blockers(st)
    return {**st, "start": {"possible": not blockers, "blockers": blockers}}


class UpdateStartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(max_length=20)
    seen: str = Field(max_length=64)
    accept_breaking: bool = False


@app.post("/api/update/start")
def start_update(body: UpdateStartIn, request: Request) -> dict:
    """Start the update of Proxer itself (admins in the web UI only, no API token). ``version``: the one
    GET /api/update names; ``seen``: its ``changes.breaking.mark``; ``accept_breaking``: needed unless there are
    certainly none. Proxer saves a rollback point, is offline for about a minute and goes back by itself when the
    update fails. Refused with 409 while runs are going, and when this install cannot be updated from here."""
    if getattr(request.state, "token", None):
        raise HTTPException(403, "an update of Proxer is started by a person in the web UI, not with an API token")
    auditlog.note(f"{__version__} to {body.version}")
    try:
        self_update.request(body.version, body.seen, body.accept_breaking)
    except CannotUpdate as e:
        raise HTTPException(e.status, str(e)) from None
    release_watch.asked(body.version, _actor(request))
    return self_update.report()


@app.get("/api/update/run")
def update_run() -> dict:
    """How the last update started in the web UI goes or went (admins only): ``state`` (idle, requested, running,
    succeeded, failed, refused, interrupted), ``from``, ``to``, ``step``, ``error``, ``rollback`` (none, done, failed),
    ``point`` (the name of its rollback point, "" when it has none or was put back),
    ``installed`` (the version that answers) and the end of its ``log``."""
    return self_update.report()


# --- the configuration of the service itself, its certificate and its restart (proxer/ownconfig.py) ---
own_config = OwnConfig(CONFIG_DIR / OWN_CONFIG)
restarter = Restarter(runner)  # its `holds`: what else a restart has to wait for
restarter.holds.append(self_update.held)
# no run, no update and no restart while an update or a restart is under way
runner.held = lambda: self_update.held() or restarter.held()


def _by_proxy(request: Request) -> bool:
    """Whether the browser reached Proxer by another name than the request says: only a reverse proxy does that."""
    origin = request.headers.get("origin")
    return origin is not None and origin.split("://", 1)[-1].rstrip("/") != request.headers.get("host", "")


register_own_config(app, own=own_config, restarter=restarter, runner=runner, update=update_check, actor=_actor,
                    by_proxy=_by_proxy,
                    cert=WebCert(os.environ.get("PROXER_TLS_CERT"), os.environ.get("PROXER_TLS_KEY"), CONFIG_DIR))


# --- MCP server (proxer/mcp.py) -----------------------------------------------------------------
mcp_server = McpServer(__version__)


@app.post(MCP_PATH)
async def mcp_endpoint(request: Request) -> Response:
    """Model Context Protocol (Streamable HTTP, JSON answers only) for AI agents. Authenticate with
    ``Authorization: Bearer <token>``; each tool is one REST call made with that very token."""
    try:
        payload = await request.json()
    except ValueError:
        return JSONResponse(mcp_error(None, -32700, "parse error"), status_code=400)
    if isinstance(payload, list) and len(payload) > 50:
        return JSONResponse(mcp_error(None, -32600, "batch too large (max 50 requests)"), status_code=400)
    if (o := auditlog.origin.get()) is not None:
        o.via = "mcp"  # for the requests the tools make below
    scope, is_token = request.state.scope, bool(getattr(request.state, "token", None))
    headers = {k: v for k in ("authorization", "cookie") if (v := request.headers.get(k))}

    def allowed(method: str, path: str) -> bool:
        return _scope_allows(scope, method, path, token=is_token)

    async def call(method: str, path: str, query: dict | None, body: Any) -> tuple[int, Any]:
        return await asgi_call(app, headers, method, path, query, body)

    if isinstance(payload, list):
        out = [r for r in [await mcp_server.handle(m, allowed, call) for m in payload] if r is not None]
        return JSONResponse(out) if out else Response(status_code=202)
    res = await mcp_server.handle(payload, allowed, call)
    return JSONResponse(res) if res is not None else Response(status_code=202)


@app.get(MCP_PATH)
def mcp_no_stream() -> Response:
    """No server-initiated stream: the MCP spec lets a server answer GET with 405."""
    return Response(status_code=405, headers={"Allow": "POST"})


# --- web UI --------------------------------------------------------------------
if STATIC_DIR.exists():
    class Assets(StaticFiles):
        """Their names change with their content (Vite), so a browser never has to ask again."""

        async def get_response(self, path: str, scope: Any) -> Response:
            r = await super().get_response(path, scope)
            if r.status_code in (200, 304):
                r.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return r

    app.mount("/assets", Assets(directory=STATIC_DIR / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> FileResponse:
        if full_path.startswith("api/"):
            raise HTTPException(404)
        # asked every time: it names the files of the version that runs
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})
