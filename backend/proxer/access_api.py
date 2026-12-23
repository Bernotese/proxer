"""Routes of the machine groups (/api/machine-groups), for admins only (main._admin_only)."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import auditlog
from .access import Access


class GroupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = ""
    machines: list[str] = Field(default_factory=list, max_length=1000)
    access: list[dict[str, Any]] = Field(default_factory=list, max_length=200)  # [{subject, rights}]


class LimitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str
    limited: bool


def register(app: FastAPI, *, access: Access, known: Callable[[str], bool], actor: Callable[[Request], str],
             audit: Callable[..., None]) -> None:
    """``known``: whether an account or token (``user:x``, ``token:x``) exists."""

    def call(fn: Callable[..., Any], *args: Any) -> Any:
        try:
            return fn(*args)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    def _known(subject: str) -> None:
        if not known(subject):
            raise HTTPException(422, f"there is no {subject.replace(':', ' ', 1)}")

    @app.get("/api/machine-groups")
    def list_groups() -> dict:
        """The machine groups (``machines``, ``access`` with the rights read, run and delete per account) and
        who is ``limited`` to them. Everybody else reaches every machine, within their role."""
        return call(access.overview)

    @app.put("/api/machine-groups/{group_id}")
    def put_group(group_id: str, body: GroupIn, request: Request) -> dict:
        """Create or replace a group. Whoever is in its ``access`` is limited to their groups from then on."""
        for a in body.access:
            _known(str(a.get("subject", "")))
        call(access.save_group, group_id, body.name, body.machines, body.access)
        audit("machine-group-save", f"group:{group_id}", actor(request), machines=len(body.machines),
              accounts=len(body.access))
        return call(access.overview)

    @app.delete("/api/machine-groups/{group_id}")
    def delete_group(group_id: str, request: Request) -> dict:
        """Its members stay limited, now without these machines."""
        if not call(access.delete_group, group_id):
            raise HTTPException(404, "machine group not found")
        audit("machine-group-delete", f"group:{group_id}", actor(request))
        return call(access.overview)

    @app.post("/api/machine-groups/limit")
    def set_limit(body: LimitIn, request: Request) -> dict:
        """Limit an account to its groups, or (``limited: false``) give it every machine again."""
        _known(body.subject)
        auditlog.note(body.subject, "only its machine groups" if body.limited else "every machine")
        call(access.limit, body.subject, body.limited)
        audit("machine-access", body.subject, actor(request), limited=body.limited)
        return call(access.overview)
