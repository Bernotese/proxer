"""Machine access: accounts and API tokens that may work on some machines only.

A role (or a token's scope) says what somebody may do, a machine group says on which machines. Everybody
reaches every machine until an admin limits them. A limited account sees and changes only the machines of the
groups that name it, each with separate rights:

    read     see the machine, its status, findings and runs
    run      change its spec (not its name, VM ID, network, login or tags) and start runs on it
    delete   take it out of the spec, destroy or replace the VM

``run`` and ``delete`` include ``read``. A right never adds to a role: a viewer with ``run`` still starts
nothing. Admins are never limited.

There are three gates, all in here: ``check_request`` (every API request, so the UI, scripts and the MCP
server alike; what is not on its list is refused), ``check_run`` (every start of a run, whoever or whatever
starts it, see JobRunner.submit) and ``changed_fields`` (what a limited account may change on a machine).

The groups live next to the accounts, in CONFIG_DIR/machine-groups.json. A file that cannot be read limits
everybody but admins to nothing, it never opens a machine to anyone.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from .auth import _write_private
from .models import NAME_RE, Host, JobDef, Machine

log = logging.getLogger(__name__)

RIGHTS = ("read", "run", "delete")
GROUP_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}\Z")
SUBJECT_RE = re.compile(r"^(user:[a-z][a-z0-9_]{1,31}|token:[A-Za-z0-9._-]{1,64})\Z")
# name -> rights of one limited account; None: not limited
Machines = dict[str, set[str]] | None

# The runs a limited account may start: they work on the machines they name and on nothing else.
MACHINE_ACTIONS = {"apply", "deploy", "configure", "check", "updates", "upgrade", "power", "destroy",
                   "service-check", "space-check", "vm-backup", "vm-restore", "restore-test", "module-remove",
                   "service-user"}

APP_ACTIONS = {"app-install", "app-remove"}  # on the machine of the app they name

# What a limited account may change on a machine. Its name, VM ID, network, login and tags say which machine
# this is and which jobs reach it: with them a spec could be pointed at somebody else's machine.
FREE_FIELDS = {"description", "cores", "memory_mb", "disk", "disks", "container", "image", "started", "on_boot",
               "enabled", "modules", "users", "guest_drift", "baseline", "appliance", "web"}

_NAME = r"[^/]+"
# Requests that name a machine in their path: the right they need.
_MACHINE_PATHS: list[tuple[str, re.Pattern[str], str]] = [(m, re.compile(rf"^/api/{p}\Z"), right) for m, p, right in (
    ("GET", f"vms/({_NAME})(/status|/updates|/login-script)?", "read"),
    ("PUT", f"vms/({_NAME})", "run"),
    ("DELETE", f"vms/({_NAME})", "delete"),
    ("GET", f"hosts/({_NAME})(/analysis)?", "read"),
    ("PUT", f"hosts/({_NAME})", "run"),
    ("POST", f"hosts/({_NAME})/preview", "read"),
    ("POST", f"hosts/({_NAME})/(check|analyze)", "run"),
    ("DELETE", f"hosts/({_NAME})", "delete"),
)]
# Requests that show or change nothing beyond the caller's machines, because their route filters by
# ``Machines`` itself or because they are about no machine at all.
_OPEN_PATHS: list[tuple[str, re.Pattern[str]]] = [(m, re.compile(rf"^/api/{p}\Z")) for m, p in (
    ("GET", r"(auth/(me|status)|health|info|docs|openapi\.json|step-types|schema/[^/]+)"),
    ("POST", "auth/(login|logout|password)"),
    ("GET", f"(modules(/{_NAME})?|images(/catalog)?|baseline|settings(/connection)?|nodes|proxmox/check)"),
    ("GET", "container-templates"),
    ("GET", f"(apps|app-sets)(/{_NAME})?"),
    ("POST", "apps(/preview|/offers)?"),
    ("(GET|POST)", "survey"),
    ("(PUT|DELETE)", f"apps/{_NAME}"),
    ("GET", "(vms|hosts|status|plan|rollout|open-changes|states|drift|updates|vulns|service-checks|backups|space)"),
    ("GET", "(what-runs|map|needs|dashboard)"),
    ("GET", f"dashboard/logos/{_NAME}"),
    ("GET", f"deletions(/{_NAME})?"),
    ("POST", "(preview|plan/preview|images/preview|cron/preview|drift/adopt)"),
    ("GET", f"jobs(/{_NAME}(/stream|/output/{_NAME})?)?"),
    ("POST", f"jobs(/{_NAME}/(cancel|rerun))?"),
    ("GET", f"job-defs(/{_NAME})?"),
    ("POST", f"job-defs/{_NAME}/run"),
    ("POST", "image-updates(/preview)?"),
    ("(GET|POST)", "sizing"),
    ("GET", "secret-(envs|approvals)"),
    ("POST", "secret-approvals/(approve|revoke)"),
    ("GET", f"restore-tests(/{_NAME})?"),
    ("POST", f"restore-tests/{_NAME}/(finish|notes|look)"),
    ("GET", f"usage/{_NAME}/{_NAME}"),
    ("(GET|POST|PUT|DELETE)", "secrets(/.+)?"),
    ("(GET|POST)", "mcp"),
    ("(GET|POST)", f"ai(/chat(/new|/warm|/cards/{_NAME}/(confirm|form|dismiss))?)?"),
)]


class AccessDenied(Exception):
    """The account may not do this on (one of) these machines."""


def _outside(names: Iterable[str]) -> str:
    return f"{', '.join(sorted(names))}: not in a machine group that gives you access"


def check_request(machines: Machines, method: str, path: str) -> None:
    """Raises AccessDenied when a limited account may not send this request. What is not listed is refused,
    so a new route is closed to limited accounts until somebody decides otherwise."""
    if machines is None or not path.startswith("/api/"):
        return
    method = "GET" if method == "HEAD" else method
    for m, pattern, right in _MACHINE_PATHS:
        if m == method and (hit := pattern.match(path)):
            need(machines, [hit[1]], right)
            return
    if not any(re.fullmatch(m, method) and pattern.match(path) for m, pattern in _OPEN_PATHS):
        raise AccessDenied(f"your access is limited to some machines, which does not allow {method} {path}")


def need(machines: Machines, names: Iterable[str], right: str) -> None:
    """Raises AccessDenied unless the account has the right on every one of these machines."""
    if machines is None:
        return
    names = set(names)
    if hidden := {n for n in names if n not in machines}:
        raise AccessDenied(_outside(hidden))
    if missing := {n for n in names if right not in machines[n]}:
        raise AccessDenied(f"{', '.join(sorted(missing))}: your machine group does not give you the right '{right}'")


def changed_fields(old: Machine, new: Machine) -> list[str]:
    """What differs between two specs of a machine that a limited account may not change."""
    a, b = old.model_dump(mode="json"), new.model_dump(mode="json")
    if not isinstance(new, Host) and b.get("vmid") is None:
        b["vmid"] = a.get("vmid")  # left out: the store keeps the ID Proxmox gave it
    return sorted(k for k in a.keys() | b.keys() if k not in FREE_FIELDS and a.get(k) != b.get(k))


# --- runs --------------------------------------------------------------------------------------
def run_machines(action: str, target: str | None, jobdef: JobDef | None = None,
                 machines: Callable[[], list[Machine]] = list,
                 app_machines: Callable[[str], list[str] | None] = lambda _: None,
                 options: dict[str, Any] | None = None) -> list[str] | None:
    """The machines a run works on. None: it is not (only) about machines it names, such as a run on
    everything, a drift check, an image build or a job with such a step."""
    if action in APP_ACTIONS:  # the target is an app
        return app_machines(target or "")
    if jobdef is None:
        if action not in MACHINE_ACTIONS:
            return None
        return [target] if target else (options or {}).get("machines")  # several, named one by one
    from .pipelines import SCOPED, _structure

    out: list[str] = []
    for stage in _structure(jobdef, machines()):
        for step in stage["steps"]:
            if step["action"] not in SCOPED:
                return None
            out += [*step["hosts"], *step["skipped_hosts"]]
    return sorted(set(out))


def check_run(machines: Machines, action: str, options: dict[str, Any], names: list[str] | None) -> None:
    """Raises AccessDenied unless a limited account may start this run: on every machine it works on, checked
    before the first one is touched."""
    if machines is None:
        return
    if names is None:
        raise AccessDenied(f"your access is limited to some machines: name one of them for '{action}'"
                           if action in MACHINE_ACTIONS else "no such app on your machines"
                           if action in APP_ACTIONS else
                           "your access is limited to some machines, and this run is not about these only")
    if not names:
        raise AccessDenied("this run matches no machine you have access to")
    need(machines, names, "run")
    if action in ("destroy", "vm-restore") or options.get("allow_destroy") or options.get("allow_replace"):
        need(machines, names, "delete")


# --- the groups ----------------------------------------------------------------------------------
class Access:
    def __init__(self, path: Path, is_admin: Callable[[str], bool]):
        """``is_admin``: whether a subject (``user:x``, ``token:x``) is an admin and so never limited."""
        self.path = path
        self.is_admin = is_admin
        self._lock = threading.RLock()

    def _load(self) -> dict[str, Any]:
        """Raises ValueError for a file that is not what Proxer writes."""
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {"limited": [], "groups": {}}
        except OSError as e:
            raise ValueError(type(e).__name__) from None
        if not isinstance(data, dict) or not isinstance(data.get("limited"), list) \
                or not isinstance(data.get("groups"), dict):
            raise ValueError("not a list of machine groups")
        return data

    def check(self) -> None:
        """Raises ValueError when the groups cannot be read."""
        with self._lock:
            self._load()

    def _save(self, data: dict[str, Any]) -> None:
        _write_private(self.path, json.dumps(data, indent=2))

    def machines(self, subject: str | None) -> Machines:
        """The machines a subject is limited to, with its rights; None when it is not limited."""
        if not subject or not subject.startswith(("user:", "token:")) or self.is_admin(subject):
            return None
        try:
            data = self._load()
            if subject not in data["limited"]:
                return None
            out: dict[str, set[str]] = {}
            for g in data["groups"].values():
                rights = {r for a in g["access"] if a["subject"] == subject for r in a["rights"]}
                for name in g["machines"] if rights else []:
                    out.setdefault(name, set()).update(rights | {"read"})
            return out
        except (ValueError, KeyError, TypeError) as e:
            log.error("%s cannot be read (%s): only admins reach machines until it is repaired", self.path, e)
            return {}

    def overview(self) -> dict[str, Any]:
        with self._lock:
            data = self._load()
        return {"limited": sorted(data["limited"]), "groups": [
            {"id": k, **v} for k, v in sorted(data["groups"].items())]}

    def save_group(self, group_id: str, name: str, machines: list[str], access: list[dict[str, Any]]) -> None:
        """Whoever gets access through a group is limited from then on, until ``limit`` says otherwise."""
        if not GROUP_RE.match(group_id):
            raise ValueError("id: up to 40 lowercase letters, digits, - and _")
        if bad := [m for m in machines if not NAME_RE.match(m)]:
            raise ValueError(f"not a machine name: {bad[0]!r}")
        clean: dict[str, set[str]] = {}
        for a in access:
            subject, rights = str(a.get("subject", "")), a.get("rights")
            if not SUBJECT_RE.match(subject):
                raise ValueError(f"access: {subject!r} is not user:<name> or token:<name>")
            if self.is_admin(subject):
                raise ValueError(f"access: {subject} is an admin and always reaches every machine")
            if not isinstance(rights, list) or not rights or any(r not in RIGHTS for r in rights):
                raise ValueError(f"access: the rights of {subject} are one or more of {', '.join(RIGHTS)}")
            clean.setdefault(subject, {"read"}).update(rights)
        with self._lock:
            data = self._load()
            data["groups"][group_id] = {
                "name": name.strip()[:64] or group_id, "machines": sorted(set(machines)),
                "access": [{"subject": s, "rights": [r for r in RIGHTS if r in v]} for s, v in sorted(clean.items())]}
            data["limited"] = sorted({*data["limited"], *clean})
            self._save(data)

    def delete_group(self, group_id: str) -> bool:
        """Its members stay limited: they lose these machines and gain none."""
        with self._lock:
            data = self._load()
            if data["groups"].pop(group_id, None) is None:
                return False
            self._save(data)
        return True

    def limit(self, subject: str, limited: bool) -> None:
        """Limit an account to its groups, or give it every machine again (it leaves its groups then)."""
        if not SUBJECT_RE.match(subject):
            raise ValueError("subject: user:<name> or token:<name>")
        if limited and self.is_admin(subject):
            raise ValueError(f"{subject} is an admin and always reaches every machine")
        with self._lock:
            data = self._load()
            data["limited"] = sorted({*data["limited"], subject} if limited else {*data["limited"]} - {subject})
            if not limited:
                for g in data["groups"].values():
                    g["access"] = [a for a in g["access"] if a["subject"] != subject]
            self._save(data)

    def rename(self, old: str, new: str) -> None:
        """A machine with another name stays in its groups."""
        with self._lock:
            data = self._load()  # raises: the rename is not finished while a group has the old name
            if not any(old in g["machines"] for g in data["groups"].values()):
                return
            for g in data["groups"].values():
                g["machines"] = sorted({new if m == old else m for m in g["machines"]})
            self._save(data)

    def forget(self, subject: str | None = None, machine: str | None = None) -> None:
        """A deleted account, token or machine leaves every group: a new one with its name starts without."""
        with self._lock:
            try:
                data = self._load()
            except ValueError as e:
                log.warning("%s cannot be read (%s): %s stays in it", self.path, e, subject or machine)
                return
            before = json.dumps(data)
            data["limited"] = [s for s in data["limited"] if s != subject]
            for g in data["groups"].values():
                g["access"] = [a for a in g["access"] if a["subject"] != subject]
                g["machines"] = [m for m in g["machines"] if m != machine]
            if json.dumps(data) != before:
                self._save(data)
