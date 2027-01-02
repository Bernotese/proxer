"""Deletions that wait for a person: a token with ``approve_deletes`` may create and change on its own, and what
deletes is kept here until somebody who is logged in approves it.

``Judge`` says whether a request deletes, in words a person can decide on, and what it would delete right now.
It is asked by the login guard (main._guard) before the request reaches its route, so it holds for the REST API and
the MCP server alike. An approved request is sent again exactly as it came, with the rights of its token, once; when
it would delete something else by then, it is dropped.

Every writing route is in one of these tables (tests/test_deletions.py checks it): ``DELETES``, ``MAY_DELETE`` with a
function that looks at the request, ``KEEPS``, or ``ACCOUNTS``, which such a token cannot use at all: it could give
itself a token without the property. The actions of a run are in ``RUN_DELETES`` and ``RUN_KEEPS``. A route in none
of them is refused. What the tables cannot see: a module or a command step that deletes with its own shell commands.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import yaml
from pydantic import ValidationError

from .auditlog import NOT_RECORDED, find
from .auth import _write_private
from .engine import EngineError, NullReporter
from .models import JobDef, PipelineStep, check_options
from .proxmox import ProxmoxError
from .statefile import load_json
from .vault import VaultError

log = logging.getLogger(__name__)

FILE_NAME = "deletions.json"
WAIT_HOURS = 24
KEEP_DONE = 100  # decided ones stay visible, the newest first
MAX_WAITING = 20  # per token
MAX_BODY = 256 * 1024
MAX_LINES = 40

_GIT = "The git history of the workspace keeps the file."
# Route -> (what it does, what is lost, the files in the workspace it is about). {0}, {1}: the parts of the path.
DELETES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "DELETE /api/vms/{name}": (
        "Take the machine {0} out of the spec", "Its settings and stored secrets go. On Proxmox it keeps running, and "
        f"a later run that may destroy machines can remove it. {_GIT}", ("vms/{0}.yaml",)),
    "DELETE /api/hosts/{name}": (
        "Remove the physical host {0}", "Its entry, stored secrets and check results go. The machine is not touched. "
        f"{_GIT}", ("hosts/{0}.yaml",)),
    "DELETE /api/modules/{module_id}": ("Delete the module {0}", f"{_GIT}", ("modules/{0}",)),
    "DELETE /api/hub/modules/{module_id}": ("Remove the module {0}", f"{_GIT}", ("modules/{0}",)),
    "DELETE /api/images/{image_id}": (
        "Delete the image {0}", f"New machines cannot be built from it any more. {_GIT}", ("images/{0}.yaml",)),
    "DELETE /api/apps/{app_id}": (
        "Take the app {0} out of the workspace", "What it set up keeps running on its machine, but Proxer does not "
        f"look after it any more. Its stored secrets go. {_GIT}", ("apps/{0}.yaml",)),
    "DELETE /api/app-sets/{set_id}": ("Delete a version of the app {0} no machine uses", f"{_GIT}", ("sets/{0}",)),
    "DELETE /api/job-defs/{job_id}": (
        "Delete the job {0}", f"Its schedules, trigger token and stored secrets go. {_GIT}", ("jobs/{0}.yaml",)),
    "DELETE /api/job-defs/{job_id}/token": (
        "Revoke the trigger token of the job {0}", "What starts the job with this token stops working.", ()),
    "DELETE /api/subnets/{subnet_id}": (
        "Delete the subnet {0}", f"Its ranges and reservations go. Machines keep their addresses. {_GIT}",
        ("subnets/{0}.yaml",)),
    "DELETE /api/subnets/{subnet_id}/reservations/{address}": (
        "Release the reservation {1} in the subnet {0}", "Another machine can get the address.", ("subnets/{0}.yaml",)),
    "DELETE /api/certificates/{cert_id}": (
        "Delete the certificate {0}", "It is not renewed any more. The certificate itself stays in the secret store. "
        f"{_GIT}", ("certificates/{0}.yaml",)),
    "DELETE /api/integrations/{integration_id}": (
        "Delete the connection {0}", "Proxer forgets which records, proxy hosts or shares there are its own. The other "
        f"side is not touched. {_GIT}", ("integrations/{0}.yaml",)),
    "DELETE /api/secrets/{name:path}": (
        "Delete the secret {0}", "Its value is gone for good. Runs that need it fail.", ()),
    "DELETE /api/secret-envs/{env_id}": ("Delete the secret environment {0}", "Its access rules go.", ()),
    "DELETE /api/git-remote/host-keys": (
        "Forget the host keys of the git remote", "The next contact accepts whatever key it is shown.", ()),
    "DELETE /api/documentation/folder/host-keys": (
        "Forget the host keys of the documentation's repository", "The next contact accepts whatever key it is shown.",
        ()),
    "POST /api/hosts/{name}/forget-key": (
        "Forget the SSH host key of {0}", "The next contact accepts whatever key it is shown.", ()),
    "POST /api/secret-approvals/revoke": (
        "Withdraw the approval of a secret", "Runs get no secret for this use until it is approved again.", ()),
}
# Accounts, tokens and who reaches what: with these a token could get around its own limit.
ACCOUNTS = {
    "POST /api/users", "PUT /api/users/{name}", "DELETE /api/users/{name}", "POST /api/tokens",
    "PUT /api/tokens/{name}", "DELETE /api/tokens/{name}", "PUT /api/machine-groups/{group_id}",
    "DELETE /api/machine-groups/{group_id}", "POST /api/machine-groups/limit", "PUT /api/oidc", "DELETE /api/oidc",
    "POST /api/dashboard/link", "DELETE /api/dashboard/link",
    "PUT /api/onepassword", "DELETE /api/onepassword", "POST /api/onepassword/resolve",
    "PUT /api/onepassword/sharing", "POST /api/onepassword/tidy",
    "POST /api/auth/password", "POST /api/deletions/{deletion_id}/approve", "POST /api/deletions/{deletion_id}/reject",
}
# They create, change, start or stop something. What they overwrite is in the git history.
KEEPS = {
    "POST /api/auth/login", "POST /api/auth/logout", "PUT /api/settings", "PUT /api/baseline",
    "PUT /api/dashboard", "PUT /api/energy/config", "POST /api/summary/send", "POST /api/messages",
    "POST /api/git-remote/sync", "POST /api/git-remote/key", "POST /api/onepassword/sync",
    # what is replaced or gone on the machine is moved to an archive folder there
    "PUT /api/documentation/folder", "POST /api/documentation/folder/write", "POST /api/documentation/folder/choice",
    "POST /api/documentation/folder/key",
    "POST /api/vms", "PUT /api/vms/{name}", "POST /api/vms/{name}/manage", "POST /api/import/vms",
    "POST /api/guests/{vmid}/appliance",
    "POST /api/machines/{name}/rename", "POST /api/machines/tags", "POST /api/sizing",
    "POST /api/drift/adopt", "POST /api/hosts", "PUT /api/hosts/{name}", "POST /api/hosts/{name}/check",
    "POST /api/hosts/{name}/analyze", "POST /api/hosts/{name}/import", "PUT /api/modules/{module_id}",
    "POST /api/hub/modules/{module_id}/install", "POST /api/hub/sets/{set_id}/install", "PUT /api/images/{image_id}",
    "POST /api/hub/images/{image_id}/add", "POST /api/apps", "PUT /api/apps/{app_id}", "PUT /api/app-sets/{set_id}",
    "POST /api/app-sets/{set_id}/submit", "POST /api/jobs/{job_id}/cancel", "PUT /api/subnets/{subnet_id}",
    "POST /api/subnets/{subnet_id}/reservations",
    "POST /api/integrations/{integration_id}/dns/records", "POST /api/integrations/{integration_id}/dns/machines",
    "POST /api/integrations/{integration_id}/dns/to-job", "POST /api/integrations/{integration_id}/dns/adopt",
    "POST /api/integrations/{integration_id}/proxy/hosts", "POST /api/integrations/{integration_id}/proxy/to-job",
    "POST /api/integrations/{integration_id}/proxy/adopt", "POST /api/integrations/{integration_id}/proxy/import",
    "POST /api/integrations/{integration_id}/nas/adopt", "POST /api/integrations/{integration_id}/nas/folder",
    "POST /api/integrations/{integration_id}/nas/to-job", "POST /api/integrations/{integration_id}/nas/share",
    "POST /api/secrets", "PUT /api/secrets/{name:path}", "POST /api/secrets/{name:path}/reveal",
    "POST /api/secret-approvals/approve", "POST /api/secret-envs", "PUT /api/secret-envs/{env_id}",
    "POST /api/discord/webhooks", "POST /api/image-updates", "POST /api/backups/setup",
    "POST /api/backups/proxmox-jobs", "POST /api/own-backup/run",
    "POST /api/own-backup/target", "POST /api/restore-tests/{test_id}/notes",
    "POST /api/restore-tests/{test_id}/finish",
    "POST /api/history/{commit}/restore",  # an older version as a save of today: it removes no file
    # these refuse every token themselves
    "PUT /api/own-config", "POST /api/own-config/certificate", "POST /api/own-config/restart",
    "POST /api/update/start", "POST /api/ai/on", "POST /api/ai/off", "POST /api/ai/keep",
}

# The actions of a run. With `delete: false` or without allow_destroy and allow_replace the ones in RUN_MAY_DELETE
# only create and change.
RUN_DELETES = {"destroy", "vm-restore", "module-remove", "app-remove", "pbs-apply"}
RUN_MAY_DELETE = {"apply", "deploy", "dns-apply", "proxy-apply", "nas-apply"}
RUN_KEEPS = {"plan", "configure", "check", "drift", "image-build", "power", "updates", "upgrade", "backup",
             "dns-check", "dns-record", "dns-machines", "proxy-check", "proxy-host", "nas-check", "nas-share",
             "pbs-check", "vm-backup", "restore-test", "certificate", "service-check", "space-check", "app-install",
             "vm-rename", "service-user", "command", "http", "wait"}
_REMOVES = {"dns-apply": "DNS records", "proxy-apply": "proxy hosts", "nas-apply": "shares"}


def run_deletes(action: str, options: Mapping[str, Any]) -> bool:
    """Whether a run or a step of a job may delete something. An action in no table counts as one that does."""
    if action in ("apply", "deploy"):
        return bool(options.get("allow_destroy") or options.get("allow_replace"))
    if action in RUN_MAY_DELETE:
        return options.get("delete", True) is not False
    return action not in RUN_KEEPS


def removing_steps(jd: JobDef) -> list[Any]:
    return [st for stage in jd.stages for st in stage.steps if run_deletes(st.action, st.options or {})]


class LookFailed(Exception):
    """What would be deleted cannot be seen now, so nobody could decide on it."""


class Refused(Exception):
    """The request can neither run nor wait; the text says what to do instead."""

    def __init__(self, message: str, status: int = 403):
        super().__init__(message)
        self.status = status


@dataclass
class Deletion:
    """What a request deletes, as things are now."""
    title: str
    lines: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)  # what it is about; changed by then = another decision
    notes: list[str] = field(default_factory=list)  # good to know; they may change until the approval
    exact: list[Any] = field(default_factory=list)  # which version of it, more exact than the lines say it
    env: str | None = None  # the secret environment it is in: only who may list that sees the request

    def mark(self, root: Path) -> str:
        seen = {f: _digest(root / f) for f in sorted(set(self.files))}
        return hashlib.sha256(json.dumps([self.title, self.lines, seen, self.exact, self.env]).encode()).hexdigest()


def _digest(p: Path) -> str:
    h = hashlib.sha256()
    try:
        for f in sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else [p]:
            h.update(f"{f.relative_to(p.parent)}\0".encode() + hashlib.sha256(f.read_bytes()).digest())
    except OSError:
        return ""
    return h.hexdigest()


def _yes(v: Any) -> bool:
    """Everything a lenient reader could take for true."""
    return str(v).strip().lower() not in ("none", "false", "0", "0.0", "off", "no", "n", "f", "")


class Judge:
    def __init__(self, store: Any, engine: Any, vault: Any, runs: Callable[[str], Any],
                 trigger: Callable[[str], Any]):
        """``runs``: a run by its id; ``trigger``: what is known about the trigger token of a job."""
        self.store, self.engine, self.vault, self.runs, self.trigger = store, engine, vault, runs, trigger

    # --- which requests ---------------------------------------------------------------------------
    def look(self, method: str, path: str, query: Mapping[str, str], raw: bytes) -> Deletion | None:
        """None: it deletes nothing (or its route will refuse it). Raises Refused and LookFailed."""
        if method in ("GET", "HEAD", "OPTIONS"):
            return None
        route, parts = find(method, path)
        if route in KEEPS or route in NOT_RECORDED:
            return None
        if route in ACCOUNTS:
            raise Refused("this token's deletions need a person's approval, so it cannot change accounts, tokens or "
                          "approvals: that is for somebody who is logged in")
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = None
        if route in DELETES:
            return self._delete(route, parts, query, body)
        if route in MAY_DELETE:
            return MAY_DELETE[route](self, parts, query, body if isinstance(body, dict) else {})
        raise Refused(f"{method} {path}: Proxer does not know whether this deletes something, and this token's "
                      "deletions need a person's approval")

    def _delete(self, route: str, parts: tuple[str, ...], query: Mapping[str, str], body: Any) -> Deletion | None:
        title, lost, files = DELETES[route]
        files = tuple(f.format(*parts) for f in files)
        if files and not any((self.store.root / f).exists() for f in files):
            return None  # the route says 404
        out = Deletion(title.format(*parts), [lost], list(files))
        if route.startswith("DELETE /api/secrets/"):
            meta = self.vault.meta(parts[0])
            if meta is None:
                return None
            out.lines.append(f"Last changed {_time(meta.get('updated'))}")
            out.exact, out.env = [meta.get("version"), meta.get("updated")], meta["env"]
        elif route == "DELETE /api/secret-envs/{env_id}":
            out.env = parts[0]
        elif route == "DELETE /api/app-sets/{set_id}":
            out.title += f" {query.get('version', '')}"
        elif route.endswith("/token"):
            info = self.trigger(parts[0])
            if info is None:
                return None
            out.lines.append(f"Created {_time(info['created'])}")
            out.exact = [info["created"]]
        elif route == "POST /api/secret-approvals/revoke" and isinstance(body, dict):
            out.title = f"Withdraw the approval of the secret {body.get('secret')}"
            out.lines.insert(0, f"Module {body.get('module')} in {body.get('place')}")
            meta = self.vault.meta(str(body.get("secret")))
            out.env = meta["env"] if meta else ""
        return out

    # --- runs -------------------------------------------------------------------------------------
    def _start(self, _: tuple[str, ...], __: Mapping[str, str], body: dict) -> Deletion | None:
        return self.run(str(body.get("action")), body.get("target"), body.get("options"))

    def run(self, action: str, target: Any, options: Any) -> Deletion | None:
        target = target if isinstance(target, str) and target else None
        try:
            options = check_options(action, options)
        except ValueError:
            return None  # the route says 422
        if action == "app-install":
            return self._switch_off(target or "") if options.get("delete", True) else None
        if not run_deletes(action, options):
            return None
        on = target or "every machine" if action in ("apply", "deploy", "destroy") else target or "every connection"
        if action in _REMOVES:
            lines = self._unwanted(action, target)
            if not lines:
                raise Refused(f"no {_REMOVES[action]} would be removed now: start it with options.delete = false, "
                              "then it needs no approval", 409)
            return Deletion(f"Remove {_REMOVES[action]} on {on} ({action})", lines)
        if action == "pbs-apply":
            return Deletion(f"Set the retention of {on} (pbs-apply)", self._retention(target))
        if action in ("module-remove", "app-remove"):
            return self._take_off(action, target or "", options)
        vms, notes = self._machines(action, target, options)
        if action == "vm-restore":
            return Deletion(f"Overwrite {on} with a backup", [
                f"Backup {options.get('backup')}", "What was written on the machine since this backup is gone from it.",
                "The current state is backed up first." if options.get("save", True) else
                "The current state is NOT backed up first.", *vms], notes=notes)
        if action == "destroy":
            return Deletion(f"Destroy {on} on Proxmox", vms or ["There is nothing on Proxmox to destroy now."],
                            notes=notes)
        if not vms:
            raise Refused("nothing would be destroyed or replaced now: start it without allow_destroy and "
                          "allow_replace, then it needs no approval", 409)
        return Deletion(f"Destroy or rebuild machines ({action} of {on})", vms, notes=notes)

    def _machines(self, action: str, target: str | None, options: dict) -> tuple[list[str], list[str]]:
        """The machines that go, with their disks, as the plan sees them now, and what is known about backups."""
        from .engine.vms import lost_disks

        try:
            plan = self.engine.plan()
        except (ProxmoxError, EngineError, OSError, ValueError, yaml.YAMLError) as e:
            raise LookFailed(f"Proxmox cannot be asked: {e}") from e
        out: list[str] = []
        notes: list[str] = []
        for p in plan.vms:
            if target and p.vm.name != target:
                continue
            what = f"{p.vm.name}: {'container' if p.vm.is_container else 'VM'} {p.vmid} on {p.node}"
            if action in ("destroy", "vm-restore"):
                if p.exists:
                    disks = "; ".join(lost_disks(p.config)) or "unknown"
                    out.append(f"{what}. Disks: {disks}")
                    out += [f"{p.vm.name}: {c.note}" for c in p.changes if c.kind == "error"]
            elif options.get("allow_replace"):
                asked = options.get("replace_vms")
                if isinstance(asked, list) and p.vmid not in {r["vmid"] for r in asked}:
                    continue
                for c in p.changes:
                    if c.kind == "replace":
                        if c.backup:
                            notes.append(f"{p.vm.name}: newest backup {c.backup.get('text')}")
                        out.append(f"{what} is destroyed and built again ({c.field}: {c.current} → {c.desired}). "
                                   f"Lost disks: {'; '.join(c.loses or []) or 'unknown'}")
        if options.get("allow_destroy"):
            listed = options.get("destroy_vmids")
            try:
                client = self.engine.client()
                for c in plan.orphans:
                    if (target and c.vm != target) or (isinstance(listed, list) and c.vmid not in listed):
                        continue
                    ct = c.machine == "container"
                    config = client.get(f"/nodes/{c.current}/{'lxc' if ct else 'qemu'}/{c.vmid}/config") or {}
                    out.append(f"{c.vm}: {'container' if ct else 'VM'} {c.vmid} on {c.current} is destroyed: it is not "
                               f"in the spec any more. Disks: {'; '.join(lost_disks(config)) or 'unknown'}")
            except (ProxmoxError, EngineError, OSError, ValueError) as e:
                raise LookFailed(f"Proxmox cannot be asked: {e}") from e
        return out, list(dict.fromkeys(notes))

    def _unwanted(self, action: str, target: str | None) -> list[str]:
        """What an apply would remove on the connections: a check, read-only."""
        r = NullReporter()
        kind = action.removesuffix("-apply")
        try:
            getattr(self.engine, kind)(r, [target] if target else None)
        except (EngineError, OSError, ValueError, yaml.YAMLError) as e:
            raise LookFailed(str(e)) from e
        reports = [e for e in r.events if e["type"] == kind]
        if failed := [f"{e['integration']}: {e['error']}" for e in reports if e.get("error")]:
            raise LookFailed("; ".join(failed))
        if not reports and target:
            raise LookFailed("; ".join(r.lines) or f"no connection '{target}'")
        out = []
        for e in reports:
            for it in e.get("items") or []:
                if it["status"] == "delete":
                    name = " ".join(map(str, it["domains"])) if it.get("domains") else \
                        f"{it.get('type') or it.get('kind') or ''} {it.get('name') or it.get('key')}".strip()
                    to = it.get("have") if kind == "dns" else it.get("target")
                    out.append(f"{e['integration']}: {name}" + (f" → {to}" if to else "")
                               + (" (the files stay)" if kind == "nas" else ""))
            out += [f"{e['integration']}: an uploaded certificate of {c.get('secret')} that is not used any more"
                    for c in e.get("certificates") or [] if c.get("status") == "remove"]
        return out

    def _retention(self, target: str | None) -> list[str]:
        from .engine.backups import connections

        return ["Backups beyond these numbers are deleted by the backup server.", *(
            f"{i.id} keeps per machine: " + ", ".join(f"{n} {k}" for k, n in cfg.keep.model_dump().items() if n)
            + f"; thinned out {cfg.prune_schedule}" for i, cfg in connections(self.store)
            if target is None or i.id == target)]

    def _switch_off(self, target: str) -> Deletion | None:
        """An app-install removes the parts the app's answers have switched off; without any it only sets up."""
        app = self.store.try_app(target)
        try:
            left = self.store.app_leftovers(app) if app else []
        except (EngineError, ValueError, OSError, yaml.YAMLError):
            return None  # the run says what is wrong with the app and does nothing
        known = self.store.modules()
        gone = [p.module.key for p in left if _steps(known.get(p.module.key))]
        if app is None or not gone:
            return None
        out = Deletion(f"Take switched off parts of the app {target} off {app.machine}", files=[f"apps/{target}.yaml"])
        self._add_steps(out, {app.machine: gone})
        return out

    def _take_off(self, action: str, target: str, options: dict) -> Deletion:
        """The `remove` steps of modules on a machine."""
        if action == "module-remove":
            key = str(options["module"])
            mods = {target: [key]}
            out = Deletion(f"Take the module {key} off {target}", files=[f"vms/{target}.yaml", f"hosts/{target}.yaml"])
        else:
            app = self.store.try_app(target)
            if app is None:
                raise Refused(f"there is no app '{target}'", 404)
            try:
                found = self.store.app_modules(app)
                left = self.store.app_leftovers(app, found)
            except (EngineError, ValueError, OSError, yaml.YAMLError) as e:
                raise LookFailed(f"the app {target} does not load: {e}") from e
            mods = {}
            for machine, own in [*found.own, *left]:
                mods.setdefault(machine, []).append(own.key)
            out = Deletion(f"Take the app {target} off {', '.join(app.machines)}", files=[f"apps/{target}.yaml"])
        self._add_steps(out, mods)
        return out

    def _add_steps(self, out: Deletion, mods: dict[str, list[str]]) -> None:
        known = self.store.modules()
        for machine, keys in mods.items():
            for key in keys:
                mod = known.get(key)
                out.lines.append(f"{machine}: the remove steps of {key}")
                out.files.append(f"modules/{key.split('@')[0]}")
                out.lines += [f"  {step}" for step in _steps(mod)]
        out.lines.append("Data usually stays on the machine; the steps say what goes.")

    # --- jobs -------------------------------------------------------------------------------------
    def job(self, jd: JobDef) -> Deletion | None:
        """A run of a job: what its steps would remove."""
        if not (steps := removing_steps(jd)):
            return None
        out = Deletion(f"Run the job {jd.id}, which removes things", files=[f"jobs/{jd.id}.yaml"])
        for st in steps:
            out.lines.append(f"Step {st.name} ({st.action})")
            found = self._unwanted(st.action, st.target) if st.action in _REMOVES else self._retention(st.target)
            out.lines += [f"  {x}" for x in found or ["nothing as things are now"]]
        return out

    def _job(self, job_id: str) -> JobDef | None:
        try:
            return self.store.get_jobdef(job_id)
        except (ValidationError, yaml.YAMLError, ValueError, TypeError, OSError):
            return None  # a file that does not load: nothing runs from it

    def _run_job(self, parts: tuple[str, ...], _: Mapping[str, str], __: dict) -> Deletion | None:
        jd = self._job(parts[0])
        return self.job(jd) if jd else None

    def _rerun(self, parts: tuple[str, ...], _: Mapping[str, str], __: dict) -> Deletion | None:
        old = self.runs(parts[0])
        if old is None:
            return None
        if old.job_def:
            jd = self._job(old.job_def)
            return self.job(jd) if jd else None
        return self.run(old.action, *old.again())  # under the name the machine has now, as the route does

    def _alone(self, jd: JobDef) -> list[str]:
        """What starts this job without anybody asking again."""
        out = [f"schedule {s}" for s in jd.triggers.schedules]
        if jd.triggers.api:
            out.append("its trigger token")
        for c in self.store.list_certificates():
            if c.deploy == jd.id:
                out.append(f"renewal of the certificate {c.id}")
        return out if jd.enabled else []

    def _save_job(self, parts: tuple[str, ...], _: Mapping[str, str], body: dict) -> Deletion | None:
        """A job that removes things on its own, or one that loses what it declares: the next apply removes that."""
        try:
            new = JobDef.model_validate(body)
        except ValidationError:
            return None  # the route says 422
        old = self._job(parts[0])
        out = Deletion(f"Save the job {parts[0]}", files=[f"jobs/{parts[0]}.yaml"])

        def acts(jd: JobDef) -> tuple:
            return [(st.action, st.target, st.options) for st in removing_steps(jd)], self._alone(jd)

        if removing_steps(new) and self._alone(new) and (old is None or acts(old) != acts(new)):
            out.lines.append(f"It then removes things without asking, started by {', '.join(self._alone(new))}:")
            out.lines += [f"  step {st.name} ({st.action} on {st.target or 'every connection'})"
                          for st in removing_steps(new)]
        out.lines += self._other_retention(new)
        if old and (gone := _undeclared(old, new)):
            out.lines += ["Not declared any more, so the next apply removes it:", *(f"  {x}" for x in gone)]
        return out if out.lines else None

    def _other_retention(self, new: JobDef) -> list[str]:
        """Rules in a job reach the backup server with any ``pbs-apply``, whichever job or schedule starts it."""
        from .engine.backups import pbs_config, rules_of
        from .engine.declared import targets

        out: list[str] = []
        for conn in targets(new, "pbs-apply"):
            rules, integ = rules_of(new, conn), self.store.get_integration(conn)
            if not rules or integ is None or (now := pbs_config(integ, self.store)) is None:
                continue
            keep = type(now).model_validate({**now.model_dump(), **rules}).keep
            if keep != now.keep:
                out += [f"The backup server {conn} then deletes backups beyond other numbers.",
                        f"Until now: {_keep(now.keep)}", f"New rules: {_keep(keep)}"]
        return out

    def _change_step(self, parts: tuple[str, ...], _: Mapping[str, str], body: dict) -> Deletion | None:
        from .engine.declared import change_step

        old, options = self._job(parts[0]), body.get("options")
        try:
            step = PipelineStep.model_validate(body.get("step"))
            new = change_step(old, step, options) if old else None
            new = JobDef.model_validate(new.model_dump()) if new else None
        except (ValidationError, KeyError, TypeError, ValueError):
            return None  # the route says 409 or 422
        if old is None:
            return None
        files = [f"jobs/{parts[0]}.yaml"]
        if options is None:
            return Deletion(f"Remove the step {step.name} ({step.action}) from the job {parts[0]}",
                            [_WHEN_GONE.get(step.action, "What it declares is not wanted any more, so the next apply "
                                                         "removes it.")], files)
        lines = self._other_retention(new) if new else []
        if new and (gone := _undeclared(old, new)):
            lines += ["Not declared any more, so the next apply removes it:", *(f"  {x}" for x in gone)]
        return Deletion(f"Change the step {step.name} ({step.action}) of the job {parts[0]}", lines, files) \
            if lines else None

    def _job_token(self, parts: tuple[str, ...], _: Mapping[str, str], __: dict) -> Deletion | None:
        jd = self._job(parts[0])
        if jd and removing_steps(jd):
            raise Refused(f"the job {jd.id} removes things, and with its trigger token it could be started without "
                          "approval: a person has to create the token")
        return None

    # --- the rest ---------------------------------------------------------------------------------
    def _save_certificate(self, parts: tuple[str, ...], _: Mapping[str, str], body: dict) -> Deletion | None:
        deploy = body.get("deploy")
        jd = self._job(deploy) if isinstance(deploy, str) and deploy else None
        if jd is None or not (steps := removing_steps(jd)):
            return None
        try:
            old = self.store.get_certificate(parts[0])
        except (ValidationError, yaml.YAMLError, ValueError, TypeError, OSError):
            old = None
        if old and old.deploy == deploy:
            return None
        return Deletion(f"Save the certificate {parts[0]}, which starts the job {deploy}", [
            "With every renewal the job removes things without asking:",
            *(f"  step {st.name} ({st.action})" for st in steps)], [f"certificates/{parts[0]}.yaml",
                                                                    f"jobs/{deploy}.yaml"])

    def _save_connection(self, parts: tuple[str, ...], _: Mapping[str, str], body: dict) -> Deletion | None:
        """Fewer backups to keep: the next apply sets it, on a schedule without anybody asking."""
        if body.get("type") != "pbs":
            return None
        old = self.store.get_integration(parts[0])
        new = body.get("config") if isinstance(body.get("config"), dict) else {}
        was = (old.config if old else {}).get("keep")
        if old is None or was == new.get("keep"):
            return None
        return Deletion(f"Change the retention of the backup server {parts[0]}", [
            "Backups beyond these numbers are deleted by the backup server.",
            f"Until now: {json.dumps(was, sort_keys=True)}",
            f"New rules: {json.dumps(new.get('keep'), sort_keys=True)}"],
            [f"integrations/{parts[0]}.yaml"])

    def _hub(self, parts: tuple[str, ...], query: Mapping[str, str], body: dict, *, what: str, folder: str,
             drops: bool) -> Deletion | None:
        if not drops:
            return None
        name = f"{what} {parts[0]}" if parts else what
        return Deletion(f"Overwrite the {name}, with the changes made here",
                        [f"Changes made here are dropped. {_GIT}"], [folder.format(*parts)] if folder else [])


# A step of these actions takes nothing with it (main._keep_what_jobs_set).
_WHEN_GONE = {"nas-share": "The folder and its shares stay on the NAS, but Proxer does not look after them any more.",
              "pbs-apply": "The rules stay as they are, in the connection."}


def _undeclared(old: JobDef, new: JobDef) -> list[str]:
    """What the steps of ``old`` keep on a connection and those of ``new`` do not: other values for the same name are a
    change, another name is not."""
    def names(jd: JobDef) -> Counter[str]:
        out: Counter[str] = Counter()
        for st in (st for stage in jd.stages for st in stage.steps):
            o = st.options
            if st.action == "dns-record":
                out[f"{st.target}: DNS record {str(o.get('name')).lower()}"] += 1
            elif st.action == "dns-machines":
                said = {k: v for k, v in sorted(o.items()) if k != "ttl" and v is not None}
                out[f"{st.target}: DNS records of machines ({json.dumps([said, st.hosts.model_dump()])})"] += 1
            elif st.action == "proxy-host":
                for d in o.get("domains") or []:
                    out[f"{st.target}: proxy host {str(d).lower()}"] += 1
            elif st.action == "nas-share":
                out[f"{st.target}: a folder. {_WHEN_GONE['nas-share']}"] += 1
        return out

    return sorted(names(old) - names(new))


def _keep(keep: Any) -> str:
    return ", ".join(f"{n} {k}" for k, n in keep.model_dump().items() if n) or "everything"


def _time(t: Any) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t or 0))


def _steps(mod: Any) -> list[str]:
    return [str(s.get("name") or next(iter(s), "step")) if isinstance(s, dict) else str(getattr(s, "name", s))
            for s in (getattr(mod, "remove", None) or [])]


MAY_DELETE: dict[str, Callable[[Judge, tuple[str, ...], Mapping[str, str], dict], Deletion | None]] = {
    "POST /api/jobs": Judge._start,
    "POST /api/jobs/{job_id}/rerun": Judge._rerun,
    "POST /api/job-defs/{job_id}/run": Judge._run_job,
    "PUT /api/job-defs/{job_id}": Judge._save_job,
    "POST /api/job-defs/{job_id}/step": Judge._change_step,
    "POST /api/job-defs/{job_id}/token": Judge._job_token,
    "PUT /api/certificates/{cert_id}": Judge._save_certificate,
    "PUT /api/integrations/{integration_id}": Judge._save_connection,
    "POST /api/hub/modules/{module_id}/update": lambda j, p, q, b: j._hub(
        p, q, b, what="module", folder="modules/{0}", drops=b.get("mode") == "replace"),
    "POST /api/hub/images/{image_id}/update": lambda j, p, q, b: j._hub(
        p, q, b, what="image", folder="images/{0}.yaml", drops=b.get("mode") == "replace"),
    "POST /api/hub/app-sets/{set_id}/install": lambda j, p, q, b: j._hub(
        p, q, b, what="app", folder="sets/{0}", drops=_yes(b.get("replace"))),
    "POST /api/hub/upload": lambda j, p, q, b: j._hub(
        p, q, b, what="module or app of an uploaded archive", folder="", drops=_yes(q.get("replace"))),
}


# --- what waits ------------------------------------------------------------------------------------
@dataclass
class Approved:
    """Set while an approved request is answered: the guard takes this identity instead of a login."""
    token: str
    method: str
    path: str
    by: str
    via: str
    token_created: float


approved: ContextVar[Approved | None] = ContextVar("proxer_approved_deletion", default=None)


def public(d: dict[str, Any]) -> dict[str, Any]:
    """A request as the API shows it: never its body, which may hold a secret."""
    return {k: d.get(k) for k in ("id", "status", "title", "lines", "notes", "token", "created", "expires", "decided",
                                  "decided_by", "run", "error")} | {"request": f"{d['method']} {d['path']}"}


def _of(d: Mapping[str, Any], token: Mapping[str, Any]) -> bool:
    return (d["token"], d["token_created"]) == (token["name"], token["created"])


class Deletions:
    """``.proxer/deletions.json``: what waits and what was decided. Status: waiting, running (it is sent now), done,
    failed, rejected, expired, changed (it would have deleted something else by then)."""

    def __init__(self, path: Path, vault: Any):
        self.path, self.vault = path, vault
        self._lock = threading.RLock()

    def _load(self) -> list[dict[str, Any]]:
        rows = load_json(self.path, [], list)
        for d in rows:
            if d["status"] == "waiting" and d["expires"] < time.time():
                d.update(status="expired", decided=d["expires"])
                d.pop("body", None)
        return rows

    def _save(self, rows: list[dict[str, Any]]) -> None:
        open_ = [d for d in rows if d["status"] in ("waiting", "running")]
        done = sorted((d for d in rows if d not in open_), key=lambda d: -d["created"])[:KEEP_DONE]
        _write_private(self.path, json.dumps(sorted([*open_, *done], key=lambda d: d["created"]), indent=1))

    def start(self) -> None:
        """At the start of the service: what was being sent when it stopped is not sent again."""
        with self._lock:
            rows = self._load()
            if stuck := [d for d in rows if d["status"] == "running"]:
                for d in stuck:
                    d.update(status="failed", error="Proxer stopped while it was carried out; look at what is left")
                    d.pop("body", None)
                self._save(rows)

    def list(self, token: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        """``token``: only what this one asked for, not one of the same name that was revoked before."""
        with self._lock:
            rows = self._load()
        return [d for d in reversed(rows) if token is None or _of(d, token)]

    def get(self, deletion_id: str) -> dict[str, Any] | None:
        return next((d for d in self.list() if d["id"] == deletion_id), None)

    def ask(self, what: Deletion, mark: str, *, token: dict[str, Any], method: str, path: str, query: str,
            content_type: str, body: bytes, via: str) -> tuple[dict[str, Any], bool]:
        """Keep a request until somebody decides. The same one that waits already is returned instead of a second
        one (False)."""
        if len(body) > MAX_BODY:
            raise Refused("too large to wait for an approval: a person has to do this in the web UI", 413)
        sealed = {"method": method, "path": path, "query": query, "token": token["name"], "mark": mark}
        with self._lock:
            rows = self._load()
            mine = [d for d in rows if d["status"] == "waiting" and _of(d, token)]
            for d in mine:
                try:
                    if all(d[k] == v for k, v in sealed.items()) and self.vault.unseal(d["body"]) == body:
                        return d, False
                except VaultError:
                    continue
            if len(mine) >= MAX_WAITING:
                raise Refused(f"{MAX_WAITING} deletions of this token wait already: they have to be decided first", 429)
            now = time.time()
            cut = len(what.lines) - MAX_LINES
            d = {**sealed, "id": uuid.uuid4().hex[:12], "status": "waiting", "title": what.title,
                 "lines": what.lines[:MAX_LINES] + ([f"and {cut} more"] if cut > 0 else []),
                 "notes": what.notes[:MAX_LINES],
                 "token_created": token["created"], "env": what.env,
                 "content_type": content_type, "body": self.vault.seal(body),
                 "via": via, "created": now, "expires": now + WAIT_HOURS * 3600}
            rows.append(d)
            self._save(rows)
            return d, True

    def move(self, deletion_id: str, frm: str, **values: Any) -> dict[str, Any] | None:
        """Change one that has the status ``frm``; None when it does not have it (any more). So two approvals at the
        same time send the request once."""
        with self._lock:
            rows = self._load()
            d = next((d for d in rows if d["id"] == deletion_id and d["status"] == frm), None)
            if d is None:
                return None
            out = {**d, **values}
            d.update(values)
            if d["status"] not in ("waiting", "running"):
                d.pop("body", None)
            self._save(rows)
            return out


async def send(app: Any, d: dict[str, Any], body: bytes, by: str) -> tuple[int, Any]:
    """The kept request, into ``app`` itself through the whole middleware, as its token."""
    transport = httpx.ASGITransport(app=app)
    reset = approved.set(Approved(d["token"], d["method"], d["path"], by, d["via"], d["token_created"]))
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://proxer.internal") as c:
            url = quote(d["path"], safe="/") + (f"?{d['query']}" if d["query"] else "")
            headers = {"content-type": d["content_type"]} if d["content_type"] else {}
            r = await c.request(d["method"], url, content=body, headers=headers, timeout=120)
    finally:
        approved.reset(reset)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, r.text
