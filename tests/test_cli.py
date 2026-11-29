from __future__ import annotations

import argparse
import io
import sys

import pytest

from cron_heartbeat import cli, notify
from cron_heartbeat.cli import main, parse_duration

from .conftest import ADMIN_TOKEN, Live


@pytest.fixture
def env(live: Live, monkeypatch: pytest.MonkeyPatch) -> Live:
    monkeypatch.setenv("CRON_HEARTBEAT_URL", live.url)
    monkeypatch.setenv("CRON_HEARTBEAT_ADMIN_TOKEN", ADMIN_TOKEN)
    return live


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = main(list(argv), out=out)
    return code, out.getvalue()


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("90", 90), ("90s", 90), ("15m", 900), ("2h", 7200), ("1d", 86400), ("1w", 604800)],
)
def test_parse_duration(text: str, seconds: int) -> None:
    assert parse_duration(text) == seconds


def test_parse_duration_invalid() -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        parse_duration("1y")


def test_checks_add_list_show(env: Live) -> None:
    code, out = run(
        "checks",
        "add",
        "Nightly DB",
        "--slug",
        "db",
        "--schedule",
        "0 3 * * *",
        "--tz",
        "Asia/Dhaka",
        "--grace",
        "30m",
        "--tags",
        "prod,db",
    )
    assert code == 0 and "Ping URL: http://hb.test/ping/" in out
    code, out = run("checks", "list")
    assert code == 0 and "Nightly DB" in out and "0 3 * * *" in out
    code, out = run("checks", "show", "db")
    assert '"grace": 1800' in out


def test_checks_list_json_and_empty(env: Live) -> None:
    assert run("checks", "list") == (0, "No checks.\n")
    code, out = run("checks", "list", "--json")
    assert code == 0 and out.strip() == "[]"


def test_delete_is_dry_run_by_default(env: Live) -> None:
    run("checks", "add", "temp", "--slug", "temp")
    code, out = run("checks", "delete", "temp")
    assert code == 0 and "Dry run" in out
    assert "temp" in run("checks", "list")[1]
    code, out = run("checks", "delete", "temp", "--yes")
    assert "Deleted temp" in out
    assert run("checks", "list")[1] == "No checks.\n"


def test_pause_resume_update_pings(env: Live) -> None:
    run("checks", "add", "job", "--slug", "job")
    assert "Paused job" in run("checks", "pause", "job")[1]
    assert "Resumed job" in run("checks", "resume", "job")[1]
    assert '"timeout": 7200' in run("checks", "update", "job", "--timeout", "2h")[1]
    assert run("checks", "update", "job")[0] == 2
    check = env.monitor.store.get_check("job")
    assert check is not None
    assert run("ping", f"{env.url}/ping/{check.id}", "--exit", "0") == (0, "OK\n")
    assert "success" in run("checks", "pings", "job")[1]


def test_ping_flags(env: Live) -> None:
    check = env.monitor.store.create_check({"name": "p"}, timeout=3600, grace=60)
    url = f"{env.url}/ping/{check.id}"
    assert run("ping", url, "--start")[0] == 0
    assert run("ping", url, "--fail", "--body", "disk full")[0] == 0
    kinds = [p.kind.value for p in env.monitor.store.list_pings(check.id)]
    assert kinds == ["fail", "start"]
    assert run("ping", url, "--exit", "300")[0] == 2


def test_ping_unknown_check_errors(env: Live, capsys: pytest.CaptureFixture[str]) -> None:
    code, _ = run("ping", f"{env.url}/ping/00000000-0000-0000-0000-000000000000")
    assert code == 2
    assert "HTTP 404" in capsys.readouterr().err


def test_missing_token(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("CRON_HEARTBEAT_ADMIN_TOKEN", raising=False)
    assert run("checks", "list")[0] == 2
    assert "CRON_HEARTBEAT_ADMIN_TOKEN" in capsys.readouterr().err


def test_wrap_end_to_end(env: Live) -> None:
    check = env.monitor.store.create_check({"name": "w"}, timeout=3600, grace=60)
    code, _ = run(
        "wrap",
        "--url",
        f"{env.url}/ping/{check.id}",
        "--",
        sys.executable,
        "-c",
        "raise SystemExit(4)",
    )
    assert code == 4
    kinds = [(p.kind.value, p.exit_status) for p in env.monitor.store.list_pings(check.id)]
    assert kinds == [("fail", 4), ("start", None)]


def test_wrap_requires_url_and_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CRON_HEARTBEAT_PING_URL", raising=False)
    assert run("wrap", "--url", "", "--", "true")[0] == 2
    assert run("wrap", "--url", "http://x.test/ping/a")[0] == 2


def test_test_alert_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CRON_HEARTBEAT_SLACK_WEBHOOK_URL", "https://hooks.slack.test/x")
    code, out = run("test-alert")
    assert code == 0 and "slack" in out and "Dry run" in out


def test_test_alert_send(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CRON_HEARTBEAT_SLACK_WEBHOOK_URL", "https://hooks.slack.test/x")
    sent: list[bytes] = []

    def fake_post(url: str, body: bytes, headers: dict[str, str], timeout: float) -> int:
        sent.append(body)
        return 200

    original = notify.build_notifiers
    monkeypatch.setattr(cli, "build_notifiers", lambda s: original(s, fake_post))
    code, out = run("test-alert", "--send")
    assert code == 0 and "slack: ok" in out
    assert b"test alert" in sent[0]


def test_test_alert_none_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "SLACK_WEBHOOK_URL",
        "DISCORD_WEBHOOK_URL",
        "WEBHOOK_URL",
        "SMTP_HOST",
        "TELEGRAM_BOT_TOKEN",
    ):
        monkeypatch.delenv("CRON_HEARTBEAT_" + key, raising=False)
    assert run("test-alert")[0] == 1


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--version"])
    assert "cron-heartbeat 0.1.0" in capsys.readouterr().out
