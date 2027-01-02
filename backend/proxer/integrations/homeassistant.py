"""Home Assistant: the power and energy sensors of smart plugs (capability "energy"). Read only.

Nothing here calls a service, sets a state or writes anything: a token of Home Assistant cannot be limited to reading,
so the limit is that this file has no code for more. Verified against 2026.12 with the token of a user who is no
administrator.

    GET /api/config                              version, time zone, components
    GET /api/states, /api/states/<entity>        what the sensors say now
    WS  /api/websocket                           {type: auth, access_token} -> auth_ok | auth_invalid, then commands
        recorder/get_statistics_metadata         does a sensor have statistics, and in which unit
        recorder/statistics_during_period        per hour: ``mean`` of a power sensor, ``change`` of an energy sensor

Home Assistant keeps hourly statistics for good, for every sensor with a ``state_class``. They are written a few seconds
after the hour, so the hour that is going on is never among them.
"""
from __future__ import annotations

import itertools
import logging
import math
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..models import Integration
from . import IntegrationError, register
from .energy import ENERGY, POWER, EnergyProvider, Hours, Reading, Sensor
from .http import Http
from .ws import Socket

log = logging.getLogger(__name__)
AUTH_TIMEOUT = 15.0
CALL_TIMEOUT = 60.0
NO_VALUE = {"unavailable": "is not reachable for Home Assistant", "unknown": "has no value yet"}
REFUSED = "Home Assistant refuses the access token: is it complete, and does it still exist there?"


def _number(value: Any) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _time(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return None


def _hint(resp: httpx.Response) -> str:
    return "" if resp.status_code != 400 else \
        "behind a reverse proxy, Home Assistant must list it under trusted_proxies"


class Session(Socket):
    """One WebSocket session, logged in."""

    def __init__(self, integration: Integration, token: str):
        self._ids = itertools.count(1)
        path = urlsplit(integration.endpoint).path.rstrip("/") + "/api/websocket"
        super().__init__(integration, path, api="the Home Assistant API", redact=[token], missing=lambda code: (
            f"has no Home Assistant API at {path} (HTTP {code})" + (
                ": does the reverse proxy in front of it pass WebSockets on?" if code != 403 else "")))
        try:
            self.exchange(None, lambda m: m.get("type") == "auth_required", "the login", AUTH_TIMEOUT)
            answer = self.exchange({"type": "auth", "access_token": token},
                                   lambda m: str(m.get("type")).startswith("auth_"), "the login", AUTH_TIMEOUT)
            if answer["type"] != "auth_ok":
                raise IntegrationError(REFUSED, kind="auth")
        except BaseException:
            self.close()
            raise

    def call(self, command: str, what: str, **params: Any) -> Any:
        call_id = next(self._ids)
        msg = self.exchange({"id": call_id, "type": command, **params},
                            lambda m: m.get("id") == call_id and m.get("type") == "result", what, CALL_TIMEOUT)
        if msg.get("success"):
            return msg.get("result")
        err = msg.get("error") if isinstance(msg.get("error"), dict) else {}
        code = err.get("code")
        if code == "unauthorized":
            raise IntegrationError(f"the user of the access token may not do this: {what}", kind="permission")
        if code == "unknown_command":
            raise IntegrationError(f"{what}: Home Assistant does not know this. Is its integration "
                                   "Recorder switched off?", kind="not_found")
        raise IntegrationError(f"{what}: {self.clean(err.get('message') or 'refused without a reason')}")


@register
class HomeAssistant(EnergyProvider):
    type = "homeassistant"
    label = "Home Assistant"
    token = True
    products = ("Home Assistant, tried with 2026.12. Proxer reads what smart plugs measure, for the page Energy. It "
                "changes and switches nothing there.")
    credentials_help = ("A long-lived access token: in Home Assistant, log in as the user for Proxer, open the profile "
                        "and create it under Security.")
    permissions = ("A user of its own, not an administrator, is enough. Home Assistant has no tokens that only read: "
                   "whoever has this one can also switch devices. If the plug of a server has a lock for switching or "
                   "for its button, turn it on.")
    default_endpoint = "http://homeassistant.lab.example:8123"

    def __init__(self, integration: Integration, secret: str | None, username: str | None,
                 transport: httpx.BaseTransport | None = None):
        super().__init__(integration, secret, username, transport)
        self.http = Http(integration, transport, headers={"Authorization": f"Bearer {secret or ''}"}, redact=[secret],
                         detail=_hint)
        self._config: dict[str, Any] | None = None

    def close(self) -> None:
        self.http.close()

    def _get(self, path: str, what: str, allow: tuple[int, ...] = ()) -> httpx.Response:
        if not self.secret:
            raise IntegrationError("Home Assistant needs a long-lived access token", kind="config")
        try:
            return self.http.request("GET", path, what=what, allow=allow)
        except IntegrationError as e:
            if e.status == 401:
                raise IntegrationError(REFUSED, kind="auth", status=401) from None
            if e.status == 403:  # it answers this to an address after too many failed logins
                raise IntegrationError("Home Assistant blocks the address of Proxer (HTTP 403): look into its file "
                                       "ip_bans.yaml", kind="auth", status=403) from None
            raise

    def config_there(self) -> dict[str, Any]:
        if self._config is None:
            data = self.http.json(self._get("/api/config", "reading the version"))
            if not isinstance(data, dict) or "version" not in data:
                raise IntegrationError(f"{self.http.origin} does not answer like Home Assistant: is the endpoint its "
                                       "address?")
            self._config = data
        return self._config

    def test(self) -> str:
        conf = self.config_there()
        parts = conf.get("components")
        return f"Home Assistant {self.http.clean(conf['version'])} reachable" + (
            ", but its integration Recorder is off: there is no history"
            if isinstance(parts, list) and "recorder" not in parts else "")

    def time_zone(self) -> str:
        return str(self.config_there().get("time_zone") or "UTC")

    # --- now ---
    def sensors(self) -> list[Sensor]:
        rows, out = self.http.json(self._get("/api/states", "reading the sensors")), []
        for row in rows if isinstance(rows, list) else []:
            entity, attrs = str(row.get("entity_id") or ""), row.get("attributes") or {}
            kind, unit = attrs.get("device_class"), attrs.get("unit_of_measurement")
            units = {"power": POWER, "energy": ENERGY}.get(kind)
            if not entity.startswith("sensor.") or units is None or unit not in units:
                continue
            state = attrs.get("state_class")
            out.append(Sensor(entity, self.http.clean(attrs.get("friendly_name") or entity), kind, unit,
                              _number(row.get("state")),
                              state == "measurement" if kind == "power" else state in ("total", "total_increasing")))
        return sorted(out, key=lambda s: (s.name.lower(), s.entity))

    def live(self, entities: list[str]) -> dict[str, Reading]:
        return {e: self._reading(e) for e in entities}

    def _reading(self, entity: str) -> Reading:
        resp = self._get(f"/api/states/{entity}", f"reading {entity}", allow=(404,))
        if resp.status_code == 404:
            return Reading(problem=f"{entity} does not exist in Home Assistant")
        row = self.http.json(resp)
        attrs = row.get("attributes") or {}
        at = _time(row.get("last_reported") or row.get("last_updated"))
        value, unit = _number(row.get("state")), attrs.get("unit_of_measurement")
        if value is None:
            why = NO_VALUE.get(str(row.get("state")), "says something that is no number")
            return Reading(at=at, problem=f"{entity} {why}")
        if unit not in POWER:
            return Reading(at=at, problem=f"{entity} does not measure in W or kW")
        return Reading(value * POWER[unit], at)

    # --- the past ---
    def hours(self, power: list[str], energy: list[str], start: float) -> dict[str, Hours]:
        ids = [*power, *energy]
        if not ids:
            return {}
        if not self.secret:
            raise IntegrationError("Home Assistant needs a long-lived access token", kind="config")
        session = Session(self.integration, self.secret)
        try:
            what = "reading the statistics"
            meta = {m.get("statistic_id"): m for m in session.call(
                "recorder/get_statistics_metadata", what, statistic_ids=ids) or []}
            out = {e: Hours({}, self._unfit(e, meta.get(e), e in power)) for e in ids}
            for wanted, field in ((power, "mean"), (energy, "change")):
                good = [e for e in wanted if not out[e].problem]
                rows = session.call(
                    "recorder/statistics_during_period", what, statistic_ids=good, period="hour", types=[field],
                    start_time=datetime.fromtimestamp(start, UTC).isoformat(),
                    units={"power": "W", "energy": "kWh"}) if good else {}
                for e in good:
                    for r in (rows or {}).get(e) or []:
                        value, at = _number(r.get(field)), _number(r.get("start"))
                        if value is not None and at is not None:  # in milliseconds
                            out[e].values[int(at // 1000)] = value
            return out
        finally:
            session.close()

    @staticmethod
    def _unfit(entity: str, meta: dict[str, Any] | None, power: bool) -> str | None:
        """Why the statistics of a sensor cannot be used. Its unit is converted by Home Assistant, which it does only
        for units it knows the class of."""
        if meta is None:
            return f"Home Assistant keeps no statistics for {entity} (yet)"
        unit = meta.get("statistics_unit_of_measurement")
        units, target = (POWER, "W") if power else (ENERGY, "kWh")
        has = meta.get("has_mean") or meta.get("mean_type") == 1 if power else meta.get("has_sum")
        if not has or unit not in units or unit != target and "unit_class" in meta and not meta["unit_class"]:
            return f"the statistics of {entity} are not {'a mean power' if power else 'an energy'} Proxer can read"
        return None
