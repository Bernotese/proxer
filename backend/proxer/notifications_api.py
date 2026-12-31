"""Routes of the global notifications (/api/notifications, admins only: main._admin_only). The channels
themselves are part of the settings (PUT /api/settings), which calls ``check_channels``."""
from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from .models import NOTIFY_EVENTS, JobDef, NotifyChannel, TelegramChannel
from .notifications import Message, Notifier, channel_secrets
from .notify import NotifyError

TOKEN_KINDS = ("password", "token", "text")


def check_channel(ch: NotifyChannel, need: Callable[[str], dict]) -> None:
    """Every secret a channel names must exist, be readable for whoever saves or tests it (``need`` raises
    otherwise) and be of a kind that fits: a private key is never sent as a token."""
    for name in channel_secrets(ch):
        kinds = ("url",) if ch.type in ("discord", "webhook") and name == ch.secret else TOKEN_KINDS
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


def check_removed(new: list[NotifyChannel], old: list[NotifyChannel], jobs: list[JobDef]) -> None:
    """A channel that jobs name cannot be removed or renamed under them."""
    for name in {c.name for c in old} - {c.name for c in new}:
        if users := [j.id for j in jobs if any(c.channel == name for c in j.notify.channels)]:
            raise HTTPException(422, f"notifications: the channel '{name}' is used by the job"
                                     f"{'' if len(users) == 1 else 's'} {', '.join(users)}; change that first")


class ChannelTestIn(BaseModel):
    channel: NotifyChannel


class TelegramIn(BaseModel):
    secret: str


def register(app: FastAPI, *, notifier: Notifier, need: Callable[[Request, str, str], dict]) -> None:
    @app.get("/api/notifications/events")
    def notification_events() -> list[dict]:
        """What a channel can subscribe to: ``[{id, label, hint, default}]``."""
        return [{"id": k, **e._asdict()} for k, e in NOTIFY_EVENTS.items()]

    @app.get("/api/notifications/status")
    def notification_status() -> dict[str, dict]:
        """The last delivery per channel since Proxer started: ``{name: {at, ok, error}}``."""
        return dict(notifier.last)

    @app.post("/api/notifications/test")
    def test_channel(body: ChannelTestIn, request: Request) -> dict:
        """Send a test message to the given channel (saved or not). 502 with a general reason when it
        fails; the answer of the other side is never passed on."""
        check_channel(body.channel, lambda name: need(request, name, "read"))
        msg = Message("Proxer test notification", [f"The channel {body.channel.name} works."], "settings",
                      "info", "test")
        try:
            notifier.send(body.channel, msg, actor=getattr(request.state, "actor", None) or "user")
        except NotifyError as e:
            raise HTTPException(502, str(e)) from None
        return {"ok": True}

    @app.post("/api/notifications/telegram/chats")
    def telegram_chats(body: TelegramIn, request: Request) -> dict:
        """The chats the bot with this token (``secret``: its entry in the secret store) heard from in the last 24
        hours: ``{chats: [{id, name, type}]}``, for the chat ID of a channel. 502 with a general reason."""
        try:
            ch = TelegramChannel(type="telegram", name="new", secret=body.secret, chat_id="1")
        except ValueError:
            raise HTTPException(422, "not the name of a secret") from None
        check_channel(ch, lambda name: need(request, name, "read"))
        try:
            return {"chats": notifier.telegram_chats(ch.secret, getattr(request.state, "actor", None) or "user")}
        except NotifyError as e:
            raise HTTPException(502, str(e)) from None
