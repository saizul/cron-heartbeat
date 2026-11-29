# Security policy

## Supported versions

Security fixes are released for the latest minor version.

| Version | Supported |
| ------- | --------- |
| 0.1.x   | yes       |

## Reporting a vulnerability

Please do not open a public issue for security problems.

Use GitHub private vulnerability reporting instead: open the repository's
**Security** tab and choose **Report a vulnerability**
(https://github.com/saizul/cron-heartbeat/security/advisories/new).

Include the version, your deployment setup (Docker, bare metal, reverse proxy),
steps to reproduce and the impact you expect. You can expect an initial reply
within 5 working days. Once a fix is ready it is released and credited in the
changelog unless you prefer to stay anonymous.

## Security model in short

- Ping URLs contain a random UUID4. Anyone who knows a ping URL can send pings
  for that check, so treat ping URLs like passwords. They are never shown on the
  public status page.
- The admin API is disabled unless `CRON_HEARTBEAT_ADMIN_TOKEN` (16+ characters)
  is set. Tokens are compared in constant time.
- Secrets are read only from environment variables and are never logged.
  Alert error messages never include destination URLs.
- The server speaks plain HTTP. Run it behind a TLS reverse proxy when exposed
  to the internet.
