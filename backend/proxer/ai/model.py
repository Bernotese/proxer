"""Asks the language model. It listens on 127.0.0.1 of Proxer's own container. Where the AI mode was switched on with
Proxer 0.33 it is on a machine of its own, and the question goes there over SSH."""
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, Protocol

import httpx

from ..engine import EngineError
from ..engine.modules import AI_MODULE, builtin_module

if TYPE_CHECKING:
    from ..engine.service import Engine

log = logging.getLogger(__name__)
PORT = int(builtin_module(AI_MODULE).inputs["port"].default)
URL = f"http://127.0.0.1:{PORT}"
ANSWER_WITHIN = 240  # seconds; a cold start and a long question take about 30


class ModelError(Exception):
    """The model did not answer. The text is for the person who asked."""


class Ask(Protocol):
    def __call__(self, messages: list[dict], *, tools: list[dict] | None = None,
                 max_tokens: int = 600) -> dict[str, Any]: ...


def payload(messages: list[dict], tools: list[dict] | None, max_tokens: int) -> str:
    """The request as the model was measured with: no dice, and no thinking aloud."""
    body: dict[str, Any] = {"messages": messages, "temperature": 0, "max_tokens": max_tokens, "cache_prompt": True,
                            "chat_template_kwargs": {"enable_thinking": False}}
    if tools:
        body |= {"tools": tools, "parallel_tool_calls": True}
    return json.dumps(body)  # one line of ASCII: it cannot end the here-document it is sent in


def answer(text: str) -> dict[str, Any]:
    """The message in what curl printed: the body, and the HTTP status in the last line."""
    body, _, status = text.rstrip().rpartition("\n")
    try:
        data = json.loads(body)
        if status == "200":
            return data["choices"][0]["message"]
        why = str((data.get("error") or {}).get("message") or "")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        why = ""
    if "context" in why:
        raise ModelError("This is too long for the model. Start a new chat, or ask about less at once.")
    raise ModelError(f"The model answered with an error (HTTP {status or '?'}).")


class Model:
    def __init__(self, engine: Engine, within: int = ANSWER_WITHIN):
        self.engine, self.within = engine, within

    def _here(self, method: str, path: str, body: str | None, timeout: float) -> str:
        """The body of the answer, and the HTTP status in the last line, as curl prints them on a machine."""
        try:
            with httpx.Client(trust_env=False, timeout=httpx.Timeout(timeout, connect=5)) as c:
                r = c.request(method, URL + path, content=body, headers={"Content-Type": "application/json"})
        except httpx.HTTPError as e:
            slow = isinstance(e, httpx.ReadTimeout)
            raise ModelError("The model took too long to answer." if slow else "The model does not answer.") from e
        return f"{r.text}\n{r.status_code}"

    def _own(self) -> bool:
        return self.engine.store.load_settings().ai.machine is None

    def _run(self, script: str, timeout: float) -> str:
        store = self.engine.store
        name = store.load_settings().ai.machine
        vm = store.try_vm(name) if name else None
        if vm is None:
            raise ModelError("The machine of the model does not exist any more.")
        try:
            conn, left_alone, down = self.engine.reach(vm)
        except EngineError as e:
            raise ModelError(f"{name}: {e}") from e
        if conn is None:
            raise ModelError(f"{name}: {left_alone or down}")
        r = conn.run(script, timeout=timeout)
        if not r.ok:
            last = (r.err.strip().splitlines() or [""])[-1][:200]
            raise ModelError(f"The model on {name} does not answer{': ' + last if last else ''}.")
        return r.out

    def __call__(self, messages: list[dict], *, tools: list[dict] | None = None,
                 max_tokens: int = 600) -> dict[str, Any]:
        if self._own():
            return answer(self._here("POST", "/v1/chat/completions", payload(messages, tools, max_tokens), self.within))
        return answer(self._run(
            f"curl -sS --max-time {self.within} -H 'Content-Type: application/json' --data-binary @- "
            f"-w '\\n%{{http_code}}' {URL}/v1/chat/completions <<'PROXER_QUESTION'\n"
            f"{payload(messages, tools, max_tokens)}\nPROXER_QUESTION\n", self.within + 20))

    def check(self) -> None:
        """Raises ModelError when it does not answer. Asking wakes nothing up."""
        if self._own():
            if not self._here("GET", "/health", None, 10).endswith("\n200"):
                raise ModelError("The model does not answer.")
            return
        self._run(f"curl -fsS --max-time 10 -o /dev/null {URL}/health", 30)
