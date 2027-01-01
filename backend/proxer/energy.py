"""What the machines and devices of the homelab use: watts now, kWh and what they cost (GET /api/energy).

``energy.yaml`` (models.EnergyConfig) says which plug measures what and what a kWh costs. The values come from the
connection of the plug (integrations/energy.py). Home Assistant keeps the hours for good, so Proxer stores none: what
was read stays in memory for a few minutes (``STATS_TTL``), the readings of now for some seconds (``LIVE_TTL``).

Nothing is guessed. Per device and period:

    kwh         the sum of the hours that were measured, None when there is none
    calculated  there is no energy counter: each hour is its mean power times one hour
    missing     hours without a value since the first one of the period. An hour in which the counter jumped is one of
                them: less than nothing, or more than a plug can deliver (``MOST``)
    since       set when the first value is younger than the period: the plug came later

Days, months and years begin in the time zone of the source. The hour that is going on is in no sum (``until``).
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .connectionchecks import target_of
from .integrations import IntegrationError, open_provider
from .integrations.energy import EnergyProvider, Hours, Reading
from .models import EnergyConfig, EnergyMeter

if TYPE_CHECKING:
    from .store import Store

log = logging.getLogger(__name__)

HOUR = 3600
LIVE_TTL, STATS_TTL = 8.0, 600.0
RETRY, REFUSED_RETRY = 60.0, 900.0  # after a failure; a refused token can get Proxer's address banned
FRESH = 3.0  # a question asked on purpose waits at least this long after the last one
LATE = 300  # seconds after a full hour until its value is expected
STALE = 120.0  # how old the answer for the dashboard may be
JITTER, MOST = -0.01, 25.0  # kWh in one hour: no plug delivers more, and none takes any back
KEEP_DAYS = 3  # single hours are kept for the last days, older ones as days
MONTHS = 12
PERIODS = ("today", "month", "year")
SPANS = {"hour": 48, "day": 31, "month": MONTHS}  # how many bars the history has


@dataclass
class Book:
    """What one connection said about its sensors."""
    key: str = ""
    live: dict[str, Reading] = field(default_factory=dict)
    live_at: float = 0.0
    live_error: str | None = None
    live_wait: float = 0.0
    zone: ZoneInfo | None = None
    built: str = ""  # the day the whole year was read
    days: dict[str, dict[str, list[float]]] = field(default_factory=dict)  # sensor -> date -> [kWh, hours]
    hours: dict[str, dict[int, float]] = field(default_factory=dict)  # sensor -> start of the hour -> kWh
    first: dict[str, int] = field(default_factory=dict)
    problems: dict[str, str] = field(default_factory=dict)
    stats_at: float = 0.0
    stats_error: str | None = None
    stats_wait: float = 0.0


def _month(d: datetime, back: int = 0) -> datetime:
    """The first of the month, ``back`` months ago."""
    n = d.year * 12 + d.month - 1 - back
    return datetime(n // 12, n % 12 + 1, 1, tzinfo=d.tzinfo)


def _full_hours(start: float, end: float) -> int:
    """How many full hours begin in this time."""
    return max(0, int(-(-end // HOUR) - -(-start // HOUR)))


class Energy:
    def __init__(self, store: Store, clock: Callable[[], float] = time.time):
        self.store, self.clock = store, clock
        self._books: dict[str, Book] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._read: dict[str, str] = {}  # connection -> the target whose secret was read: one line in the trail
        self._last: tuple[float, str, dict[str, Any]] | None = None
        self._asking: threading.Thread | None = None

    # --- asking -------------------------------------------------------------------------------------------
    def _open(self, conn: str) -> EnergyProvider:
        integ = self.store.get_integration(conn)
        target = target_of(self.store, integ) if integ else ""
        actor = None if self._read.get(conn) == target else "energy"
        provider = open_provider(self.store, self.store.vault, conn, actor)
        if not isinstance(provider, EnergyProvider):
            provider.close()
            raise IntegrationError(f"connection '{conn}' has no power or energy sensors", kind="config")
        self._read[conn] = target
        return provider

    def sensors(self, conn: str) -> list[dict[str, Any]]:
        """What of a connection can be a meter, asked now."""
        provider = self._open(conn)
        try:
            return [s.to_json() for s in provider.sensors()]  # type: ignore[attr-defined]
        finally:
            provider.close()

    def _book(self, conn: str, meters: list[EnergyMeter], fresh: bool) -> Book:
        """The book of a connection, brought up to date. Who asks at the same time waits for the one answer."""
        with self._guard:
            lock = self._locks.setdefault(conn, threading.Lock())
        with lock:
            power, energy = sorted({m.power for m in meters if m.power}), sorted({m.energy for m in meters if m.energy})
            try:
                integ = self.store.get_integration(conn)
                key = f"{target_of(self.store, integ) if integ else ''}|{power}|{energy}"
            except Exception:  # noqa: BLE001 - edited by hand into something that does not load; _open says so
                key = "?"
            book = self._books.get(conn)
            if book is None or book.key != key:
                book = self._books[conn] = Book(key)
            now = self.clock()

            def due(at: float, wait: float) -> bool:
                if fresh:  # on purpose, but a refused token is not sent every few seconds
                    wait = RETRY if wait == REFUSED_RETRY else FRESH
                return not 0 <= now - at < wait

            live = due(book.live_at, book.live_wait)
            # the statistics of an hour are there soon after it: do not wait for the ten minutes then
            turned = not book.stats_error and (now - LATE) // HOUR > (book.stats_at - LATE) // HOUR
            stats = due(book.stats_at, book.stats_wait) or turned
            if live or stats:
                self._ask(conn, book, power, energy, live, stats, now)
            return book

    def _ask(self, conn: str, book: Book, power: list[str], energy: list[str], live: bool, stats: bool,
             now: float) -> None:
        provider: EnergyProvider | None = None
        try:
            provider = self._open(conn)
            if live:
                if power:
                    book.live = provider.live(power)
                book.live_at, book.live_error, book.live_wait = now, None, LIVE_TTL
            if stats:
                self._read_hours(provider, book, power, energy, now)
                book.stats_at, book.stats_error, book.stats_wait = now, None, STATS_TTL
        except Exception as e:
            if isinstance(e, IntegrationError):
                why, wait = str(e), REFUSED_RETRY if e.kind == "auth" else RETRY
            else:
                log.warning("connection %s: the energy was not understood: %s", conn, type(e).__name__, exc_info=True)
                why, wait = f"the answer was not understood ({type(e).__name__})", RETRY
            if live and book.live_at != now:
                book.live = {}  # an old number would read as the power of now
                book.live_at, book.live_error, book.live_wait = now, why, wait
            if stats:  # the sums from before stay: they say until when they count
                book.stats_at, book.stats_error, book.stats_wait = now, why, wait
        finally:
            if provider is not None:
                provider.close()

    def _read_hours(self, provider: EnergyProvider, book: Book, power: list[str], energy: list[str],
                    now: float) -> None:
        name = provider.time_zone()
        try:
            zone = ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            raise IntegrationError(f"the time zone {name[:60]} is not known here", kind="config") from None
        here = datetime.fromtimestamp(now, zone)
        midnight = here.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
        whole = book.zone != zone or book.built != f"{here:%Y-%m-%d}" or bool(book.problems)
        start = _month(here, MONTHS - 1) if whole else midnight - timedelta(days=KEEP_DAYS - 1)
        got = provider.hours(power, energy, start.timestamp())
        if whole:
            book.days, book.hours, book.first = {}, {}, {}
        book.problems = {e: h.problem for e, h in got.items() if h.problem}
        for entity, h in got.items():
            self._put(book, entity, h, entity in power, zone, start, midnight)
        book.zone, book.built = zone, f"{here:%Y-%m-%d}"

    @staticmethod
    def _put(book: Book, entity: str, h: Hours, power: bool, zone: ZoneInfo, start: datetime,
             midnight: datetime) -> None:
        days: dict[str, list[float]] = {}
        recent = int((midnight - timedelta(days=KEEP_DAYS - 1)).timestamp())
        hours: dict[int, float] = {}
        first: int | None = None
        for at, value in h.values.items():
            kwh = value / 1000 if power else value  # a mean power, for one hour
            if not JITTER <= kwh <= MOST:  # the counter jumped, for example with a new plug: nobody knows what was used
                continue
            kwh = max(0.0, kwh)
            day = days.setdefault(f"{datetime.fromtimestamp(at, zone):%Y-%m-%d}", [0.0, 0])
            day[0], day[1] = day[0] + kwh, day[1] + 1
            if at >= recent:
                hours[at] = kwh
            first = min(at, first or at)
        since = f"{start:%Y-%m-%d}"
        book.days[entity] = {k: v for k, v in book.days.get(entity, {}).items() if k < since} | days
        book.hours[entity] = hours
        if first is not None:
            book.first[entity] = min(first, book.first.get(entity, first))

    # --- answers --------------------------------------------------------------------------------------------
    def _books_of(self, conf: EnergyConfig, fresh: bool = False) -> dict[str, Book]:
        by: dict[str, list[EnergyMeter]] = {}
        for m in conf.meters:
            by.setdefault(m.connection, []).append(m)
        return {conn: self._book(conn, meters, fresh) for conn, meters in by.items()}

    @staticmethod
    def _source(m: EnergyMeter, book: Book) -> tuple[str | None, bool]:
        """The sensor the kWh come from, and whether they are calculated from its power."""
        if m.energy and m.energy not in book.problems:
            return m.energy, False
        return (m.power, True) if m.power and m.power not in book.problems else (None, False)

    def _names(self) -> tuple[dict[str, str], set[str]]:
        return {i.id: i.name or i.id for i in self.store.list_integrations()}, \
            {m.name for m in self.store.list_machines()}

    def report(self, conf: EnergyConfig, fresh: bool = False) -> dict[str, Any]:
        """What GET /api/energy answers, without the parts that are about the file."""
        books, now = self._books_of(conf, fresh), self.clock()
        connections, machines = self._names()
        end = (now - LATE) // HOUR * HOUR
        rows = []
        for m in conf.meters:
            book = books[m.connection]
            source, calculated = self._source(m, book)
            reading = book.live.get(m.power or "") or Reading(
                problem="" if book.live_error else "it has no power sensor" if not m.power else "not read yet")
            row: dict[str, Any] = {
                "id": m.id, "name": m.name or connections.get(m.measures.id, m.measures.id)
                if m.measures.kind == "connection" else m.name or m.measures.id,
                "connection": m.connection, "measures": {
                    **m.measures.model_dump(), "gone": m.measures.kind == "machine" and m.measures.id not in machines
                    or m.measures.kind == "connection" and m.measures.id not in connections},
                "watts": None if reading.watts is None else round(reading.watts, 2), "at": reading.at,
                "problem": reading.problem or None, "calculated": calculated,
                "history_problem": next((p for e in (m.energy, m.power) if e and (p := book.problems.get(e))), None),
                "until": max((*book.hours.get(source or "", {}), 0)) + HOUR if book.hours.get(source or "") else None}
            for period in PERIODS:
                row[period] = self._sum(book, source, period, end, conf.price)
            rows.append(row)
        watts = [r["watts"] for r in rows if r["watts"] is not None]
        total: dict[str, Any] = {"watts": round(sum(watts), 2) if watts else None, "measured": len(watts)}
        for period in PERIODS:
            there = [r[period] for r in rows if r[period]["kwh"] is not None]
            kwh = sum(p["kwh"] for p in there) if there else None
            total[period] = {
                "kwh": None if kwh is None else round(kwh, 4), "cost": self._cost(kwh, conf.price),
                "measured": len(there), "missing": sum(p["missing"] for p in there),
                "calculated": any(r["calculated"] for r in rows if r[period]["kwh"] is not None)}
        return {"checked": now, "meters": rows, "total": total, "connections": [
            {"id": c, "name": connections.get(c, c), "error": b.live_error, "history_error": b.stats_error}
            for c, b in books.items()]}

    @staticmethod
    def _cost(kwh: float | None, price: float | None) -> float | None:
        return None if kwh is None or price is None else round(kwh * price, 4)

    def _sum(self, book: Book, source: str | None, period: str, end: float, price: float | None) -> dict[str, Any]:
        out: dict[str, Any] = {"kwh": None, "cost": None, "missing": 0, "since": None}
        if source is None or book.zone is None or source not in book.first:
            return out
        here = datetime.fromtimestamp(self.clock(), book.zone)
        begin = {"today": here.replace(hour=0, minute=0, second=0, microsecond=0, fold=0), "month": _month(here),
                 "year": datetime(here.year, 1, 1, tzinfo=book.zone)}[period]
        got = [v for k, v in book.days.get(source, {}).items() if k >= f"{begin:%Y-%m-%d}"]
        if not got:
            return out
        start, first = begin.timestamp(), book.first[source]
        if first - start >= HOUR:
            out["since"] = start = first
        kwh, hours = sum(v[0] for v in got), int(sum(v[1] for v in got))
        return {**out, "kwh": round(kwh, 4), "cost": self._cost(kwh, price),
                "missing": max(0, _full_hours(start, end) - hours)}

    def history(self, conf: EnergyConfig, period: str) -> dict[str, Any]:
        """Bars of the last 48 hours, 31 days or 12 months: per bar the kWh of each device, None where nothing was
        measured. ``running``: the bar that is still growing."""
        books = self._books_of(conf)
        zone = next((b.zone for b in books.values() if b.zone), None)
        bars: list[dict[str, Any]] = []
        if zone is not None:
            here = datetime.fromtimestamp(self.clock(), zone)
            if period == "hour":
                last = int((self.clock() - LATE) // HOUR) * HOUR - HOUR
                starts: list[Any] = [last - i * HOUR for i in reversed(range(SPANS[period]))]
                keys = [f"{datetime.fromtimestamp(t, zone):%Y-%m-%dT%H}" for t in starts]
            elif period == "day":
                starts = keys = [f"{here - timedelta(days=i):%Y-%m-%d}" for i in reversed(range(SPANS[period]))]
            else:
                starts = keys = [f"{_month(here, i):%Y-%m}" for i in reversed(range(SPANS[period]))]
            bars = [{"key": k, "kwh": {}, "running": period != "hour" and i == len(keys) - 1}
                    for i, k in enumerate(keys)]
            for m in conf.meters:
                book = books[m.connection]
                source, _ = self._source(m, book)
                values: dict[Any, float] = dict(book.hours.get(source or "", {})) if period == "hour" else {}
                for day, (kwh, _hours) in (book.days.get(source or "", {}) if period != "hour" else {}).items():
                    k = day if period == "day" else day[:7]
                    values[k] = values.get(k, 0.0) + kwh
                for bar, start in zip(bars, starts, strict=True):
                    v = values.get(start)
                    bar["kwh"][m.id] = None if v is None else round(v, 4)
        connections, _ = self._names()
        return {"period": period, "bars": bars, "connections": [
            {"id": c, "name": connections.get(c, c), "error": b.stats_error} for c, b in books.items()]}

    # --- for the dashboard ------------------------------------------------------------------------------------
    def latest(self, conf: EnergyConfig) -> dict[str, Any] | None:
        """The last report, without waiting for one: a dashboard asks every few seconds, and a source that is away
        must not hold it up. None while there is none that is young enough."""
        now, key = self.clock(), conf.model_dump_json()
        last = self._last if self._last and self._last[1] == key else None
        if last is None or not 0 <= now - last[0] < LIVE_TTL:
            with self._guard:
                if self._asking is None or not self._asking.is_alive():
                    self._asking = threading.Thread(target=self._refresh, args=(conf, key), daemon=True,
                                                    name="proxer-energy")
                    self._asking.start()
        return last[2] if last and 0 <= now - last[0] < STALE else None

    def _refresh(self, conf: EnergyConfig, key: str) -> None:
        try:
            report = self.report(conf)
            self._last = (report["checked"], key, report)
        except Exception as e:
            log.warning("the energy for the dashboard could not be read: %s", type(e).__name__, exc_info=True)
