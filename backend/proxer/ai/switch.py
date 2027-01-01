"""The switch of the AI mode: on makes a container (or starts the one that is there), puts the model on it and waits
until it answers; off ends the chat and stops the container. The container is a machine like any other: it is in the
workspace, on the page Machines, in the backups, and it is deleted there."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from ..models import DEFAULT_CONTAINER_TEMPLATE, AiMode
from .model import Model, ModelError
from .view import Api

if TYPE_CHECKING:
    from ..jobs import JobRunner
    from ..store import Store

log = logging.getLogger(__name__)
FILE = "ai.json"
NAME = "proxer-ai"
CORES, MEMORY_MB, DISK_GB = 4, 3072, 10  # the model takes 2.5 GB of memory while it is loaded, and 1.3 GB of the disk
CHECKED_FOR = 15.0  # seconds an answer of the model about itself counts


class Switch:
    def __init__(self, store: Store, runner: JobRunner, model: Model, commit: Callable[..., Any]):
        self.store, self.runner, self.model, self.commit = store, runner, model, commit
        self._seen: tuple[float, str] | None = None  # when it was asked last, and what was wrong
        self._lock = threading.Lock()

    def _save(self, request: Any, ai: AiMode) -> None:
        with self.store.lock, self.commit(request, f"proxer: AI mode {'on' if ai.enabled else 'off'}"):
            s = self.store.load_settings()
            s.ai = ai
            self.store.save_settings(s, commit=False)
        self._seen = None

    async def on(self, request: Any, api: Api, place: dict[str, Any]) -> None:
        """``place``: node, storage, subnet and name of a new container; not used when there is one."""
        ai = self.store.load_settings().ai
        name = ai.machine if ai.machine and self.store.try_vm(ai.machine) else None
        if name:
            vm = (await api.get(f"/api/vms/{quote(name)}"))["vm"]
            if not vm["started"]:
                await api.send("PUT", f"/api/vms/{quote(name)}", {**vm, "started": True})
        else:
            name = place.get("name") or self._free()
            cores = [int(n.get("maxcpu") or CORES) for n in (await api.maybe("/api/nodes")).get("nodes") or []
                     if not place.get("node") or n.get("node") == place["node"]]
            await api.send(
                "POST",
                "/api/vms",
                {
                    "name": name,
                    "type": "container",
                    "image": DEFAULT_CONTAINER_TEMPLATE,
                    "description": "The language model of Proxer's AI mode",
                    "cores": min([CORES, *cores]),
                    "memory_mb": MEMORY_MB,
                    "disk": {"size_gb": DISK_GB, "storage": place.get("storage") or None},
                    "node": place.get("node") or None,
                    "networks": [
                        {"mode": "static", "subnet": place["subnet"]} if place.get("subnet") else {"mode": "dhcp"}
                    ],
                },
            )
        await asyncio.to_thread(self._save, request, AiMode(enabled=True, machine=name))
        await self._start(api, "deploy", name)

    async def off(self, request: Any, api: Api) -> None:
        name = self.store.load_settings().ai.machine
        await asyncio.to_thread(self._save, request, AiMode(enabled=False, machine=name))
        if name and self.store.try_vm(name):
            vm = (await api.get(f"/api/vms/{quote(name)}"))["vm"]
            if vm["started"]:
                await api.send("PUT", f"/api/vms/{quote(name)}", {**vm, "started": False})
            await self._start(api, "apply", name)

    async def _start(self, api: Api, action: str, name: str) -> None:
        job = await api.send("POST", "/api/jobs", {"action": action, "target": name, "queue": True})
        self.store._save_json(FILE, {"run": job["id"]})

    def _free(self) -> str:
        name, i = NAME, 2
        while self.store.name_taken(name):
            name, i = f"{NAME}-{i}", i + 1
        return name

    def forget(self, name: str) -> bool:
        """The machine is deleted: nothing is left to ask. True when the settings were changed (not committed)."""
        s = self.store.load_settings()
        if s.ai.machine != name:
            return False
        s.ai = AiMode()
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

    def status(self) -> dict[str, Any]:
        """``state``: off, stopping, starting, ready or failed, with ``error``; ``run``: the run that does it."""
        ai = self.store.load_settings().ai
        job = self.runner.jobs.get(str(self.store._json(FILE, {}).get("run") or ""))  # type: ignore[union-attr]
        going = job is not None and job.status in ("queued", "running")
        out = {
            "enabled": ai.enabled,
            "machine": ai.machine,
            "state": "off",
            "error": "",
            "run": job.id if job else None,
        }
        if not ai.enabled:
            return {**out, "state": "stopping" if going and ai.machine else "off"}
        if going:
            return {**out, "state": "starting"}
        if not (wrong := self._wrong()):
            return {**out, "state": "ready"}
        if job is not None and job.status != "succeeded":
            wrong = "Setting up the model did not work. The run says why."
        return {**out, "state": "failed", "error": wrong}
