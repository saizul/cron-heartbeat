"""Core service: records pings, detects status flips and dispatches alerts."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable, Sequence
from datetime import datetime

from .config import Settings
from .models import Check, CheckStatus, Ping, PingKind, compute_status, utcnow
from .notify import Event, Notifier, send_all
from .store import Store

__all__ = ["Dispatcher", "Monitor", "SyncDispatcher", "ThreadDispatcher"]

log = logging.getLogger("cron_heartbeat.monitor")

# Statuses that trigger an alert when entered, and the statuses that count as
# "previously alerted" for sending a recovery.
ALERT_ON = frozenset({CheckStatus.DOWN})


class Dispatcher:
    def submit(self, event: Event, channels: Sequence[str]) -> None:  # pragma: no cover
        raise NotImplementedError

    def close(self) -> None:
        """Flush and stop."""


class SyncDispatcher(Dispatcher):
    """Send alerts inline. Used by tests and the ``test-alert`` CLI command."""

    def __init__(self, notifiers: Sequence[Notifier], **send_kwargs: object) -> None:
        self.notifiers = list(notifiers)
        self.send_kwargs = send_kwargs
        self.results: list[dict[str, str]] = []

    def submit(self, event: Event, channels: Sequence[str]) -> None:
        self.results.append(send_all(self.notifiers, event, channels, **self.send_kwargs))  # type: ignore[arg-type]


class ThreadDispatcher(Dispatcher):
    """Send alerts from a background thread so pings return immediately."""

    def __init__(self, notifiers: Sequence[Notifier]) -> None:
        self.notifiers = list(notifiers)
        self._queue: queue.Queue[tuple[Event, Sequence[str]] | None] = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="alerts", daemon=True)
        self._thread.start()

    def submit(self, event: Event, channels: Sequence[str]) -> None:
        self._queue.put((event, channels))

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            event, channels = item
            try:
                send_all(self.notifiers, event, channels)
            except Exception:  # pragma: no cover - defensive
                log.exception("alert dispatch crashed")

    def close(self) -> None:
        self._queue.put(None)
        self._thread.join(timeout=30)


class Monitor:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        dispatcher: Dispatcher,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.store = store
        self.settings = settings
        self.dispatcher = dispatcher
        self.clock = clock
        self._stop = threading.Event()
        # Serialises evaluation so the sweeper and a ping can't both alert on one flip.
        self._eval_lock = threading.Lock()

    # -- pings ------------------------------------------------------------

    def ping(
        self,
        check: Check,
        kind: PingKind,
        *,
        exit_status: int | None = None,
        remote_addr: str = "",
        user_agent: str = "",
        body: str = "",
        duration: float | None = None,
    ) -> Check:
        if exit_status is not None:
            kind = PingKind.SUCCESS if exit_status == 0 else PingKind.FAIL
        ping = Ping(
            check_id=check.id,
            kind=kind,
            created_at=self.clock(),
            exit_status=exit_status,
            duration=duration,
            remote_addr=remote_addr[:64],
            user_agent=user_agent[:200],
            body=body[: self.settings.max_body_bytes],
        )
        updated = self.store.record_ping(ping, self.settings.ping_retention)
        detail = ""
        if kind == PingKind.FAIL:
            detail = f"exit status {exit_status}" if exit_status is not None else "failure ping"
        self.evaluate(updated, detail=detail)
        return updated

    # -- evaluation ---------------------------------------------------------

    def evaluate(self, check: Check, *, detail: str = "") -> CheckStatus:
        """Compare live status with the last stored one and alert on flips."""
        with self._eval_lock:
            fresh = self.store.get_check(check.id)
            if fresh is None:  # deleted meanwhile
                return check.status
            return self._evaluate_locked(fresh, detail)

    def _evaluate_locked(self, check: Check, detail: str) -> CheckStatus:
        now = self.clock()
        new = compute_status(check, now)
        old = check.status
        if new == old:
            return new
        # LATE is a soft state: store it (it shows on the status page) but
        # never alert on it, and don't let it reset an outstanding DOWN.
        if new == CheckStatus.LATE and old == CheckStatus.DOWN:
            return new
        self.store.record_flip(check.id, old, new)
        if new in ALERT_ON or (new == CheckStatus.UP and old in ALERT_ON):
            if new == CheckStatus.DOWN and not detail:
                detail = "job did not finish in time" if check.running else "no ping received"
            event = Event.from_check(
                check, old, new, detail=detail, base_url=self.settings.base_url
            )
            log.info("check %s (%s): %s -> %s", check.id, check.name, old.value, new.value)
            self.dispatcher.submit(event, check.channels)
        return new

    def sweep(self) -> int:
        """Evaluate every check once. Returns how many flipped."""
        flipped = 0
        for check in self.store.list_checks():
            before = check.status
            try:
                after = self.evaluate(check)
            except Exception:
                log.exception("failed to evaluate check %s", check.id)
                continue
            if after != before:
                flipped += 1
        return flipped

    def run_forever(self) -> None:
        while not self._stop.wait(self.settings.sweep_interval):
            self.sweep()

    def start_background(self) -> threading.Thread:
        thread = threading.Thread(target=self.run_forever, name="sweeper", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._stop.set()
        self.dispatcher.close()
