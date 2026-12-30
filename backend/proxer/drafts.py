"""New machines and apps somebody began to fill in and did not save yet: ``.proxer/drafts.json``, routes /api/drafts.

A draft is what the form holds, not a spec: it may be incomplete and nothing reads it but the form that opens it again.
It is outside of git, no run and no plan knows it, and saving the machine or the app ends it.

It never holds a password. What a form sends is taken apart here, not in the browser: the inputs a module or an app
declares as secret, and those whose name says so, stay out unless they only name an entry of the secret store
(``vault:...``). What was left out is listed, so the form can say what has to be typed again.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from .models import VM, App
from .store import VAULT_REF, Store

log = logging.getLogger(__name__)

FILE = "drafts.json"
MAX_DRAFTS = 50
MAX_BYTES = 256 * 1024
ID_RE = re.compile(r"^[a-z0-9]{8,32}\Z")
SECRET_NAME = re.compile(r"(^|_)(pass(word|phrase|wd)?|secret|token|(api|private|access|encryption)_?key)$", re.I)
_LOCK = threading.Lock()


class DraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["machine", "app"]
    data: dict[str, Any]


def _keeps(key: str, value: Any, kind: str | None) -> bool:
    """Whether an input may stand in a draft. ``kind``: its declared type, None when nothing declares it."""
    if value in (None, "", [], {}) or isinstance(value, bool):
        return True
    if isinstance(value, str) and value.startswith(VAULT_REF):
        return True
    return kind is not None and kind != "secret" and not SECRET_NAME.search(key)


def _clean(values: Any, types: dict[str, str], where: str, left_out: list[str]) -> dict[str, Any]:
    out = {}
    for key, value in (values if isinstance(values, dict) else {}).items():
        if _keeps(str(key), value, types.get(str(key))):
            out[key] = value
        else:
            left_out.append(f"{where}{key}")
    return out


def _machine(store: Store, data: dict[str, Any], left_out: list[str]) -> dict[str, Any]:
    out = {k: v for k, v in data.items() if k in VM.model_fields}
    mods = store.modules()
    modules = []
    for sel in out.get("modules") or []:
        if not isinstance(sel, dict):
            continue
        mod = mods.get(str(sel.get("id")))
        types = {k: str(i.type) for k, i in mod.inputs.items()} if mod else {}
        name = mod.name if mod else sel.get("id")
        modules.append({**{k: sel[k] for k in ("id", "instance") if k in sel},
                        "inputs": _clean(sel.get("inputs"), types, f"{name}: ", left_out)})
    return {**out, "modules": modules}


def strip(store: Store, kind: str, data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The draft without its passwords, and what was left out ('PostgreSQL: db_password')."""
    left_out: list[str] = []
    if kind == "machine":
        return _machine(store, data, left_out), left_out
    out = {k: v for k, v in data.items() if k in App.model_fields}
    loaded = store.get_set(str(out.get("set") or ""), str(out.get("version") or ""))
    types = {k: str(q.type) for k, q in loaded.spec.ask.items()} if loaded and loaded.spec else {}
    out["values"] = _clean(out.get("values"), types, "", left_out)
    if isinstance(new := data.get("new_machine"), dict):  # the machine that is made together with the app
        out["new_machine"] = _machine(store, new, left_out)
    return out, left_out


def register(app: FastAPI, *, store: Store, actor: Callable[[Request], str]) -> None:
    def read() -> dict[str, dict]:
        found = store._json(FILE, {})
        return {k: v for k, v in found.items() if isinstance(v, dict)}  # type: ignore[union-attr]

    def known(draft_id: str) -> str:
        if not ID_RE.match(draft_id):
            raise HTTPException(422, "a draft's id has 8 to 32 lowercase letters and digits")
        return draft_id

    @app.get("/api/drafts")
    def list_drafts() -> dict:
        """New machines and apps that were begun and not saved, newest first: ``kind`` (machine, app), ``data`` as the
        form had it, ``left_out`` = the passwords it does not keep, ``by`` and ``updated``."""
        return {"drafts": sorted(({"id": k, **v} for k, v in read().items()),
                                 key=lambda d: d.get("updated") or 0, reverse=True)}

    @app.get("/api/drafts/{draft_id}")
    def get_draft(draft_id: str) -> dict:
        found = read().get(draft_id)
        if found is None:
            raise HTTPException(404, "this draft does not exist any more")
        return {"id": draft_id, **found}

    @app.put("/api/drafts/{draft_id}")
    def put_draft(draft_id: str, body: DraftIn, request: Request) -> dict:
        """Keep what a form holds now, under an id the form chose. Not a spec: nothing is checked, no commit is made
        and nothing is rolled out from it. Passwords are left out (``left_out``)."""
        known(draft_id)
        data, left_out = strip(store, body.kind, body.data)
        if len(json.dumps(data)) > MAX_BYTES:
            raise HTTPException(413, f"a draft holds at most {MAX_BYTES // 1024} KB")
        with _LOCK:
            all_drafts = read()
            old = all_drafts.get(draft_id)
            if old is None and len(all_drafts) >= MAX_DRAFTS:
                raise HTTPException(409, f"there are {MAX_DRAFTS} drafts already: discard some first")
            entry = {"kind": body.kind, "data": data, "left_out": left_out, "by": actor(request),
                     "created": old.get("created") if old else time.time(), "updated": time.time()}
            store._save_json(FILE, {**all_drafts, draft_id: entry})
        return {"id": draft_id, **entry}

    @app.delete("/api/drafts/{draft_id}")
    def delete_draft(draft_id: str) -> dict:
        """Discard a draft. Machines and apps that were saved are not touched."""
        with _LOCK:
            all_drafts = read()
            if all_drafts.pop(draft_id, None) is not None:
                store._save_json(FILE, all_drafts)
        return {"ok": True}
