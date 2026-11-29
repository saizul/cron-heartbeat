"""Command-line interface: ``cron-heartbeat <command>``."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import signal
import sys
from collections.abc import Sequence
from typing import IO, Any

from . import __version__
from .client import AdminClient, ClientError, send_ping
from .config import ConfigError, Settings
from .models import CheckStatus
from .monitor import Monitor, SyncDispatcher, ThreadDispatcher
from .notify import Event, build_notifiers
from .store import Store
from .wrap import run_wrapped

__all__ = ["main", "parse_duration"]

DURATION_RE = re.compile(r"^(\d+)\s*([smhdw]?)$")
UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(text: str) -> int:
    """Parse ``90``, ``90s``, ``15m``, ``2h``, ``1d`` or ``1w`` into seconds."""
    m = DURATION_RE.match(text.strip().lower())
    if not m:
        raise argparse.ArgumentTypeError(f"invalid duration {text!r} (use e.g. 90s, 15m, 1h, 1d)")
    return int(m.group(1)) * UNITS[m.group(2)]


def _env_url() -> str:
    return os.environ.get("CRON_HEARTBEAT_URL", "http://127.0.0.1:8000").rstrip("/")


def _admin() -> AdminClient:
    return AdminClient(_env_url(), os.environ.get("CRON_HEARTBEAT_ADMIN_TOKEN", "").strip())


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cron-heartbeat",
        description="Self-hosted dead man's switch for cron jobs, backups and workers.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("serve", help="run the HTTP server and the monitor")
    s.add_argument("--host", help="bind address (default: CRON_HEARTBEAT_HOST or 127.0.0.1)")
    s.add_argument("--port", type=int, help="port (default: CRON_HEARTBEAT_PORT or 8000)")
    s.add_argument("--db", help="SQLite path (default: CRON_HEARTBEAT_DB)")
    s.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])

    pg = sub.add_parser("ping", help="send a ping to a ping URL")
    pg.add_argument("url", help="ping URL, e.g. https://hb.example.com/ping/<uuid>")
    g = pg.add_mutually_exclusive_group()
    g.add_argument("--start", action="store_true", help="signal that the job started")
    g.add_argument("--fail", action="store_true", help="signal a failure")
    g.add_argument("--log", action="store_true", help="attach a log message only")
    g.add_argument("--exit", type=int, metavar="CODE", help="report an exit status (0-255)")
    pg.add_argument("--body", default="", help="text to attach to the ping")

    w = sub.add_parser("wrap", help="run a command and report start/success/failure")
    w.add_argument(
        "--url",
        default=os.environ.get("CRON_HEARTBEAT_PING_URL", ""),
        help="ping URL (default: CRON_HEARTBEAT_PING_URL)",
    )
    w.add_argument(
        "--send-output",
        action="store_true",
        help="send the last bytes of stdout/stderr with the final ping",
    )
    w.add_argument("--capture-bytes", type=int, default=10_000)
    w.add_argument("cmd", nargs=argparse.REMAINDER, help="-- command [args...]")

    c = sub.add_parser("checks", help="manage checks through the admin API")
    csub = c.add_subparsers(dest="checks_command", required=True)
    ls = csub.add_parser("list", help="list checks")
    ls.add_argument("--tag")
    ls.add_argument("--json", action="store_true")
    add = csub.add_parser("add", help="create a check and print its ping URL")
    add.add_argument("name")
    _check_options(add)
    upd = csub.add_parser("update", help="change a check")
    upd.add_argument("key", help="check UUID or slug")
    upd.add_argument("--name")
    _check_options(upd)
    for name, helptext in (
        ("show", "show a check"),
        ("pause", "pause alerts"),
        ("resume", "resume monitoring"),
        ("pings", "show recent pings"),
    ):
        sp = csub.add_parser(name, help=helptext)
        sp.add_argument("key", help="check UUID or slug")
        if name == "pings":
            sp.add_argument("--limit", type=int, default=20)
    rm = csub.add_parser("delete", help="delete a check (dry run unless --yes)")
    rm.add_argument("key", help="check UUID or slug")
    rm.add_argument("--yes", action="store_true", help="really delete")

    t = sub.add_parser("test-alert", help="show configured channels; --send to send a test")
    t.add_argument("--send", action="store_true", help="actually send the test alert")
    t.add_argument("--channel", action="append", default=[], help="limit to a channel")
    return p


def _check_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--slug", help="short name usable instead of the UUID in the admin API")
    p.add_argument("--timeout", type=parse_duration, help="expected period, e.g. 1d")
    p.add_argument("--grace", type=parse_duration, help="grace time, e.g. 1h")
    p.add_argument("--schedule", help="cron expression, e.g. '0 3 * * *'")
    p.add_argument("--tz", help="timezone for --schedule, e.g. Asia/Dhaka")
    p.add_argument("--tags", help="comma separated tags")
    p.add_argument("--channels", help="comma separated channels (default: all)")
    p.add_argument("--description")


def _fields(args: argparse.Namespace) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("name", "slug", "timeout", "grace", "schedule", "tz", "description"):
        value = getattr(args, key, None)
        if value is not None:
            out[key] = value
    for key in ("tags", "channels"):
        value = getattr(args, key, None)
        if value is not None:
            out[key] = [v.strip() for v in value.split(",") if v.strip()]
    return out


def _print_table(checks: list[dict[str, Any]], out: IO[str]) -> None:
    if not checks:
        print("No checks.", file=out)
        return
    rows = [("STATUS", "NAME", "SLUG", "SCHEDULE", "LAST PING", "ID")]
    for c in checks:
        sched = c["schedule"] or f"every {c['timeout']}s"
        rows.append(
            (c["status"], c["name"], c["slug"] or "-", sched, c["last_ping_at"] or "never", c["id"])
        )
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(str(v).ljust(w) for v, w in zip(r, widths, strict=True)).rstrip(), file=out)


def cmd_serve(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=args.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    env = dict(os.environ)
    if args.db:
        env["CRON_HEARTBEAT_DB"] = args.db
    settings = Settings.from_env(env)
    from .server import make_server

    store = Store(settings.db_path)
    notifiers = build_notifiers(settings)
    monitor = Monitor(store, settings, ThreadDispatcher(notifiers))
    server = make_server(monitor, args.host, args.port)
    host, port = server.server_address[:2]
    log = logging.getLogger("cron_heartbeat")
    log.info("cron-heartbeat %s listening on http://%s:%s", __version__, host, port)
    log.info("alert channels: %s", ", ".join(n.name for n in notifiers) or "none configured")
    if not settings.admin_token:
        log.warning("CRON_HEARTBEAT_ADMIN_TOKEN is not set: the admin API is disabled")
    monitor.sweep()
    monitor.start_background()

    def _stop(signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("shutting down")
    finally:
        server.server_close()
        monitor.stop()
        store.close()
    return 0


def cmd_ping(args: argparse.Namespace, out: IO[str]) -> int:
    url = args.url.rstrip("/")
    if args.start:
        url += "/start"
    elif args.fail:
        url += "/fail"
    elif args.log:
        url += "/log"
    elif args.exit is not None:
        if not 0 <= args.exit <= 255:
            raise ClientError("--exit must be between 0 and 255")
        url += f"/{args.exit}"
    status = send_ping(url, args.body)
    if status >= 400:
        raise ClientError(f"ping rejected: HTTP {status}", status)
    print("OK", file=out)
    return 0


def cmd_wrap(args: argparse.Namespace) -> int:
    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        raise ClientError("usage: cron-heartbeat wrap --url URL -- command [args...]")
    if not args.url:
        raise ClientError("no ping URL: pass --url or set CRON_HEARTBEAT_PING_URL")
    result = run_wrapped(
        args.url, cmd, capture_bytes=args.capture_bytes, send_output=args.send_output
    )
    return result.exit_status


def cmd_checks(args: argparse.Namespace, out: IO[str]) -> int:
    client = _admin()
    sub = args.checks_command
    if sub == "list":
        checks = client.list_checks(args.tag)
        if args.json:
            print(json.dumps(checks, indent=2), file=out)
        else:
            _print_table(checks, out)
        return 0
    if sub == "add":
        check = client.create_check(_fields(args))
        print(f"Created {check['name']} ({check['id']})", file=out)
        print(f"Ping URL: {check['ping_url']}", file=out)
        return 0
    if sub == "update":
        fields = _fields(args)
        if not fields:
            raise ClientError("nothing to update: pass at least one option")
        print(json.dumps(client.update_check(args.key, fields), indent=2), file=out)
        return 0
    if sub == "show":
        print(json.dumps(client.get_check(args.key), indent=2), file=out)
        return 0
    if sub == "pause":
        print(f"Paused {client.pause(args.key)['name']}", file=out)
        return 0
    if sub == "resume":
        check = client.resume(args.key)
        print(f"Resumed {check['name']} (status: {check['status']})", file=out)
        return 0
    if sub == "pings":
        for p in client.pings(args.key, args.limit):
            extra = f" exit={p['exit_status']}" if p["exit_status"] is not None else ""
            dur = f" {p['duration']:.1f}s" if p["duration"] is not None else ""
            print(f"{p['created_at']}  {p['kind']:<7}{extra}{dur}  {p['remote_addr']}", file=out)
        return 0
    if sub == "delete":
        check = client.get_check(args.key)
        if not args.yes:
            print(
                f"Dry run: would delete {check['name']} ({check['id']}) and its history.", file=out
            )
            print("Re-run with --yes to delete.", file=out)
            return 0
        client.delete_check(args.key)
        print(f"Deleted {check['name']} ({check['id']})", file=out)
        return 0
    raise ClientError(f"unknown checks command: {sub}")  # pragma: no cover


def cmd_test_alert(args: argparse.Namespace, out: IO[str]) -> int:
    settings = Settings.from_env()
    notifiers = build_notifiers(settings)
    selected = [n for n in notifiers if not args.channel or n.name in args.channel]
    if not selected:
        print("No alert channels configured (or none match --channel).", file=out)
        return 1
    names = ", ".join(n.name for n in selected)
    if not args.send:
        print(f"Configured channels: {names}", file=out)
        print("Dry run: re-run with --send to deliver a test alert.", file=out)
        return 0
    dispatcher = SyncDispatcher(selected, retries=0)
    event = Event(
        check_id="test",
        check_name="cron-heartbeat test alert",
        old_status=CheckStatus.UP,
        new_status=CheckStatus.DOWN,
        detail="this is a test, no action needed",
    )
    dispatcher.submit(event, [])
    failed = 0
    for name, result in dispatcher.results[0].items():
        print(f"{name}: {result}", file=out)
        failed += result != "ok"
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None, out: IO[str] | None = None) -> int:
    out = out or sys.stdout
    args = build_parser().parse_args(argv)
    try:
        if args.command == "serve":
            return cmd_serve(args)
        if args.command == "ping":
            return cmd_ping(args, out)
        if args.command == "wrap":
            return cmd_wrap(args)
        if args.command == "checks":
            return cmd_checks(args, out)
        if args.command == "test-alert":
            return cmd_test_alert(args, out)
    except (ClientError, ConfigError) as exc:
        print(f"cron-heartbeat: error: {exc}", file=sys.stderr)
        return 2
    return 2  # pragma: no cover
