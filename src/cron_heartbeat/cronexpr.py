"""A small, dependency-free parser for standard 5-field cron expressions.

Supported syntax (Vixie cron compatible):

* fields: minute hour day-of-month month day-of-week
* ``*``, single values, ranges ``a-b``, lists ``a,b,c`` and steps ``*/n`` or ``a-b/n``
* month names (``jan``..``dec``) and weekday names (``sun``..``sat``)
* day-of-week ``7`` as an alias for Sunday
* macros: ``@yearly``, ``@annually``, ``@monthly``, ``@weekly``, ``@daily``,
  ``@midnight``, ``@hourly``

When both day-of-month and day-of-week are restricted (neither is ``*``), a day
matches if *either* field matches, exactly like cron does.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = ["CronError", "CronExpression", "load_timezone"]

MACROS: dict[str, str] = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}

MONTH_NAMES = {
    name: i + 1
    for i, name in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
    )
}
DOW_NAMES = {name: i for i, name in enumerate(["sun", "mon", "tue", "wed", "thu", "fri", "sat"])}

# Searching minute by minute is simple and correct; this bound (a bit over
# four years) guarantees termination for expressions like "0 0 29 2 *".
_MAX_DAYS = 366 * 5


class CronError(ValueError):
    """Raised when a cron expression or timezone cannot be parsed."""


def load_timezone(name: str) -> tzinfo:
    """Return a ``ZoneInfo`` for *name*, raising :class:`CronError` if unknown."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise CronError(f"unknown timezone: {name!r}") from exc


def _parse_value(token: str, names: dict[str, int], lo: int, hi: int, field: str) -> int:
    lowered = token.lower()
    if lowered in names:
        return names[lowered]
    if not token.isdigit():
        raise CronError(f"invalid value {token!r} in {field} field")
    value = int(token)
    if not lo <= value <= hi:
        raise CronError(f"value {value} out of range {lo}-{hi} in {field} field")
    return value


def _parse_field(
    text: str, lo: int, hi: int, field: str, names: dict[str, int] | None = None
) -> frozenset[int]:
    names = names or {}
    result: set[int] = set()
    for part in text.split(","):
        if not part:
            raise CronError(f"empty list item in {field} field")
        step = 1
        if "/" in part:
            base, _, step_text = part.partition("/")
            if not step_text.isdigit() or int(step_text) == 0:
                raise CronError(f"invalid step {step_text!r} in {field} field")
            step = int(step_text)
        else:
            base = part
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a, _, b = base.partition("-")
            start = _parse_value(a, names, lo, hi, field)
            end = _parse_value(b, names, lo, hi, field)
            if start > end:
                raise CronError(f"invalid range {base!r} in {field} field")
        else:
            start = _parse_value(base, names, lo, hi, field)
            # "5/15" means "5-max/15" in Vixie cron.
            end = hi if "/" in part else start
        result.update(range(start, end + 1, step))
    return frozenset(result)


@dataclass(frozen=True)
class CronExpression:
    """A parsed cron expression. Create instances with :meth:`parse`."""

    source: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0 = Sunday
    dom_restricted: bool
    dow_restricted: bool

    @classmethod
    def parse(cls, expression: str) -> CronExpression:
        source = expression.strip()
        text = MACROS.get(source.lower(), source)
        if text.startswith("@"):
            raise CronError(f"unknown macro: {source!r}")
        fields = text.split()
        if len(fields) != 5:
            raise CronError(f"expected 5 fields, got {len(fields)}: {source!r}")
        minute, hour, dom, month, dow = fields
        weekdays = _parse_field(dow, 0, 7, "day-of-week", DOW_NAMES)
        if 7 in weekdays:
            weekdays = (weekdays - {7}) | {0}
        return cls(
            source=source,
            minutes=_parse_field(minute, 0, 59, "minute"),
            hours=_parse_field(hour, 0, 23, "hour"),
            days=_parse_field(dom, 1, 31, "day-of-month"),
            months=_parse_field(month, 1, 12, "month", MONTH_NAMES),
            weekdays=weekdays,
            dom_restricted=not dom.startswith("*"),
            dow_restricted=not dow.startswith("*"),
        )

    def _day_matches(self, dt: datetime) -> bool:
        dom_ok = dt.day in self.days
        dow_ok = (dt.isoweekday() % 7) in self.weekdays
        if self.dom_restricted and self.dow_restricted:
            return dom_ok or dow_ok
        return dom_ok and dow_ok

    def matches(self, dt: datetime) -> bool:
        """Return True if the wall-clock minute of *dt* matches the expression."""
        return (
            dt.minute in self.minutes
            and dt.hour in self.hours
            and dt.month in self.months
            and self._day_matches(dt)
        )

    def next_after(self, when: datetime, tz: tzinfo) -> datetime:
        """Return the first matching time strictly after *when*.

        *when* must be timezone-aware. The search runs on wall-clock time in *tz*,
        so "0 2 * * *" means 02:00 local time. The result is returned in UTC.
        Wall-clock times skipped by a DST jump are skipped, like most cron daemons.
        """
        if when.tzinfo is None:
            raise ValueError("next_after() requires a timezone-aware datetime")
        local = when.astimezone(tz).replace(tzinfo=None, second=0, microsecond=0)
        candidate = local + timedelta(minutes=1)
        limit = local + timedelta(days=_MAX_DAYS)
        while candidate <= limit:
            if candidate.month not in self.months or not self._day_matches(candidate):
                candidate = (candidate + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if candidate.hour not in self.hours:
                candidate = (candidate + timedelta(hours=1)).replace(minute=0)
                continue
            if candidate.minute not in self.minutes:
                candidate += timedelta(minutes=1)
                continue
            aware = candidate.replace(tzinfo=tz)
            # Drop non-existent local times (spring-forward gap).
            roundtrip = aware.astimezone(ZoneInfo("UTC")).astimezone(tz).replace(tzinfo=None)
            if roundtrip != candidate:
                candidate += timedelta(minutes=1)
                continue
            return aware.astimezone(ZoneInfo("UTC"))
        raise CronError(f"expression never matches: {self.source!r}")
