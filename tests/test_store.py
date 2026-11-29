from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from cron_heartbeat.models import CheckStatus, Ping, PingKind
from cron_heartbeat.store import Store, StoreError

T0 = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def test_create_and_get(store: Store) -> None:
    c = store.create_check({"name": "a", "slug": "a-job", "tags": ["x"]}, timeout=60, grace=5)
    assert store.get_check(c.id) == c
    got = store.get_check("a-job")
    assert got is not None and got.id == c.id
    assert got.tags == ["x"] and got.timeout == 60


def test_duplicate_slug(store: Store) -> None:
    store.create_check({"name": "a", "slug": "dup"}, timeout=60, grace=5)
    with pytest.raises(StoreError):
        store.create_check({"name": "b", "slug": "dup"}, timeout=60, grace=5)


def test_list_and_filter_by_tag(store: Store) -> None:
    store.create_check({"name": "b", "tags": ["prod"]}, timeout=60, grace=5)
    store.create_check({"name": "a"}, timeout=60, grace=5)
    assert [c.name for c in store.list_checks()] == ["a", "b"]
    assert [c.name for c in store.list_checks(tag="prod")] == ["b"]


def test_update(store: Store) -> None:
    c = store.create_check({"name": "a"}, timeout=60, grace=5)
    updated = store.update_check(c.id, {"name": "renamed", "paused": True, "tags": ["t"]})
    assert updated is not None
    assert updated.name == "renamed" and updated.paused and updated.tags == ["t"]
    with pytest.raises(ValueError):
        store.update_check(c.id, {"id": "nope"})


def test_delete_cascades(store: Store) -> None:
    c = store.create_check({"name": "a"}, timeout=60, grace=5)
    store.record_ping(Ping(c.id, PingKind.SUCCESS, T0), retention=10)
    assert store.delete_check(c.id)
    assert store.get_check(c.id) is None
    assert store.list_pings(c.id) == []
    assert not store.delete_check(c.id)


def test_record_ping_updates_check(store: Store) -> None:
    c = store.create_check({"name": "a"}, timeout=60, grace=5)
    store.record_ping(Ping(c.id, PingKind.START, T0), retention=10)
    after = store.record_ping(Ping(c.id, PingKind.SUCCESS, T0 + timedelta(seconds=42)), 10)
    assert after.last_ping_at == T0 + timedelta(seconds=42)
    assert after.last_duration == pytest.approx(42)
    assert after.n_pings == 2
    assert not after.running
    pings = store.list_pings(c.id)
    assert [p.kind for p in pings] == [PingKind.SUCCESS, PingKind.START]
    assert pings[0].duration == pytest.approx(42)


def test_log_ping_does_not_change_last_ping(store: Store) -> None:
    c = store.create_check({"name": "a"}, timeout=60, grace=5)
    after = store.record_ping(Ping(c.id, PingKind.LOG, T0, body="hello"), retention=10)
    assert after.last_ping_at is None
    assert store.list_pings(c.id)[0].body == "hello"


def test_retention(store: Store) -> None:
    c = store.create_check({"name": "a"}, timeout=60, grace=5)
    for i in range(7):
        store.record_ping(Ping(c.id, PingKind.SUCCESS, T0 + timedelta(minutes=i)), retention=3)
    assert len(store.list_pings(c.id, limit=100)) == 3


def test_record_ping_unknown_check(store: Store) -> None:
    with pytest.raises(StoreError):
        store.record_ping(Ping("missing", PingKind.SUCCESS, T0), retention=3)


def test_flips(store: Store) -> None:
    c = store.create_check({"name": "a"}, timeout=60, grace=5)
    store.record_flip(c.id, CheckStatus.UP, CheckStatus.DOWN)
    got = store.get_check(c.id)
    assert got is not None and got.status == CheckStatus.DOWN
    assert store.list_flips(c.id)[0]["new_status"] == "down"


def test_persists_across_connections(settings, store: Store) -> None:  # type: ignore[no-untyped-def]
    c = store.create_check({"name": "a"}, timeout=60, grace=5)
    other = Store(settings.db_path)
    try:
        assert other.get_check(c.id) is not None
    finally:
        other.close()
