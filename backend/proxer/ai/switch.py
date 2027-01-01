"""The switch of the AI mode: on has the model loaded and started in Proxer's own container (here.py); off ends the chat
and deletes the model. Proxer 0.33 made a container for it, a machine like any other: where the AI mode was on then, it
stays there until it is switched on anew. That container is then stopped, and deleted only by a person."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from ..models import AiMode
from .here import Here
from .model import Model, ModelError
from .view import Api

if TYPE_CHECKING:
    from ..jobs import JobRunner
    from ..store import Store

log = logging.getLogger(__name__)
FILE = "ai.json"
CHECKED_FOR = 15.0  # seconds an answer of the model about itself counts


class CannotRun(Exception):
    """The text is for the person who switched it on."""


class Switch:
    def __init__(self, store: Store, runner: JobRunner, model: Model, commit: Callable[..., Any], here: Here):
        self.store, self.runner, self.model, self.commit, self.here = store, runner, model, commit, here
        self._seen: tuple[float, str] | None = None  # when it was asked last, and what was wrong
        self._lock = threading.Lock()

    def _save(self, request: Any, ai: AiMode, message: str = "") -> None:
        with self.store.lock, self.commit(request, message or f"proxer: AI mode {'on' if ai.enabled else 'off'}"):
            s = self.store.load_settings()
            s.ai = ai
            self.store.save_settings(s, commit=False)
        self._seen = None

    async def on(self, request: Any, api: Api) -> None:
        """Puts the model into Proxer's own container, or tries again. The container 0.33 made for it is stopped."""
        ai = self.store.load_settings().ai
        if why := await asyncio.to_thread(self.here.blocked):
            raise CannotRun(" ".join(t for t in (why["text"], why["command"]) if t))
        old = next((n for n in (ai.machine, ai.old_machine) if n and self.store.try_vm(n)), None)
        stop = old is not None and await self._stopped(api, old)
        try:
            await asyncio.to_thread(self.here.on, ai.keep_loaded)
        except OSError as e:
            raise CannotRun(f"The model could not be started ({type(e).__name__}).") from e
        await asyncio.to_thread(self._save, request, AiMode(enabled=True, keep_loaded=ai.keep_loaded, old_machine=old))
        if stop:
            await self._roll_out(api, old)

    async def off(self, request: Any, api: Api) -> None:
        ai = self.store.load_settings().ai
        await asyncio.to_thread(self._save, request, ai.model_copy(update={"enabled": False}))
        await asyncio.to_thread(self.here.off)
        if ai.machine and self.store.try_vm(ai.machine) and await self._stopped(api, ai.machine):
            await self._roll_out(api, ai.machine)

    async def keep(self, request: Any, loaded: bool) -> None:
        """Whether the model stays in memory when nobody asks. It is started anew for that, which takes seconds."""
        ai = self.store.load_settings().ai
        if not ai.enabled or ai.machine:
            raise CannotRun("The model does not run in Proxer's own container.")
        if ai.keep_loaded == loaded:
            return
        await asyncio.to_thread(self._save, request, ai.model_copy(update={"keep_loaded": loaded}),
                                f"proxer: the model {'stays' if loaded else 'does not stay'} in memory")
        try:
            await asyncio.to_thread(self.here.on, loaded)
        except OSError as e:
            raise CannotRun(f"The model could not be started ({type(e).__name__}).") from e

    async def _stopped(self, api: Api, name: str) -> bool:
        """Saves that the machine is off. False when it was already."""
        vm = (await api.get(f"/api/vms/{quote(name)}"))["vm"]
        if not vm["started"]:
            return False
        await api.send("PUT", f"/api/vms/{quote(name)}", {**vm, "started": False})
        return True

    async def _roll_out(self, api: Api, name: str | None) -> None:
        job = await api.send("POST", "/api/jobs", {"action": "apply", "target": name, "queue": True})
        self.store._save_json(FILE, {"run": job["id"]})

    def forget(self, name: str) -> bool:
        """The machine is deleted: nothing is left to ask. True when the settings were changed (not committed)."""
        s = self.store.load_settings()
        if s.ai.machine == name:
            s.ai = AiMode()
        elif s.ai.old_machine == name:
            s.ai.old_machine = None
        else:
            return False
        self.store.save_settings(s, commit=False)
        return True

    def _wrong(self) -> str:
        """Why the model does not answer, or "". Asked at most every few seconds, by one request at a time."""
        with self._lock:
            if self._seen is None or time.monotonic() - self._seen[0] > CHECKED_FOR:
                try:
                    self.model.check()
                    self._seen = (time.monotonic(), "")
                except ModelError as e:
                    self._seen = (time.monotonic(), str(e))
            return self._seen[1]

    def status(self, check: bool = True) -> dict[str, Any]:
        """``state``: off, stopping, starting, ready or failed, with ``error`` and, while it starts, ``step``.
        ``slow``: how it would answer faster, once it is ready."""
        ai = self.store.load_settings().ai
        out = {"enabled": ai.enabled, "machine": ai.machine, "old_machine": ai.old_machine, "error": "", "step": "",
               "state": "on" if ai.enabled else "off", "run": None, "blocked": None,
               "keep_loaded": ai.keep_loaded, "slow": None}
        if not check:
            return out
        job = self.runner.jobs.get(str(self.store._json(FILE, {}).get("run") or ""))  # type: ignore[union-attr]
        if job is not None and job.status in ("queued", "running"):
            out["run"] = job.id
        if not ai.enabled:
            going = bool(out["run"] and ai.machine)
            return {**out, "state": "stopping" if going else "off", "blocked": None if going else self.here.blocked()}
        if not ai.machine:
            state, text = self.here.status()
            if state == "starting":
                return {**out, "state": state, "step": text}
            if state == "failed":
                return {**out, "state": state, "error": text, "blocked": self.here.blocked()}
        if wrong := self._wrong():
            return {**out, "state": "failed", "error": wrong}
        return {**out, "state": "ready", "slow": None if ai.machine else self.here.slow()}
