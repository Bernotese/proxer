"""The routes of the AI mode (/api/ai): its switch, and the chat.

The chat is for people who are logged in, not for API tokens: an agent has the MCP server. What the chat reads and what
a confirmed card does are requests to this API with the session of that person (mcp.asgi_call), so their role and their
machine groups decide, as everywhere else.
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .. import auditlog
from ..jobs import JobRunner
from ..mcp import asgi_call
from ..models import NAME_RE
from .cards import Card, CardError, Cards, take
from .chat import QUESTION, Chats, Talk
from .switch import Switch
from .view import Api, ApiError, Reader, View, look


class OnIn(BaseModel):
    """Where a new container goes. All of it has a default, and none of it counts when there is a container already."""
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(None, max_length=63, pattern=NAME_RE.pattern.replace(r"\Z", "$"))
    node: str | None = Field(None, max_length=63)
    storage: str | None = Field(None, max_length=100)
    subnet: str | None = Field(None, max_length=63, description="Takes the next free address of it. Left out: DHCP.")


class SayIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=QUESTION)


class CardIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    values: dict[str, Any] = Field(default_factory=dict, description="Fields of the card the person changed.")
    name: str = Field("", max_length=63, description="The name of the machine, typed again. For a deletion.")


def register(app: FastAPI, *, switch: Switch, chats: Chats, runner: JobRunner) -> None:
    # Everything that reads or changes a conversation is async: it runs on one thread, so nothing changes in between
    def who(request: Request) -> str:
        if getattr(request.state, "token", None):
            raise HTTPException(403, "the chat is for people in the web UI; an agent uses the MCP server")
        return request.state.user

    def api(request: Request, via: str = "chat") -> Api:
        """This API with the session of the request. ``via``: how the audit log names its requests."""
        if (o := auditlog.origin.get()) is not None:
            o.via = via
        headers = {"cookie": c} if (c := request.headers.get("cookie")) else {}

        async def call(method: str, path: str, query: dict | None, body: Any) -> tuple[int, Any]:
            return await asgi_call(app, headers, method, path, query, body)
        return Api(call)

    def enabled() -> None:
        if not switch.store.load_settings().ai.enabled:
            raise HTTPException(409, "the AI mode is off; an admin switches it on in the settings")

    def shown(talk: Talk) -> dict[str, Any]:
        for card in talk.cards.values():
            if card.state == "running" and (job := runner.jobs.get(card.run or "")) is not None:
                if job.status == "succeeded":
                    card.state = "done"
                elif job.status in ("failed", "cancelled"):
                    card.state = "failed"
                    card.error = "The run was cancelled." if job.status == "cancelled" else "The run failed."
        return talk.public()

    @app.get("/api/ai")
    def get_ai(check: bool = True) -> dict[str, Any]:
        """The AI mode: ``enabled``, ``machine`` (the container with the model), ``state`` (off, starting, ready,
        failed, stopping), ``error`` and ``run`` (the run that sets it up or stops it). ``check=false`` does not ask the
        model whether it answers: ``state`` is then only off or on."""
        if not check:
            ai = switch.store.load_settings().ai
            return {"enabled": ai.enabled, "machine": ai.machine, "state": "on" if ai.enabled else "off", "error": "",
                    "run": None}
        return switch.status()

    @app.post("/api/ai/on")
    async def ai_on(request: Request, body: OnIn | None = None) -> dict[str, Any]:
        """Switch the AI mode on: makes a container for the model (4 cores, 3 GB of memory, 10 GB of disk), or starts
        the one that is there, and installs the model with a run ``deploy``. The chat is there when ``state`` is
        ready."""
        who(request)
        try:
            await switch.on(request, api(request, "ui"), (body or OnIn()).model_dump(exclude_none=True))
        except ApiError as e:
            raise HTTPException(e.status, str(e)) from None
        return await asyncio.to_thread(switch.status)

    @app.post("/api/ai/off")
    async def ai_off(request: Request) -> dict[str, Any]:
        """Switch the AI mode off: the conversations are gone and the container is stopped. It is not deleted."""
        who(request)
        try:
            await switch.off(request, api(request, "ui"))
        except ApiError as e:
            raise HTTPException(e.status, str(e)) from None
        chats.clear()
        return await asyncio.to_thread(switch.status)

    @app.get("/api/ai/chat")
    async def get_chat(request: Request) -> dict[str, Any]:
        """The own conversation: ``entries`` ({role: user, assistant or error, text, tables, docs, cards}) and ``busy``,
        what it is doing right now, null when it waits for a question."""
        enabled()
        return shown(chats.of(who(request)))

    @app.post("/api/ai/chat")
    async def say(body: SayIn, request: Request) -> dict[str, Any]:
        """Ask something. Returns at once with ``busy``; the answer is in GET /api/ai/chat some seconds later. It
        changes nothing: what the model wants to change comes as a card that waits for a confirmation."""
        me = who(request)
        enabled()
        if chats.of(me).busy:
            raise HTTPException(409, "the last question is not answered yet")
        if not body.text.strip():
            raise HTTPException(422, "text: a question")
        mine = api(request)

        async def prepare() -> tuple[View, Reader, Cards]:
            view, offers = await look(mine)
            reader = Reader(mine, view, offers)
            return view, reader, Cards(mine, view, reader)
        return shown(chats.say(me, body.text.strip(), prepare))

    @app.post("/api/ai/chat/new")
    async def new_chat(request: Request) -> dict[str, Any]:
        """Start over, 409 while a question is being answered. The cards of the old conversation are gone with it; runs
        they started go on."""
        me = who(request)
        if chats.of(me).busy:
            raise HTTPException(409, "the last question is not answered yet")
        return shown(chats.new(me))

    def card_of(request: Request, card_id: str) -> tuple[Talk, Card]:
        enabled()
        talk = chats.of(who(request))
        card = talk.cards.get(card_id)
        if card is None:
            raise HTTPException(404, "this card does not exist any more")
        shown(talk)
        if card.state != "open":
            raise HTTPException(409, "this card is settled already")
        return talk, card

    def doer(request: Request) -> Cards:
        mine, view = api(request), View([], [])
        return Cards(mine, view, Reader(mine, view, []))

    def changed(card: Card, body: CardIn) -> None:
        try:
            take(card, body.values)
        except CardError as e:
            raise HTTPException(422, str(e)) from None

    @app.post("/api/ai/chat/cards/{card_id}/confirm")
    async def confirm_card(card_id: str, body: CardIn, request: Request) -> dict[str, Any]:
        """Do what the card shows, with the ``values`` changed on it. Saves what has to be saved and starts the run."""
        talk, card = card_of(request, card_id)
        if card.only_form or card.state != "open":
            raise HTTPException(409, "this card goes on in the form")
        if (first := talk.before(card)) is not None:
            raise HTTPException(409, f"first “{first.title}”: confirm or drop it, and wait for its run")
        if card.danger and body.name != card.machine:
            raise HTTPException(422, "type the name of the machine to confirm")
        changed(card, body)
        card.state, card.error = "working", ""
        try:
            await doer(request).confirm(card)
        except (ApiError, CardError) as e:
            # nothing is saved yet: it can be changed and confirmed again
            card.state, card.error = "failed" if card.plan.get("saved") else "open", str(e)
        except BaseException as e:
            # before anything was saved it can be confirmed again; a request that was cut off may have got through
            again = isinstance(e, Exception) and not card.plan.get("saved")
            card.state, card.error = "open" if again else "failed", "This did not work. The log has the details."
            raise
        return shown(talk)

    @app.post("/api/ai/chat/cards/{card_id}/form")
    async def card_form(card_id: str, body: CardIn, request: Request) -> dict[str, Any]:
        """Go on in the form of the machine or the app: installs what the card needs from the hub and saves a draft.
        Returns ``href``, its address in the web UI."""
        _, card = card_of(request, card_id)
        if not card.form:
            raise HTTPException(409, "this card has no form")
        changed(card, body)
        try:
            return {"href": await doer(request).open_form(card)}
        except (ApiError, CardError) as e:
            raise HTTPException(getattr(e, "status", 422), str(e)) from None

    @app.post("/api/ai/chat/cards/{card_id}/dismiss")
    async def dismiss_card(card_id: str, request: Request) -> dict[str, Any]:
        """Drop a card. Nothing happens."""
        talk, card = card_of(request, card_id)
        card.state = "dismissed"
        return shown(talk)
