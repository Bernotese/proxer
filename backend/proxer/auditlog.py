"""The audit log: who changed or started what, when, and from where.

One line of JSON per action in ``.proxer/audit.jsonl``, never rewritten. It is filled in two places: the
outermost middleware (main.log_requests) records every request that changes something, and JobRunner every run,
whoever or whatever started it. An MCP tool call is such a request as well. Commands of the ``proxer`` CLI that
work on the files themselves write their own line.

What a route is called here stands in ``ACTIONS``; a route that only reads although it is a POST stands in
``NOT_RECORDED`` with the reason. tests/test_auditlog.py fails for a writing route in neither; at runtime such a
request is recorded under its path. A line holds names, never what was typed: no values, bodies or parameters.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

log = logging.getLogger(__name__)

FILE_NAME = "audit.jsonl"
MAX_BYTES = 8 * 1024 * 1024  # then it moves to audit.jsonl.1, and the one before that goes
SAME_REFUSAL_S = 60  # a client that repeats a refused request gets one line per minute, not hundreds

# What the entries are about, for the filter of the page.
AREAS = ("run", "machine", "app", "module", "image", "job", "network", "connection", "secret", "backup",
         "settings", "account", "login")
VIAS = ("ui", "chat", "api", "mcp", "cli", "hook", "schedule", "system")

# Route -> (area, what happened). "GET" only for the way back from the login provider.
ACTIONS: dict[str, tuple[str, str]] = {
    "POST /api/auth/login": ("login", "Logged in"),
    "GET /api/auth/oidc/callback": ("login", "Logged in through the login provider"),
    "POST /api/auth/logout": ("login", "Logged out"),
    "POST /api/auth/password": ("account", "Changed the own password"),
    "POST /api/users": ("account", "Created user"),
    "PUT /api/users/{name}": ("account", "Changed user"),
    "DELETE /api/users/{name}": ("account", "Deleted user"),
    "POST /api/tokens": ("account", "Created API token"),
    "DELETE /api/tokens/{name}": ("account", "Revoked API token"),
    "PUT /api/machine-groups/{group_id}": ("account", "Saved machine group"),
    "DELETE /api/machine-groups/{group_id}": ("account", "Deleted machine group"),
    "PUT /api/tokens/{name}": ("account", "Changed API token"),
    "POST /api/machine-groups/limit": ("account", "Changed the machine access of"),
    "PUT /api/oidc": ("account", "Saved the login provider"),
    "DELETE /api/oidc": ("account", "Removed the login provider"),
    "PUT /api/settings": ("settings", "Saved the settings"),
    "POST /api/update/start": ("settings", "Started an update of Proxer"),
    "POST /api/summary/send": ("settings", "Sent the daily summary"),
    "POST /api/messages": ("settings", "Sent a message to the notification channels"),
    "POST /api/ai/on": ("settings", "Switched the AI mode on"),
    "POST /api/ai/off": ("settings", "Switched the AI mode off"),
    "POST /api/ai/keep": ("settings", "Changed whether the model of the AI mode stays in memory"),
    "PUT /api/baseline": ("settings", "Saved the baseline"),
    "PUT /api/energy/config": ("settings", "Saved the energy settings"),
    "PUT /api/dashboard": ("settings", "Saved the dashboard"),
    "POST /api/dashboard/link": ("account", "Made the lasting link to the dashboard"),
    "DELETE /api/dashboard/link": ("account", "Switched off the lasting link to the dashboard"),
    "POST /api/git-remote/sync": ("settings", "Pushed the workspace to the git remote"),
    "POST /api/git-remote/key": ("settings", "Replaced the key of the git remote"),
    "PUT /api/onepassword": ("secret", "Made 1Password the secret store:"),
    "DELETE /api/onepassword": ("secret", "Switched 1Password off as the secret store"),
    "POST /api/onepassword/sync": ("secret", "Brought the secrets in step with 1Password"),
    "POST /api/onepassword/resolve": ("secret", "Decided about a secret that is gone in 1Password:"),
    "POST /api/onepassword/tidy": ("secret", "Gave items in 1Password clear names and types:"),
    "PUT /api/onepassword/sharing": ("secret", "Changed what agents may read:"),
    "PUT /api/documentation/folder": ("settings", "Set the folder of the documentation"),
    "POST /api/documentation/folder/key": ("settings", "Replaced the key for the repository of the documentation"),
    "DELETE /api/documentation/folder/host-keys": (
        "settings", "Forgot the host keys of the repository of the documentation"),
    "POST /api/documentation/folder/write": ("settings", "Wrote the documentation to its folder"),
    "POST /api/documentation/folder/choice": ("settings", "Chose the version of pages in the documentation's folder"),
    "DELETE /api/git-remote/host-keys": ("settings", "Forgot the host keys of the git remote"),
    "POST /api/vms": ("machine", "Added machine"),
    "PUT /api/vms/{name}": ("machine", "Saved machine"),
    "POST /api/history/{commit}/restore": ("settings", "Brought back an older version of"),
    "DELETE /api/vms/{name}": ("machine", "Removed machine from the spec:"),
    "POST /api/machines/{name}/rename": ("machine", "Renamed machine"),
    "POST /api/machines/tags": ("machine", "Changed the tags of"),
    "POST /api/sizing": ("machine", "Changed the size of"),
    "POST /api/vms/{name}/manage": ("machine", "Took over machine"),
    "POST /api/guests/{vmid}/appliance": ("machine", "Linked as an appliance:"),
    "POST /api/import/vms": ("machine", "Imported machines from Proxmox:"),
    "POST /api/drift/adopt": ("machine", "Adopted the value of Proxmox for"),
    "POST /api/hosts": ("machine", "Added physical host"),
    "PUT /api/hosts/{name}": ("machine", "Saved physical host"),
    "DELETE /api/hosts/{name}": ("machine", "Removed physical host"),
    "POST /api/hosts/{name}/check": ("machine", "Checked the connection of physical host"),
    "POST /api/hosts/{name}/forget-key": ("machine", "Forgot the SSH host key of"),
    "POST /api/hosts/{name}/analyze": ("machine", "Analysed the applications on"),
    "POST /api/hosts/{name}/import": ("machine", "Imported applications of"),
    "PUT /api/modules/{module_id}": ("module", "Saved module"),
    "DELETE /api/modules/{module_id}": ("module", "Removed module"),
    "POST /api/hub/modules/{module_id}/install": ("module", "Installed module from the hub:"),
    "POST /api/hub/modules/{module_id}/update": ("module", "Updated module from the hub:"),
    "DELETE /api/hub/modules/{module_id}": ("module", "Removed module"),
    "POST /api/hub/sets/{set_id}/install": ("module", "Installed several modules from the hub:"),
    "POST /api/hub/upload": ("module", "Installed an uploaded archive"),
    "PUT /api/images/{image_id}": ("image", "Saved image"),
    "DELETE /api/images/{image_id}": ("image", "Deleted image"),
    "POST /api/hub/images/{image_id}/add": ("image", "Added image from the hub:"),
    "POST /api/hub/images/{image_id}/update": ("image", "Updated image from the hub:"),
    "POST /api/apps": ("app", "Added app"),
    "PUT /api/apps/{app_id}": ("app", "Saved app"),
    "DELETE /api/apps/{app_id}": ("app", "Removed app from the spec:"),
    "PUT /api/app-sets/{set_id}": ("app", "Saved the version of an app to choose from:"),
    "DELETE /api/app-sets/{set_id}": ("app", "Deleted a version nobody uses of the app"),
    "POST /api/app-sets/{set_id}/submit": ("app", "Proposed an app to the public hub:"),
    "POST /api/hub/app-sets/{set_id}/install": ("app", "Got an app from the hub:"),
    "PUT /api/job-defs/{job_id}": ("job", "Saved job"),
    "POST /api/job-defs/{job_id}/step": ("job", "Changed one step of job"),
    "DELETE /api/job-defs/{job_id}": ("job", "Deleted job"),
    "POST /api/job-defs/{job_id}/token": ("job", "Created a trigger token for job"),
    "DELETE /api/job-defs/{job_id}/token": ("job", "Revoked the trigger token of job"),
    "POST /api/jobs": ("run", "Start run"),
    "POST /api/jobs/{job_id}/rerun": ("run", "Repeat run"),
    "POST /api/job-defs/{job_id}/run": ("run", "Start job"),
    "POST /api/deletions/{deletion_id}/approve": ("run", "Approved:"),
    "POST /api/deletions/{deletion_id}/reject": ("run", "Rejected:"),
    "POST /api/jobs/{job_id}/cancel": ("run", "Asked to stop run"),
    "PUT /api/subnets/{subnet_id}": ("network", "Saved subnet"),
    "DELETE /api/subnets/{subnet_id}": ("network", "Deleted subnet"),
    "POST /api/subnets/{subnet_id}/reservations": ("network", "Reserved an address in subnet"),
    "DELETE /api/subnets/{subnet_id}/reservations/{address}": ("network", "Released the reservation in subnet"),
    "PUT /api/certificates/{cert_id}": ("network", "Saved certificate"),
    "DELETE /api/certificates/{cert_id}": ("network", "Deleted certificate"),
    "PUT /api/integrations/{integration_id}": ("connection", "Saved connection"),
    "DELETE /api/integrations/{integration_id}": ("connection", "Deleted connection"),
    "POST /api/integrations/{integration_id}/dns/records": ("connection", "Added a DNS record to a job, for"),
    "POST /api/integrations/{integration_id}/dns/machines": (
        "connection", "Added the DNS records of machines to a job, for"),
    "POST /api/integrations/{integration_id}/dns/to-job": ("connection", "Moved the DNS records into a job from"),
    "POST /api/integrations/{integration_id}/proxy/hosts": ("connection", "Added a proxy host to a job, for"),
    "POST /api/integrations/{integration_id}/proxy/to-job": ("connection", "Moved the proxy hosts into a job from"),
    "POST /api/integrations/{integration_id}/dns/adopt": ("connection", "Took over a DNS record on"),
    "POST /api/integrations/{integration_id}/proxy/adopt": ("connection", "Took over a proxy host on"),
    "POST /api/integrations/{integration_id}/proxy/import": ("connection", "Imported proxy hosts of"),
    "POST /api/integrations/{integration_id}/nas/adopt": ("connection", "Took over a NAS item on"),
    "POST /api/integrations/{integration_id}/nas/folder": ("connection", "Added a folder on the NAS to a job, for"),
    "POST /api/integrations/{integration_id}/nas/to-job": ("connection", "Moved the shares into a job from"),
    "POST /api/integrations/{integration_id}/nas/share": ("connection", "Opened an NFS share to machines on"),
    "POST /api/secrets": ("secret", "Created secret"),
    "PUT /api/secrets/{name:path}": ("secret", "Saved secret"),
    "DELETE /api/secrets/{name:path}": ("secret", "Deleted secret"),
    "POST /api/secrets/{name:path}/reveal": ("secret", "Revealed secret"),
    "POST /api/secret-approvals/approve": ("secret", "Approved the use of secret"),
    "POST /api/secret-approvals/revoke": ("secret", "Revoked the use of secret"),
    "POST /api/secret-envs": ("secret", "Created secret environment"),
    "PUT /api/secret-envs/{env_id}": ("secret", "Saved secret environment"),
    "DELETE /api/secret-envs/{env_id}": ("secret", "Deleted secret environment"),
    "POST /api/discord/webhooks": ("secret", "Stored Discord webhook"),
    "POST /api/image-updates": ("machine", "Took over a newer image version on"),
    "POST /api/backups/setup": ("backup", "Set up the backup server"),
    "POST /api/backups/proxmox-jobs": ("backup", "Compared the backup jobs in Proxmox"),
    "POST /api/own-backup/run": ("backup", "Backed up Proxer itself"),
    "POST /api/own-backup/target": ("backup", "Set where the backups of Proxer itself are copied to"),
    "PUT /api/own-config": ("settings", "Changed the configuration of the Proxer service"),
    "POST /api/own-config/certificate": ("settings", "Replaced the certificate of the web UI"),
    "POST /api/own-config/restart": ("settings", "Asked Proxer to restart"),
    "POST /api/restore-tests/{test_id}/notes": ("backup", "Added a note to restore test"),
    "POST /api/restore-tests/{test_id}/finish": ("backup", "Closed restore test"),
}
# Started runs are recorded by the runner, with their result: of these requests only a refusal is.
STARTS_RUN = {"POST /api/jobs", "POST /api/jobs/{job_id}/rerun", "POST /api/job-defs/{job_id}/run"}

_PREVIEW = "Shows what would happen and saves nothing"
_READS = "Reads or tests something and changes nothing"
NOT_RECORDED: dict[str, str] = {
    **{r: _PREVIEW for r in (
        "POST /api/preview", "POST /api/plan/preview", "POST /api/images/preview", "POST /api/cron/preview",
        "POST /api/job-defs/preview-hosts", "POST /api/import/vms/preview", "POST /api/hosts/{name}/preview",
        "POST /api/integrations/{integration_id}/proxy/import/preview", "POST /api/modules/validate",
        "POST /api/apps/preview", "POST /api/image-updates/preview",
        "POST /api/app-sets/check", "POST /api/app-sets/draft", "POST /api/own-config/certificate/check",
        "POST /api/secrets/generate")},
    **{r: _READS for r in (
        "POST /api/survey", "POST /api/apps/offers", "POST /api/app-sets/running", "POST /api/hub/refresh",
        "POST /api/subnets/{subnet_id}/scan", "POST /api/integrations/{integration_id}/test",
        "POST /api/git-remote/test", "POST /api/onepassword/check", "POST /api/documentation/folder/test",
        "POST /api/oidc/test", "POST /api/discord/test",
        "POST /api/notifications/test", "POST /api/notifications/telegram/chats",
        "POST /api/restore-tests/{test_id}/look", "POST /api/ai/chat/warm")},
    **{r: "What a form holds and nobody saved yet" for r in (
        "PUT /api/drafts/{draft_id}", "DELETE /api/drafts/{draft_id}")},
    **{r: "What a confirmed card does is recorded as the requests it makes" for r in (
        "POST /api/ai/chat", "POST /api/ai/chat/new", "POST /api/ai/chat/cards/{card_id}/confirm",
        "POST /api/ai/chat/cards/{card_id}/form", "POST /api/ai/chat/cards/{card_id}/dismiss")},
    "POST /api/mcp": "Each tool call is recorded as the REST request it makes",
    "POST /api/hooks/jobs/{job_id}": "The run it starts is recorded",
}

# Runs that change nothing. On a schedule they come many times a day and would bury the rest.
READING_RUNS = {"plan", "check", "drift", "updates", "service-check", "space-check", "dns-check", "proxy-check",
                "nas-check", "pbs-check"}
RUN_VIA = {"schedule": "schedule", "hook": "hook", "certificate": "system", "resume": "system"}


@dataclass
class Origin:
    """The request that is being answered: where it came from, and what its handler adds to its line."""
    via: str
    client: str | None = None
    target: str | None = None
    detail: str = ""
    actor: str | None = None  # a login: nobody is logged in yet when the request arrives
    outcome: str | None = None
    run: str | None = None
    commits: list[str] = field(default_factory=list)
    area: str | None = None  # where the route alone does not say it
    names: list[str] = field(default_factory=list)  # everything it is about, when the target is a summary
    approved: str = ""  # a deletion somebody approved (deletions.py): who did
    changed: bool = False  # something is saved already, so an error from here on is no longer "nothing happened"


origin: ContextVar[Origin | None] = ContextVar("proxer_audit_origin", default=None)


def note(target: str | None = None, detail: str = "", *, actor: str | None = None, outcome: str | None = None,
         run: str | None = None, area: str | None = None, names: list[str] | None = None) -> None:
    """Add to the line of the request that is being answered: what it is about when the path does not say,
    and a few words of detail. Never a value somebody typed into a secret field. ``names``: a list that may be
    long; the target then says the first ones and how many more, the entry keeps all."""
    if (o := origin.get()) is None:
        return
    if names:
        o.names = names if len(names) > 5 else []
        target = ", ".join(names if len(names) <= 5 else [*names[:3], f"and {len(names) - 3} more"])
    o.target, o.detail = target or o.target, detail or o.detail
    o.actor, o.outcome, o.run = actor or o.actor, outcome or o.outcome, run or o.run
    o.area = area or o.area


def changed() -> None:
    """The current request saved something outside git (an account, a secret) and may still fail."""
    if (o := origin.get()) is not None:
        o.changed = True


def committed(commit: str | None) -> None:
    """A commit of the workspace was made while the current request is answered."""
    if (o := origin.get()) is not None and commit:
        o.commits.append(commit[:12])


def _pattern(route: str) -> re.Pattern[str]:
    parts = re.split(r"\{(\w+)(:path)?\}", route)
    out = re.escape(parts[0])
    for _, path, rest in zip(parts[1::3], parts[2::3], parts[3::3], strict=True):
        out += ("(.+)" if path else "([^/]+)") + re.escape(rest)
    return re.compile(out)


_ROUTES = [(r, _pattern(r)) for r in (*NOT_RECORDED, *ACTIONS)]


def find(method: str, path: str) -> tuple[str | None, tuple[str, ...]]:
    """The route of a request (None: in neither table) and the parts its path names."""
    for route, pattern in _ROUTES:
        if hit := pattern.fullmatch(f"{method} {path}"):
            return route, hit.groups()
    return None, ()


def match(method: str, path: str) -> tuple[str | None, str]:
    """The same with the parts as one text."""
    route, parts = find(method, path)
    return route, " ".join(parts)


class AuditLog:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._refused: dict[tuple, float] = {}

    # --- writing ----------------------------------------------------------------------------------
    def write(self, what: str, area: str, target: str = "", *, actor: str, via: str, outcome: str = "ok",
              **extra: Any) -> None:
        """Append one entry. Never raises: the action itself went through, so a line that cannot be written
        is a warning in the system log."""
        if actor == "token:cli" and via == "api":  # the token the `proxer` command made for itself
            actor, via = "cli", "cli"
        self._append({"id": uuid.uuid4().hex[:12], "t": time.time(), "actor": actor, "via": via, "area": area,
                      "what": what, "target": target[:200], "outcome": outcome,
                      **{k: v[:300] if isinstance(v, str) else v for k, v in extra.items() if v}})

    def _append(self, row: dict[str, Any]) -> None:
        line = (json.dumps(row) + "\n").encode()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._exclusive():
                if self.path.exists() and self.path.stat().st_size > MAX_BYTES:
                    self.path.replace(self._older)
                with os.fdopen(os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600), "ab") as f:
                    if os.geteuid() == 0:  # a command run by root: the service has to be able to write it too
                        folder = self.path.parent.stat()
                        os.fchown(f.fileno(), folder.st_uid, folder.st_gid)
                    size = os.fstat(f.fileno()).st_size
                    if size and os.pread(f.fileno(), 1, size - 1) != b"\n":
                        line = b"\n" + line  # the write before was cut off: only that entry is lost
                    f.write(line)
        except OSError as e:
            log.warning("audit log: an entry was not written (%s by %s): %s", row.get("what", "end of a run"),
                        row.get("actor", "-"), e)

    @contextlib.contextmanager
    def _exclusive(self) -> Iterator[None]:
        """One at a time, also between the service and a command: a lock on the folder itself, which both can
        open whoever created what in it. On a file system without locks only this process is covered."""
        with self._lock:
            fd = os.open(self.path.parent, os.O_RDONLY)
            try:
                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)

    def open_files(self) -> list[tuple[str, BinaryIO]]:
        """Name and open file of each generation, the current one first, as they are at one moment: a rotation
        afterwards does not change what is read from them. The caller closes them."""
        out: list[tuple[str, BinaryIO]] = []
        with contextlib.suppress(OSError), self._exclusive():  # no folder yet: no entries
            for p in (self.path, self._older):
                try:
                    out.append((p.name, p.open("rb")))
                except FileNotFoundError:
                    continue
                except OSError as e:
                    log.warning("audit log: %s cannot be read: %s", p.name, e)
        return out

    @property
    def _older(self) -> Path:
        return self.path.with_name(self.path.name + ".1")

    def request(self, o: Origin, method: str, path: str, code: int, actor: str | None) -> None:
        """A request was answered with ``code``. Recorded: what went through, what was refused for lack of
        rights, and what broke half-way. A request that was merely wrong (400, 404, 409, 422) changed nothing,
        unless its handler had saved a part by then: that is a failure too."""
        route, named = match(method, path)
        if route in NOT_RECORDED or (route is None and method in ("GET", "HEAD", "OPTIONS")):
            return
        who = o.actor or actor
        outcome = o.outcome or ("ok" if code < 400 else "failed" if code >= 500 or o.commits or o.changed else
                                "refused" if code == 403 else None)
        if who is None or outcome in (None, "known") or (outcome == "ok" and route in STARTS_RUN):
            return
        area, what = ACTIONS.get(route or "", ("settings", f"{method} {path}"))
        if outcome == "waiting":  # nothing happened yet (deletions.py)
            what = "Asked for approval:"
        target = o.target or named
        if outcome == "refused":
            key, now = (who, route or path, target), time.time()
            with self._lock:
                self._refused = {k: t for k, t in self._refused.items() if now - t < SAME_REFUSAL_S}
                if key in self._refused:
                    return
                self._refused[key] = now
        detail = ", ".join(x for x in (o.detail, o.approved) if x)
        self.write(what, o.area or area, target, actor=who, via=o.via, outcome=outcome, detail=detail,
                   client=o.client, run=o.run, commits=o.commits, names=o.names)

    @staticmethod
    def _recorded(job: Any) -> bool:
        return job.source != "schedule" or job.action not in READING_RUNS

    def run_started(self, job: Any) -> None:
        if not self._recorded(job):
            return
        o = origin.get()
        via = RUN_VIA.get(job.source) or (o.via if o else "system")
        what = "Started job" if job.action == "pipeline" else f"Started {job.action}"
        given = [k for k in ("allow_destroy", "allow_replace", "force", "all") if job.options.get(k) is True]
        if job.action == "power" and job.options.get("action"):
            given.insert(0, str(job.options["action"]))
        if len(several := job.options.get("machines") or []) > 0:
            given.append(", ".join(several))
        if job.options.get("module"):
            given.insert(0, f"module {job.options['module']}")
        if job.action == "vm-restore":  # overwrites the machine: from which backup
            given.insert(0, str(job.options.get("backup", "")))
        if o and o.approved:
            given.append(o.approved)
        self.write(what, "run", job.target or "", actor=job.actor or "system", via=via, outcome="running", run=job.id,
                   detail=", ".join(given), client=o.client if o else None, names=several)

    def run_ended(self, job: Any, status: str) -> None:
        """A second line; reading puts the result into the entry of the start."""
        if self._recorded(job):
            self._append({"end": job.id, "t": time.time(), "status": status})

    def close_open(self, jobs: dict[str, Any]) -> None:
        """At the start of the service: a run the log still calls running gets its end, from the saved runs.
        One that is not among them any more is ``unknown``. ``jobs``: the runs, by id."""
        ended: set[str] = set()
        left: dict[str, str] = {}
        for row in self._rows():
            if "end" in row:
                ended.add(str(row["end"]))
            elif row.get("outcome") == "running" and (run := str(row.get("run"))) not in ended:
                left[run] = jobs[run].status if run in jobs else "unknown"
        for run, status in left.items():
            if status not in ("queued", "running"):
                self._append({"end": run, "t": time.time(), "status": status})

    # --- reading ----------------------------------------------------------------------------------
    def _rows(self) -> Iterator[dict[str, Any]]:
        """Newest first; the end of a run comes before its start."""
        for _, f in self.open_files():
            with f:
                lines = f.read().decode(errors="replace").split("\n")
            for line in reversed(lines):
                try:
                    row = json.loads(line)
                except ValueError:  # cut off by a full disk or a crash
                    continue
                if isinstance(row, dict):
                    yield row

    def read(self, limit: int = 100, before: str | None = None, actor: str | None = None, area: str | None = None,
             via: str | None = None, q: str = "") -> dict[str, Any]:
        """``entries`` newest first, ``more``: whether older ones match, ``actors``: everybody in the log.
        ``before``: the id of the last entry somebody has."""
        ends: dict[str, str] = {}
        actors: set[str] = set()
        out: list[dict[str, Any]] = []
        reached, more, words = before is None, False, q.lower().split()

        def matches(r: dict[str, Any]) -> bool:
            if any(want and r[k] != want for k, want in (("actor", actor), ("area", area), ("via", via))):
                return False
            text = " ".join((r["what"], r["target"], r["actor"], r.get("detail", ""), *r.get("names", ()))).lower()
            return all(w in text for w in words)

        for row in self._rows():
            if "end" in row:
                ends.setdefault(str(row["end"]), str(row.get("status")))
                continue
            if not all(isinstance(row.get(k), str) for k in ("id", "actor", "via", "area", "what", "target")):
                continue
            actors.add(row["actor"])
            if not reached:
                reached = row["id"] == before
            elif more or not matches(row):
                continue
            elif len(out) == limit:
                more = True
            else:
                if row.get("outcome") == "running":
                    end = ends.get(row.get("run", ""))
                    row["outcome"] = {"succeeded": "ok", None: "running"}.get(end, end)
                out.append(row)
        return {"entries": out, "more": more, "actors": sorted(actors)}
