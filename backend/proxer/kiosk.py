"""The lasting link to the dashboard: an address that shows the services without a login, and nothing else of Proxer.

There is one link at a time. Its key is random and stands behind the ``#`` of the address, which a browser sends to no
server; the page hands it over in a header. Only its SHA-256 is kept (``.proxer/kiosk.json``, 0600), so the link is
shown once, when it is made. A new link ends the one before. ``GET /api/kiosk`` is the one route the key opens: it
answers with the tiles that are shown and only with the fields the page draws (``shared``).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request

from .auth import _write_private
from .statefile import load_json

log = logging.getLogger(__name__)

HEADER = "x-proxer-kiosk"
TILE = ("id", "kind", "name", "url", "description", "icon", "color", "group", "set", "category", "set_icon",
        "capabilities")
STATE = ("state", "text", "since", "checked", "ms")  # not `detail`: an error can say more than the lamp


class Link:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def info(self) -> dict[str, Any]:
        data = load_json(self.path, {})
        return {"active": bool(data.get("sha256")), "created": data.get("created"), "by": data.get("by")}

    def make(self, by: str) -> str:
        key = secrets.token_urlsafe(32)
        with self._lock:
            _write_private(self.path, json.dumps({"sha256": hashlib.sha256(key.encode()).hexdigest(),
                                                  "created": time.time(), "by": by}))
        return key

    def end(self) -> bool:
        with self._lock:
            there = self.path.exists()
            self.path.unlink(missing_ok=True)
        return there

    def opens(self, key: str) -> bool:
        stored = load_json(self.path, {}).get("sha256")
        digest = hashlib.sha256(key.encode()).hexdigest()
        return isinstance(stored, str) and hmac.compare_digest(stored.encode(), digest.encode())


def shared(report: dict[str, Any]) -> dict[str, Any]:
    """What the link shows of the dashboard. Fields are named here, so a new one stays inside until it is listed."""
    tiles = [{k: t[k] for k in TILE if k in t}
             | {"state": t["state"] and {k: t["state"][k] for k in STATE if k in t["state"]}}
             for t in report["tiles"] if not t["hidden"]]
    used = {t["group"] for t in tiles}
    return {"title": report["title"], "checked": report["checked"], "tiles": tiles,
            "groups": [g for g in report["groups"] if g in used]}


def register(app: FastAPI, *, link: Link, report: Callable[[Request], dict[str, Any]], instance: str) -> None:
    @app.get("/api/kiosk")
    def get_kiosk(request: Request) -> dict[str, Any]:
        """The dashboard for whoever has the lasting link; its key comes in the header ``X-Proxer-Kiosk``, a login is
        not needed. ``title``, ``groups`` and the shown ``tiles`` of GET /api/dashboard, without what is hidden and
        without details of a failure. ``instance`` changes when Proxer was started again. 401: no such link."""
        if not link.opens(request.headers.get(HEADER, "")):
            raise HTTPException(401, "this link does not work (any more)")
        return {**shared(report(request)), "instance": instance}

    @app.get("/api/dashboard/link")
    def get_link() -> dict[str, Any]:
        """Whether there is a lasting link to the dashboard (``active``), since when and who made it. Admins only."""
        return link.info()

    @app.post("/api/dashboard/link", status_code=201)
    def make_link(request: Request) -> dict[str, Any]:
        """Make the lasting link; one there was before stops working. ``key`` is in this answer only: the address is
        ``https://<proxer>/#/kiosk/<key>``. Whoever has it sees the dashboard without a login. Admins only."""
        actor = getattr(request.state, "actor", None) or ""
        key = link.make(actor.partition(":")[2])
        log.info("a lasting link to the dashboard was made")
        return {**link.info(), "key": key}

    @app.delete("/api/dashboard/link")
    def end_link() -> dict[str, bool]:
        """Switch the lasting link off. Admins only."""
        if not link.end():
            raise HTTPException(404, "there is no link")
        log.info("the lasting link to the dashboard was switched off")
        return {"ok": True}
