from __future__ import annotations

import json
from typing import Any

import pytest

from cron_heartbeat.client import AdminClient, ClientError, send_ping

from .conftest import ADMIN_TOKEN, Live


class FakeTransport:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str, bytes | None, dict[str, str]]] = []

    def __call__(
        self, method: str, url: str, body: bytes | None, headers: dict[str, str], timeout: float
    ) -> tuple[int, bytes]:
        self.calls.append((method, url, body, headers))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item  # type: ignore[no-any-return]


def test_send_ping_retries_on_network_error() -> None:
    t = FakeTransport([ClientError("down"), (503, b""), (200, b"OK")])
    sleeps: list[float] = []
    assert send_ping("http://x.test/ping/a", "hi", transport=t, sleep=sleeps.append) == 200
    assert len(t.calls) == 3 and sleeps == [1, 2]
    assert t.calls[0][2] == b"hi"


def test_send_ping_does_not_retry_4xx() -> None:
    t = FakeTransport([(404, b"not found")])
    assert send_ping("http://x.test/ping/a", transport=t, sleep=lambda s: None) == 404


def test_send_ping_gives_up() -> None:
    t = FakeTransport([ClientError("down")] * 3)
    with pytest.raises(ClientError):
        send_ping("http://x.test/ping/a", retries=2, transport=t, sleep=lambda s: None)


def test_admin_client_requires_token() -> None:
    with pytest.raises(ClientError, match="token"):
        AdminClient("http://x.test", "")


def test_admin_client_sends_bearer_and_parses_errors() -> None:
    t = FakeTransport([(422, json.dumps({"error": "bad name"}).encode())])
    client = AdminClient("http://x.test/", ADMIN_TOKEN, transport=t)
    with pytest.raises(ClientError, match="HTTP 422: bad name"):
        client.create_check({"name": ""})
    method, url, _, headers = t.calls[0]
    assert (method, url) == ("POST", "http://x.test/api/v1/checks")
    assert headers["Authorization"] == f"Bearer {ADMIN_TOKEN}"


def test_admin_client_rejects_odd_keys() -> None:
    client = AdminClient("http://x.test", ADMIN_TOKEN, transport=FakeTransport([]))
    with pytest.raises(ClientError):
        client.get_check("../etc")


def test_admin_client_against_live_server(live: Live) -> None:
    client = AdminClient(live.url, ADMIN_TOKEN)
    check = client.create_check({"name": "live", "slug": "live"})
    assert client.get_check("live")["id"] == check["id"]
    assert send_ping(f"{live.url}/ping/{check['id']}") == 200
    assert client.pings("live")[0]["kind"] == "success"
    assert client.pause("live")["paused"] is True
    assert client.resume("live")["paused"] is False
    assert client.update_check("live", {"grace": 5})["grace"] == 5
    assert [c["name"] for c in client.list_checks()] == ["live"]
    client.delete_check("live")
    assert client.list_checks() == []
