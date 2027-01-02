"""Routes of 1Password as the secret store (/api/onepassword). Registered by main.py. For admins; everything that
changes the connection or what agents may read is for a person who is logged in, never for an API token
(main._persons_only)."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from . import auditlog
from .onepassword import OnePasswordError, Sync
from .vault import Vault, VaultError

log = logging.getLogger(__name__)
TOKEN_PAUSE = 300.0


class TokenIn(BaseModel):
    token: str | None = Field(None, max_length=8192)  # None: the stored one


class ConnectIn(TokenIn):
    vault: str = Field(max_length=64)  # the only vault, or with ``shared`` the one agents cannot read
    shared: str | None = Field(None, max_length=64)  # two vaults: the one agents may read


class ResolveIn(BaseModel):
    name: str
    action: Literal["restore", "delete"]


class TidyIn(BaseModel):
    names: list[str] = Field(min_length=1, max_length=5000)  # of the preview


class ShareIn(BaseModel):
    kind: Literal["secret", "owner", "env"]  # one entry; a machine, _app.<id>, _job.<id>, _baseline; an environment
    key: str = Field(max_length=200)
    shared: bool | None  # None: no choice of its own, the next wider one counts


def register(app: FastAPI, *, sync: Sync, vault: Vault, actor: Callable[[Request], str]) -> None:
    def call(fn, *args):
        try:
            return fn(*args)
        except OnePasswordError as e:
            raise HTTPException(502, e.message) from None
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        except VaultError as e:
            raise HTTPException(500, str(e)) from None

    asked = 0.0

    def status() -> dict:
        return {**call(sync.status), "sharing": call(vault.sharing)}

    @app.get("/api/onepassword")
    def onepassword_status() -> dict:
        """Is 1Password the secret store: ``mode`` (one | two vaults), what is not written there yet (``pending``),
        ``missing`` (the item is gone there), ``failed``, ``ignored`` (items Proxer cannot use), the last look and the
        last error, ``leftover`` (items that are not used any more and that 1Password does not let go), ``tidy``
        (``old``: items that still have the name as their title, ``waiting``: being changed), and
        ``sharing``: what agents may read. Never the token."""
        return status()

    @app.post("/api/onepassword/check")
    def onepassword_check(body: TokenIn) -> dict:
        """The vaults a service account reaches (id, title, number of items). Saves nothing."""
        return call(sync.check, body.token)

    @app.put("/api/onepassword")
    def onepassword_on(body: ConnectIn, request: Request) -> dict:
        """Make 1Password the secret store, or change the token or the vaults. Each vault is tried first with an item
        that is made, read and deleted. The secrets follow in the background."""
        out = call(sync.turn_on, body.token, body.vault, body.shared, actor(request))
        auditlog.note(out["vault"]["title"], f"shared with agents: {out['shared']['title']}" if out["shared"] else "")
        return status()

    @app.delete("/api/onepassword")
    def onepassword_off(request: Request) -> dict:
        """Proxer's own store again. The items in 1Password stay."""
        call(sync.turn_off, actor(request))
        return status()

    @app.post("/api/onepassword/sync")
    def onepassword_sync(request: Request) -> dict:
        """Fetch and write now, and wait for it. 502 with the reason when it fails. An API token may ask once in five
        minutes (429): the requests of the account are counted."""
        if token := actor(request).startswith("token:"):
            nonlocal asked
            if asked and time.monotonic() - asked < TOKEN_PAUSE:
                raise HTTPException(429, "a token asked less than five minutes ago, and 1Password counts the requests. "
                                         "Proxer looks by itself every ten minutes")
            asked = time.monotonic()
        call(sync.sync, not token)
        return status()

    @app.post("/api/onepassword/resolve")
    def onepassword_resolve(body: ResolveIn, request: Request) -> dict:
        """A secret whose item is gone in 1Password: write it there again, or delete it here too."""
        auditlog.note(body.name, body.action)
        try:
            call(sync.resolve, body.name, body.action, actor(request))
        except KeyError:
            raise HTTPException(404, "no secret that is missing in 1Password") from None
        return status()

    @app.get("/api/onepassword/tidy")
    def onepassword_preview() -> dict:
        """What the items of secrets could look like: ``items`` with the title and type now and then, the fields that
        are filled in (user name, address, never a value), ``new_item`` (the type cannot be changed, so a new item takes
        the place of the old one, which goes to the archive) and ``note``. Changes nothing."""
        return call(sync.preview)

    @app.post("/api/onepassword/tidy")
    def onepassword_tidy(body: TidyIn, request: Request) -> dict:
        """Change these items like the preview says. It happens in the background: see ``tidy`` of the status."""
        auditlog.note(f"{len(body.names)} secrets" if len(body.names) != 1 else body.names[0])
        call(sync.tidy, body.names, actor(request))
        return status()

    @app.put("/api/onepassword/sharing")
    def onepassword_sharing(body: ShareIn, request: Request) -> dict:
        """Whether agents may read a secret, those of a deployment or those of an environment. It decides which of the
        two vaults they are in, and is kept while only one is used."""
        auditlog.note(body.key, {True: "shared with agents", False: "not for agents",
                                 None: "no own choice"}[body.shared])
        try:
            call(vault.share, body.kind, body.key, body.shared, actor(request))
        except KeyError:
            raise HTTPException(404, "not found") from None
        return status()
