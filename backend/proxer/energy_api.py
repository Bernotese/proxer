"""Routes of the energy page (/api/energy...): what is measured now and was used, its history, and the file that says
which plug measures what. Also the sensors of a connection to choose from. Registered by main.py.

Everything but saving ``energy.yaml`` reads. Nothing is switched or changed at the source.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any, Literal

import yaml
from fastapi import FastAPI, HTTPException, Request

from .energy import Energy
from .integrations import IntegrationError, capabilities_of
from .models import EnergyConfig, Integration
from .store import Change, Store

log = logging.getLogger(__name__)


def load(store: Store) -> tuple[EnergyConfig, str | None]:
    """energy.yaml, or an empty one and why it does not load."""
    try:
        return store.load_energy(), None
    except (yaml.YAMLError, TypeError, ValueError, OSError) as e:
        log.warning("energy.yaml does not load: %s", type(e).__name__)
        return EnergyConfig(), f"energy.yaml does not load: {str(e)[:500]}"


def users_of(store: Store, connection: str) -> list[str]:
    """The devices in energy.yaml that need this connection: as their source, or because it is what they measure."""
    return [m.id for m in load(store)[0].meters
            if m.connection == connection or m.measures.kind == "connection" and m.measures.id == connection]


def register(app: FastAPI, *, store: Store, energy: Energy, get_integration: Callable[[str], Integration],
             commit: Callable[[Request, str], AbstractContextManager[Change]],
             error: Callable[[IntegrationError], HTTPException]) -> None:

    @app.get("/api/energy")
    def get_energy(fresh: bool = False) -> dict[str, Any]:
        """What the devices behind smart plugs use, read through Home Assistant. ``meters``: per device ``watts`` now
        (null with ``problem`` = why), and for ``today``, ``month`` and ``year`` (since midnight, the first, January 1)
        ``kwh``, ``cost``, ``missing`` (hours without a value) and ``since`` (the plug came later than the period
        began). ``calculated``: there is no energy counter, the kWh are the hourly means of the power. ``until``: the
        end of the last hour in the sums, the running hour is in none. ``total`` adds up what is known, ``measured`` =
        how many devices that are. ``price`` per kWh and ``currency``; all costs are at today's price.
        ``connections``: why a source did not answer (``error`` now, ``history_error`` the past; the sums are then
        older). ``error``: why energy.yaml does not load. The past is at most ten minutes old, ``fresh`` asks again."""
        conf, why = load(store)
        return {"price": conf.price, "currency": conf.currency, "error": why, **energy.report(conf, fresh)}

    @app.get("/api/energy/history")
    def get_energy_history(period: Literal["hour", "day", "month"] = "day") -> dict[str, Any]:
        """The kWh of the last 48 hours, 31 days or 12 months: ``bars`` with ``key`` (2026-01-31T14, 2026-01-31 or
        2026-01, in the time zone of the source), ``kwh`` per device (null = nothing was measured) and ``running``
        (this day or month is not over)."""
        conf, why = load(store)
        return {"error": why, **energy.history(conf, period)}

    @app.get("/api/energy/config")
    def get_energy_config() -> dict[str, Any]:
        """energy.yaml as it is saved: ``config`` with ``price``, ``currency`` and ``meters``. ``error``: why it does
        not load."""
        conf, why = load(store)
        return {"config": conf.model_dump(mode="json"), "error": why}

    @app.put("/api/energy/config")
    def put_energy_config(body: EnergyConfig, request: Request) -> dict[str, Any]:
        """Replace energy.yaml (one commit): the price, and per plug ``connection``, ``power`` and/or ``energy`` (its
        sensors) and ``measures`` ({kind: node, connection, machine or other, id}). Nothing changes in Home
        Assistant."""
        before = {(m.measures.kind, m.measures.id) for m in load(store)[0].meters}
        machines = {m.name for m in store.list_machines()}
        connections = {i.id for i in store.list_integrations()}
        for m in body.meters:
            try:
                if "energy" not in capabilities_of(store, m.connection):
                    raise HTTPException(422, f"{m.id}: connection '{m.connection}' has no power or energy sensors")
            except IntegrationError as e:
                raise HTTPException(422, f"{m.id}: {e}") from None
            kind, ident = m.measures.kind, m.measures.id
            known = {"machine": machines, "connection": connections}.get(kind)
            if known is not None and ident not in known and (kind, ident) not in before:
                raise HTTPException(422, f"{m.id}: there is no {kind} '{ident}'")
        with commit(request, "proxer: update energy"):
            try:
                store.save_energy(body)
            except OSError as e:
                raise HTTPException(500, f"energy.yaml could not be written: {e.strerror}") from None
        return get_energy_config()

    @app.get("/api/integrations/{integration_id}/energy/sensors")
    def get_energy_sensors(integration_id: str) -> dict[str, Any]:
        """The power and energy sensors of a connection, read now: ``entity``, ``name``, ``kind`` (power, energy),
        ``unit``, ``value`` and ``history`` (Home Assistant keeps statistics for it, so there can be kWh of the
        past)."""
        get_integration(integration_id)
        try:
            return {"id": integration_id, "sensors": energy.sensors(integration_id)}
        except IntegrationError as e:
            raise error(e) from None
