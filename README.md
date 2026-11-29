# cron-heartbeat

[![CI](https://github.com/saizul/cron-heartbeat/actions/workflows/ci.yml/badge.svg)](https://github.com/saizul/cron-heartbeat/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/saizul/cron-heartbeat)](https://github.com/saizul/cron-heartbeat/releases)
[![License: MIT](https://img.shields.io/github/license/saizul/cron-heartbeat)](LICENSE)
[![Stars](https://img.shields.io/github/stars/saizul/cron-heartbeat?style=social)](https://github.com/saizul/cron-heartbeat/stargazers)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)

**Find out when your cron jobs, backups and workers stop running, not weeks later.**

cron-heartbeat is a small self-hosted dead man's switch. Every job gets a secret ping URL.
When a ping is late, a job reports a failure, or a job starts and never finishes, you get an
alert on Telegram, email, Slack, Discord or any webhook. When the job recovers, you get told
that too.

It is one Python package with **zero runtime dependencies** (standard library only) and a
single SQLite file. Run it with `pip install` or Docker on the smallest VPS you have.

```bash
# in your crontab
0 3 * * * cron-heartbeat wrap --url https://hb.example.com/ping/<uuid> -- /usr/local/bin/backup.sh
```

## Contents

- [Features](#features)
- [Install](#install)
- [Quick start](#quick-start)
- [How status is decided](#how-status-is-decided)
- [Ping API](#ping-api)
- [CLI reference](#cli-reference)
- [Admin API](#admin-api)
- [Configuration](#configuration)
- [Alert channels](#alert-channels)
- [Examples](#examples)
- [FAQ](#faq)
- [Roadmap](#roadmap)
- [Contributing](#contributing)

## Features

- **Ping URLs** per check: `/ping/<uuid>` for success, `/start`, `/fail`, `/log` and `/<exit-code>`.
  GET, POST and HEAD all work, so `curl`, `wget`, PowerShell and browsers can ping.
- **Two schedule types**: a simple period ("every 24h") or a **cron expression** with a
  timezone (`0 3 * * *` in `Asia/Dhaka`). The built-in cron parser handles ranges, steps,
  lists, month and weekday names, `@daily`-style macros and daylight-saving gaps.
- **Grace periods** so a slow night does not page you, and a `late` state you can see before
  it becomes `down`.
- **Hung job detection**: a job that sent `/start` and does not finish within the grace time
  goes `down`.
- **Run durations** measured from `/start` to the finishing ping.
- **Alerts on down and on recovery** to Telegram, email (SMTP), Slack, Discord and a generic
  JSON webhook signed with HMAC-SHA256. Pick channels per check. Failed sends are retried.
- **`cron-heartbeat wrap -- <cmd>`**: pings start, runs your command, reports its exit status
  and optionally the last 10 KB of output. It always exits with your command's own status and
  never fails your job because the monitor is unreachable.
- **Status page** (`/` and `/status.json`) that never shows ping URLs.
- **Admin API + CLI** with bearer-token auth: create, update, pause, resume, delete checks and
  read ping history and status flips. Deleting asks for `--yes` (dry run otherwise).
- **SQLite storage** in WAL mode with per-check ping retention.
- **Docker image** running as a non-root user with a built-in healthcheck.

## Install

```bash
pip install git+https://github.com/saizul/cron-heartbeat
# or, from a release: pip install cron_heartbeat-0.1.0-py3-none-any.whl
```

Requires Python 3.11 or newer. The package is not on PyPI yet; wheels are attached to each
[GitHub release](https://github.com/saizul/cron-heartbeat/releases).

With Docker:

```bash
git clone https://github.com/saizul/cron-heartbeat && cd cron-heartbeat
cp .env.example .env    # set CRON_HEARTBEAT_ADMIN_TOKEN and an alert channel
docker compose up -d
```

## Quick start

```bash
# 1. Start the server
export CRON_HEARTBEAT_ADMIN_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
export CRON_HEARTBEAT_TELEGRAM_BOT_TOKEN=...   # optional, see "Alert channels"
export CRON_HEARTBEAT_TELEGRAM_CHAT_ID=...
cron-heartbeat serve
# INFO cron-heartbeat 0.1.0 listening on http://127.0.0.1:8000

# 2. In another shell, create a check (the CLI talks to the admin API)
export CRON_HEARTBEAT_URL=http://127.0.0.1:8000
export CRON_HEARTBEAT_ADMIN_TOKEN=...          # same token
cron-heartbeat checks add "Nightly backup" --slug backup --schedule "0 3 * * *" \
    --tz Asia/Dhaka --grace 30m --tags prod,db
# Created Nightly backup (6f1c...)
# Ping URL: http://127.0.0.1:8000/ping/6f1c...

# 3. Ping it from your job
curl -fsS -m 10 --retry 3 http://127.0.0.1:8000/ping/6f1c...

# 4. Or wrap the job
cron-heartbeat wrap --url http://127.0.0.1:8000/ping/6f1c... -- ./backup.sh

# 5. Check what is going on
cron-heartbeat checks list
cron-heartbeat checks pings backup
open http://127.0.0.1:8000/
```

Before relying on alerts, send a test:

```bash
cron-heartbeat test-alert          # lists configured channels (dry run)
cron-heartbeat test-alert --send   # actually sends one
```

## How status is decided

| Status | Meaning |
| --- | --- |
| `new` | Created, never pinged. Never alerts. |
| `up` | Last run succeeded and the next one is not due yet. |
| `late` | The next ping is overdue but still inside the grace period. Shown, never alerted. |
| `down` | A failure was reported, the grace period passed, or a started job did not finish within the grace time. Alerts once. |
| `paused` | Monitoring is off. Pings are still recorded. |

"Due" means `last ping + timeout` for simple checks, or the next cron match after the last
ping for scheduled checks. A background sweep re-evaluates all checks every 30 seconds
(`CRON_HEARTBEAT_SWEEP_INTERVAL`), and every ping is evaluated immediately, so a failure
alert goes out right away.

You get one alert when a check goes `down` and one when it comes back `up`. Nothing repeats
in between.

## Ping API

All ping endpoints accept `GET`, `POST` and `HEAD`, need no auth (the UUID is the secret)
and reply `200 OK`. A POST body (up to `CRON_HEARTBEAT_MAX_BODY_BYTES`, 10 KB by default) is
stored with the ping, which is handy for log excerpts.

| Endpoint | Effect |
| --- | --- |
| `/ping/<uuid>` | Success |
| `/ping/<uuid>/start` | Job started (enables duration and hung-job detection) |
| `/ping/<uuid>/fail` | Failure, alerts immediately |
| `/ping/<uuid>/<0-255>` | Exit status: `0` is success, anything else is failure |
| `/ping/<uuid>/log` | Store the body only, no status change |

Unknown UUIDs return `404`. Pinging by slug is not supported on purpose: slugs are guessable.

## CLI reference

```text
cron-heartbeat serve [--host H] [--port P] [--db PATH] [--log-level LEVEL]
cron-heartbeat ping URL [--start | --fail | --log | --exit CODE] [--body TEXT]
cron-heartbeat wrap [--url URL] [--send-output] [--capture-bytes N] -- COMMAND [ARGS...]
cron-heartbeat checks list [--tag TAG] [--json]
cron-heartbeat checks add NAME [options]
cron-heartbeat checks update KEY [--name NAME] [options]
cron-heartbeat checks show|pause|resume KEY
cron-heartbeat checks pings KEY [--limit N]
cron-heartbeat checks delete KEY [--yes]
cron-heartbeat test-alert [--send] [--channel NAME ...]
```

`KEY` is a check UUID or slug. Check options: `--slug`, `--timeout 1d`, `--grace 1h`,
`--schedule "0 3 * * *"`, `--tz Europe/London`, `--tags a,b`, `--channels slack,email`,
`--description TEXT`. Durations accept `90`, `90s`, `15m`, `2h`, `1d` and `1w`.

The `checks` commands read `CRON_HEARTBEAT_URL` (default `http://127.0.0.1:8000`) and
`CRON_HEARTBEAT_ADMIN_TOKEN`. `wrap` reads `CRON_HEARTBEAT_PING_URL` when `--url` is not given.

`wrap` details:

- Exit status is passed through. A command killed by a signal reports `128 + N`
  (e.g. `143` for SIGTERM); a missing command reports `127`.
- Ping errors print a warning on stderr and are retried 3 times with backoff; they never
  change the job's result.
- `--send-output` merges stdout and stderr, still echoes them, and sends the last
  `--capture-bytes` (10 000 by default) with the final ping.

## Admin API

Enabled only when `CRON_HEARTBEAT_ADMIN_TOKEN` is set. Send `Authorization: Bearer <token>`.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/v1/checks[?tag=x]` | List checks |
| `POST` | `/api/v1/checks` | Create a check |
| `GET` | `/api/v1/checks/<key>` | Get one check |
| `PATCH` | `/api/v1/checks/<key>` | Update fields |
| `DELETE` | `/api/v1/checks/<key>` | Delete a check and its history |
| `POST` | `/api/v1/checks/<key>/pause` | Pause |
| `POST` | `/api/v1/checks/<key>/resume` | Resume (adopts the current status without alerting) |
| `GET` | `/api/v1/checks/<key>/pings[?limit=n]` | Recent pings |
| `GET` | `/api/v1/checks/<key>/flips[?limit=n]` | Status change history |

Check fields: `name` (required), `slug`, `description`, `tags`, `timeout` (seconds, min 60),
`grace` (seconds), `schedule` (cron expression or `null`), `tz`, `channels`.

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/checks \
  -H "Authorization: Bearer $CRON_HEARTBEAT_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "Queue worker", "timeout": 300, "grace": 120, "channels": ["slack"]}'
```

Errors are JSON: `{"error": "..."}` with `400`, `401`, `403`, `404`, `409` or `422`.

Public endpoints: `GET /` (HTML status page), `GET /status.json`, `GET /healthz`.

## Configuration

Everything is set with environment variables.

| Variable | Default | Description |
| --- | --- | --- |
| `CRON_HEARTBEAT_HOST` | `127.0.0.1` | Bind address (`0.0.0.0` in Docker) |
| `CRON_HEARTBEAT_PORT` | `8000` | Port |
| `CRON_HEARTBEAT_DB` | `cron-heartbeat.db` | SQLite file |
| `CRON_HEARTBEAT_BASE_URL` | `http://HOST:PORT` | Public URL, used in ping URLs and alerts |
| `CRON_HEARTBEAT_ADMIN_TOKEN` | unset | Admin API token, 16+ chars. Unset = admin API off |
| `CRON_HEARTBEAT_STATUS_PAGE` | `true` | Serve `/` and `/status.json` |
| `CRON_HEARTBEAT_SWEEP_INTERVAL` | `30` | Seconds between status sweeps |
| `CRON_HEARTBEAT_DEFAULT_TIMEOUT` | `86400` | Default period for new checks |
| `CRON_HEARTBEAT_DEFAULT_GRACE` | `3600` | Default grace for new checks |
| `CRON_HEARTBEAT_MAX_BODY_BYTES` | `10000` | Max stored ping body |
| `CRON_HEARTBEAT_PING_RETENTION` | `100` | Pings kept per check |

Alert channel variables are listed in the next section and in [`.env.example`](.env.example).

## Alert channels

Every configured channel receives every alert, unless a check lists `channels`.

| Channel | Variables | What is sent |
| --- | --- | --- |
| Telegram | `CRON_HEARTBEAT_TELEGRAM_BOT_TOKEN`, `CRON_HEARTBEAT_TELEGRAM_CHAT_ID` | Bot API [`sendMessage`](https://core.telegram.org/bots/api#sendmessage), plain text, link previews off |
| Email | `CRON_HEARTBEAT_SMTP_HOST`, `_PORT` (587), `_USERNAME`, `_PASSWORD`, `_FROM`, `_TO` (comma separated), `_STARTTLS` (true), `_SSL` (false, port 465) | Plain text email |
| Slack | `CRON_HEARTBEAT_SLACK_WEBHOOK_URL` | [Incoming webhook](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/) `{"text": ...}` |
| Discord | `CRON_HEARTBEAT_DISCORD_WEBHOOK_URL` | [Execute webhook](https://docs.discord.com/developers/resources/webhook) `{"content": ...}` (2000 char limit, mentions disabled) |
| Webhook | `CRON_HEARTBEAT_WEBHOOK_URL`, `CRON_HEARTBEAT_WEBHOOK_SECRET` | JSON event, see below |

Generic webhook payload:

```json
{
  "event": "check.down",
  "at": "2026-01-15T03:41:00Z",
  "check": {
    "id": "6f1c...",
    "name": "Nightly backup",
    "status": "down",
    "previous_status": "up",
    "tags": ["prod"],
    "last_ping_at": "2026-01-14T03:00:12+00:00",
    "last_duration": 812.4
  },
  "detail": "no ping received",
  "text": "[DOWN] Nightly backup is down\n..."
}
```

`event` is `check.down` or `check.up`. With a secret set, the request carries
`X-Cron-Heartbeat-Signature: sha256=<hex HMAC-SHA256 of the raw body>`; see
[`examples/verify_webhook.py`](examples/verify_webhook.py).

The Telegram, Slack and Discord request formats were checked against the official docs
linked above in November 2026.

## Examples

See [`examples/`](examples/): crontab lines, a self-reporting backup script, a systemd unit,
a Caddy reverse proxy config and a webhook signature verifier.

## FAQ

**Why not healthchecks.io or Cronitor?** Both are good. cron-heartbeat is for when you want
something tiny you fully own: no account, no external database, no runtime dependencies,
one SQLite file you can back up with `cp`.

**Why the standard library instead of FastAPI?** A monitor should be the most boring thing on
the box. `http.server` with threads is plenty for pings (a few requests per minute per job), it
installs anywhere Python 3.11 runs, and there is nothing to keep patched except Python itself.

**Is it safe to expose to the internet?** Put it behind a TLS reverse proxy (see
[`examples/Caddyfile`](examples/Caddyfile)). Ping URLs are random UUIDs, the admin API needs a
token and is off without one, and the status page never shows ping URLs. Turn the status page
off with `CRON_HEARTBEAT_STATUS_PAGE=false` if check names are sensitive.

**Will an outage of cron-heartbeat break my jobs?** No. `wrap` and the curl examples ignore
ping failures. You will simply not get pings recorded while it is down.

**What happens after a restart?** Status is stored. On start-up the server sweeps all checks
once, so anything that went down while it was offline alerts right away.

**Can I run several instances?** Not against the same SQLite file. Run one instance; it handles
hundreds of checks comfortably.

**Which cron syntax is supported?** Standard 5-field cron (minute, hour, day of month, month,
day of week) with `*`, `,`, `-`, `/`, names and `@yearly`, `@monthly`, `@weekly`, `@daily`,
`@hourly`. Like cron, if both day fields are restricted, either may match. Seconds fields,
`L`, `W` and `#` are not supported.

## Roadmap

Ideas marked *good first issue* are small and well scoped.

- [ ] SVG status badges per check or tag (*good first issue*)
- [ ] Prometheus `/metrics` endpoint (*good first issue*)
- [ ] Ntfy, Gotify, Pushover and Microsoft Teams channels (*good first issue* each)
- [ ] `cron-heartbeat checks export/import` as JSON for backups (*good first issue*)
- [ ] Repeat "still down" reminders at a configurable interval
- [ ] Per-IP rate limiting on ping endpoints
- [ ] Optional HTTP basic auth for the status page
- [ ] Run IDs (`?rid=`) to track overlapping runs of the same job
- [ ] PostgreSQL storage backend

## Contributing

Contributions are welcome, from typo fixes to new alert channels. Read
[CONTRIBUTING.md](CONTRIBUTING.md) for the dev setup and a list of beginner-friendly issues,
and please follow the [code of conduct](CODE_OF_CONDUCT.md). Security issues go through
[private reporting](SECURITY.md).

## License

[MIT](LICENSE) © Saizul Amin
