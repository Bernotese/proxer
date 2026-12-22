"""Routes of the restore tests (/api/restore-tests). Registered by main.py.

A test is a run (``POST /api/jobs`` with the action ``restore-test``). Here are its reports, and what can be done
with a copy that was kept: look at it, write down what was seen, delete it before its time is up. Looking is a
fixed list of questions (engine/restoretest.py, LOOKS); nothing here runs a command of the caller.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .access import AccessDenied, Machines, need
from .engine import EngineError
from .engine.restoretest import LOOK_LINES, LOOKS, look, network_problem
from .engine.service import Engine
from .proxmox import ProxmoxError
from .restoretests import markdown
from .store import Store

log = logging.getLogger(__name__)
NET_SCRIPT = Path(__file__).parent / "engine" / "restore-net.sh"  # install/proxer.sh carries a copy
BRIEF = ("id", "machine", "state", "result", "summary", "started", "finished", "ready_seconds", "hold_until",
         "leftover", "job", "actor")


def net_command() -> str:
    """For root's shell on the Proxmox host: a shell of its own, so that an `exit` in it does not end the login."""
    return f"bash <<'RESTORE_NET'\n{NET_SCRIPT.read_text()}RESTORE_NET\n"


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000, description="what was looked at and what it means")


class LookIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    what: Literal[tuple(LOOKS)]  # type: ignore[valid-type]
    name: str = Field("", max_length=400, pattern=r"^[^\x00-\x1f]*$",
                      description="log: a systemd unit; container-log: a container; files: an absolute path")
    lines: int = Field(100, ge=1, le=LOOK_LINES)


def register(app: FastAPI, *, store: Store, engine: Engine, machines: Callable[[Request], Machines],
             actor: Callable[[Request], str]) -> None:
    tests = engine.restores

    def report(test_id: str, request: Request, right: str = "read") -> dict[str, Any]:
        rep, limit = tests.get(test_id), machines(request)
        if rep is None or (limit is not None and rep["machine"] not in limit):
            raise HTTPException(404, "no such restore test")
        try:
            need(limit, [rep["machine"]], right)
        except AccessDenied as e:
            raise HTTPException(403, str(e)) from None
        return rep

    @app.get("/api/restore-tests")
    def list_restore_tests(request: Request, machine: str | None = None) -> dict:
        """The restore tests, newest first, without their steps and checks. ``result``: passed, partial (some checks
        make no sense in a copy without a network), failed, or error (not carried out: says nothing about the
        backup); null while it runs. ``state``: running, held (the copy is kept until ``hold_until``), cleanup (the
        copy could not be deleted yet, see ``leftover``) or done. ``network``: what is missing before a test can run,
        null when nothing is;
        ``command``: what root runs once on the Proxmox host to set it up."""
        limit = machines(request)
        rows = [{k: r.get(k) for k in BRIEF} | {"backup_time": (r["backup"] or {}).get("time")} for r in tests.all()
                if (limit is None or r["machine"] in limit) and machine in (None, r["machine"])]
        try:
            c = engine.client(timeout=10)
            try:
                network = network_problem(c, store.load_settings().default_node)
            finally:
                c.close()
        except ProxmoxError as e:
            network = str(e)
        return {"network": network, "tests": rows,
                "command": net_command() if network and limit is None else None}

    @app.get("/api/restore-tests/{test_id}")
    def get_restore_test(test_id: str, request: Request) -> dict:
        """One report: the backup, every step with its duration, every check, disks the backup does not hold, notes,
        and all of it once more as ``markdown``."""
        rep = report(test_id, request)
        return {**rep, "markdown": markdown(rep)}

    @app.post("/api/restore-tests/{test_id}/notes")
    def add_restore_note(test_id: str, body: NoteIn, request: Request) -> dict:
        """Add what somebody saw in the copy to the report. It never changes the measured result."""
        report(test_id, request, "run")
        return tests.note(test_id, body.text.strip(), actor(request)) or {}

    @app.post("/api/restore-tests/{test_id}/look")
    def look_at_copy(test_id: str, body: LookIn, request: Request) -> dict:
        """Ask a kept copy (state ``held``) one of a fixed list of questions. Reads only; known patterns of
        credentials are masked in the answer."""
        rep = report(test_id, request, "run")
        try:
            return {"what": body.what, "text": look(engine, rep, body.what, body.name.strip(), body.lines)}
        except (EngineError, ProxmoxError) as e:
            raise HTTPException(409, str(e)) from None

    @app.post("/api/restore-tests/{test_id}/finish")
    def finish_restore_test(test_id: str, request: Request) -> dict:
        """Delete the copy now and close the test."""
        report(test_id, request, "run")
        log.info("restore test %s: finished by %s", test_id, actor(request))
        try:
            return tests.finish(test_id) or {}
        except ValueError as e:
            raise HTTPException(409, str(e)) from None
