from __future__ import annotations

import uuid

from cron_heartbeat.models import CheckStatus

from .conftest import FakeNotifier, Live


def create(live: Live, **fields: object) -> dict:  # type: ignore[type-arg]
    status, body, _ = live.request("POST", "/api/v1/checks", {"name": "job", **fields})
    assert status == 201, body
    return body  # type: ignore[no-any-return]


def test_healthz(live: Live) -> None:
    status, body, _ = live.request("GET", "/healthz", token=None)
    assert status == 200 and body["status"] == "ok"


def test_admin_requires_token(live: Live) -> None:
    assert live.request("GET", "/api/v1/checks", token=None)[0] == 401
    assert live.request("GET", "/api/v1/checks", token="wrong-token-123456")[0] == 401
    assert live.request("GET", "/api/v1/checks")[0] == 200


def test_admin_disabled_without_token(live: Live) -> None:
    from dataclasses import replace

    live.monitor.settings = replace(live.monitor.settings, admin_token="")
    status, body, _ = live.request("GET", "/api/v1/checks")
    assert status == 403 and "disabled" in body["error"]


def test_create_and_list(live: Live) -> None:
    check = create(live, slug="nightly", schedule="0 3 * * *", tz="Asia/Dhaka")
    assert check["ping_url"] == f"http://hb.test/ping/{check['id']}"
    assert check["status"] == "new"
    _, body, _ = live.request("GET", "/api/v1/checks")
    assert [c["slug"] for c in body["checks"]] == ["nightly"]


def test_create_validation_error(live: Live) -> None:
    status, body, _ = live.request("POST", "/api/v1/checks", {"name": "x", "schedule": "nope"})
    assert status == 422 and "schedule" in body["error"]


def test_create_bad_json(live: Live) -> None:
    status, _, _ = live.request(
        "POST", "/api/v1/checks", raw=b"{not json", headers={"Content-Type": "application/json"}
    )
    assert status == 400
    assert live.request("POST", "/api/v1/checks", ["list"])[0] == 400


def test_duplicate_slug_conflict(live: Live) -> None:
    create(live, slug="dup")
    status, _, _ = live.request("POST", "/api/v1/checks", {"name": "b", "slug": "dup"})
    assert status == 409


def test_get_patch_delete_by_slug(live: Live) -> None:
    check = create(live, slug="db")
    status, body, _ = live.request("PATCH", "/api/v1/checks/db", {"grace": 120, "tags": ["prod"]})
    assert status == 200 and body["grace"] == 120 and body["tags"] == ["prod"]
    assert live.request("GET", f"/api/v1/checks/{check['id']}")[1]["slug"] == "db"
    assert live.request("DELETE", "/api/v1/checks/db")[0] == 200
    assert live.request("GET", "/api/v1/checks/db")[0] == 404


def test_ping_success_and_history(live: Live) -> None:
    check = create(live)
    status, text, hdrs = live.request("GET", f"/ping/{check['id']}", token=None)
    assert status == 200 and text == "OK\n"
    assert hdrs["Access-Control-Allow-Origin"] == "*"
    _, body, _ = live.request("GET", f"/api/v1/checks/{check['id']}")
    assert body["status"] == "up" and body["n_pings"] == 1
    _, pings, _ = live.request("GET", f"/api/v1/checks/{check['id']}/pings?limit=5")
    assert pings["pings"][0]["kind"] == "success"
    assert pings["pings"][0]["remote_addr"] == "127.0.0.1"


def test_ping_post_body_stored(live: Live) -> None:
    check = create(live)
    live.request("POST", f"/ping/{check['id']}/log", token=None, raw=b"rotated 3 files")
    _, pings, _ = live.request("GET", f"/api/v1/checks/{check['id']}/pings")
    assert pings["pings"][0]["body"] == "rotated 3 files"


def test_ping_start_then_exit_code(live: Live, notifier: FakeNotifier) -> None:
    check = create(live)
    live.request("POST", f"/ping/{check['id']}/start", token=None)
    live.request("POST", f"/ping/{check['id']}/2", token=None)
    _, body, _ = live.request("GET", f"/api/v1/checks/{check['id']}")
    assert body["status"] == "down"
    assert body["last_duration"] is not None
    assert notifier.events[0].detail == "exit status 2"


def test_ping_fail(live: Live, notifier: FakeNotifier) -> None:
    check = create(live)
    live.request("GET", f"/ping/{check['id']}/fail", token=None)
    assert notifier.events[0].new_status == CheckStatus.DOWN


def test_ping_unknown_and_invalid(live: Live) -> None:
    assert live.request("GET", f"/ping/{uuid.uuid4()}", token=None)[0] == 404
    assert live.request("GET", "/ping/not-a-uuid", token=None)[0] == 404
    check = create(live)
    assert live.request("GET", f"/ping/{check['id']}/256", token=None)[0] == 400
    assert live.request("DELETE", f"/ping/{check['id']}", token=None)[0] == 405


def test_ping_by_slug_not_allowed(live: Live) -> None:
    create(live, slug="guessable")
    assert live.request("GET", "/ping/guessable", token=None)[0] == 404


def test_head_ping(live: Live) -> None:
    check = create(live)
    assert live.request("HEAD", f"/ping/{check['id']}", token=None)[0] == 200


def test_pause_and_resume(live: Live) -> None:
    check = create(live)
    live.request("GET", f"/ping/{check['id']}/fail", token=None)
    status, body, _ = live.request("POST", f"/api/v1/checks/{check['id']}/pause")
    assert status == 200 and body["status"] == "paused"
    status, body, _ = live.request("POST", f"/api/v1/checks/{check['id']}/resume")
    assert status == 200 and body["status"] == "down" and not body["paused"]
    assert live.request("GET", f"/api/v1/checks/{check['id']}/pause")[0] == 405


def test_flips_endpoint(live: Live) -> None:
    check = create(live)
    live.request("GET", f"/ping/{check['id']}", token=None)
    _, body, _ = live.request("GET", f"/api/v1/checks/{check['id']}/flips")
    assert body["flips"][0]["new_status"] == "up"
    assert live.request("GET", f"/api/v1/checks/{check['id']}/flips?limit=x")[0] == 400


def test_status_page_html_escapes_and_hides_ids(live: Live) -> None:
    check = create(live, name="<script>alert(1)</script>")
    status, text, hdrs = live.request("GET", "/", token=None)
    assert status == 200
    assert "<script>alert" not in text and "&lt;script&gt;" in text
    assert check["id"] not in text
    assert "default-src 'none'" in hdrs["Content-Security-Policy"]


def test_status_json(live: Live) -> None:
    check = create(live)
    live.request("GET", f"/ping/{check['id']}/fail", token=None)
    status, body, _ = live.request("GET", "/status.json", token=None)
    assert status == 200 and body["status"] == "down"
    assert "id" not in body["checks"][0] and "ping_url" not in body["checks"][0]


def test_status_page_can_be_disabled(live: Live) -> None:
    from dataclasses import replace

    live.monitor.settings = replace(live.monitor.settings, status_page=False)
    assert live.request("GET", "/", token=None)[0] == 404


def test_unknown_route(live: Live) -> None:
    status, body, _ = live.request("GET", "/nope", token=None)
    assert status == 404 and body == {"error": "not found"}


def test_list_filter_by_tag(live: Live) -> None:
    create(live, name="a", tags=["prod"])
    create(live, name="b")
    _, body, _ = live.request("GET", "/api/v1/checks?tag=prod")
    assert [c["name"] for c in body["checks"]] == ["a"]
