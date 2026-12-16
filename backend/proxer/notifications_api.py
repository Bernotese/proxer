"""Routes of the global notifications (/api/notifications, admins only: main._admin_only). The channels
themselves are part of the settings (PUT /api/settings), which calls ``check_channels``."""
from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from .models import NotifyChannel
from .notifications import Message, Notifier, channel_secrets
from .notify import NotifyError

TOKEN_KINDS = ("password", "token", "text")


def check_channel(ch: NotifyChannel, need: Callable[[str], dict]) -> None:
    """Every secret a channel names must exist, be readable for whoever saves or tests it (``need`` raises
    otherwise) and be of a kind that fits: a private key is never sent as a token."""
    kinds = ("url",) if ch.type == "discord" else TOKEN_KINDS
    for name in channel_secrets(ch):
        try:
            kind = need(name)["kind"]
        except HTTPException as e:
            raise HTTPException(e.status_code, f"notifications: {ch.name}: '{name}': {e.detail}") from None
        if kind not in kinds:
            raise HTTPException(422, f"notifications: {ch.name}: the secret '{name}' is of kind {kind}, "
                                     f"not {' or '.join(kinds)}")


def check_channels(new: list[NotifyChannel], old: list[NotifyChannel], need: Callable[[str], dict]) -> None:
    """Checks the channels that are new or changed; a secret deleted later does not block other settings."""
    for ch in new:
        if ch not in old:
            check_channel(ch, need)


class ChannelTestIn(BaseModel):
    channel: NotifyChannel


def register(app: FastAPI, *, notifier: Notifier, need: Callable[[Request, str, str], dict]) -> None:
    @app.get("/api/notifications/status")
    def notification_status() -> dict[str, dict]:
        """The last delivery per channel since Proxer started: ``{name: {at, ok, error}}``."""
        return dict(notifier.last)

    @app.post("/api/notifications/test")
    def test_channel(body: ChannelTestIn, request: Request) -> dict:
        """Send a test message to the given channel (saved or not). 502 with a general reason when it
        fails; the answer of the other side is never passed on."""
        check_channel(body.channel, lambda name: need(request, name, "read"))
        msg = Message("Proxer test notification", [f"The channel {body.channel.name} works."], "settings", "info")
        try:
            notifier.send(body.channel, msg, actor=getattr(request.state, "actor", None) or "user")
        except NotifyError as e:
            raise HTTPException(502, str(e)) from None
        return {"ok": True}
