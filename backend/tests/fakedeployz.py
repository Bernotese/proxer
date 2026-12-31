"""The status API of deployz 0.2.0 in memory (httpx.MockTransport), with the answers its documentation shows."""
from __future__ import annotations

from typing import Any

import httpx

TOKEN = "dz_status-token-1"
UID = "23ebd2de1e1346e9963d7a841916b401"


def app(env: str = "prod", **over: Any) -> dict[str, Any]:
    dev = env == "dev"
    return {"id": f"{UID}:{env}", "name": "demo (dev)" if dev else "demo", "description": "A small list",
            "group": env, "url": f"https://demo{'-dev' if dev else ''}.apps.example",
            "manage_url": "https://deployz.apps.example/ui/apps/demo", "icon_url": None, "icon": "todoist",
            "status": "running", "health": {"status": "healthy", "message": "Health check passed.",
                                            "checked_at": "2026-12-31T02:00:26Z"},
            "version": "v1.1.0", "image": "deployz/demo:02ff7cf", "commit": "02ff7cf",
            "update": None if dev else {"available": False, "version": None},
            "last_deployment": {"status": "succeeded", "version": "v1.1.0", "started_at": "2026-12-31T01:59:37Z",
                                "finished_at": "2026-12-31T01:59:43Z"}, "host": None, **over}


class FakeDeployz:
    def __init__(self) -> None:
        self.apps: list[Any] = [app("dev"), app()]
        self.system: dict[str, Any] = {"instance_id": "d57ea69d-0d03-461a-85ba-5b5e2fb714f0", "name": "deployz",
                                       "version": "0.2.0", "api_version": "1",
                                       "health": {"status": "ok", "message": None}, "update": None}
        self.answer: httpx.Response | Exception | None = None  # instead of everything else
        self.requests: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        assert request.method == "GET" and not request.url.query
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.answer is not None:
            return self.answer
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return self.error(401, "unauthorized", "Token missing or wrong")
        match request.url.path:
            case "/api/v1/status/system":
                return httpx.Response(200, json=self.system)
            case "/api/v1/status/apps":
                return httpx.Response(200, json={"apps": self.apps})
        return self.error(404, "not_found", "No such page")

    @staticmethod
    def error(status: int, code: str, message: str) -> httpx.Response:
        return httpx.Response(status, json={"error": {"code": code, "message": message}})
