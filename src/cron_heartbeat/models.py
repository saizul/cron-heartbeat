"""Domain model and the status state machine."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from .cronexpr import CronError, CronExpression, load_timezone

__all__ = [
    "Check",
    "CheckStatus",
    "Ping",
    "PingKind",
    "ValidationError",
    "compute_status",
    "next_due",
    "validate_check_fields",
]

NAME_MAX = 100
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
CHANNELS = frozenset({"telegram", "email", "slack", "discord", "webhook"})


class ValidationError(ValueError):
    """Raised when user-supplied check data is invalid."""


class CheckStatus(StrEnum):
    NEW = "new"  # never pinged
    UP = "up"  # last run succeeded and the next one is not due yet
    LATE = "late"  # next run is overdue but still inside the grace period
    DOWN = "down"  # failed, or missed the grace period
    PAUSED = "paused"  # monitoring switched off


class PingKind(StrEnum):
    SUCCESS = "success"
    START = "start"
    FAIL = "fail"
    LOG = "log"


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class Check:
    id: str
    name: str
    slug: str | None = None
    description: str = ""
    tags: list[str] = field(default_factory=list)
    timeout: int = 86400  # seconds between expected pings (simple schedule)
    grace: int = 3600  # seconds of tolerance after a ping was due
    schedule: str | None = None  # cron expression; overrides timeout when set
    tz: str = "UTC"
    channels: list[str] = field(default_factory=list)  # empty = all configured
    status: CheckStatus = CheckStatus.NEW  # last *notified* status
    paused: bool = False
    created_at: datetime = field(default_factory=utcnow)
    last_ping_at: datetime | None = None  # last success or fail
    last_start_at: datetime | None = None
    last_kind: PingKind | None = None
    last_duration: float | None = None
    n_pings: int = 0

    @property
    def running(self) -> bool:
        if self.last_start_at is None:
            return False
        return self.last_ping_at is None or self.last_start_at > self.last_ping_at

    def to_dict(self, now: datetime | None = None, base_url: str = "") -> dict[str, Any]:
        now = now or utcnow()
        due = next_due(self)
        return {
            "id": self.id,
            "name": self.name,
            "slug": self.slug,
            "description": self.description,
            "tags": list(self.tags),
            "timeout": self.timeout,
            "grace": self.grace,
            "schedule": self.schedule,
            "tz": self.tz,
            "channels": list(self.channels),
            "status": compute_status(self, now).value,
            "paused": self.paused,
            "running": self.running,
            "created_at": _iso(self.created_at),
            "last_ping_at": _iso(self.last_ping_at),
            "last_start_at": _iso(self.last_start_at),
            "last_kind": self.last_kind.value if self.last_kind else None,
            "last_duration": self.last_duration,
            "next_due_at": _iso(due),
            "n_pings": self.n_pings,
            "ping_url": f"{base_url}/ping/{self.id}" if base_url else f"/ping/{self.id}",
        }


@dataclass(frozen=True)
class Ping:
    check_id: str
    kind: PingKind
    created_at: datetime
    exit_status: int | None = None
    duration: float | None = None
    remote_addr: str = ""
    user_agent: str = ""
    body: str = ""
    id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind.value,
            "created_at": _iso(self.created_at),
            "exit_status": self.exit_status,
            "duration": self.duration,
            "remote_addr": self.remote_addr,
            "user_agent": self.user_agent,
            "body": self.body,
        }


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z") if dt else None


def next_due(check: Check) -> datetime | None:
    """When the next success ping is expected, or None if never pinged."""
    if check.last_ping_at is None:
        return None
    if check.schedule:
        expr = CronExpression.parse(check.schedule)
        return expr.next_after(check.last_ping_at, load_timezone(check.tz))
    return check.last_ping_at + timedelta(seconds=check.timeout)


def compute_status(check: Check, now: datetime) -> CheckStatus:
    """Derive the live status of *check* at time *now*.

    Rules, in order:

    1. paused checks are ``paused``;
    2. a job that sent ``/start`` and has not finished within ``grace`` is ``down``;
    3. a check whose last ping was a failure is ``down``;
    4. never pinged: ``new``;
    5. past ``due + grace``: ``down``; past ``due``: ``late``; otherwise ``up``.
    """
    if check.paused:
        return CheckStatus.PAUSED
    if (
        check.running
        and check.last_start_at is not None
        and now > check.last_start_at + timedelta(seconds=check.grace)
    ):
        return CheckStatus.DOWN
    if check.last_kind == PingKind.FAIL:
        return CheckStatus.DOWN
    due = next_due(check)
    if due is None:
        return CheckStatus.NEW
    if now > due + timedelta(seconds=check.grace):
        return CheckStatus.DOWN
    if now > due:
        return CheckStatus.LATE
    return CheckStatus.UP


def validate_check_fields(data: dict[str, Any], *, partial: bool = False) -> dict[str, Any]:
    """Validate and normalise user input for creating or updating a check."""
    allowed = {
        "name",
        "slug",
        "description",
        "tags",
        "timeout",
        "grace",
        "schedule",
        "tz",
        "channels",
    }
    unknown = set(data) - allowed
    if unknown:
        raise ValidationError(f"unknown field(s): {', '.join(sorted(unknown))}")
    out: dict[str, Any] = {}
    if "name" in data or not partial:
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValidationError("name is required and must be a non-empty string")
        if len(name) > NAME_MAX:
            raise ValidationError(f"name must be at most {NAME_MAX} characters")
        out["name"] = name.strip()
    if "slug" in data:
        slug = data["slug"]
        if slug is not None and (not isinstance(slug, str) or not SLUG_RE.match(slug)):
            raise ValidationError("slug must match [a-z0-9][a-z0-9_-]{0,63}")
        out["slug"] = slug
    if "description" in data:
        if not isinstance(data["description"], str):
            raise ValidationError("description must be a string")
        out["description"] = data["description"][:1000]
    for key in ("tags", "channels"):
        if key in data:
            value = data[key]
            if isinstance(value, str):
                value = [v for v in value.replace(",", " ").split() if v]
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ValidationError(f"{key} must be a list of strings")
            out[key] = value
    if "channels" in out:
        bad = set(out["channels"]) - CHANNELS
        if bad:
            raise ValidationError(
                f"unknown channel(s): {', '.join(sorted(bad))}; "
                f"valid: {', '.join(sorted(CHANNELS))}"
            )
    for key, minimum in (("timeout", 60), ("grace", 0)):
        if key in data:
            value = data[key]
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValidationError(f"{key} must be an integer number of seconds")
            if value < minimum or value > 366 * 86400:
                raise ValidationError(f"{key} must be between {minimum} and {366 * 86400}")
            out[key] = value
    if "tz" in data:
        if not isinstance(data["tz"], str):
            raise ValidationError("tz must be a string")
        try:
            load_timezone(data["tz"])
        except CronError as exc:
            raise ValidationError(str(exc)) from exc
        out["tz"] = data["tz"]
    if "schedule" in data:
        schedule = data["schedule"]
        if schedule in (None, ""):
            out["schedule"] = None
        else:
            if not isinstance(schedule, str):
                raise ValidationError("schedule must be a cron expression string")
            try:
                expr = CronExpression.parse(schedule)
                expr.next_after(utcnow(), load_timezone(out.get("tz", "UTC")))
            except CronError as exc:
                raise ValidationError(f"invalid schedule: {exc}") from exc
            out["schedule"] = expr.source
    return out
