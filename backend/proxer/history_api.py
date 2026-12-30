"""Routes that bring an older version of a workspace file back (/api/history/{commit}/restore). Registered by main.py.

The history is never rewritten. An older version comes back as a save of today: the file as the commit left it is read,
loaded with the model of its kind and handed to the same function that saves it from its page. So every check of a
save holds (names, addresses, modules, who may refer to which secret), secret inputs go where they always go, and the
result is one new commit. Saving is not rolling out: nothing on Proxmox or on a machine changes here.

The first scope is small on purpose:

- only files that are one thing with a page of its own: a machine, a physical host, a job, the baseline;
- nothing is removed: a file the commit did not have stays (remove the thing on its page);
- secrets are not part of the history. What the older version refers to and the secret store no longer has is named,
  not brought back.
"""
from __future__ import annotations

import difflib
import logging
import re
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, ValidationError

from . import auditlog
from .engine.appsets import AppSetError
from .models import GONE_JOB_FIELDS, VM, Baseline, Host, JobDef, gone_fields
from .store import BASELINE_SECRETS, DIFF_MAX_LINES, JOB_SECRETS, VAULT_REF, Store, input_secret_name

log = logging.getLogger(__name__)

# kind -> (the file, its model, the word for it)
KINDS: dict[str, tuple[re.Pattern[str], type[BaseModel], str]] = {
    "machine": (re.compile(r"^vms/([^/]+)\.yaml\Z"), VM, "machine"),
    "host": (re.compile(r"^hosts/([^/]+)\.yaml\Z"), Host, "host"),
    "job": (re.compile(r"^jobs/([^/]+)\.yaml\Z"), JobDef, "job"),
    "baseline": (re.compile(r"^(baseline)\.yaml\Z"), Baseline, "baseline"),
}
NOT_OFFERED = ("Only the file of a machine, a host, a job or the baseline can be brought back this way. "
               "The page Code shows this version: copy from there what you need.")


class RestoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str


def kind_of(path: str) -> tuple[str, str] | None:
    """(kind, id) of a file that can be brought back, None for any other."""
    for kind, (pattern, _, _) in KINDS.items():
        if m := pattern.match(path):
            return kind, m.group(1)
    return None


def load(kind: str, ident: str, text: str) -> BaseModel:
    """The older text as the model of its kind. ValueError says why it does not load today."""
    model = KINDS[kind][1]
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        raise ValueError("this version is not valid YAML") from None
    if not isinstance(data, dict):
        raise ValueError("this version is empty or not a mapping")
    if kind == "job":
        data.setdefault("id", ident)
        if found := gone_fields(data, GONE_JOB_FIELDS):  # as the route that saves a job refuses them
            raise ValueError("; ".join(found))
    try:
        spec = model(**data)
    except ValidationError as e:
        first = e.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ()))
        raise ValueError(f"this version does not load with today's format ({where}: {first.get('msg', '')})") from None
    inside = getattr(spec, "id" if kind == "job" else "name", ident)
    if kind != "baseline" and inside != ident:
        raise ValueError(f"the file is named {ident}, but inside it says {inside}")
    return spec


def diff(now: str | None, then: str, path: str) -> tuple[str, bool]:
    """What bringing it back changes in the file: a unified diff from now to then, and whether it was cut."""
    lines = list(difflib.unified_diff((now or "").splitlines(), then.splitlines(), f"a/{path}", f"b/{path}",
                                      lineterm="", n=3))[2:]
    return "\n".join(lines[:DIFF_MAX_LINES]), len(lines) > DIFF_MAX_LINES


def register(app: FastAPI, *, store: Store, vault: Any, commit_as: ContextVar[str | None],
             scrub: Callable[[str], str], principal: Callable[[Request], Any],
             savers: dict[str, Callable[[str, Any, Request], Any]], check: dict[str, Callable[[str, Any], None]],
             secret_names: Callable[[Any], dict[str, dict]]) -> None:
    def version(commit: str, path: str) -> tuple[str, str, str, str]:
        """(short hash, kind, id, the older text) or the HTTP error that says why not."""
        found = store.file_at(commit, path)
        if found is None:
            raise HTTPException(404, "no such commit or file in the workspace")
        short, text = found
        what = kind_of(path)
        if what is None:
            raise HTTPException(422, NOT_OFFERED)
        if text is None:
            raise HTTPException(409, f"{path} did not exist at {short} (or was no text file). Nothing is removed from "
                                     f"here: remove the {KINDS[what[0]][2]} on its page")
        return short, what[0], what[1], text

    def now_text(path: str) -> str | None:
        p = store.root / path
        try:
            return p.read_text() if p.is_file() and not p.is_symlink() else None
        except (OSError, UnicodeDecodeError):
            return None

    def keep_vmid(kind: str, ident: str, spec: BaseModel) -> str | None:
        """The VM ID is what Proxmox has, not a setting: the spec keeps the one it has today, and none when it has
        none (Proxer then finds the machine as it does for a new file). An older version never points the spec at
        another VM. Returns the sentence that says so when the older version names another."""
        if kind != "machine":
            return None
        now = store.try_vm(ident)
        today, then = (now.vmid if now else None), getattr(spec, "vmid", None)
        if then == today:
            return None
        spec.vmid = today  # type: ignore[attr-defined]
        if today:
            return f"The VM ID stays {today}" + (f": this version says {then}, which is not put back." if then else ".")
        return (f"This version says VM ID {then}, which is not put back: the ID may belong to another machine by now. "
                f"A rollout finds the machine by its name, or builds a new one.")

    def lost_values(kind: str, ident: str, spec: BaseModel) -> list[str]:
        """Secret inputs that have a value in the secret store today and a reference in the older version: saving it
        would delete the value, and that is not in the history. So it stops the restore."""
        scope = {"baseline": BASELINE_SECRETS, "job": JOB_SECRETS + ident}.get(kind, ident)
        sels = [m for stage in spec.stages for step in stage.steps for m in step.modules or []] \
            if isinstance(spec, JobDef) else list(getattr(spec, "modules", []))
        out = []
        for sel in sels:
            for key, value in sel.inputs.items():
                if isinstance(value, str) and value.startswith((VAULT_REF, "${secret:")) \
                        and vault.exists(input_secret_name(scope, sel.key, key)):
                    out.append(f"the secret input {key} of the module {sel.key} has a value of its own today, and this "
                               f"version names another secret for it: saving it would delete that value. Change it on "
                               f"the page instead")
        return out

    def warnings(request: Request, kind: str, spec: BaseModel, exists: bool) -> list[str]:
        out: list[str] = []
        if kind == "machine" and not exists:
            out.append("The machine is not in the spec today. Bringing its file back does not bring back the machine "
                       "or its data: the next rollout builds a new one. For the data, restore a backup.")
        if kind in ("machine", "host") and not exists:
            out.append("Secret inputs it had were deleted with it and are not part of the history.")
        if kind in ("machine", "host"):
            today = store.get_machine(spec.name) if exists else None  # type: ignore[attr-defined]
            here = {m.key for m in today.modules} if today else set()
            for app in store.list_apps(spec.name):  # type: ignore[attr-defined]
                try:
                    of_app = {m.key for m in store.app_modules(app).on(spec.name)}  # type: ignore[attr-defined]
                except AppSetError:
                    continue
                if back := sorted(of_app & {m.key for m in spec.modules} - here):  # type: ignore[attr-defined]
                    out.append(f"{', '.join(back)} belongs to the app {app.name or app.id} today. This version lists "
                               f"it on the machine itself, and the values there win over those of the app.")
        if principal(request).admin:  # never tells anybody else whether a hidden entry exists
            gone = sorted(n for n, ref in secret_names(spec.model_dump(mode="json")).items()
                          if not ref.get("generate") and not vault.exists(n))
            if gone:
                out.append(f"It refers to secrets that are not in the secret store: {', '.join(gone)}. Create them "
                           f"before a run needs them.")
        return out

    @app.get("/api/history/{commit}/restore")
    def restore_preview(commit: str, path: str, request: Request) -> dict:
        """What bringing ``path`` back to the version of ``commit`` would do, without doing it: ``change`` (create |
        modify | same, by the text of the file), the ``diff`` from now to then (credentials masked), ``problems`` that
        stop it and ``warnings`` that do not (secrets and data are not part of the history). Problems: the version
        does not load today, it would delete a stored secret input, and for a machine, a job and the baseline what
        their save checks (a name or an address that is taken, a module that is gone). The save itself checks
        everything again, also what only it can (a host, who may refer to which secret). Only the file of a machine,
        a host, a job or the baseline; a file the commit did not have is 409, nothing is ever removed."""
        short, kind, ident, then = version(commit, path)
        now = now_text(path)
        text, cut = diff(now, then, path)
        out: dict[str, Any] = {"commit": short, "path": path, "kind": kind, "id": ident,
                               "change": "create" if now is None else "same" if now == then else "modify",
                               "diff": scrub(text), "truncated": cut, "problems": [], "warnings": []}
        try:
            spec = load(kind, ident, then)
        except ValueError as e:
            out["problems"].append(str(e))
            return out
        kept = keep_vmid(kind, ident, spec)
        out["problems"] += lost_values(kind, ident, spec)
        if out["change"] != "same" and kind in check:
            try:
                check[kind](ident, spec.model_copy(deep=True))
            except HTTPException as e:
                out["problems"].append(str(e.detail))
        out["warnings"] = [*([kept] if kept else []), *warnings(request, kind, spec, now is not None)]
        return out

    @app.post("/api/history/{commit}/restore")
    def restore(commit: str, body: RestoreIn, request: Request) -> dict:
        """Bring one file back to the version of ``commit``: a save of today with the older content, as one new
        commit ("proxer: restore <path> as of <commit>"). The history is not rewritten, nothing is removed, and
        nothing is rolled out: the open changes lead to the rollout. Every check of a normal save holds and answers
        as it does there (422, 403, 409). 409 also when the save would delete a secret input that is stored today.
        ``changed`` false: the file was like that already."""
        short, kind, ident, then = version(commit, body.path)
        try:
            spec = load(kind, ident, then)
        except ValueError as e:
            raise HTTPException(422, f"{body.path} as of {short}: {e}") from None
        auditlog.note(f"{body.path} as of {short}",
                      area={"machine": "machine", "host": "machine", "job": "job", "baseline": "module"}[kind])
        existed = now_text(body.path) is not None
        if lost := lost_values(kind, ident, spec):
            raise HTTPException(409, f"{body.path} as of {short}: " + "; ".join(lost))
        kept = keep_vmid(kind, ident, spec)
        notes = [*([kept] if kept else []), *warnings(request, kind, spec, existed)]
        token = commit_as.set(f"proxer: restore {body.path} as of {short}")
        try:
            savers[kind](ident, spec, request)
        finally:
            commit_as.reset(token)
        change = getattr(request.state, "change", None)
        changed = bool(getattr(change, "paths", None))  # the files this save wrote, whatever became of the commit
        made = getattr(change, "commit", None) if changed else None
        log.info("%s brought back to its version of %s (%s)", body.path, short,
                 made or ("saved, commit pending" if changed else "nothing differed"))
        return {"ok": True, "path": body.path, "kind": kind, "id": ident, "from": short, "changed": changed,
                "commit": made, "pending": bool(getattr(change, "pending", False)), "warnings": notes}
