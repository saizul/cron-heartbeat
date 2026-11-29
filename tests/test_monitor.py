from __future__ import annotations

from cron_heartbeat.models import CheckStatus, PingKind
from cron_heartbeat.monitor import Monitor, SyncDispatcher, ThreadDispatcher
from cron_heartbeat.notify import Event

from .conftest import Clock, FakeNotifier


def add(monitor: Monitor, **fields: object):  # type: ignore[no-untyped-def]
    data = {"name": "job", **fields}
    return monitor.store.create_check(data, timeout=3600, grace=600)


def test_success_ping_marks_up_without_alert(monitor: Monitor, notifier: FakeNotifier) -> None:
    c = add(monitor)
    updated = monitor.ping(c, PingKind.SUCCESS)
    assert updated.last_kind == PingKind.SUCCESS
    stored = monitor.store.get_check(c.id)
    assert stored is not None and stored.status == CheckStatus.UP
    assert notifier.events == []


def test_missed_ping_alerts_once(monitor: Monitor, notifier: FakeNotifier, clock: Clock) -> None:
    c = add(monitor)
    monitor.ping(c, PingKind.SUCCESS)
    clock.advance(minutes=65)
    assert monitor.sweep() == 1  # up -> late (no alert)
    assert notifier.events == []
    clock.advance(minutes=10)
    assert monitor.sweep() == 1  # late -> down
    assert monitor.sweep() == 0
    assert len(notifier.events) == 1
    assert notifier.events[0].new_status == CheckStatus.DOWN
    assert notifier.events[0].detail == "no ping received"


def test_recovery_alert(monitor: Monitor, notifier: FakeNotifier, clock: Clock) -> None:
    c = add(monitor)
    monitor.ping(c, PingKind.SUCCESS)
    clock.advance(hours=2)
    monitor.sweep()
    c2 = monitor.store.get_check(c.id)
    assert c2 is not None
    monitor.ping(c2, PingKind.SUCCESS)
    assert [e.new_status for e in notifier.events] == [CheckStatus.DOWN, CheckStatus.UP]
    assert notifier.events[1].is_recovery


def test_fail_ping_alerts_immediately(monitor: Monitor, notifier: FakeNotifier) -> None:
    c = add(monitor)
    monitor.ping(c, PingKind.SUCCESS, exit_status=3)
    assert len(notifier.events) == 1
    assert notifier.events[0].detail == "exit status 3"


def test_exit_zero_is_success(monitor: Monitor, notifier: FakeNotifier) -> None:
    c = add(monitor)
    updated = monitor.ping(c, PingKind.FAIL, exit_status=0)
    assert updated.last_kind == PingKind.SUCCESS
    assert notifier.events == []


def test_new_check_never_alerts(monitor: Monitor, notifier: FakeNotifier, clock: Clock) -> None:
    add(monitor)
    clock.advance(days=30)
    assert monitor.sweep() == 0
    assert notifier.events == []


def test_started_job_that_hangs(monitor: Monitor, notifier: FakeNotifier, clock: Clock) -> None:
    c = add(monitor)
    monitor.ping(c, PingKind.SUCCESS)
    clock.advance(minutes=5)
    c = monitor.store.get_check(c.id)
    assert c is not None
    monitor.ping(c, PingKind.START)
    clock.advance(minutes=11)
    monitor.sweep()
    assert notifier.events[-1].detail == "job did not finish in time"


def test_paused_check_does_not_alert(
    monitor: Monitor, notifier: FakeNotifier, clock: Clock
) -> None:
    c = add(monitor)
    monitor.ping(c, PingKind.SUCCESS)
    monitor.store.update_check(c.id, {"paused": True})
    clock.advance(days=3)
    monitor.sweep()
    assert notifier.events == []


def test_channel_filter(store, settings, clock) -> None:  # type: ignore[no-untyped-def]
    slack, email = FakeNotifier("slack"), FakeNotifier("email")
    monitor = Monitor(store, settings, SyncDispatcher([slack, email], retries=0), clock=clock)
    c = add(monitor, channels=["email"])
    monitor.ping(c, PingKind.FAIL)
    assert slack.events == [] and len(email.events) == 1


def test_start_while_down_stays_down(
    monitor: Monitor, notifier: FakeNotifier, clock: Clock
) -> None:
    c = add(monitor)
    monitor.ping(c, PingKind.FAIL)
    c = monitor.store.get_check(c.id)
    assert c is not None and c.status == CheckStatus.DOWN
    # a /start while down keeps it down; no duplicate alert
    monitor.ping(c, PingKind.START)
    assert len(notifier.events) == 1


def test_thread_dispatcher_delivers() -> None:
    n = FakeNotifier()
    d = ThreadDispatcher([n])
    event = Event("id", "job", CheckStatus.UP, CheckStatus.DOWN)
    d.submit(event, [])
    d.close()
    assert n.events == [event]


def test_body_is_truncated(monitor: Monitor) -> None:
    c = add(monitor)
    monitor.ping(c, PingKind.LOG, body="x" * 50_000)
    pings = monitor.store.list_pings(c.id)
    assert len(pings[0].body) == monitor.settings.max_body_bytes


def test_stale_object_does_not_double_alert(
    monitor: Monitor, notifier: FakeNotifier, clock: Clock
) -> None:
    c = add(monitor)
    monitor.ping(c, PingKind.SUCCESS)
    stale = monitor.store.get_check(c.id)
    assert stale is not None
    clock.advance(hours=3)
    monitor.evaluate(stale)
    monitor.evaluate(stale)  # same stale snapshot: the stored status wins
    assert len(notifier.events) == 1


def test_evaluate_deleted_check_is_noop(monitor: Monitor, notifier: FakeNotifier) -> None:
    c = add(monitor)
    monitor.store.delete_check(c.id)
    assert monitor.evaluate(c) == CheckStatus.NEW
    assert notifier.events == []
