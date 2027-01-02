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
from .cards import Card, CardError, Cards, take
from .chat import QUESTION, Chats, Talk
from .switch import CannotRun, Switch
from .view import Api, ApiError, Reader, View, look


class SayIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=QUESTION)
    alone: bool = Field(False, description="The model gets this question without the one before it.")


class KeepIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keep: bool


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

    async def prepare(mine: Api, question: str = "") -> tuple[View, Reader, Cards]:
        view, offers = await look(mine)
        reader = Reader(mine, view, offers)
        return view, reader, Cards(mine, view, reader, question)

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
        """The AI mode: ``enabled``, ``state`` (off, starting, ready, failed, stopping), ``step`` (what it does while it
        starts), ``error``, and ``blocked``: why it cannot be switched on, ``text`` and ``command``, or null. The model
        is in Proxer's own container; ``machine``: it is still on this one, which 0.33 made; ``old_machine``: that one
        is not needed any more; ``run``: the run that stops it; ``keep_loaded``: the model stays in memory; ``slow``:
        more cores would make it faster, ``text`` and ``command``, or null. ``check=false`` does not ask whether the
        model answers: ``state`` is then only off or on."""
        return switch.status(check)

    @app.post("/api/ai/on")
    async def ai_on(request: Request) -> dict[str, Any]:
        """Switch the AI mode on: loads the model (1.3 GB) into Proxer's own container and starts it there, or tries
        that again. 409 when it has not enough memory or disk. The chat is there when ``state`` is ready."""
        who(request)
        try:
            await switch.on(request, api(request, "ui"))
        except CannotRun as e:
            raise HTTPException(409, str(e)) from None
        except ApiError as e:
            raise HTTPException(e.status, str(e)) from None
        return await asyncio.to_thread(switch.status)

    @app.post("/api/ai/off")
    async def ai_off(request: Request) -> dict[str, Any]:
        """Switch the AI mode off: the conversations are gone, and the model is stopped and deleted. A container
        that 0.33 made for it is stopped, not deleted."""
        who(request)
        try:
            await switch.off(request, api(request, "ui"))
        except ApiError as e:
            raise HTTPException(e.status, str(e)) from None
        chats.clear()
        return await asyncio.to_thread(switch.status)

    @app.post("/api/ai/keep")
    async def ai_keep(body: KeepIn, request: Request) -> dict[str, Any]:
        """Whether the model stays in memory (1.7 GB) when nobody asks, instead of leaving it after five minutes. It
        starts anew for that. 409 while it is not in Proxer's own container."""
        who(request)
        try:
            async with chats.turn:  # not in the middle of an answer
                await switch.keep(request, body.keep)
        except CannotRun as e:
            raise HTTPException(409, str(e)) from None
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
        changes nothing: what the model wants to change comes as a card that waits for a confirmation. ``alone``: a
        question from the search. It joins the same conversation, but means nothing that was said before."""
        me = who(request)
        enabled()
        if chats.of(me).busy:
            raise HTTPException(409, "the last question is not answered yet")
        if not body.text.strip():
            raise HTTPException(422, "text: a question")
        text = body.text.strip()
        return shown(chats.say(me, text, lambda: prepare(api(request), text), body.alone))

    @app.post("/api/ai/chat/warm")
    async def warm(request: Request) -> dict[str, Any]:
        """Somebody is about to ask: loads the model into memory if it is not there, and has it read the list of the
        machines, in the background. The first answer then comes as fast as the next ones."""
        me = who(request)
        enabled()
        chats.warm(me, lambda: prepare(api(request)))
        return {}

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
