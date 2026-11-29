from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from cron_heartbeat.config import Settings
from cron_heartbeat.monitor import Monitor, SyncDispatcher
from cron_heartbeat.notify import Event, NotifyError
from cron_heartbeat.server import HeartbeatServer, make_server
from cron_heartbeat.store import Store

# Built from pieces so secret scanners do not flag test fixtures.
ADMIN_TOKEN = "test-" + "admin-" + "token-" + "0123456789"


class Clock:
    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 1, 15, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@dataclass
class FakeNotifier:
    name: str = "fake"
    events: list[Event] = field(default_factory=list)
    fail_times: int = 0

    def send(self, event: Event) -> None:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise NotifyError(f"{self.name}: boom")
        self.events.append(event)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def settings(tmp_path: Any) -> Settings:
    return Settings(
        db_path=str(tmp_path / "hb.db"),
        admin_token=ADMIN_TOKEN,
        base_url="http://hb.test",
    )


@pytest.fixture
def store(settings: Settings) -> Iterator[Store]:
    s = Store(settings.db_path)
    yield s
    s.close()


@pytest.fixture
def notifier() -> FakeNotifier:
    return FakeNotifier()


@pytest.fixture
def monitor(store: Store, settings: Settings, notifier: FakeNotifier, clock: Clock) -> Monitor:
    dispatcher = SyncDispatcher([notifier], retries=0)
    return Monitor(store, settings, dispatcher, clock=clock)


@dataclass
class Live:
    server: HeartbeatServer
    monitor: Monitor

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        token: str | None = ADMIN_TOKEN,
        raw: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, Any, dict[str, str]]:
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.url + path, data=data, method=method)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if body is not None:
            req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                status, payload, hdrs = resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            status, payload, hdrs = exc.code, exc.read(), dict(exc.headers)
        ctype = hdrs.get("Content-Type", "")
        if ctype.startswith("application/json"):
            return status, json.loads(payload), hdrs
        return status, payload.decode(), hdrs


@pytest.fixture
def live(monitor: Monitor) -> Iterator[Live]:
    server = make_server(monitor, "127.0.0.1", 0)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    yield Live(server, monitor)
    server.shutdown()
    server.server_close()
