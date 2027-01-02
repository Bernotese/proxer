"""The chat: one question is up to five rounds with the model. It reads through the tools, and what it wants to change
it proposes; the proposals become cards only when every one of them passes guard.py and cards.py. A simple question is
answered from what was read, without another round (direct.py).

A conversation belongs to one account and lives in memory: it is gone after a restart, after a day without a question,
or when somebody starts a new one. Nothing of it is logged.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
import traceback
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from . import direct, guard
from .cards import Card, Refused
from .contract import SYSTEM, TOOLS
from .contract import system as system_prompt
from .model import Ask, ModelError
from .view import View

log = logging.getLogger(__name__)
ROUNDS = 5
QUESTION = 2000  # characters
RESULT = 3500  # characters of one tool's answer
HISTORY = 6000  # characters of older questions and answers the model still gets
TURNS = 1  # and how many of them: it was trained on one question and a follow-up, and more only confuse it
INVENTORY = 7500  # characters of machines
KEEP = 24 * 3600.0
MAX_ENTRIES = 200
# What Proxer says instead of the model, in English and German: the languages it was trained in
NO_ANSWER = ("I could not work this out. Please say it in other words, or ask for one thing at a time.",
             "Das habe ich nicht verstanden. Sag es bitte anders, oder frag nach einer Sache auf einmal.")
TYPES: dict[str, Any] = {"string": str, "integer": (int, float), "boolean": bool, "array": list, "object": dict}
ASKS = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in TOOLS}
NOT_IN_THE_MANUAL = ("The user guide has nothing about this.", "Dazu steht nichts im Handbuch.")
# No word that is an English one as well, such as "was" and "die"
IS_GERMAN = re.compile(r"\b(ich|ist|sind|der|das|dem|und|nicht|ein|eine|einen|wie|welche|wo|mir|mein|bitte|vom|"
                       r"zum|auf|für|mit|gib|gibt|steht|kein|keine|mach|starte|stoppe|erstelle|zeig|alle|"
                       r"alles|hat|wann|wurde|wieviel|zuletzt|verbraucht|braucht|fehler|probleme|kerne|strom)\b|"
                       r"[äöüß]", re.I)
HOW = re.compile(r"\b(wie|wo|how|where|kann ich|can i)\b", re.I)
STEPS = {
    "get_machine": "Looks at the machine",
    "list_backups": "Looks at the backups",
    "get_updates": "Looks at the updates",
    "get_problems": "Looks for problems",
    "list_proxy_hosts": "Looks at the proxy hosts",
    "get_energy": "Looks at the energy use",
    "get_jobs": "Looks at the runs",
    "search_hub": "Searches the hub",
    "search_docs": "Searches the manual",
    "list_energy_measures": "Looks at the energy use",
}


class Reads(Protocol):
    async def call(self, name: str, args: dict[str, Any]) -> Any: ...


@dataclass
class Reply:
    text: str = ""
    cards: list[Card] = field(default_factory=list)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


def inventory(view: View, text: str) -> str:
    """The system prompt. With very many machines: those the question is about first, then as many as there is room."""
    rows = view.machines
    if len(system_prompt(rows, view.devices)) - len(SYSTEM) > INVENTORY:
        t, size, kept = text.lower(), 0, []
        about = [m for m in rows if guard.has(t, m["name"]) or any(a.lower() in t for a in m["apps"])]
        for m in [*about, *(m for m in rows if m not in about)]:
            size += len(system_prompt([m], [])) - len(SYSTEM)
            if size > INVENTORY:
                break
            kept.append(m["name"])
        rows = [m for m in rows if m["name"] in kept]
    return system_prompt(rows, view.devices)


def recent(turns: list[list[dict]], limit: int = HISTORY) -> list[dict]:
    """The last turns as far as they fit, whole ones only."""
    out: list[dict] = []
    for turn in reversed(turns[-TURNS:]):
        limit -= len(json.dumps(turn, ensure_ascii=False))
        if limit < 0:
            break
        out = [*turn, *out]
    return out


def _arguments(call: dict) -> dict[str, Any] | None:
    try:
        found = json.loads(call["function"].get("arguments") or "{}")
    except (ValueError, TypeError):
        return None
    return found if isinstance(found, dict) else None


def fitted(name: str, args: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """The arguments in the types the tool asks for, and what is wrong with them: nothing behind this has to expect a
    list where a name belongs."""
    out = dict(args)
    for key, asks in ASKS.get(name, {}).items():
        value, kind = args.get(key), asks["type"]
        if value is None:
            continue
        if kind == "integer" and isinstance(value, str) and re.fullmatch(r"\s*\d{1,9}\s*", value):
            value = int(value)
        elif kind == "array" and isinstance(value, str):
            value = [v.strip() for v in value.split(",") if v.strip()]
        if not isinstance(value, TYPES[kind]) or kind == "integer" and (
                isinstance(value, bool) or not math.isfinite(value)):
            return args, f"{key} has to be of type {kind}"
        out[key] = value
    return out, None


def said_in(question: str, both: tuple[str, str]) -> str:
    """A fixed text in the language of the question."""
    return both[bool(IS_GERMAN.search(question))]


def _told(answer: Any) -> str:
    text = json.dumps(answer, ensure_ascii=False)
    return text if len(text) <= RESULT else text[:RESULT] + " ... (cut)"


async def respond(
    ask: Ask,
    view: View,
    reads: Reads,
    make: Callable[[str, dict], Awaitable[Card]],
    turns: list[list[dict]],
    text: str,
    step: Callable[[str], None] = lambda _: None,
    waiting: Callable[[str, dict], bool] = lambda *_: False,
    turn_at_model: AbstractAsyncContextManager[Any] | None = None,
) -> tuple[Reply, list[dict]]:
    """Answer one question. Returns the reply, and the turn as the model gets it with the next question. ``waiting``:
    whether a card for exactly this proposal is already there, not confirmed. ``turn_at_model``: held while the model
    is asked."""
    before = [{"role": "system", "content": inventory(view, text)}, *recent(turns)]
    turn: list[dict] = [{"role": "user", "content": text}]
    reply = Reply()
    tried: list[Any] = []
    read: list[tuple[str, dict[str, Any], Any]] = []  # what was read so far
    for _ in range(ROUNDS):
        async with turn_at_model or nullcontext():
            message = await asyncio.to_thread(ask, [*before, *turn], tools=TOOLS)
        wanted = message.get("tool_calls") or []
        if not wanted:
            reply.text = (message.get("content") or "").strip()
            turn.append({"role": "assistant", "content": guard.completed(view, text, reply.calls, reply.text)})
            return reply, turn
        turn.append({"role": "assistant", "content": "", "tool_calls": wanted})
        said = " ".join(m["content"] for m in [*before[1:], *turn] if m["role"] in ("user", "assistant"))
        parsed: list[tuple[dict, str, dict, str | None, Card | None]] = []
        for call in wanted:
            name, args, card, why = str(call["function"]["name"]), _arguments(call), None, None
            if args is None:
                args, why = {}, "the arguments are not valid JSON"
            else:
                args, why = fitted(name, args)
                if why is None:
                    args = guard.repair(said, name, args)
                    why = guard.guard(view, said, name, args)
                if why is None and waiting(name, args):
                    why = "this card is shown already; do what the last message of the user asks"
                if why is None and guard.is_card(name):
                    try:
                        card = await make(name, args)
                    except Refused as e:
                        why = str(e)
            parsed.append((call, name, args, why, card))
        found: list[str] | None = None
        shown: list[Any] = []
        refused = any(why for *_, why, _ in parsed)
        again = refused and (now := [(name, args) for _, name, args, *_ in parsed]) in tried
        tried += [now] if refused and not again else []
        for call, name, args, why, card in parsed:
            reply.calls.append((name, args))
            if guard.is_card(name):
                if refused:
                    answer: Any = {"error": why or guard.AGAIN}
                else:
                    answer = {"status": "card shown"}
                    if (name, args) not in shown:  # the same proposal two times in one answer is one card
                        shown.append((name, args))
                        reply.cards.append(card)  # type: ignore[arg-type]
            elif why:
                answer = {"error": why}
            else:
                step(STEPS.get(name, "Thinks"))
                if name == "search_docs":  # the model asks with one word, the person said more
                    args = {"query": f"{text} {args.get('query') or ''}"}
                answer = await reads.call(name, args)
                read.append((name, args, answer))
                if name == "search_docs":
                    found = [str(s.get("title")) for s in answer] if isinstance(answer, list) else []
            turn.append({"role": "tool", "tool_call_id": call.get("id") or "x", "content": _told(answer)})
        if reply.cards:
            return reply, turn
        if found is not None:
            # the sections are shown as they are; the model would retell them, and get them wrong
            reply.text = "" if found else said_in(text, NOT_IN_THE_MANUAL)
            turn.append({"role": "assistant", "content": ", ".join(found) or reply.text})
            return reply, turn
        if len(read) == len(reply.calls) and (
                short := direct.sentence(view, text, bool(IS_GERMAN.search(text)), read)):
            reply.text = short
            turn.append({"role": "assistant", "content": guard.completed(view, text, reply.calls, short)})
            return reply, turn
        if again:
            break  # the same proposal with the same mistake: it would go on like that
        step("Thinks")
    if HOW.search(text):
        await reads.call("search_docs", {"query": text})
    reply.text = said_in(text, NO_ANSWER)
    turn.append({"role": "assistant", "content": reply.text})
    return reply, turn


@dataclass
class Talk:
    """One conversation, as the page shows it (``entries``) and as the model gets it (``turns``)."""
    entries: list[dict[str, Any]] = field(default_factory=list)
    turns: list[list[dict]] = field(default_factory=list)
    cards: dict[str, Card] = field(default_factory=dict)
    busy: str = ""  # what it is doing, while it answers
    since: float = 0.0
    used: float = field(default_factory=time.time)

    def add(self, role: str, text: str = "", **more: Any) -> dict[str, Any]:
        entry = {"role": role, "text": text, "at": time.time(), **more}
        self.entries = [*self.entries, entry][-MAX_ENTRIES:]
        return entry

    def waiting(self, name: str, args: dict[str, Any]) -> bool:
        return any(c.state == "open" and c.plan.get("asked") == (name, args) for c in self.cards.values())

    def before(self, card: Card) -> Card | None:
        """The card that has to be settled first: an earlier one of the same answer for the same machine."""
        for e in self.entries:
            ids = e.get("cards") or []
            if card.id in ids:
                earlier = [self.cards[i] for i in ids[:ids.index(card.id)]]
                return next((c for c in earlier if c.state in ("open", "working", "running")
                             and (c.machine == card.machine or not c.machine or not card.machine)), None)
        return None

    def public(self) -> dict[str, Any]:
        return {
            "busy": self.busy or None,
            "since": self.since if self.busy else None,
            "entries": [
                {
                    **e,
                    "cards": [
                        {**self.cards[i].public(), "after": (b.title if (b := self.before(self.cards[i])) else None)}
                        for i in e.get("cards") or []
                    ],
                }
                for e in self.entries
            ],
        }


class Chats:
    """The conversations by account. The model answers one question at a time."""

    def __init__(self, ask: Ask, clock: Callable[[], float] = time.time):
        self.ask, self.clock = ask, clock
        self._talks: dict[str, Talk] = {}
        self._tasks: set[asyncio.Task] = set()
        # at the model: who waits for it holds no thread, and no time to answer runs out meanwhile
        self.turn = asyncio.Lock()

    def of(self, who: str) -> Talk:
        now = self.clock()
        self._talks = {k: t for k, t in self._talks.items() if t.busy or now - t.used < KEEP}
        return self._talks.setdefault(who, Talk())

    def new(self, who: str) -> Talk:
        """A new conversation. Not while an answer is on its way: each would go on beside the next one."""
        self._talks[who] = Talk()
        return self._talks[who]

    def clear(self) -> None:
        self._talks.clear()

    def say(self, who: str, text: str, prepare: Callable[[], Awaitable[tuple[View, Any, Any]]],
            alone: bool = False) -> Talk:
        """Take a question and answer it in the background. ``prepare`` reads the homelab: (view, reader, cards).
        ``alone``: it was asked where nothing of the conversation is in sight, so the model does not get it either."""
        talk = self.of(who)
        talk.used = self.clock()
        talk.add("user", text)
        talk.busy, talk.since = "Thinks", self.clock()
        task = asyncio.get_running_loop().create_task(self._answer(talk, text, prepare, alone))
        self._tasks.add(task)  # the loop itself keeps only a weak reference
        task.add_done_callback(self._tasks.discard)
        return talk

    def warm(self, who: str, prepare: Callable[[], Awaitable[tuple[View, Any, Any]]]) -> None:
        """Somebody opened the chat: have the model loaded, and have it read what is in front of every question, which
        takes longer than an answer. Nothing to do while it is asked something, or does this already."""
        if self.turn.locked() or self.of(who).busy:
            return
        task = asyncio.get_running_loop().create_task(self._warm(self.of(who), prepare))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _warm(self, talk: Talk, prepare: Callable[[], Awaitable[tuple[View, Any, Any]]]) -> None:
        try:
            async with self.turn:  # a question that comes meanwhile waits, and finds the work done
                view = (await prepare())[0]
                await asyncio.to_thread(self.ask, [
                    {"role": "system", "content": inventory(view, "")}, *recent(talk.turns),
                    {"role": "user", "content": "."}], tools=TOOLS, max_tokens=1)
        except Exception as e:  # noqa: BLE001 - nobody waits for it; the next question says what is wrong
            log.debug("the model was not loaded ahead: %s", type(e).__name__)

    async def _answer(self, talk: Talk, text: str, prepare: Callable[[], Awaitable[tuple[View, Any, Any]]],
                      alone: bool = False) -> None:
        def step(what: str) -> None:
            talk.busy = what

        try:
            view, reader, cards = await prepare()
            reply, turn = await respond(self.ask, view, reader, cards.make, [] if alone else talk.turns, text, step,
                                        (lambda *_: False) if alone else talk.waiting, self.turn)
            if not (reply.text or reply.cards or reader.shown or reader.docs):
                reply.text = said_in(text, NO_ANSWER)  # it said nothing at all
            talk.turns = [*talk.turns, turn][-TURNS:]
            if alone:  # an open card for the same is out of sight: the new one takes its place
                for old in talk.cards.values():
                    if old.state == "open" and any(old.plan.get("asked") == c.plan.get("asked") for c in reply.cards):
                        old.state = "dismissed"
            talk.cards |= {c.id: c for c in reply.cards}
            talk.add("assistant", reply.text, cards=[c.id for c in reply.cards],
                     tables=[] if reply.cards else list(reader.shown.values()),
                     docs=[] if reply.cards else reader.docs)
        except ModelError as e:
            talk.add("error", str(e))
        except Exception as e:  # noqa: BLE001 - the page would wait for ever
            at = traceback.extract_tb(e.__traceback__)[-1]  # not the message: it could hold what somebody wrote
            log.error("the chat could not answer: %s in %s:%s", type(e).__name__, Path(at.filename).name, at.lineno)
            talk.add("error", f"This did not work ({type(e).__name__}). The log has the details.")
        finally:
            talk.busy, talk.used = "", self.clock()
