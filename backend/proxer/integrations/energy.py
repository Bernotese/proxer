"""What a provider with the capability "energy" can say (class EnergyProvider): power now, and energy of the past.

It only reads. Values come as the sensors gave them; what is missing stays missing, nothing is filled in.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar, Literal

from . import Provider

POWER = {"mW": 1e-3, "W": 1.0, "kW": 1e3, "MW": 1e6}  # -> W
ENERGY = {"Wh": 1e-3, "kWh": 1.0, "MWh": 1e3}  # -> kWh


@dataclass
class Sensor:
    """One that can be a meter. ``value``: in ``unit``, None while it has none. ``history``: energy can be worked out
    for the past from it."""
    entity: str
    name: str
    kind: Literal["power", "energy"]
    unit: str
    value: float | None
    history: bool

    def to_json(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class Reading:
    """The power a sensor says now. ``problem``: why there is none."""
    watts: float | None = None
    at: float | None = None
    problem: str | None = None


@dataclass
class Hours:
    """Per full hour (its start in epoch seconds) the mean power in W or the energy in kWh. An hour the source has
    nothing for is not in it. ``problem``: why there is none at all."""
    values: dict[int, float]
    problem: str | None = None


class EnergyProvider(Provider):
    capabilities: ClassVar[frozenset[str]] = frozenset({"energy"})

    def sensors(self) -> list[Sensor]:
        raise NotImplementedError

    def live(self, entities: list[str]) -> dict[str, Reading]:
        raise NotImplementedError

    def time_zone(self) -> str:
        """The time zone its days and months begin in, like Europe/Berlin."""
        raise NotImplementedError

    def hours(self, power: list[str], energy: list[str], start: float) -> dict[str, Hours]:
        """The hours since ``start`` of these sensors."""
        raise NotImplementedError
