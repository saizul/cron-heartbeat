"""Configuration loaded from environment variables.

Every setting has a safe default. Secrets (tokens, passwords, webhook URLs) are
only ever read from the environment and are never logged or rendered.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

__all__ = ["ConfigError", "Settings", "SmtpSettings"]

PREFIX = "CRON_HEARTBEAT_"


class ConfigError(ValueError):
    """Raised for invalid configuration values."""


def _get(env: Mapping[str, str], name: str, default: str = "") -> str:
    return env.get(name, default).strip()


def _int(env: Mapping[str, str], name: str, default: int, minimum: int = 0) -> int:
    raw = _get(env, name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


def _bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = _get(env, name).lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be a boolean (true/false), got {raw!r}")


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int = 587
    username: str = ""
    password: str = field(default="", repr=False)
    sender: str = ""
    recipients: tuple[str, ...] = ()
    starttls: bool = True
    ssl: bool = False
    timeout: int = 15


@dataclass(frozen=True)
class Settings:
    db_path: str = "cron-heartbeat.db"
    host: str = "127.0.0.1"
    port: int = 8000
    base_url: str = "http://127.0.0.1:8000"
    admin_token: str = field(default="", repr=False)
    status_page: bool = True
    sweep_interval: int = 30
    default_timeout: int = 86400
    default_grace: int = 3600
    max_body_bytes: int = 10_000
    ping_retention: int = 100
    telegram_bot_token: str = field(default="", repr=False)
    telegram_chat_id: str = ""
    slack_webhook_url: str = field(default="", repr=False)
    discord_webhook_url: str = field(default="", repr=False)
    webhook_url: str = field(default="", repr=False)
    webhook_secret: str = field(default="", repr=False)
    smtp: SmtpSettings | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        e: Mapping[str, str] = os.environ if env is None else env
        p = PREFIX
        host = _get(e, p + "HOST", "127.0.0.1")
        port = _int(e, p + "PORT", 8000, minimum=1)
        if port > 65535:
            raise ConfigError(f"{p}PORT must be <= 65535, got {port}")
        base_url = _get(e, p + "BASE_URL") or f"http://{host}:{port}"
        admin_token = _get(e, p + "ADMIN_TOKEN")
        if admin_token and len(admin_token) < 16:
            raise ConfigError(f"{p}ADMIN_TOKEN must be at least 16 characters")

        smtp: SmtpSettings | None = None
        smtp_host = _get(e, p + "SMTP_HOST")
        if smtp_host:
            recipients = tuple(r.strip() for r in _get(e, p + "SMTP_TO").split(",") if r.strip())
            sender = _get(e, p + "SMTP_FROM")
            if not sender or not recipients:
                raise ConfigError(f"{p}SMTP_FROM and {p}SMTP_TO are required with SMTP_HOST")
            ssl = _bool(e, p + "SMTP_SSL", False)
            smtp = SmtpSettings(
                host=smtp_host,
                port=_int(e, p + "SMTP_PORT", 465 if ssl else 587, minimum=1),
                username=_get(e, p + "SMTP_USERNAME"),
                password=_get(e, p + "SMTP_PASSWORD"),
                sender=sender,
                recipients=recipients,
                starttls=_bool(e, p + "SMTP_STARTTLS", not ssl),
                ssl=ssl,
            )

        telegram_token = _get(e, p + "TELEGRAM_BOT_TOKEN")
        telegram_chat = _get(e, p + "TELEGRAM_CHAT_ID")
        if bool(telegram_token) != bool(telegram_chat):
            raise ConfigError(f"{p}TELEGRAM_BOT_TOKEN and {p}TELEGRAM_CHAT_ID must be set together")

        return cls(
            db_path=_get(e, p + "DB", "cron-heartbeat.db"),
            host=host,
            port=port,
            base_url=base_url.rstrip("/"),
            admin_token=admin_token,
            status_page=_bool(e, p + "STATUS_PAGE", True),
            sweep_interval=_int(e, p + "SWEEP_INTERVAL", 30, minimum=1),
            default_timeout=_int(e, p + "DEFAULT_TIMEOUT", 86400, minimum=60),
            default_grace=_int(e, p + "DEFAULT_GRACE", 3600, minimum=0),
            max_body_bytes=_int(e, p + "MAX_BODY_BYTES", 10_000, minimum=0),
            ping_retention=_int(e, p + "PING_RETENTION", 100, minimum=1),
            telegram_bot_token=telegram_token,
            telegram_chat_id=telegram_chat,
            slack_webhook_url=_get(e, p + "SLACK_WEBHOOK_URL"),
            discord_webhook_url=_get(e, p + "DISCORD_WEBHOOK_URL"),
            webhook_url=_get(e, p + "WEBHOOK_URL"),
            webhook_secret=_get(e, p + "WEBHOOK_SECRET"),
            smtp=smtp,
        )
