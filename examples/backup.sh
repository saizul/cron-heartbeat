#!/usr/bin/env bash
# Example: a backup script that reports its own start, failure and success.
set -euo pipefail

PING_URL="${CRON_HEARTBEAT_PING_URL:?set CRON_HEARTBEAT_PING_URL}"

ping() { curl -fsS -m 10 --retry 3 --data-raw "${2:-}" "$PING_URL$1" > /dev/null || true; }

ping /start
trap 'ping /fail "backup failed at line $LINENO"' ERR

tar -czf "/backups/site-$(date +%F).tar.gz" /var/www/site
find /backups -name 'site-*.tar.gz' -mtime +14 -delete

ping "" "backup ok: $(du -sh /backups | cut -f1)"
