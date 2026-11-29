# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-11-29

### Added

- Ping endpoints `/ping/<uuid>`, `/start`, `/fail`, `/log` and `/<exit-code>` (GET, POST, HEAD), with optional request body stored as a log.
- Simple period + grace schedules and 5-field cron schedules with timezones (built-in parser, DST aware).
- Status model: `new`, `up`, `late`, `down`, `paused`; jobs that send `/start` and never finish go `down` after the grace time.
- Run durations measured from `/start` to the finishing ping.
- Alerts on down and recovery to Telegram, email (SMTP), Slack, Discord and a generic HMAC-signed webhook, with per-check channel selection and retries.
- Public HTML status page and `/status.json` that never expose ping URLs.
- Token-authenticated admin API for check CRUD, pause/resume, ping history and status flips.
- CLI: `serve`, `ping`, `wrap`, `checks` (`list`, `add`, `update`, `show`, `pause`, `resume`, `pings`, `delete` with dry run) and `test-alert` (dry run by default).
- SQLite storage with WAL mode and per-check ping retention.
- Dockerfile (non-root, healthcheck) and docker-compose file.

[Unreleased]: https://github.com/saizul/cron-heartbeat/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/saizul/cron-heartbeat/releases/tag/v0.1.0
