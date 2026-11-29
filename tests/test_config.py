from __future__ import annotations

import pytest

from cron_heartbeat.config import ConfigError, Settings

P = "CRON_HEARTBEAT_"


def test_defaults() -> None:
    s = Settings.from_env({})
    assert s.host == "127.0.0.1"
    assert s.port == 8000
    assert s.base_url == "http://127.0.0.1:8000"
    assert s.admin_token == ""
    assert s.status_page is True
    assert s.smtp is None


def test_overrides() -> None:
    s = Settings.from_env(
        {
            P + "PORT": "9000",
            P + "BASE_URL": "https://hb.example.com/",
            P + "STATUS_PAGE": "off",
            P + "DEFAULT_GRACE": "120",
        }
    )
    assert s.port == 9000
    assert s.base_url == "https://hb.example.com"
    assert s.status_page is False
    assert s.default_grace == 120


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("PORT", "abc"),
        ("PORT", "0"),
        ("PORT", "70000"),
        ("STATUS_PAGE", "maybe"),
        ("DEFAULT_TIMEOUT", "10"),
        ("ADMIN_TOKEN", "short"),
    ],
)
def test_invalid_values(key: str, value: str) -> None:
    with pytest.raises(ConfigError):
        Settings.from_env({P + key: value})


def test_telegram_requires_both() -> None:
    with pytest.raises(ConfigError, match="together"):
        Settings.from_env({P + "TELEGRAM_BOT_TOKEN": "x"})


def test_smtp_settings() -> None:
    s = Settings.from_env(
        {
            P + "SMTP_HOST": "mail.test",
            P + "SMTP_FROM": "hb@x.test",
            P + "SMTP_TO": "a@x.test, b@x.test",
        }
    )
    assert s.smtp is not None
    assert s.smtp.port == 587
    assert s.smtp.starttls is True
    assert s.smtp.recipients == ("a@x.test", "b@x.test")


def test_smtp_ssl_defaults_port_465() -> None:
    s = Settings.from_env(
        {
            P + "SMTP_HOST": "mail.test",
            P + "SMTP_FROM": "a@x.test",
            P + "SMTP_TO": "b@x.test",
            P + "SMTP_SSL": "true",
        }
    )
    assert s.smtp is not None and s.smtp.port == 465 and s.smtp.starttls is False


def test_smtp_requires_from_and_to() -> None:
    with pytest.raises(ConfigError):
        Settings.from_env({P + "SMTP_HOST": "mail.test"})


def test_secrets_not_in_repr() -> None:
    secret = "tok-" + "abcdefghijklmnop"
    s = Settings.from_env({P + "ADMIN_TOKEN": secret, P + "SLACK_WEBHOOK_URL": "https://h.test/x"})
    assert secret not in repr(s)
    assert "h.test" not in repr(s)
