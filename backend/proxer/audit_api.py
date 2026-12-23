"""Route of the audit log (auditlog.py): /api/audit, admins only (main._admin_only)."""
from __future__ import annotations

from typing import Literal

from fastapi import FastAPI, Query

from .auditlog import AREAS, VIAS, AuditLog


def register(app: FastAPI, *, audit: AuditLog) -> None:
    @app.get("/api/audit")
    def get_audit(limit: int = Query(100, ge=1, le=500), before: str | None = None, actor: str | None = None,
                  area: Literal[AREAS] | None = None, via: Literal[VIAS] | None = None,  # type: ignore[valid-type]
                  q: str = Query("", max_length=200)) -> dict:
        """Who changed or started what, newest first (admins only). ``entries``: t, actor (user:<name>, token:<name>,
        scheduler, hook, cli), via (ui, api, mcp, cli, hook, schedule, system), area, what, target,
        outcome (ok, refused, failed, running, cancelled, unknown) and, where there is one, detail, client, run, commits
        and names (all of them, when target only counts them).
        ``before`` = the id of the last entry you have gives older ones while ``more`` is true. Filters: ``actor``,
        ``area``, ``via``, ``q`` (words that all have to occur). Never values, secrets or parameters."""
        return audit.read(limit, before, actor, area, via, q)
