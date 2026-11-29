from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from cron_heartbeat.cronexpr import CronError, CronExpression, load_timezone

UTCZ = ZoneInfo("UTC")


def nxt(expr: str, when: datetime, tz: str = "UTC") -> datetime:
    return CronExpression.parse(expr).next_after(when, ZoneInfo(tz))


def at(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)  # type: ignore[misc]


def test_every_minute() -> None:
    assert nxt("* * * * *", at(2026, 1, 1, 10, 0, 30)) == at(2026, 1, 1, 10, 1)


def test_next_is_strictly_after() -> None:
    assert nxt("0 3 * * *", at(2026, 1, 1, 3, 0)) == at(2026, 1, 2, 3, 0)


def test_daily_at_time() -> None:
    assert nxt("30 2 * * *", at(2026, 1, 1, 1, 0)) == at(2026, 1, 1, 2, 30)


def test_step_minutes() -> None:
    assert nxt("*/15 * * * *", at(2026, 1, 1, 10, 16)) == at(2026, 1, 1, 10, 30)


def test_range_with_step() -> None:
    expr = CronExpression.parse("0 8-18/2 * * *")
    assert expr.hours == frozenset({8, 10, 12, 14, 16, 18})


def test_value_with_step_means_open_range() -> None:
    assert CronExpression.parse("5/20 * * * *").minutes == frozenset({5, 25, 45})


def test_lists() -> None:
    assert CronExpression.parse("0,15,45 * * * *").minutes == frozenset({0, 15, 45})


def test_month_and_day_names() -> None:
    expr = CronExpression.parse("0 0 * jan-mar mon-fri")
    assert expr.months == frozenset({1, 2, 3})
    assert expr.weekdays == frozenset({1, 2, 3, 4, 5})


def test_sunday_as_seven() -> None:
    assert CronExpression.parse("0 0 * * 7").weekdays == frozenset({0})


def test_weekday_only() -> None:
    # 2026-01-01 is a Thursday; next Monday is the 5th.
    assert nxt("0 9 * * 1", at(2026, 1, 1, 12)) == at(2026, 1, 5, 9)


def test_dom_or_dow_semantics() -> None:
    # "1st of month OR Friday": from Thu 2026-01-01 noon -> Fri 2026-01-02.
    assert nxt("0 0 1 * 5", at(2026, 1, 1, 12)) == at(2026, 1, 2, 0)


def test_macros() -> None:
    assert nxt("@hourly", at(2026, 1, 1, 10, 5)) == at(2026, 1, 1, 11)
    assert nxt("@daily", at(2026, 1, 1, 10)) == at(2026, 1, 2)
    assert nxt("@weekly", at(2026, 1, 1)) == at(2026, 1, 4)
    assert nxt("@monthly", at(2026, 1, 15)) == at(2026, 2, 1)
    assert nxt("@yearly", at(2026, 6, 1)) == at(2027, 1, 1)


def test_leap_day() -> None:
    assert nxt("0 0 29 2 *", at(2026, 3, 1)) == at(2028, 2, 29)


def test_timezone_wall_clock() -> None:
    # 03:00 in Dhaka (UTC+6) is 21:00 UTC the previous day.
    assert nxt("0 3 * * *", at(2026, 1, 1, 0), "Asia/Dhaka") == at(2026, 1, 1, 21)


def test_dst_gap_is_skipped() -> None:
    # 2026-03-08 02:30 does not exist in New York; next valid is the 9th 02:30 EDT.
    result = nxt("30 2 * * *", at(2026, 3, 8, 5), "America/New_York")
    assert result == at(2026, 3, 9, 6, 30)


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValueError):
        CronExpression.parse("* * * * *").next_after(datetime(2026, 1, 1), UTCZ)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "* * * *",
        "* * * * * *",
        "60 * * * *",
        "* 24 * * *",
        "* * 0 * *",
        "* * * 13 *",
        "*/0 * * * *",
        "5-1 * * * *",
        "a * * * *",
        "1,,2 * * * *",
        "@reboot",
        "* * * foo *",
    ],
)
def test_invalid_expressions(bad: str) -> None:
    with pytest.raises(CronError):
        CronExpression.parse(bad)


def test_never_matching_expression() -> None:
    with pytest.raises(CronError, match="never matches"):
        nxt("0 0 31 2 *", at(2026, 1, 1))


def test_matches() -> None:
    expr = CronExpression.parse("30 4 * * *")
    assert expr.matches(datetime(2026, 1, 1, 4, 30))
    assert not expr.matches(datetime(2026, 1, 1, 4, 31))


def test_load_timezone() -> None:
    assert str(load_timezone("Asia/Dhaka")) == "Asia/Dhaka"
    with pytest.raises(CronError):
        load_timezone("Mars/Olympus")
