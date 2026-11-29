# Contributing to cron-heartbeat

Thanks for helping. This guide gets you from clone to pull request.

## Dev setup

You need Python 3.11 or newer.

```bash
git clone https://github.com/saizul/cron-heartbeat
cd cron-heartbeat
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

Run the server locally:

```bash
CRON_HEARTBEAT_ADMIN_TOKEN=dev-token-change-me cron-heartbeat serve --log-level DEBUG
```

## Checks to run before a pull request

These are exactly what CI runs:

```bash
ruff check .
ruff format --check .     # or `ruff format .` to fix
mypy                      # strict mode, configured in pyproject.toml
pytest
```

## Ground rules

- **No runtime dependencies.** The package uses only the standard library. Dev tools are fine.
- **No real network calls in tests.** HTTP channels take a `post` callable and SMTP takes a
  factory; pass fakes. Tests may start the server on `127.0.0.1` with port `0`.
- **Never log secrets.** Tokens, passwords and webhook URLs must not appear in logs, error
  messages or `repr()`. Use `field(repr=False)` for new secret settings.
- **Type everything.** `mypy --strict` must pass.
- Keep pull requests focused: one feature or fix each, with tests and a CHANGELOG entry
  under "Unreleased".

## Project layout

```text
src/cron_heartbeat/
  cronexpr.py   5-field cron parser and next-run calculation
  models.py     Check/Ping dataclasses, status rules, input validation
  store.py      SQLite storage
  monitor.py    ping handling, status flips, alert dispatch, sweeper
  notify.py     Telegram, email, Slack, Discord, webhook channels
  server.py     http.server routes: pings, status page, admin API
  client.py     HTTP client used by the CLI
  wrap.py       `cron-heartbeat wrap` implementation
  cli.py        argparse CLI
tests/          pytest suite (fixtures in conftest.py)
```

## Adding an alert channel

1. Add a class to `notify.py` with a `name` and a `send(event)` method. Reuse
   `_HttpNotifier._send_json` for JSON webhooks.
2. Add its settings to `config.py` (secrets with `repr=False`) and wire it into
   `build_notifiers`.
3. Add the name to `CHANNELS` in `models.py`.
4. Verify the request format against the provider's official docs and link them in the README.
5. Test the payload with a fake `post` callable.

## Good first issues

Pick one, comment on the issue (or open one) so nobody duplicates work, and ask questions
freely.

1. **SVG status badge**: `GET /badge/<tag>.svg` returning a shields-style badge for checks
   with that tag.
2. **Prometheus metrics**: `GET /metrics` with `cron_heartbeat_check_up{name="..."}` and
   last-ping age gauges, behind an optional token.
3. **ntfy channel**: POST plain text to an ntfy topic URL (`CRON_HEARTBEAT_NTFY_URL`).
4. **Gotify or Pushover channel**: same pattern as Slack.
5. **`checks export` / `checks import`**: dump and restore check definitions as JSON.
6. **Human-friendly durations in `checks list`**: show `1d` instead of `every 86400s`.
7. **`--json` for `checks pings`**: machine-readable output like `checks list --json`.
8. **Dark mode for the status page** using `prefers-color-scheme`.
9. **`cron-heartbeat checks next KEY`**: print the next five expected run times of a
   cron-scheduled check, using `CronExpression.next_after`.
10. **Docs**: a guide for monitoring Windows Task Scheduler jobs with PowerShell
    `Invoke-WebRequest`.

## Releasing (maintainers)

1. Update the version in `pyproject.toml` and `src/cron_heartbeat/__init__.py`.
2. Move CHANGELOG entries from "Unreleased" to the new version.
3. Tag `vX.Y.Z` and publish a GitHub release. The release workflow builds the sdist and
   wheel and attaches them to the release.
