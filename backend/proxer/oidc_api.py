"""Routes of the login through an OpenID Connect provider: /api/auth/oidc/... for the browser that logs in,
/api/oidc for the configuration (admins only, main._admin_only)."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import ValidationError

from . import auditlog
from .auth import Auth
from .oidc import STATE_COOKIE, STATE_TTL, LoginFailed, Oidc, OidcConfig, explain

log = logging.getLogger(__name__)
COOKIE_PATH = "/api/auth/oidc"


def register(app: FastAPI, *, oidc: Oidc, auth: Auth, set_session: Callable[[Response, Request, str, int], None],
             actor: Callable[[Request], str], audit: Callable[..., None], off: bool) -> None:
    """``off``: a reverse proxy does the login (PROXER_AUTH=off)."""

    def back(code: str = "") -> RedirectResponse:
        r = RedirectResponse(f"/?login={code}" if code else "/", status_code=303, headers={"Cache-Control": "no-store"})
        r.delete_cookie(STATE_COOKIE, path=COOKIE_PATH)
        return r

    def ready() -> OidcConfig:
        config = None if off else oidc.active()
        if config is None:
            raise HTTPException(404, "login through a provider is not set up")
        if not auth.configured:  # the owner's own access comes first
            raise HTTPException(409, "No admin password set yet. Run `proxer passwd` inside the container.")
        return config

    @app.get("/api/auth/oidc/login")
    def oidc_login(request: Request, here: bool = False) -> Response:
        """Sends the browser to the login provider."""
        config = ready()
        if not here and request.headers.get("host", "") != urlsplit(config.public_url).netloc:
            # The provider answers to public_url. Opened under another name, the cookie would be missing there.
            return RedirectResponse(f"{config.public_url}{COOKIE_PATH}/login?here=true", status_code=303)
        try:
            url, state = oidc.start()
        except LoginFailed as e:
            log.warning("login through the provider could not start: %s", e)
            return back(e.code)
        r = RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})
        # lax: the way back from the provider starts on another site
        r.set_cookie(STATE_COOKIE, state, max_age=STATE_TTL, httponly=True, samesite="lax",
                     secure=config.public_url.startswith("https://"), path=COOKIE_PATH)
        return r

    @app.get("/api/auth/oidc/callback")
    def oidc_callback(request: Request) -> Response:
        """The way back from the provider: checks its answer and logs in, or returns to the login page."""
        config = ready()
        client = request.client.host if request.client else "?"
        try:
            who = oidc.finish(request.cookies.get(STATE_COOKIE), dict(request.query_params))
        except LoginFailed as e:
            log.warning("login through the provider failed for %s: %s", client, e)
            auditlog.note(actor="unknown", outcome="refused", detail=f"login provider: {e.code}")
            return back(e.code)
        role = config.role(who.groups)
        try:
            name, change = auth.sso_login(who.issuer, who.subject, role, who.username, who.display_name)
            r = back()
            set_session(r, request, name, config.session_hours * 3600)
        except PermissionError as e:
            log.warning("login through the provider refused for %r from %s: %s", who.username[:64], client,
                        "none of the groups has a role in Proxer" if str(e) == "no_role" else "disabled in Proxer")
            # which account the provider named stays in the system log, as with a wrong password
            auditlog.note(actor="unknown", outcome="refused", detail="no role in Proxer" if str(e) == "no_role"
                          else "disabled in Proxer")
            return back(str(e))
        except KeyError:  # deleted in this moment
            auditlog.note(actor="unknown", outcome="refused")
            return back("failed")
        if change:
            audit("user-create" if change == "created" else "user-update", f"user:{name}", "oidc", role=role)
        auditlog.note(actor=f"user:{name}")
        log.info("login: user %s from %s through the provider", name, client)
        return r

    # --- configuration ------------------------------------------------------------------------------
    def parsed(body: dict[str, Any]) -> OidcConfig:
        try:
            return oidc.merged(body)
        except ValidationError as e:
            raise HTTPException(422, explain(e)) from None
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    @app.get("/api/oidc")
    def get_oidc() -> dict:
        """The login provider: ``config`` (null: none) without the client secret, ``secret_set``, and the
        ``redirect_uri`` to enter at the provider."""
        return oidc.public()

    @app.put("/api/oidc")
    def put_oidc(body: dict[str, Any], request: Request) -> dict:
        """Save the login provider. Without ``client_secret`` the stored one stays, for the same provider and
        client only. Another issuer ends every session that came from the previous one."""
        config = parsed(body)
        oidc.save(config)
        audit("login-provider-save", "login-provider", actor(request), issuer=config.issuer, enabled=config.enabled)
        return oidc.public()

    @app.post("/api/oidc/test")
    def test_oidc(body: dict[str, Any]) -> dict:
        """Read the provider's configuration and keys with these settings; saves nothing."""
        try:
            return {"ok": True, "detail": oidc.test(parsed(body))}
        except LoginFailed as e:
            return {"ok": False, "detail": str(e)}

    @app.delete("/api/oidc")
    def delete_oidc(request: Request) -> dict:
        """Remove the login provider. Its accounts stay in the list but cannot log in any more."""
        if not oidc.delete():
            raise HTTPException(404, "no login provider is set up")
        audit("login-provider-delete", "login-provider", actor(request))
        return {"ok": True}
