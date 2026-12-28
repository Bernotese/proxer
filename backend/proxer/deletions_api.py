"""Deletions of a token that need a person's approval (deletions.py): the question in the login guard, and the routes
of the view Rollout > Deletions (/api/deletions). Only somebody who is logged in decides, never a token and never
over MCP."""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import auditlog
from .access import AccessDenied, Machines
from .deletions import WAIT_HOURS, Deletion, Deletions, Judge, LookFailed, Refused, public, send
from .notifications import Message, Notifier
from .vault import VaultError

log = logging.getLogger(__name__)
PAGE = "rollout/~deletions"
WHERE = "Machines > Rollout > Deletions"


def register(app: FastAPI, *, deletions: Deletions, judge: Judge, tokens: Any, notifier: Notifier, store: Any,
             actor: Callable[[Request], str], machines: Callable[[Request], Machines],
             allows: Callable[[str, str, str], bool], secrets: Callable[[Request, str, str], bool],
             check: Callable[[Request, str, str, bytes], None],
             ) -> Callable[[Request], Awaitable[JSONResponse | None]]:
    """``allows(scope, method, path)``: whether a logged-in account of this scope may send a request;
    ``secrets(request, env, level)``: what it may do in this secret environment;
    ``check(request, method, path, body)``: the rights of the token that its route would ask for, before anything is
    read for it. Returns what the guard asks for every request of a token."""

    async def hold(request: Request) -> JSONResponse | None:
        """The answer when the request has to wait, or cannot even do that. None: go on."""
        method, path = request.method, request.scope["path"]
        if method in ("GET", "HEAD", "OPTIONS"):
            return None
        token = tokens.get(request.state.token)
        if token is not None and not token["approve_deletes"]:
            return None
        if token is None:  # revoked while the request was on its way
            return JSONResponse({"detail": "invalid or expired API token"}, status_code=401)
        body = await request.body()

        def ask() -> tuple[dict[str, Any], bool] | None:
            check(request, method, path, body)
            what = judge.look(method, path, request.query_params, body)
            if what is None:
                return None
            o = auditlog.origin.get()
            return deletions.ask(what, what.mark(store.root), token=token, method=method, path=path,
                                 query=request.scope.get("query_string", b"").decode("latin-1"),
                                 content_type=request.headers.get("content-type", ""), body=body,
                                 via=o.via if o else "api")

        try:
            got = await run_in_threadpool(ask)
        except Refused as e:
            return JSONResponse({"detail": str(e)}, status_code=e.status)
        except AccessDenied as e:
            return JSONResponse({"detail": str(e)}, status_code=403)
        except HTTPException as e:
            return JSONResponse({"detail": e.detail}, status_code=e.status_code)
        except LookFailed as e:
            return JSONResponse({"detail": f"this needs a person's approval, and what it would delete cannot be seen "
                                           f"now: {e}"}, status_code=503)
        except (VaultError, OSError) as e:
            log.error("a deletion of token %s cannot be kept: %s", token["name"], e)
            return JSONResponse({"detail": "this needs a person's approval, and the request cannot be kept: the "
                                           "system log has the reason"}, status_code=503)
        if got is None:
            return None
        d, new = got
        if new:
            log.info("deletion %s of token %s waits for approval: %s", d["id"], token["name"], d["title"])
            auditlog.note(d["title"], "waits for approval", outcome="waiting", area="run")
            notifier.emit("deletion_waiting", Message(
                f"Waits for your approval: {d['title']}",
                [f"Asked for by the token {token['name']}", *d["lines"][:12], *d["notes"][:5],
                 f"Without an answer nothing is deleted. The request ends after {WAIT_HOURS} hours."], PAGE, "warn",
                data={"id": d["id"], "token": token["name"], "title": d["title"]}))
        else:
            auditlog.note(outcome="known")
        # only the address from the settings: what the request says about itself (its Host) could be anything
        base = (store.load_settings().public_url or "").rstrip("/")
        return JSONResponse({
            "status": "waiting_for_approval", "id": d["id"], "page": f"{base}/#/{PAGE}" if base else WHERE,
            "deletion": public(d),
            "detail": "Nothing was deleted yet. A person has to approve this in Proxer's web UI, " + WHERE + ". "
                      "Tell the user what waits and why, then ask GET /api/deletions/<id> (MCP: get_deletion) for the "
                      "decision. Do not look for another way to delete it."}, status_code=202)

    # --- the page -----------------------------------------------------------------------------------
    def visible(request: Request) -> list[dict[str, Any]]:
        if name := request.state.token:
            token = tokens.get(name)
            return deletions.list(token) if token else []
        if machines(request) is not None:
            return []
        return [d for d in deletions.list() if d.get("env") is None or secrets(request, d["env"], "list")]

    def may(request: Request, d: dict[str, Any]) -> bool:
        """Only who could send the request without anybody's approval decides about it."""
        level = "read" if d["path"].startswith("/api/secret-approvals") else "write"
        return request.state.token is None and machines(request) is None \
            and allows(request.state.scope, d["method"], d["path"]) \
            and (d.get("env") is None or secrets(request, d["env"], level))

    def shown(request: Request, d: dict[str, Any]) -> dict[str, Any]:
        return {**public(d), "can_decide": d["status"] == "waiting" and may(request, d)}

    def the(deletion_id: str, request: Request) -> dict[str, Any]:
        d = next((d for d in visible(request) if d["id"] == deletion_id), None)
        if d is None:
            raise HTTPException(404, "no such deletion")
        return d

    def decidable(deletion_id: str, request: Request) -> dict[str, Any]:
        if request.state.token is not None:
            raise HTTPException(403, "only a person who is logged in decides about a deletion")
        d = the(deletion_id, request)
        if not may(request, d):
            raise HTTPException(403, "you may not delete this yourself, so you cannot approve or reject it")
        auditlog.note(d["title"], f"asked for by the token {d['token']}")
        return d

    @app.get("/api/deletions")
    def list_deletions(request: Request) -> list[dict]:
        """What tokens with ``approve_deletes`` asked to delete, newest first. A token sees its own requests.
        ``status``: waiting, running, done, failed, rejected, expired or changed (it would have deleted
        something else by the time it was approved). ``lines``: what goes and what is lost; ``run``: the run
        an approved one started."""
        return [shown(request, d) for d in visible(request)]

    @app.get("/api/deletions/{deletion_id}")
    def get_deletion(deletion_id: str, request: Request) -> dict:
        return shown(request, the(deletion_id, request))

    @app.post("/api/deletions/{deletion_id}/reject")
    def reject_deletion(deletion_id: str, request: Request) -> dict:
        """Nothing is deleted. Only for somebody who is logged in."""
        decidable(deletion_id, request)
        d = deletions.move(deletion_id, "waiting", status="rejected", decided=time.time(), decided_by=actor(request))
        if d is None:
            raise HTTPException(409, "this deletion does not wait any more")
        return shown(request, d)

    @app.post("/api/deletions/{deletion_id}/approve")
    async def approve_deletion(deletion_id: str, request: Request) -> dict:
        """Send the kept request now, once, with the rights of its token. When it would delete something else than what
        was shown, nothing happens and its status is ``changed``. Only for somebody who is logged in."""
        await run_in_threadpool(decidable, deletion_id, request)
        who = actor(request)
        d = deletions.move(deletion_id, "waiting", status="running", decided=time.time(), decided_by=who)
        if d is None:
            raise HTTPException(409, "this deletion does not wait any more")

        def end(**values: Any) -> dict:
            return shown(request, deletions.move(deletion_id, "running", **values) or d)

        def back(status: int, why: str) -> HTTPException:
            deletions.move(deletion_id, "running", status="waiting", decided=None, decided_by=None)
            auditlog.note(outcome="failed")
            return HTTPException(status, why)

        token = tokens.get(d["token"])
        if token is None or token["created"] != d["token_created"]:
            auditlog.note(outcome="failed")
            return end(status="changed", error=f"the token {d['token']} was revoked or has expired")
        try:
            body = deletions.vault.unseal(d["body"])
            now: Deletion | None = await run_in_threadpool(judge.look, d["method"], d["path"], _query(d["query"]), body)
        except LookFailed as e:
            raise back(503, f"what it would delete cannot be seen now, so nothing was done: {e}") from None
        except Refused as e:
            auditlog.note(outcome="failed")
            return end(status="changed", error=str(e))
        except VaultError as e:
            auditlog.note(outcome="failed")
            return end(status="failed", error=str(e))
        except BaseException:
            deletions.move(deletion_id, "running", status="waiting", decided=None, decided_by=None)
            raise
        if now is None or now.mark(store.root) != d["mark"]:
            auditlog.note(outcome="failed")
            return end(status="changed", error="it would delete something else now than what was shown")
        starts = d["path"].startswith("/api/jobs") or d["path"].endswith("/run")
        try:
            code, answer = await send(app, d, _no_queue(body) if starts else body, who)
        except Exception as e:  # whatever it was, the request was sent and is not sent again
            log.exception("deletion %s: the approved request broke: %s", deletion_id, type(e).__name__)
            code, answer = 500, None
        detail = answer.get("detail") if isinstance(answer, dict) else None
        if code == 409 and isinstance(answer, dict) and "job" in answer:
            raise back(409, "another run is in the way; approve it again when that has ended")
        if code >= 400:
            auditlog.note(outcome="failed")
            return end(status="failed", error=str(detail or f"HTTP {code}")[:500])
        run = answer.get("id") if starts and isinstance(answer, dict) else None
        return end(status="done", run=run if isinstance(run, str) else None)

    return hold


def _no_queue(body: bytes) -> bytes:
    """An approved run starts now or not at all: behind other runs it could meet other things than were shown."""
    try:
        data = json.loads(body)
    except ValueError:
        return body
    return json.dumps({**data, "queue": False}).encode() if isinstance(data, dict) and "queue" in data else body


def _query(text: str) -> Any:
    from starlette.datastructures import QueryParams

    return QueryParams(text)
