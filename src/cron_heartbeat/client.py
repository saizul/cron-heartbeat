"""Tiny HTTP client for the admin API and the ping endpoints (stdlib only)."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from . import __version__

__all__ = ["AdminClient", "ClientError", "send_ping"]

USER_AGENT = f"cron-heartbeat-cli/{__version__}"

# (method, url, body, headers, timeout) -> (status, body)
Transport = Callable[[str, str, bytes | None, dict[str, str], float], tuple[int, bytes]]


class ClientError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def urllib_transport(
    method: str, url: str, body: bytes | None, headers: dict[str, str], timeout: float
) -> tuple[int, bytes]:
    if not url.lower().startswith(("http://", "https://")):
        raise ClientError("URL must start with http:// or https://")
    req = urllib.request.Request(url, data=body, method=method)  # noqa: S310
    req.add_header("User-Agent", USER_AGENT)
    for key, value in headers.items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ClientError(f"cannot reach server: {reason}") from None


def send_ping(
    url: str,
    body: str = "",
    *,
    retries: int = 3,
    timeout: float = 10.0,
    transport: Transport = urllib_transport,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """POST a ping, retrying on network errors and 5xx. Returns the HTTP status."""
    data = body.encode()
    last_error: ClientError | None = None
    for attempt in range(retries + 1):
        try:
            status, _ = transport("POST", url, data, {"Content-Type": "text/plain"}, timeout)
        except ClientError as exc:
            last_error = exc
        else:
            if status < 500:
                return status
            last_error = ClientError(f"server error HTTP {status}", status)
        if attempt < retries:
            sleep(min(2**attempt, 10))
    assert last_error is not None
    raise last_error


class AdminClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        transport: Transport = urllib_transport,
        timeout: float = 15.0,
    ) -> None:
        if not token:
            raise ClientError("admin token missing: set CRON_HEARTBEAT_ADMIN_TOKEN")
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._transport = transport
        self.timeout = timeout

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        body = json.dumps(payload).encode() if payload is not None else None
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        status, raw = self._transport(method, self.base_url + path, body, headers, self.timeout)
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {"error": raw[:200].decode("utf-8", "replace")}
        if status >= 400:
            message = data.get("error") if isinstance(data, dict) else None
            raise ClientError(f"HTTP {status}: {message or 'request failed'}", status)
        return data

    def list_checks(self, tag: str | None = None) -> list[dict[str, Any]]:
        path = "/api/v1/checks" + (f"?tag={urllib.parse.quote(tag)}" if tag else "")
        return list(self.request("GET", path)["checks"])

    def create_check(self, fields: dict[str, Any]) -> dict[str, Any]:
        return dict(self.request("POST", "/api/v1/checks", fields))

    def get_check(self, key: str) -> dict[str, Any]:
        return dict(self.request("GET", f"/api/v1/checks/{_key(key)}"))

    def update_check(self, key: str, fields: dict[str, Any]) -> dict[str, Any]:
        return dict(self.request("PATCH", f"/api/v1/checks/{_key(key)}", fields))

    def delete_check(self, key: str) -> dict[str, Any]:
        return dict(self.request("DELETE", f"/api/v1/checks/{_key(key)}"))

    def pause(self, key: str) -> dict[str, Any]:
        return dict(self.request("POST", f"/api/v1/checks/{_key(key)}/pause"))

    def resume(self, key: str) -> dict[str, Any]:
        return dict(self.request("POST", f"/api/v1/checks/{_key(key)}/resume"))

    def pings(self, key: str, limit: int = 20) -> list[dict[str, Any]]:
        return list(self.request("GET", f"/api/v1/checks/{_key(key)}/pings?limit={limit}")["pings"])


def _key(key: str) -> str:
    if not key or not all(ch.isalnum() or ch in "-_" for ch in key):
        raise ClientError(f"invalid check id or slug: {key!r}")
    return key
