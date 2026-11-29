"""SQLite storage. One connection guarded by a lock: simple and safe for the
modest write rate of a heartbeat monitor."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from .models import Check, CheckStatus, Ping, PingKind, utcnow

__all__ = ["Store", "StoreError"]

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS checks (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    slug TEXT UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    timeout INTEGER NOT NULL,
    grace INTEGER NOT NULL,
    schedule TEXT,
    tz TEXT NOT NULL DEFAULT 'UTC',
    channels TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'new',
    paused INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_ping_at TEXT,
    last_start_at TEXT,
    last_kind TEXT,
    last_duration REAL,
    n_pings INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS pings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id TEXT NOT NULL REFERENCES checks(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    created_at TEXT NOT NULL,
    exit_status INTEGER,
    duration REAL,
    remote_addr TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS pings_check_idx ON pings(check_id, id);
CREATE TABLE IF NOT EXISTS flips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id TEXT NOT NULL REFERENCES checks(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    old_status TEXT NOT NULL,
    new_status TEXT NOT NULL
);
"""


class StoreError(RuntimeError):
    """Raised for storage-level conflicts (e.g. duplicate slug)."""


def _ts(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat() if dt else None


def _dt(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


def _row_to_check(row: sqlite3.Row) -> Check:
    created = _dt(row["created_at"])
    assert created is not None
    return Check(
        id=row["id"],
        name=row["name"],
        slug=row["slug"],
        description=row["description"],
        tags=json.loads(row["tags"]),
        timeout=row["timeout"],
        grace=row["grace"],
        schedule=row["schedule"],
        tz=row["tz"],
        channels=json.loads(row["channels"]),
        status=CheckStatus(row["status"]),
        paused=bool(row["paused"]),
        created_at=created,
        last_ping_at=_dt(row["last_ping_at"]),
        last_start_at=_dt(row["last_start_at"]),
        last_kind=PingKind(row["last_kind"]) if row["last_kind"] else None,
        last_duration=row["last_duration"],
        n_pings=row["n_pings"],
    )


class Store:
    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(SCHEMA)
        self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    # -- checks -----------------------------------------------------------

    def create_check(self, fields: dict[str, Any], *, timeout: int, grace: int) -> Check:
        check = Check(
            id=str(uuid.uuid4()),
            name=fields["name"],
            slug=fields.get("slug"),
            description=fields.get("description", ""),
            tags=fields.get("tags", []),
            timeout=fields.get("timeout", timeout),
            grace=fields.get("grace", grace),
            schedule=fields.get("schedule"),
            tz=fields.get("tz", "UTC"),
            channels=fields.get("channels", []),
        )
        try:
            with self._tx() as c:
                c.execute(
                    "INSERT INTO checks (id, name, slug, description, tags, timeout, grace,"
                    " schedule, tz, channels, status, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        check.id,
                        check.name,
                        check.slug,
                        check.description,
                        json.dumps(check.tags),
                        check.timeout,
                        check.grace,
                        check.schedule,
                        check.tz,
                        json.dumps(check.channels),
                        check.status.value,
                        _ts(check.created_at),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise StoreError(f"slug already in use: {check.slug!r}") from exc
        return check

    def get_check(self, key: str) -> Check | None:
        """Look a check up by id (UUID) or slug."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM checks WHERE id = ? OR slug = ?", (key, key)
            ).fetchone()
        return _row_to_check(row) if row else None

    def list_checks(self, tag: str | None = None) -> list[Check]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM checks ORDER BY name, created_at").fetchall()
        checks = [_row_to_check(r) for r in rows]
        if tag:
            checks = [c for c in checks if tag in c.tags]
        return checks

    def update_check(self, check_id: str, fields: dict[str, Any]) -> Check | None:
        columns = {
            "name",
            "slug",
            "description",
            "tags",
            "timeout",
            "grace",
            "schedule",
            "tz",
            "channels",
            "paused",
            "status",
        }
        values: list[Any] = []
        sets: list[str] = []
        for key, value in fields.items():
            if key not in columns:
                raise ValueError(f"cannot update column {key!r}")
            if key in {"tags", "channels"}:
                value = json.dumps(value)
            elif key == "paused":
                value = int(bool(value))
            elif key == "status":
                value = CheckStatus(value).value
            sets.append(f"{key} = ?")
            values.append(value)
        if sets:
            try:
                with self._tx() as c:
                    c.execute(
                        f"UPDATE checks SET {', '.join(sets)} WHERE id = ?",  # noqa: S608
                        (*values, check_id),
                    )
            except sqlite3.IntegrityError as exc:
                raise StoreError(f"slug already in use: {fields.get('slug')!r}") from exc
        return self.get_check(check_id)

    def delete_check(self, check_id: str) -> bool:
        with self._tx() as c:
            cur = c.execute("DELETE FROM checks WHERE id = ?", (check_id,))
        return cur.rowcount > 0

    # -- pings ------------------------------------------------------------

    def record_ping(self, ping: Ping, retention: int) -> Check:
        """Store a ping, update the check's last-* fields and return the new check."""
        with self._tx() as c:
            row = c.execute("SELECT * FROM checks WHERE id = ?", (ping.check_id,)).fetchone()
            if row is None:
                raise StoreError(f"no such check: {ping.check_id}")
            check = _row_to_check(row)
            duration = ping.duration
            if ping.kind in (PingKind.SUCCESS, PingKind.FAIL):
                if duration is None and check.running and check.last_start_at is not None:
                    duration = max(0.0, (ping.created_at - check.last_start_at).total_seconds())
                c.execute(
                    "UPDATE checks SET last_ping_at = ?, last_kind = ?, last_duration = ?,"
                    " n_pings = n_pings + 1 WHERE id = ?",
                    (_ts(ping.created_at), ping.kind.value, duration, ping.check_id),
                )
            elif ping.kind == PingKind.START:
                c.execute(
                    "UPDATE checks SET last_start_at = ?, n_pings = n_pings + 1 WHERE id = ?",
                    (_ts(ping.created_at), ping.check_id),
                )
            else:
                c.execute("UPDATE checks SET n_pings = n_pings + 1 WHERE id = ?", (ping.check_id,))
            c.execute(
                "INSERT INTO pings (check_id, kind, created_at, exit_status, duration,"
                " remote_addr, user_agent, body) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ping.check_id,
                    ping.kind.value,
                    _ts(ping.created_at),
                    ping.exit_status,
                    duration,
                    ping.remote_addr,
                    ping.user_agent,
                    ping.body,
                ),
            )
            c.execute(
                "DELETE FROM pings WHERE check_id = ? AND id NOT IN"
                " (SELECT id FROM pings WHERE check_id = ? ORDER BY id DESC LIMIT ?)",
                (ping.check_id, ping.check_id, retention),
            )
            row = c.execute("SELECT * FROM checks WHERE id = ?", (ping.check_id,)).fetchone()
        return _row_to_check(row)

    def list_pings(self, check_id: str, limit: int = 50) -> list[Ping]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM pings WHERE check_id = ? ORDER BY id DESC LIMIT ?",
                (check_id, limit),
            ).fetchall()
        result = []
        for r in rows:
            created = _dt(r["created_at"])
            assert created is not None
            result.append(
                Ping(
                    id=r["id"],
                    check_id=r["check_id"],
                    kind=PingKind(r["kind"]),
                    created_at=created,
                    exit_status=r["exit_status"],
                    duration=r["duration"],
                    remote_addr=r["remote_addr"],
                    user_agent=r["user_agent"],
                    body=r["body"],
                )
            )
        return result

    # -- flips ------------------------------------------------------------

    def record_flip(self, check_id: str, old: CheckStatus, new: CheckStatus) -> None:
        with self._tx() as c:
            c.execute("UPDATE checks SET status = ? WHERE id = ?", (new.value, check_id))
            c.execute(
                "INSERT INTO flips (check_id, created_at, old_status, new_status)"
                " VALUES (?, ?, ?, ?)",
                (check_id, _ts(utcnow()), old.value, new.value),
            )

    def list_flips(self, check_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT created_at, old_status, new_status FROM flips WHERE check_id = ?"
                " ORDER BY id DESC LIMIT ?",
                (check_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def ping_db(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT 1").fetchone()
            return bool(row[0] == 1)
