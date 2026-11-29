"""HTTP server built on the standard library (``http.server``).

Routes
------
Ping endpoints (no auth, the UUID is the secret)::

    GET|POST|HEAD /ping/<uuid>            success
    GET|POST|HEAD /ping/<uuid>/start      job started
    GET|POST|HEAD /ping/<uuid>/fail       job failed
    GET|POST|HEAD /ping/<uuid>/log        attach a log line, no status change
    GET|POST|HEAD /ping/<uuid>/<0-255>    exit status (0 = success)

Public::

    GET /             HTML status page (unless CRON_HEARTBEAT_STATUS_PAGE=false)
    GET /status.json  same data as JSON
    GET /healthz      liveness + database check

Admin API (``Authorization: Bearer <CRON_HEARTBEAT_ADMIN_TOKEN>``)::

    GET    /api/v1/checks[?tag=x]
    POST   /api/v1/checks
    GET    /api/v1/checks/<id-or-slug>
    PATCH  /api/v1/checks/<id-or-slug>
    DELETE /api/v1/checks/<id-or-slug>
    POST   /api/v1/checks/<id-or-slug>/pause
    POST   /api/v1/checks/<id-or-slug>/resume
    GET    /api/v1/checks/<id-or-slug>/pings[?limit=n]
    GET    /api/v1/checks/<id-or-slug>/flips[?limit=n]
"""

from __future__ import annotations

import hmac
import html
import json
import logging
import re
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .models import (
    Check,
    CheckStatus,
    PingKind,
    ValidationError,
    compute_status,
    validate_check_fields,
)
from .monitor import Monitor
from .notify import format_duration
from .store import StoreError

__all__ = ["HeartbeatServer", "make_server"]

log = logging.getLogger("cron_heartbeat.server")

PING_RE = re.compile(r"^/ping/([0-9a-fA-F-]{36})(?:/(start|fail|log|\d{1,3}))?/?$")
CHECK_RE = re.compile(r"^/api/v1/checks/([A-Za-z0-9_-]{1,64})(?:/(pause|resume|pings|flips))?/?$")
MAX_JSON_BYTES = 64 * 1024
CSP = "default-src 'none'; style-src 'unsafe-inline'"
PUBLIC_FIELDS = (
    "name",
    "status",
    "tags",
    "last_ping_at",
    "next_due_at",
    "last_duration",
    "running",
)


class HttpError(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class HeartbeatServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], monitor: Monitor) -> None:
        self.monitor = monitor
        super().__init__(address, Handler)


def make_server(
    monitor: Monitor, host: str | None = None, port: int | None = None
) -> HeartbeatServer:
    s = monitor.settings
    return HeartbeatServer(
        (host if host is not None else s.host, port if port is not None else s.port), monitor
    )


class Handler(BaseHTTPRequestHandler):
    server: HeartbeatServer
    server_version = f"cron-heartbeat/{__version__}"
    sys_version = ""

    # -- plumbing ---------------------------------------------------------

    @property
    def monitor(self) -> Monitor:
        return self.server.monitor

    def log_message(self, format: str, *args: Any) -> None:
        # Never log query strings or headers; paths contain only the check UUID.
        log.debug("%s %s", self.address_string(), format % args)

    def _send(
        self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data: Any) -> None:
        self._send(status, json.dumps(data, indent=2).encode() + b"\n", "application/json")

    def _text(self, status: int, text: str, extra: dict[str, str] | None = None) -> None:
        self._send(status, text.encode(), "text/plain; charset=utf-8", extra)

    def _read_body(self, limit: int) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise HttpError(HTTPStatus.BAD_REQUEST, "invalid Content-Length") from None
        if length < 0:
            raise HttpError(HTTPStatus.BAD_REQUEST, "invalid Content-Length")
        if length > max(limit, MAX_JSON_BYTES) * 10:
            raise HttpError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request body too large")
        return self.rfile.read(length) if length else b""

    def _read_json(self) -> dict[str, Any]:
        raw = self._read_body(MAX_JSON_BYTES)
        if len(raw) > MAX_JSON_BYTES:
            raise HttpError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "JSON body too large")
        try:
            data = json.loads(raw or b"{}")
        except (ValueError, UnicodeDecodeError):
            raise HttpError(HTTPStatus.BAD_REQUEST, "body must be valid JSON") from None
        if not isinstance(data, dict):
            raise HttpError(HTTPStatus.BAD_REQUEST, "body must be a JSON object")
        return data

    def _require_admin(self) -> None:
        token = self.monitor.settings.admin_token
        if not token:
            raise HttpError(
                HTTPStatus.FORBIDDEN, "admin API disabled: set CRON_HEARTBEAT_ADMIN_TOKEN"
            )
        header = self.headers.get("Authorization", "")
        scheme, _, supplied = header.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            supplied.strip().encode(), token.encode()
        ):
            raise HttpError(HTTPStatus.UNAUTHORIZED, "missing or invalid bearer token")

    def _dispatch(self) -> None:
        url = urlsplit(self.path)
        try:
            self._route(url.path, parse_qs(url.query))
        except HttpError as exc:
            if url.path.startswith("/ping/"):
                self._text(exc.status, exc.message + "\n")
            else:
                self._json(exc.status, {"error": exc.message})
        except Exception:
            log.exception("unhandled error for %s %s", self.command, url.path)
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal server error"})

    do_GET = do_POST = do_HEAD = do_PATCH = do_DELETE = do_PUT = _dispatch

    def do_OPTIONS(self) -> None:
        self._send(
            HTTPStatus.NO_CONTENT,
            b"",
            "text/plain",
            {
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, POST, HEAD, OPTIONS",
            },
        )

    # -- routing ----------------------------------------------------------

    def _route(self, path: str, query: dict[str, list[str]]) -> None:
        m = PING_RE.match(path)
        if m:
            if self.command not in ("GET", "POST", "HEAD"):
                raise HttpError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            self._handle_ping(m.group(1).lower(), m.group(2))
            return
        if path == "/healthz":
            ok = self.monitor.store.ping_db()
            self._json(
                HTTPStatus.OK if ok else HTTPStatus.SERVICE_UNAVAILABLE,
                {"status": "ok" if ok else "error", "version": __version__},
            )
            return
        if path in ("/", "/status.json"):
            if self.command not in ("GET", "HEAD"):
                raise HttpError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            if not self.monitor.settings.status_page:
                raise HttpError(HTTPStatus.NOT_FOUND, "status page disabled")
            if path == "/":
                self._send(
                    HTTPStatus.OK,
                    self._status_html().encode(),
                    "text/html; charset=utf-8",
                    {"Content-Security-Policy": CSP},
                )
            else:
                self._json(HTTPStatus.OK, self._status_data())
            return
        if path.rstrip("/") == "/api/v1/checks":
            self._require_admin()
            if self.command == "GET":
                tags = query.get("tag")
                tag = tags[0] if tags else None
                checks = self.monitor.store.list_checks(tag=tag)
                now = self.monitor.clock()
                base = self.monitor.settings.base_url
                self._json(HTTPStatus.OK, {"checks": [c.to_dict(now, base) for c in checks]})
            elif self.command == "POST":
                self._create_check()
            else:
                raise HttpError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            return
        m = CHECK_RE.match(path)
        if m:
            self._require_admin()
            check = self.monitor.store.get_check(m.group(1))
            if check is None:
                raise HttpError(HTTPStatus.NOT_FOUND, "check not found")
            self._check_route(check, m.group(2), query)
            return
        raise HttpError(HTTPStatus.NOT_FOUND, "not found")

    # -- ping -------------------------------------------------------------

    def _handle_ping(self, check_id: str, action: str | None) -> None:
        try:
            uuid.UUID(check_id)
        except ValueError:
            raise HttpError(HTTPStatus.NOT_FOUND, "not found") from None
        check = self.monitor.store.get_check(check_id)
        if check is None or check.id != check_id:
            raise HttpError(HTTPStatus.NOT_FOUND, "not found")
        limit = self.monitor.settings.max_body_bytes
        body = self._read_body(limit)[:limit].decode("utf-8", errors="replace")
        exit_status: int | None = None
        kind = PingKind.SUCCESS
        if action in ("start", "fail", "log"):
            kind = PingKind(action)
        elif action is not None:
            exit_status = int(action)
            if exit_status > 255:
                raise HttpError(HTTPStatus.BAD_REQUEST, "exit status must be 0-255")
        self.monitor.ping(
            check,
            kind,
            exit_status=exit_status,
            remote_addr=self._client_ip(),
            user_agent=self.headers.get("User-Agent", ""),
            body=body,
        )
        self._text(HTTPStatus.OK, "OK\n", {"Access-Control-Allow-Origin": "*"})

    def _client_ip(self) -> str:
        return str(self.client_address[0]) if self.client_address else ""

    # -- admin ------------------------------------------------------------

    def _create_check(self) -> None:
        data = self._read_json()
        try:
            fields = validate_check_fields(data)
        except ValidationError as exc:
            raise HttpError(HTTPStatus.UNPROCESSABLE_ENTITY, str(exc)) from None
        s = self.monitor.settings
        try:
            check = self.monitor.store.create_check(
                fields, timeout=s.default_timeout, grace=s.default_grace
            )
        except StoreError as exc:
            raise HttpError(HTTPStatus.CONFLICT, str(exc)) from None
        self._json(HTTPStatus.CREATED, check.to_dict(self.monitor.clock(), s.base_url))

    def _check_route(self, check: Check, action: str | None, query: dict[str, list[str]]) -> None:
        store = self.monitor.store
        base = self.monitor.settings.base_url
        cmd = self.command
        if action in ("pings", "flips"):
            if cmd != "GET":
                raise HttpError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            limit = _limit(query)
            if action == "pings":
                items = [p.to_dict() for p in store.list_pings(check.id, limit)]
                self._json(HTTPStatus.OK, {"pings": items})
            else:
                self._json(HTTPStatus.OK, {"flips": store.list_flips(check.id, limit)})
            return
        if action in ("pause", "resume"):
            if cmd != "POST":
                raise HttpError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            if action == "pause":
                updated = store.update_check(
                    check.id, {"paused": True, "status": CheckStatus.PAUSED}
                )
            else:
                check.paused = False
                # Resume silently: adopt the current state without alerting.
                live = compute_status(check, self.monitor.clock())
                updated = store.update_check(check.id, {"paused": False, "status": live})
            assert updated is not None
            self._json(HTTPStatus.OK, updated.to_dict(self.monitor.clock(), base))
            return
        if cmd == "GET":
            self._json(HTTPStatus.OK, check.to_dict(self.monitor.clock(), base))
        elif cmd == "PATCH":
            try:
                fields = validate_check_fields(self._read_json(), partial=True)
            except ValidationError as exc:
                raise HttpError(HTTPStatus.UNPROCESSABLE_ENTITY, str(exc)) from None
            try:
                updated = store.update_check(check.id, fields)
            except StoreError as exc:
                raise HttpError(HTTPStatus.CONFLICT, str(exc)) from None
            assert updated is not None
            self._json(HTTPStatus.OK, updated.to_dict(self.monitor.clock(), base))
        elif cmd == "DELETE":
            store.delete_check(check.id)
            self._json(HTTPStatus.OK, {"deleted": check.id})
        else:
            raise HttpError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

    # -- status page ------------------------------------------------------

    def _status_data(self) -> dict[str, Any]:
        now = self.monitor.clock()
        checks = []
        for c in self.monitor.store.list_checks():
            d = c.to_dict(now)
            # Ping URLs are secrets; the public page shows only display fields.
            checks.append({k: d[k] for k in PUBLIC_FIELDS})
        statuses = {c["status"] for c in checks}
        overall = "down" if "down" in statuses else ("late" if "late" in statuses else "up")
        return {"status": overall, "generated_at": now.isoformat(), "checks": checks}

    def _status_html(self) -> str:
        data = self._status_data()
        rows = []
        for c in data["checks"]:
            duration = (
                format_duration(c["last_duration"]) if c["last_duration"] is not None else "-"
            )
            status = c["status"] + (" (running)" if c["running"] else "")
            rows.append(
                "<tr>"
                f"<td><span class='dot {html.escape(c['status'])}'></span>"
                f"{html.escape(c['name'])}</td>"
                f"<td>{html.escape(status)}</td>"
                f"<td>{html.escape(c['last_ping_at'] or 'never')}</td>"
                f"<td>{html.escape(duration)}</td>"
                f"<td>{html.escape(c['next_due_at'] or '-')}</td>"
                f"<td>{html.escape(', '.join(c['tags']))}</td>"
                "</tr>"
            )
        body = "\n".join(rows) or "<tr><td colspan='6'>No checks yet.</td></tr>"
        overall = html.escape(data["status"])
        return STATUS_TEMPLATE.format(overall=overall, rows=body, version=__version__)


def _limit(query: dict[str, list[str]]) -> int:
    raw = (query.get("limit") or ["50"])[0]
    if not raw.isdigit():
        raise HttpError(HTTPStatus.BAD_REQUEST, "limit must be a positive integer")
    return max(1, min(int(raw), 1000))


STATUS_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="60">
<title>Status: {overall}</title>
<style>
body {{ font: 15px/1.5 system-ui, sans-serif; margin: 2rem auto; max-width: 980px;
       padding: 0 1rem; color: #1d1d1f; background: #fafafa; }}
h1 {{ font-size: 1.4rem; }}
table {{ width: 100%; border-collapse: collapse; background: #fff; }}
th, td {{ text-align: left; padding: .55rem .7rem; border-bottom: 1px solid #eee; }}
th {{ font-weight: 600; font-size: .85rem; color: #666; }}
.dot {{ display: inline-block; width: .7rem; height: .7rem; border-radius: 50%;
        margin-right: .5rem; background: #bbb; }}
.up {{ background: #2fb344; }} .late {{ background: #f59f00; }}
.down {{ background: #d63939; }} .paused {{ background: #868e96; }}
.banner {{ padding: .8rem 1rem; border-radius: 8px; color: #fff; margin-bottom: 1rem; }}
footer {{ margin-top: 1rem; color: #888; font-size: .8rem; }}
</style>
</head>
<body>
<h1>Job status</h1>
<div class="banner {overall}">Overall: {overall}</div>
<table>
<thead><tr><th>Check</th><th>Status</th><th>Last ping (UTC)</th><th>Duration</th>
<th>Next due (UTC)</th><th>Tags</th></tr></thead>
<tbody>
{rows}
</tbody>
</table>
<footer>cron-heartbeat {version}. Refreshes every 60 seconds.</footer>
</body>
</html>
"""
