"""Five-field cron expressions (minute hour day month weekday), plus @hourly/@daily/@weekly/@monthly."""
from __future__ import annotations

from datetime import datetime, timedelta

PRESETS = {"@hourly": "0 * * * *", "@daily": "0 3 * * *", "@weekly": "0 4 * * 0", "@monthly": "0 4 1 * *"}
RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]


class CronError(ValueError):
    pass


def _field(text: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in text.split(","):
        if part == "":
            raise CronError(f"empty value in '{text}'")
        step, stepped = 1, "/" in part
        if stepped:
            part, s = part.split("/", 1)
            if not s.isdigit() or int(s) == 0:
                raise CronError(f"bad step in '{text}'")
            step = int(s)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            x, y = part.split("-", 1)
            if not (x.isdigit() and y.isdigit()):
                raise CronError(f"bad range '{part}'")
            a, b = int(x), int(y)
        elif part.isdigit():
            a = b = int(part)
            if stepped:
                b = hi
        else:
            raise CronError(f"bad value '{part}'")
        if a < lo or b > hi or a > b:
            raise CronError(f"'{part}' is outside {lo}-{hi}")
        out.update(range(a, b + 1, step))
    return out


class Cron:
    def __init__(self, expr: str):
        self.expr = expr.strip()
        fields = PRESETS.get(self.expr, self.expr).split()
        if len(fields) != 5:
            raise CronError("needs 5 fields: minute hour day month weekday")
        self.minute, self.hour, self.day, self.month, dow = (
            _field(f, lo, hi) for f, (lo, hi) in zip(fields, RANGES, strict=True))
        self.dow = {d % 7 for d in dow}
        self._day_any, self._dow_any = fields[2] == "*", fields[4] == "*"

    def _day_matches(self, t: datetime) -> bool:
        day_ok = t.day in self.day
        dow_ok = (t.isoweekday() % 7) in self.dow
        if self._day_any or self._dow_any:
            return day_ok and dow_ok
        return day_ok or dow_ok  # classic cron: either one when both are restricted

    def matches(self, t: datetime) -> bool:
        if t.minute not in self.minute or t.hour not in self.hour or t.month not in self.month:
            return False
        return self._day_matches(t)

    def next_after(self, t: datetime, limit_days: int = 3000) -> datetime | None:
        """The next run. The limit covers the longest gap a valid expression can have (29 February
        across a skipped leap year is eight years); dates that never come (30 February) give None."""
        t = t.replace(second=0, microsecond=0) + timedelta(minutes=1)
        end = t + timedelta(days=limit_days)
        while t < end:
            if t.month not in self.month:
                t = (t.replace(day=1, hour=0, minute=0) + timedelta(days=32)).replace(day=1)
                continue
            if not self._day_matches(t):
                t = t.replace(hour=0, minute=0) + timedelta(days=1)
                continue
            if t.hour not in self.hour:
                t = t.replace(minute=0) + timedelta(hours=1)
                continue
            if t.minute in self.minute:
                return t
            t += timedelta(minutes=1)
        return None


def validate(expr: str) -> str | None:
    try:
        Cron(expr)
    except CronError as e:
        return str(e)
    return None
