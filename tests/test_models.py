from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from cron_heartbeat.models import (
    Check,
    CheckStatus,
    PingKind,
    ValidationError,
    compute_status,
    next_due,
    validate_check_fields,
)

T0 = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def make(**kw: object) -> Check:
    base: dict[str, object] = {"id": "c1", "name": "backup", "timeout": 3600, "grace": 600}
    base.update(kw)
    return Check(**base)  # type: ignore[arg-type]


def test_new_check_is_new() -> None:
    assert compute_status(make(), T0) == CheckStatus.NEW
    assert next_due(make()) is None


def test_up_late_down_progression() -> None:
    c = make(last_ping_at=T0, last_kind=PingKind.SUCCESS)
    assert compute_status(c, T0 + timedelta(minutes=30)) == CheckStatus.UP
    assert compute_status(c, T0 + timedelta(minutes=65)) == CheckStatus.LATE
    assert compute_status(c, T0 + timedelta(minutes=71)) == CheckStatus.DOWN


def test_boundary_is_inclusive() -> None:
    c = make(last_ping_at=T0, last_kind=PingKind.SUCCESS)
    assert compute_status(c, T0 + timedelta(seconds=3600)) == CheckStatus.UP
    assert compute_status(c, T0 + timedelta(seconds=4200)) == CheckStatus.LATE


def test_fail_ping_is_down() -> None:
    c = make(last_ping_at=T0, last_kind=PingKind.FAIL)
    assert compute_status(c, T0) == CheckStatus.DOWN


def test_paused_wins() -> None:
    c = make(last_ping_at=T0, last_kind=PingKind.FAIL, paused=True)
    assert compute_status(c, T0) == CheckStatus.PAUSED


def test_running_too_long_is_down() -> None:
    c = make(last_ping_at=T0, last_kind=PingKind.SUCCESS, last_start_at=T0 + timedelta(minutes=1))
    assert c.running
    assert compute_status(c, T0 + timedelta(minutes=5)) == CheckStatus.UP
    assert compute_status(c, T0 + timedelta(minutes=12)) == CheckStatus.DOWN


def test_start_before_last_ping_is_not_running() -> None:
    c = make(last_ping_at=T0, last_start_at=T0 - timedelta(minutes=1), last_kind=PingKind.SUCCESS)
    assert not c.running


def test_cron_schedule_due() -> None:
    c = make(
        schedule="0 3 * * *",
        last_ping_at=datetime(2026, 1, 15, 3, 1, tzinfo=UTC),
        last_kind=PingKind.SUCCESS,
    )
    assert next_due(c) == datetime(2026, 1, 16, 3, 0, tzinfo=UTC)
    assert compute_status(c, datetime(2026, 1, 16, 3, 5, tzinfo=UTC)) == CheckStatus.LATE
    assert compute_status(c, datetime(2026, 1, 16, 3, 11, tzinfo=UTC)) == CheckStatus.DOWN


def test_cron_schedule_respects_tz() -> None:
    c = make(schedule="0 3 * * *", tz="Asia/Dhaka", last_ping_at=T0, last_kind=PingKind.SUCCESS)
    assert next_due(c) == datetime(2026, 1, 15, 21, 0, tzinfo=UTC)


def test_to_dict_contains_ping_url() -> None:
    d = make().to_dict(T0, "https://hb.test")
    assert d["ping_url"] == "https://hb.test/ping/c1"
    assert d["status"] == "new"
    assert d["next_due_at"] is None


def test_validate_minimal() -> None:
    assert validate_check_fields({"name": " nightly "}) == {"name": "nightly"}


def test_validate_full() -> None:
    out = validate_check_fields(
        {
            "name": "db",
            "slug": "db-backup",
            "timeout": 3600,
            "grace": 0,
            "schedule": "@daily",
            "tz": "Europe/London",
            "tags": "prod, db",
            "channels": ["slack", "email"],
        }
    )
    assert out["tags"] == ["prod", "db"]
    assert out["schedule"] == "@daily"


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"name": ""},
        {"name": "x" * 101},
        {"name": "a", "slug": "Bad Slug"},
        {"name": "a", "timeout": 10},
        {"name": "a", "timeout": "60"},
        {"name": "a", "timeout": True},
        {"name": "a", "grace": -1},
        {"name": "a", "schedule": "bogus"},
        {"name": "a", "tz": "Nowhere/City"},
        {"name": "a", "channels": ["pager"]},
        {"name": "a", "tags": [1, 2]},
        {"name": "a", "extra": 1},
    ],
)
def test_validate_rejects(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        validate_check_fields(data)


def test_validate_partial_allows_missing_name() -> None:
    assert validate_check_fields({"grace": 30}, partial=True) == {"grace": 30}


def test_validate_clears_schedule() -> None:
    assert validate_check_fields({"schedule": ""}, partial=True) == {"schedule": None}
