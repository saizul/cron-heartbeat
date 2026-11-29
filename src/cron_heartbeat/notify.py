"""Alert channels: Telegram, email (SMTP), Slack, Discord and a generic webhook.

All HTTP channels go through a single injectable ``post`` callable so tests (and
users who need a proxy) can replace the transport. Error messages never contain
the destination URL, because for every channel here the URL itself is a secret.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import smtplib
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from typing import Any, Protocol

from .config import Settings, SmtpSettings
from .models import Check, CheckStatus

__all__ = [
    "DiscordNotifier",
    "EmailNotifier",
    "Event",
    "Notifier",
    "NotifyError",
    "SlackNotifier",
    "TelegramNotifier",
    "WebhookNotifier",
    "build_notifiers",
    "send_all",
    "urllib_post",
]

log = logging.getLogger("cron_heartbeat.notify")

USER_AGENT = "cron-heartbeat (+https://github.com/saizul/cron-heartbeat)"
SIGNATURE_HEADER = "X-Cron-Heartbeat-Signature"

PostFn = Callable[[str, bytes, dict[str, str], float], int]


class NotifyError(RuntimeError):
    """A channel failed to deliver an alert."""


def urllib_post(url: str, body: bytes, headers: dict[str, str], timeout: float) -> int:
    """POST *body* to *url* and return the HTTP status. Raises NotifyError."""
    if not url.lower().startswith(("https://", "http://")):
        raise NotifyError("destination URL must use http or https")
    req = urllib.request.Request(url, data=body, method="POST")  # noqa: S310
    for key, value in {"User-Agent": USER_AGENT, **headers}.items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        raise NotifyError(f"HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise NotifyError(f"connection failed: {type(reason).__name__}") from None


@dataclass(frozen=True)
class Event:
    check_id: str
    check_name: str
    old_status: CheckStatus
    new_status: CheckStatus
    at: datetime = field(default_factory=lambda: datetime.now(UTC))
    description: str = ""
    tags: tuple[str, ...] = ()
    last_ping_at: datetime | None = None
    last_duration: float | None = None
    detail: str = ""  # e.g. "exit status 2"
    dashboard_url: str = ""

    @classmethod
    def from_check(
        cls,
        check: Check,
        old: CheckStatus,
        new: CheckStatus,
        *,
        detail: str = "",
        base_url: str = "",
    ) -> Event:
        return cls(
            check_id=check.id,
            check_name=check.name,
            old_status=old,
            new_status=new,
            description=check.description,
            tags=tuple(check.tags),
            last_ping_at=check.last_ping_at,
            last_duration=check.last_duration,
            detail=detail,
            dashboard_url=f"{base_url}/" if base_url else "",
        )

    @property
    def is_recovery(self) -> bool:
        return self.new_status == CheckStatus.UP

    @property
    def title(self) -> str:
        if self.is_recovery:
            return f"[UP] {self.check_name} is back up"
        if self.new_status == CheckStatus.DOWN:
            return f"[DOWN] {self.check_name} is down"
        return f"[{self.new_status.value.upper()}] {self.check_name}"

    def summary(self) -> str:
        lines = [self.title]
        if self.detail:
            lines.append(f"Reason: {self.detail}")
        if self.last_ping_at:
            lines.append(f"Last ping: {self.last_ping_at.strftime('%Y-%m-%d %H:%M:%S UTC')}")
        else:
            lines.append("Last ping: never")
        if self.last_duration is not None:
            lines.append(f"Last duration: {format_duration(self.last_duration)}")
        if self.tags:
            lines.append(f"Tags: {', '.join(self.tags)}")
        if self.description:
            lines.append(self.description)
        if self.dashboard_url:
            lines.append(self.dashboard_url)
        return "\n".join(lines)

    def to_payload(self) -> dict[str, Any]:
        return {
            "event": "check.up" if self.is_recovery else f"check.{self.new_status.value}",
            "at": self.at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "check": {
                "id": self.check_id,
                "name": self.check_name,
                "status": self.new_status.value,
                "previous_status": self.old_status.value,
                "tags": list(self.tags),
                "last_ping_at": self.last_ping_at.astimezone(UTC).isoformat()
                if self.last_ping_at
                else None,
                "last_duration": self.last_duration,
            },
            "detail": self.detail,
            "text": self.summary(),
        }


def format_duration(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, sec = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes}m {sec}s"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours}h {minutes}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h"


class Notifier(Protocol):
    name: str

    def send(self, event: Event) -> None: ...


class _HttpNotifier:
    name = "http"
    timeout = 10.0

    def __init__(self, post: PostFn | None = None) -> None:
        self._post = post or urllib_post

    def _send_json(self, url: str, payload: dict[str, Any], headers: dict[str, str]) -> None:
        body = json.dumps(payload).encode()
        status = self._post(
            url, body, {"Content-Type": "application/json", **headers}, self.timeout
        )
        if not 200 <= status < 300:
            raise NotifyError(f"{self.name}: HTTP {status}")


class TelegramNotifier(_HttpNotifier):
    """Bot API ``sendMessage`` (https://core.telegram.org/bots/api#sendmessage)."""

    name = "telegram"
    api_base = "https://api.telegram.org"

    def __init__(self, bot_token: str, chat_id: str, post: PostFn | None = None) -> None:
        super().__init__(post)
        self._token = bot_token
        self.chat_id = chat_id

    def send(self, event: Event) -> None:
        # Plain text (no parse_mode) so check names never need Markdown escaping.
        payload = {
            "chat_id": self.chat_id,
            "text": event.summary()[:4096],
            "link_preview_options": {"is_disabled": True},
        }
        self._send_json(f"{self.api_base}/bot{self._token}/sendMessage", payload, {})


class SlackNotifier(_HttpNotifier):
    """Slack incoming webhook: POST ``{"text": ...}`` as JSON."""

    name = "slack"

    def __init__(self, webhook_url: str, post: PostFn | None = None) -> None:
        super().__init__(post)
        self._url = webhook_url

    def send(self, event: Event) -> None:
        self._send_json(self._url, {"text": event.summary()}, {})


class DiscordNotifier(_HttpNotifier):
    """Discord execute-webhook: POST ``{"content": ...}`` (max 2000 chars)."""

    name = "discord"

    def __init__(self, webhook_url: str, post: PostFn | None = None) -> None:
        super().__init__(post)
        self._url = webhook_url

    def send(self, event: Event) -> None:
        payload = {
            "content": event.summary()[:2000],
            "allowed_mentions": {"parse": []},  # never ping @everyone from a job name
        }
        self._send_json(self._url, payload, {})


class WebhookNotifier(_HttpNotifier):
    """Generic JSON webhook, optionally signed with HMAC-SHA256.

    When a secret is configured the request carries
    ``X-Cron-Heartbeat-Signature: sha256=<hex>`` computed over the raw body.
    """

    name = "webhook"

    def __init__(self, url: str, secret: str = "", post: PostFn | None = None) -> None:
        super().__init__(post)
        self._url = url
        self._secret = secret

    def send(self, event: Event) -> None:
        body = json.dumps(event.to_payload(), separators=(",", ":")).encode()
        headers = {"Content-Type": "application/json"}
        if self._secret:
            headers[SIGNATURE_HEADER] = "sha256=" + sign(self._secret, body)
        status = self._post(self._url, body, headers, self.timeout)
        if not 200 <= status < 300:
            raise NotifyError(f"webhook: HTTP {status}")


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


SmtpFactory = Callable[[SmtpSettings], smtplib.SMTP]


def _default_smtp(cfg: SmtpSettings) -> smtplib.SMTP:
    context = ssl.create_default_context()
    if cfg.ssl:
        return smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=cfg.timeout, context=context)
    client = smtplib.SMTP(cfg.host, cfg.port, timeout=cfg.timeout)
    if cfg.starttls:
        client.starttls(context=context)
    return client


class EmailNotifier:
    name = "email"

    def __init__(self, cfg: SmtpSettings, factory: SmtpFactory | None = None) -> None:
        self.cfg = cfg
        self._factory = factory or _default_smtp

    def build_message(self, event: Event) -> EmailMessage:
        msg = EmailMessage()
        msg["Subject"] = event.title
        msg["From"] = self.cfg.sender
        msg["To"] = ", ".join(self.cfg.recipients)
        msg.set_content(event.summary())
        return msg

    def send(self, event: Event) -> None:
        msg = self.build_message(event)
        try:
            client = self._factory(self.cfg)
            try:
                if self.cfg.username:
                    client.login(self.cfg.username, self.cfg.password)
                client.send_message(msg)
            finally:
                with contextlib.suppress(smtplib.SMTPException):
                    client.quit()
        except (smtplib.SMTPException, OSError) as exc:
            raise NotifyError(f"email: {type(exc).__name__}") from None


def build_notifiers(settings: Settings, post: PostFn | None = None) -> list[Notifier]:
    """Instantiate every channel that is configured in *settings*."""
    notifiers: list[Notifier] = []
    if settings.telegram_bot_token and settings.telegram_chat_id:
        notifiers.append(
            TelegramNotifier(settings.telegram_bot_token, settings.telegram_chat_id, post)
        )
    if settings.smtp:
        notifiers.append(EmailNotifier(settings.smtp))
    if settings.slack_webhook_url:
        notifiers.append(SlackNotifier(settings.slack_webhook_url, post))
    if settings.discord_webhook_url:
        notifiers.append(DiscordNotifier(settings.discord_webhook_url, post))
    if settings.webhook_url:
        notifiers.append(WebhookNotifier(settings.webhook_url, settings.webhook_secret, post))
    return notifiers


def send_all(
    notifiers: Sequence[Notifier],
    event: Event,
    channels: Sequence[str] = (),
    *,
    retries: int = 2,
    backoff: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, str]:
    """Send *event* to each notifier (filtered by *channels* if non-empty).

    Each channel is retried independently with exponential backoff. Returns a
    mapping of channel name to ``"ok"`` or the final error message; failures in
    one channel never stop the others.
    """
    results: dict[str, str] = {}
    for notifier in notifiers:
        if channels and notifier.name not in channels:
            continue
        for attempt in range(retries + 1):
            try:
                notifier.send(event)
                results[notifier.name] = "ok"
                break
            except NotifyError as exc:
                results[notifier.name] = str(exc)
                if attempt < retries:
                    sleep(backoff * (2**attempt))
            except Exception as exc:  # pragma: no cover - defensive
                results[notifier.name] = f"unexpected {type(exc).__name__}"
                break
        if results[notifier.name] != "ok":
            log.warning(
                "alert via %s failed for %s: %s",
                notifier.name,
                event.check_id,
                results[notifier.name],
            )
    return results
