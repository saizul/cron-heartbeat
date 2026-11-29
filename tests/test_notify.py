from __future__ import annotations

import json
import smtplib
from datetime import UTC, datetime
from email.message import EmailMessage
from typing import Any

import pytest

from cron_heartbeat import notify
from cron_heartbeat.config import Settings, SmtpSettings
from cron_heartbeat.models import CheckStatus
from cron_heartbeat.notify import (
    DiscordNotifier,
    EmailNotifier,
    Event,
    NotifyError,
    SlackNotifier,
    TelegramNotifier,
    WebhookNotifier,
    build_notifiers,
    format_duration,
    send_all,
    sign,
)

from .conftest import FakeNotifier

BOT_TOKEN = "123456" + ":" + "ABCdef" + "-fake"
EVENT = Event(
    check_id="c1",
    check_name="nightly-backup",
    old_status=CheckStatus.UP,
    new_status=CheckStatus.DOWN,
    at=datetime(2026, 1, 1, tzinfo=UTC),
    last_ping_at=datetime(2026, 1, 1, 3, 0, tzinfo=UTC),
    last_duration=125.0,
    detail="exit status 1",
    tags=("prod",),
)


class Recorder:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.calls: list[tuple[str, bytes, dict[str, str], float]] = []

    def __call__(self, url: str, body: bytes, headers: dict[str, str], timeout: float) -> int:
        self.calls.append((url, body, headers, timeout))
        return self.status

    def json(self, i: int = 0) -> Any:
        return json.loads(self.calls[i][1])


def test_event_summary_and_title() -> None:
    text = EVENT.summary()
    assert text.startswith("[DOWN] nightly-backup is down")
    assert "Reason: exit status 1" in text
    assert "Last duration: 2m 5s" in text
    assert "Tags: prod" in text


def test_recovery_title() -> None:
    e = Event("c1", "job", CheckStatus.DOWN, CheckStatus.UP)
    assert e.is_recovery and e.title == "[UP] job is back up"
    assert "Last ping: never" in e.summary()


def test_payload_shape() -> None:
    p = EVENT.to_payload()
    assert p["event"] == "check.down"
    assert p["check"]["previous_status"] == "up"
    assert p["at"] == "2026-01-01T00:00:00Z"


@pytest.mark.parametrize(
    ("seconds", "text"), [(5.25, "5.2s"), (61, "1m 1s"), (3700, "1h 1m"), (200000, "2d 7h")]
)
def test_format_duration(seconds: float, text: str) -> None:
    assert format_duration(seconds) == text


def test_telegram_payload() -> None:
    rec = Recorder()
    TelegramNotifier(BOT_TOKEN, "-100123", rec).send(EVENT)
    url, _, headers, _ = rec.calls[0]
    assert url == f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    assert headers["Content-Type"] == "application/json"
    body = rec.json()
    assert body["chat_id"] == "-100123"
    assert body["link_preview_options"] == {"is_disabled": True}
    assert "parse_mode" not in body


def test_slack_payload() -> None:
    rec = Recorder()
    SlackNotifier("https://hooks.slack.test/services/x", rec).send(EVENT)
    assert rec.json() == {"text": EVENT.summary()}


def test_discord_payload_truncates_and_blocks_mentions() -> None:
    rec = Recorder(204)
    long_event = Event("c", "@everyone " + "x" * 3000, CheckStatus.UP, CheckStatus.DOWN)
    DiscordNotifier("https://discord.test/api/webhooks/1/abc", rec).send(long_event)
    body = rec.json()
    assert len(body["content"]) == 2000
    assert body["allowed_mentions"] == {"parse": []}


def test_webhook_signature() -> None:
    rec = Recorder()
    secret = "s3" + "cret"
    WebhookNotifier("https://example.test/hook", secret, rec).send(EVENT)
    _, body, headers, _ = rec.calls[0]
    assert headers[notify.SIGNATURE_HEADER] == "sha256=" + sign(secret, body)
    assert json.loads(body)["check"]["name"] == "nightly-backup"


def test_webhook_unsigned_without_secret() -> None:
    rec = Recorder()
    WebhookNotifier("https://example.test/hook", "", rec).send(EVENT)
    assert notify.SIGNATURE_HEADER not in rec.calls[0][2]


def test_non_2xx_raises_without_leaking_url() -> None:
    rec = Recorder(500)
    with pytest.raises(NotifyError) as info:
        TelegramNotifier(BOT_TOKEN, "1", rec).send(EVENT)
    assert BOT_TOKEN not in str(info.value)
    assert "HTTP 500" in str(info.value)


def test_urllib_post_rejects_other_schemes() -> None:
    with pytest.raises(NotifyError):
        notify.urllib_post("file:///etc/passwd", b"", {}, 1)


def test_urllib_post_connection_error_hides_url(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error

    def boom(*a: Any, **k: Any) -> Any:
        raise urllib.error.URLError(ConnectionRefusedError("refused"))

    monkeypatch.setattr(notify.urllib.request, "urlopen", boom)
    with pytest.raises(NotifyError) as info:
        notify.urllib_post("https://secret.test/hook/xyz", b"{}", {}, 1)
    assert "secret.test" not in str(info.value)


class FakeSMTP:
    def __init__(self) -> None:
        self.logged_in: tuple[str, str] | None = None
        self.sent: list[EmailMessage] = []
        self.quit_called = False

    def login(self, user: str, password: str) -> None:
        self.logged_in = (user, password)

    def send_message(self, msg: EmailMessage) -> None:
        self.sent.append(msg)

    def quit(self) -> None:
        self.quit_called = True


SMTP_CFG = SmtpSettings(
    host="mail.test",
    username="u",
    password="p" + "w",
    sender="hb@x.test",
    recipients=("ops@x.test", "me@x.test"),
)


def test_email_send() -> None:
    fake = FakeSMTP()
    EmailNotifier(SMTP_CFG, lambda cfg: fake).send(EVENT)  # type: ignore[arg-type,return-value]
    assert fake.logged_in == ("u", "pw")
    msg = fake.sent[0]
    assert msg["Subject"] == "[DOWN] nightly-backup is down"
    assert msg["To"] == "ops@x.test, me@x.test"
    assert fake.quit_called


def test_email_error_wrapped() -> None:
    def factory(cfg: SmtpSettings) -> smtplib.SMTP:
        raise smtplib.SMTPConnectError(421, b"busy")

    with pytest.raises(NotifyError, match="email"):
        EmailNotifier(SMTP_CFG, factory).send(EVENT)


def test_build_notifiers_from_settings() -> None:
    s = Settings(
        telegram_bot_token=BOT_TOKEN,
        telegram_chat_id="1",
        slack_webhook_url="https://s.test",
        discord_webhook_url="https://d.test",
        webhook_url="https://w.test",
        smtp=SMTP_CFG,
    )
    assert [n.name for n in build_notifiers(s)] == [
        "telegram",
        "email",
        "slack",
        "discord",
        "webhook",
    ]
    assert build_notifiers(Settings()) == []


def test_send_all_retries_and_isolates_failures() -> None:
    flaky = FakeNotifier("slack", fail_times=1)
    broken = FakeNotifier("discord", fail_times=99)
    sleeps: list[float] = []
    results = send_all([flaky, broken], EVENT, retries=2, backoff=0.5, sleep=sleeps.append)
    assert results == {"slack": "ok", "discord": "discord: boom"}
    assert len(flaky.events) == 1
    assert sleeps == [0.5, 0.5, 1.0]


def test_send_all_channel_filter() -> None:
    a, b = FakeNotifier("slack"), FakeNotifier("email")
    assert send_all([a, b], EVENT, ["email"], retries=0) == {"email": "ok"}
