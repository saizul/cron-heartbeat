"""Verify the X-Cron-Heartbeat-Signature header on a generic webhook (stdlib only).

Run: CRON_HEARTBEAT_WEBHOOK_SECRET=... python verify_webhook.py
then point CRON_HEARTBEAT_WEBHOOK_URL at http://127.0.0.1:9000/.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

SECRET = os.environ["CRON_HEARTBEAT_WEBHOOK_SECRET"].encode()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        expected = "sha256=" + hmac.new(SECRET, body, hashlib.sha256).hexdigest()
        supplied = self.headers.get("X-Cron-Heartbeat-Signature", "")
        if not hmac.compare_digest(expected, supplied):
            self.send_response(401)
            self.end_headers()
            return
        event = json.loads(body)
        print(event["event"], event["check"]["name"], event["detail"])
        self.send_response(204)
        self.end_headers()


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 9000), Handler).serve_forever()
