"""``cron-heartbeat wrap -- <command>``: ping start, run, ping the exit status.

The wrapper never changes the behaviour of the wrapped job: it always exits
with the job's own exit status, and ping failures only print a warning.
"""

from __future__ import annotations

import collections
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from typing import IO

from .client import ClientError, send_ping

__all__ = ["WrapResult", "run_wrapped"]

PingFn = Callable[[str, str], int]


class WrapResult:
    def __init__(self, exit_status: int, duration: float, output_tail: str) -> None:
        self.exit_status = exit_status
        self.duration = duration
        self.output_tail = output_tail


def _default_ping(url: str, body: str) -> int:
    return send_ping(url, body)


def _safe_ping(ping: PingFn, url: str, body: str, err: IO[str]) -> None:
    try:
        status = ping(url, body)
    except ClientError as exc:
        print(f"cron-heartbeat: warning: ping failed: {exc}", file=err)
        return
    if status >= 400:
        print(f"cron-heartbeat: warning: ping returned HTTP {status}", file=err)


def run_wrapped(
    ping_url: str,
    command: Sequence[str],
    *,
    capture_bytes: int = 10_000,
    send_output: bool = False,
    ping: PingFn = _default_ping,
    out: IO[str] | None = None,
    err: IO[str] | None = None,
    popen: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
) -> WrapResult:
    """Run *command* between a ``/start`` ping and an exit-status ping.

    With *send_output* the last *capture_bytes* of combined stdout/stderr are
    sent as the ping body (they are still echoed to stdout as the job runs).
    """
    if not command:
        raise ValueError("no command given")
    out = out or sys.stdout
    err = err or sys.stderr
    base = ping_url.rstrip("/")
    _safe_ping(ping, base + "/start", "", err)
    started = time.monotonic()
    tail: collections.deque[str] = collections.deque()
    tail_len = 0
    try:
        if send_output:
            proc = popen(
                list(command),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                bufsize=1,
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                out.write(line)
                tail.append(line)
                tail_len += len(line)
                while tail_len > capture_bytes and len(tail) > 1:
                    tail_len -= len(tail.popleft())
            out.flush()
        else:
            proc = popen(list(command))
        returncode = proc.wait()
    except FileNotFoundError:
        print(f"cron-heartbeat: command not found: {command[0]}", file=err)
        returncode = 127
    except PermissionError:
        print(f"cron-heartbeat: permission denied: {command[0]}", file=err)
        returncode = 126
    except KeyboardInterrupt:
        returncode = 130
    duration = time.monotonic() - started
    # Killed by signal N -> shell convention 128 + N.
    exit_status = 128 - returncode if returncode < 0 else returncode
    exit_status = min(exit_status, 255)
    body = "".join(tail)[-capture_bytes:] if send_output else ""
    _safe_ping(ping, f"{base}/{exit_status}", body, err)
    return WrapResult(exit_status, duration, body)
