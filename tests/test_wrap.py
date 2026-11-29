from __future__ import annotations

import io
import sys

from cron_heartbeat.client import ClientError
from cron_heartbeat.wrap import run_wrapped


class PingLog:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail = fail

    def __call__(self, url: str, body: str) -> int:
        self.calls.append((url, body))
        if self.fail:
            raise ClientError("unreachable")
        return 200


URL = "http://hb.test/ping/abc"


def test_success_pings_start_and_zero() -> None:
    pings = PingLog()
    r = run_wrapped(URL + "/", [sys.executable, "-c", "pass"], ping=pings, err=io.StringIO())
    assert r.exit_status == 0
    assert [u for u, _ in pings.calls] == [URL + "/start", URL + "/0"]


def test_failure_reports_exit_code() -> None:
    pings = PingLog()
    r = run_wrapped(
        URL, [sys.executable, "-c", "raise SystemExit(3)"], ping=pings, err=io.StringIO()
    )
    assert r.exit_status == 3
    assert pings.calls[-1][0] == URL + "/3"


def test_send_output_captures_tail() -> None:
    pings = PingLog()
    out = io.StringIO()
    code = "import sys\nfor i in range(50): print('line', i)\nprint('oops', file=sys.stderr)"
    r = run_wrapped(
        URL,
        [sys.executable, "-u", "-c", code],
        ping=pings,
        send_output=True,
        capture_bytes=40,
        out=out,
        err=io.StringIO(),
    )
    assert "line 0" in out.getvalue()  # still echoed
    body = pings.calls[-1][1]
    assert len(body) <= 40 and body.endswith("oops\n")
    assert r.output_tail == body


def test_command_not_found_is_127() -> None:
    pings = PingLog()
    err = io.StringIO()
    r = run_wrapped(URL, ["definitely-not-a-real-command-xyz"], ping=pings, err=err)
    assert r.exit_status == 127
    assert pings.calls[-1][0] == URL + "/127"
    assert "command not found" in err.getvalue()


def test_ping_failures_do_not_break_job() -> None:
    pings = PingLog(fail=True)
    err = io.StringIO()
    r = run_wrapped(URL, [sys.executable, "-c", "pass"], ping=pings, err=err)
    assert r.exit_status == 0
    assert "warning: ping failed" in err.getvalue()


def test_signal_maps_to_128_plus_n() -> None:
    pings = PingLog()
    code = "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"
    r = run_wrapped(URL, [sys.executable, "-c", code], ping=pings, err=io.StringIO())
    assert r.exit_status == 143


def test_empty_command_rejected() -> None:
    import pytest

    with pytest.raises(ValueError):
        run_wrapped(URL, [], ping=PingLog())
