"""A fake Home Assistant: the REST and the WebSocket API of 2026.12 on one port of 127.0.0.1, as far as
proxer/integrations/homeassistant.py uses them. Answers and error shapes were taken from a real 2026.12."""
from __future__ import annotations

import asyncio
import json
import ssl
import threading
from datetime import UTC, datetime
from http import HTTPStatus

from websockets.asyncio.server import serve

HOUR = 3600


class FakeHass:
    TOKEN = "eyJhbGciOiJIUzI1NiJ9.example-long-lived-token"

    def __init__(self, cert_file: str | None = None, zone: str = "Europe/Berlin"):
        self.zone, self.version = zone, "2026.12.4"
        self.components = ["api", "recorder", "sensor"]
        self.states: dict[str, dict] = {}
        self.stats: dict[str, dict] = {}  # sensor -> {meta, rows: {start: value}}
        self.requests: list[str] = []  # paths and commands, in order
        self.status: int | None = None  # answer every request with this
        self.no_socket = self.no_recorder = False
        ctx = None
        if cert_file:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(cert_file)
        ready = threading.Event()

        async def main():
            self.stop = asyncio.Event()
            async with serve(self._session, "127.0.0.1", 0, ssl=ctx, process_request=self._request) as server:
                self.port = server.sockets[0].getsockname()[1]
                self.loop = asyncio.get_running_loop()
                ready.set()
                await self.stop.wait()

        self.thread = threading.Thread(target=asyncio.run, args=(main(),), daemon=True)
        self.thread.start()
        assert ready.wait(10)
        self.url = f"{'https' if cert_file else 'http'}://127.0.0.1:{self.port}"

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.stop.set)
        self.thread.join(10)

    # --- setup --------------------------------------------------------------------------------------
    def sensor(self, name: str, kind: str = "power", state: object = "74.5", unit: str = "W",
               state_class: str | None = None, rows: dict[int, float] | None = None, **meta) -> str:
        """A sensor, and with ``rows`` ({start of the hour: W or kWh}) its statistics."""
        entity = f"sensor.{name}"
        default = "measurement" if kind == "power" else "total_increasing"
        self.states[entity] = {"entity_id": entity, "state": str(state), "attributes": {
            "device_class": kind, "unit_of_measurement": unit, "friendly_name": name.replace("_", " ").capitalize(),
            "state_class": state_class or default}, "last_reported": "2026-12-31T12:00:00.123456+00:00"}
        if rows is not None:
            self.stats[entity] = {"rows": rows, "meta": {
                "statistic_id": entity, "source": "recorder", "statistics_unit_of_measurement": unit,
                "has_mean": kind == "power", "mean_type": int(kind == "power"), "has_sum": kind == "energy",
                "unit_class": kind, **meta}}
        return entity

    # --- protocol -----------------------------------------------------------------------------------
    def _request(self, connection, request):
        def answer(code: int, data: object):
            r = connection.respond(HTTPStatus(code), data if isinstance(data, str) else json.dumps(data))
            del r.headers["Content-Type"]
            r.headers["Content-Type"] = "text/plain" if isinstance(data, str) else "application/json"
            return r

        self.requests.append(request.path)
        if self.status:
            return answer(self.status, f"{self.status}: {HTTPStatus(self.status).phrase}")
        if request.path == "/api/websocket":
            return answer(404, "404: Not Found") if self.no_socket else None
        if request.headers.get("Authorization") != f"Bearer {self.TOKEN}":
            return answer(401, "401: Unauthorized")
        if request.path == "/api/config":
            return answer(200, {"version": self.version, "time_zone": self.zone, "components": self.components})
        if request.path == "/api/states":
            return answer(200, [*self.states.values()])
        entity = request.path.removeprefix("/api/states/")
        return answer(200, self.states[entity]) if entity in self.states else \
            answer(404, {"message": "Entity not found."})

    async def _session(self, ws) -> None:
        await ws.send(json.dumps({"type": "auth_required", "ha_version": self.version}))
        msg = json.loads(await ws.recv())
        if msg != {"type": "auth", "access_token": self.TOKEN}:
            await ws.send(json.dumps({"type": "auth_invalid", "message": "Invalid access token or password"}))
            return
        await ws.send(json.dumps({"type": "auth_ok", "ha_version": self.version}))
        async for raw in ws:
            msg = json.loads(raw)
            self.requests.append(msg["type"])
            out: dict = {"id": msg["id"], "type": "result", "success": True}
            if self.no_recorder:
                out |= {"success": False, "error": {"code": "unknown_command", "message": "Unknown command."}}
            elif msg["type"] == "recorder/get_statistics_metadata":
                out["result"] = [self.stats[e]["meta"] for e in msg["statistic_ids"] if e in self.stats]
            elif msg["type"] == "recorder/statistics_during_period":
                assert msg["period"] == "hour" and msg["units"] == {"power": "W", "energy": "kWh"}
                start, field = datetime.fromisoformat(msg["start_time"]).timestamp(), msg["types"][0]
                out["result"] = {e: [{"start": t * 1000, "end": (t + HOUR) * 1000, field: v}
                                     for t, v in sorted(self.stats[e]["rows"].items()) if t >= start]
                                 for e in msg["statistic_ids"]}
            else:  # nothing else is ever asked: this fake has no command that changes something
                raise AssertionError(msg["type"])
            await ws.send(json.dumps({"id": 0, "type": "event", "event": {}}))  # must not confuse the client
            await ws.send(json.dumps(out))


def hour(text: str) -> int:
    """2026-12-31T10+01:00 -> the start of that hour in epoch seconds."""
    at = datetime.fromisoformat(text.replace("+", ":00+") if "+" in text else text + ":00+00:00")
    return int(at.astimezone(UTC).timestamp())
