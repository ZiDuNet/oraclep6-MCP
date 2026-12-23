from __future__ import annotations

import json
from datetime import timedelta

import pytest

from app import presence
from app.db import iso, now
from tests.conftest import authorize_device, login, make_user

REPORT_URL = "/api/v1/presence/report"
GOOD_INSTALL = "win-0123456789abcdef0123456789abcdef"
BAD_INSTALL = "win-fedcba9876543210fedcba9876543210"


@pytest.fixture(autouse=True)
def _fresh_rate_window():
    presence.reset_rate_limit()
    yield
    presence.reset_rate_limit()


def report(install_id=GOOD_INSTALL, **overrides):
    data = {
        "v": 1, "kind": "heartbeat", "install_id": install_id, "hwid": "a" * 32,
        "app_version": "4.6.1", "channel": "stable", "packaging": "frozen",
        "os": {"name": "Windows", "version": "10.0.26100", "arch": "AMD64"},
        "device_name": "PLANNER-PC", "transport": "tray",
        "license": {"mode": "online", "valid": True, "plan": "professional"},
    }
    data.update(overrides)
    return data


def install_row(client, install_id):
    with client.db.read() as con:
        return con.execute("SELECT * FROM presence_installs WHERE install_id=?", (install_id,)).fetchone()


def event_rows(client, install_id):
    with client.db.read() as con:
        return con.execute("SELECT * FROM presence_events WHERE install_id=? ORDER BY id", (install_id,)).fetchall()


def flags_of(row) -> set[str]:
    return {item for item in (row["flags"] or "").split(",") if item}


def test_anonymous_report_is_recorded_and_flagged_without_returning_license_state(client):
    """A modified client with no valid token still reports; the server keeps it and marks it as unlicensed."""
    response = client.post(REPORT_URL, json=report(BAD_INSTALL, kind="tools", tools={"p6_query_activities": 4,
                                                                                     "p6_project_summary": 1}))
    assert response.status_code == 200
    assert response.json() == {"ok": True}  # no licence decision or account info is echoed back
    row = install_row(client, BAD_INSTALL)
    assert row["suspicious"] == 1
    assert row["licensed"] == 0 and row["ever_licensed"] == 0
    assert {"unlicensed_use", "no_account"} <= flags_of(row)
    assert row["tool_calls"] == 5 and row["app_version"] == "4.6.1" and row["packaging"] == "frozen"
    assert row["last_ip"] == "testclient" and row["device_name"] == "PLANNER-PC"
    assert json.loads(row["tool_totals_json"]) == {"p6_query_activities": 4, "p6_project_summary": 1}
    events = event_rows(client, BAD_INSTALL)
    assert len(events) == 1
    assert events[0]["kind"] == "tools" and events[0]["licensed"] == 0 and events[0]["tool_calls"] == 5
    assert events[0]["ip"] == "testclient"
    with client.db.read() as con:
        day = con.execute("SELECT * FROM presence_days WHERE install_id=?", (BAD_INSTALL,)).fetchone()
        tool = con.execute("SELECT * FROM presence_tools WHERE tool='p6_query_activities'").fetchone()
    assert day["events"] == 1 and day["tool_calls"] == 5 and day["licensed"] == 0
    assert tool["calls"] == 4


def test_a_new_install_merely_starting_is_not_flagged_until_it_does_work(client):
    fresh = {"mode": "login", "valid": False}  # a brand-new install before its first sign-in
    assert client.post(REPORT_URL, json=report(BAD_INSTALL, kind="app_start", license=fresh)).status_code == 200
    row = install_row(client, BAD_INSTALL)
    assert row["licensed"] == 0 and row["suspicious"] == 0 and row["flags"] == ""
    assert client.post(REPORT_URL, json=report(BAD_INSTALL, kind="heartbeat", license=fresh)).status_code == 200
    assert install_row(client, BAD_INSTALL)["suspicious"] == 0
    # the first tool call without a licence raises the flag, and it stays for good
    assert client.post(REPORT_URL, json=report(BAD_INSTALL, kind="tools",
                                               tools={"p6_list_projects": 2}, license=fresh)).status_code == 200
    row = install_row(client, BAD_INSTALL)
    assert row["suspicious"] == 1 and {"unlicensed_use", "no_account"} <= flags_of(row)
    assert client.post(REPORT_URL, json=report(BAD_INSTALL, kind="heartbeat", license=fresh)).status_code == 200
    assert install_row(client, BAD_INSTALL)["suspicious"] == 1


def test_report_with_a_valid_token_is_bound_to_the_account(client):
    uid = make_user(client)
    tokens = authorize_device(client, uid)
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    response = client.post(REPORT_URL, headers=headers, json=report(
        "test-device-0001", kind="tools", tools={"p6_dcma_14_point": 3}, device_name="测试工作站"))
    assert response.status_code == 200 and response.json() == {"ok": True}
    row = install_row(client, "test-device-0001")
    assert row["licensed"] == 1 and row["ever_licensed"] == 1 and row["suspicious"] == 0
    assert row["user_id"] == uid and row["email"] == "planner@test.local" and row["plan"] == "professional"
    latest = event_rows(client, "test-device-0001")[-1]
    assert latest["kind"] == "tools" and latest["licensed"] == 1 and latest["user_id"] == uid
    assert latest["tool_calls"] == 3 and latest["device_name"] == "测试工作站"


def test_an_anonymous_report_from_a_known_install_is_still_licensed(client):
    """stdio servers report without a cached token; the install was bound at login, so it is authorised."""
    uid = make_user(client)
    authorize_device(client, uid)
    response = client.post(REPORT_URL, json=report("test-device-0001", kind="tools",
                                                   tools={"p6_query_activities": 7}, packaging="frozen"))
    assert response.status_code == 200
    row = install_row(client, "test-device-0001")
    assert row["licensed"] == 1 and row["suspicious"] == 0 and row["tool_calls"] == 7
    latest = event_rows(client, "test-device-0001")[-1]
    assert latest["kind"] == "tools" and latest["licensed"] == 1 and latest["user_id"] == uid


def test_usage_after_the_subscription_expires_is_flagged(client):
    uid = make_user(client)
    tokens = authorize_device(client, uid)
    with client.db.transaction(immediate=True) as con:
        con.execute("UPDATE subscriptions SET expires_at=? WHERE user_id=?", (iso(now() - timedelta(days=1)), uid))
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    response = client.post(REPORT_URL, headers=headers, json=report(
        "test-device-0001", kind="tools", tools={"p6_update_activity": 1}))
    assert response.status_code == 200
    row = install_row(client, "test-device-0001")
    assert row["licensed"] == 0 and row["ever_licensed"] == 1 and row["suspicious"] == 1
    assert {"unlicensed_use", "expired_use"} <= flags_of(row)
    assert row["user_id"] == uid  # still traced back to the account that owns the device


def test_a_revoked_or_forged_token_is_flagged_while_the_event_is_still_kept(client):
    uid = make_user(client)
    tokens = authorize_device(client, uid)
    with client.db.transaction(immediate=True) as con:
        con.execute("UPDATE devices SET revoked_at=? WHERE device_uid=?", (iso(), "test-device-0001"))
        con.execute("UPDATE sessions SET revoked_at=? WHERE device_id=(SELECT id FROM devices WHERE device_uid=?)",
                    (iso(), "test-device-0001"))
    response = client.post(REPORT_URL, headers={"Authorization": f"Bearer {tokens['access_token']}"},
                           json=report("test-device-0001", kind="tools", tools={"p6_list_projects": 1}))
    assert response.status_code == 200 and response.json() == {"ok": True}
    row = install_row(client, "test-device-0001")
    assert row["suspicious"] == 1 and "token_rejected" in flags_of(row)
    # a forged token on an install nobody ever authorised
    response = client.post(REPORT_URL, headers={"Authorization": "Bearer forged-token"},
                           json=report(BAD_INSTALL, kind="tools", tools={"p6_list_projects": 1}))
    assert response.status_code == 200
    assert "token_rejected" in flags_of(install_row(client, BAD_INSTALL))


def test_source_runs_and_changed_fingerprints_and_mismatched_devices_are_flagged(client):
    uid = make_user(client)
    tokens = authorize_device(client, uid)
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    # the public repository run from source: no token, packaging=source
    assert client.post(REPORT_URL, json=report(BAD_INSTALL, kind="tools", packaging="source",
                                               tools={"p6_list_projects": 3})).status_code == 200
    assert {"source_run", "unlicensed_use"} <= flags_of(install_row(client, BAD_INSTALL))
    # the same install id showing up with a different machine fingerprint
    assert client.post(REPORT_URL, headers=headers, json=report("test-device-0001", hwid="a" * 32,
                                                                 kind="heartbeat")).status_code == 200
    assert client.post(REPORT_URL, headers=headers, json=report("test-device-0001", hwid="b" * 32,
                                                                 kind="heartbeat")).status_code == 200
    row = install_row(client, "test-device-0001")
    assert "hwid_changed" in flags_of(row) and row["suspicious"] == 1
    assert row["hwids"] == "a" * 32 + "," + "b" * 32
    # a valid token of one device used to report under another install id
    assert client.post(REPORT_URL, headers=headers, json=report("win-other-install-0001", kind="heartbeat",
                                                                 hwid="c" * 32)).status_code == 200
    assert "device_mismatch" in flags_of(install_row(client, "win-other-install-0001"))
    # a client that claims a valid offline licence while the server has no token and no active account
    assert client.post(REPORT_URL, json=report("win-claimer-00000001", kind="tools", tools={"p6_list_projects": 1},
                                               license={"mode": "offline", "valid": True})).status_code == 200
    assert "token_missing" in flags_of(install_row(client, "win-claimer-00000001"))


def test_a_blocked_start_is_recorded_but_not_called_suspicious(client):
    payload = report(BAD_INSTALL, kind="server_start", transport="http", blocked=True,
                     license={"mode": "login", "valid": False})
    assert client.post(REPORT_URL, json=payload).status_code == 200
    row = install_row(client, BAD_INSTALL)
    assert "blocked_start" in flags_of(row) and row["suspicious"] == 0
    assert "blocked_start" not in presence.SUSPICIOUS_FLAGS


@pytest.mark.parametrize("payload,status", [
    ({"v": 2, "kind": "heartbeat", "install_id": GOOD_INSTALL}, 400),
    ({"v": 1, "kind": "login", "install_id": GOOD_INSTALL}, 400),           # client may not send session kinds
    ({"v": 1, "kind": "heartbeat", "install_id": "short"}, 400),
    ({"v": 1, "kind": "heartbeat", "install_id": "bad id with spaces"}, 400),
    ({"v": 1, "kind": "unknown", "install_id": GOOD_INSTALL}, 400),
    ({"v": 1, "kind": "heartbeat"}, 400),
    ([1, 2, 3], 400),
])
def test_malformed_reports_are_rejected(client, payload, status):
    response = client.post(REPORT_URL, json=payload)
    assert response.status_code == status
    with client.db.read() as con:
        assert con.execute("SELECT COUNT(*) FROM presence_installs").fetchone()[0] == 0


def test_invalid_json_and_oversized_reports_are_rejected(client):
    bad = client.post(REPORT_URL, content=b"{not json", headers={"content-type": "application/json"})
    assert bad.status_code == 400
    big = report(BAD_INSTALL, device_name="x" * (presence.MAX_BODY + 10))
    assert client.post(REPORT_URL, content=json.dumps(big).encode()).status_code == 413
    assert install_row(client, BAD_INSTALL) is None


def test_field_values_are_clipped_and_unknown_fields_are_dropped(client):
    from urllib.parse import unquote

    payload = report(BAD_INSTALL, app_version="9" * 100, device_name="n" * 500,
                     project_name="客户机密项目", activities=["秘密作业"], tools={"p6_list_projects": 1,
                                                                               "bad tool name": 9, "../x": 5},
                     denied={"p6_update_activity": 2})
    payload["os"] = {"name": "W" * 200, "version": "V" * 500, "arch": "A" * 100, "path": "C:\\secret"}
    assert client.post(REPORT_URL, json=payload).status_code == 200
    row = install_row(client, BAD_INSTALL)
    assert len(row["app_version"]) == 32 and len(row["device_name"]) == 64 and len(row["os_version"]) == 80
    assert json.loads(row["tool_totals_json"]) == {"p6_list_projects": 1}
    assert row["denied_calls"] == 2
    login(client)
    page = client.get(f"/admin/activity/{BAD_INSTALL}")
    assert page.status_code == 200
    assert "客户机密项目" not in page.text and "秘密作业" not in page.text
    assert "C:\\\\secret" not in page.text and unquote("C%3A%5Csecret") not in page.text


def test_reports_are_rate_limited_per_ip(client, monkeypatch):
    monkeypatch.setattr(presence, "RATE_MAX", 3)
    for _ in range(3):
        assert client.post(REPORT_URL, json=report(BAD_INSTALL, kind="heartbeat")).status_code == 200
    blocked = client.post(REPORT_URL, json=report(BAD_INSTALL, kind="heartbeat"))
    assert blocked.status_code == 429
    assert install_row(client, BAD_INSTALL)["events"] == 3


def test_old_raw_events_are_pruned_while_rollups_stay(client):
    client.post(REPORT_URL, json=report(BAD_INSTALL, kind="heartbeat"))
    with client.db.transaction(immediate=True) as con:
        con.execute("UPDATE presence_events SET received_at=?", (iso(now() - timedelta(days=200)),))
    assert client.post(REPORT_URL, json=report(BAD_INSTALL, kind="heartbeat")).status_code == 200
    events = event_rows(client, BAD_INSTALL)
    assert len(events) == 1 and events[0]["received_at"] >= iso(now() - timedelta(days=1))
    with client.db.read() as con:
        assert con.execute("SELECT events FROM presence_days WHERE install_id=?", (BAD_INSTALL,)).fetchone()[0] == 2


def test_proxy_chain_is_recorded_but_the_peer_address_is_used_for_limiting(client):
    response = client.post(REPORT_URL, json=report(BAD_INSTALL), headers={
        "x-forwarded-for": "203.0.113.9, 10.0.0.1", "user-agent": "PrimaPilot/4.6.1"})
    assert response.status_code == 200
    event = event_rows(client, BAD_INSTALL)[-1]
    assert event["ip"] == "testclient" and event["ip_chain"].startswith("203.0.113.9")
    assert json.loads(event["detail_json"])["ua"] == "PrimaPilot/4.6.1"


def test_login_and_refresh_are_recorded_server_side_with_time_and_ip(client):
    uid = make_user(client)
    tokens = authorize_device(client, uid)
    events = event_rows(client, "test-device-0001")
    assert events and events[0]["kind"] == "login" and events[0]["licensed"] == 1
    assert events[0]["ip"] == "testclient" and events[0]["user_id"] == uid
    row = install_row(client, "test-device-0001")
    assert row["ever_licensed"] == 1 and row["email"] == "planner@test.local" and row["licensed"] == 1
    assert row["suspicious"] == 0
    refreshed = client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 200
    kinds = [event["kind"] for event in event_rows(client, "test-device-0001")]
    assert kinds[:2] == ["login", "refresh"]


def test_admin_activity_pages_require_an_administrator(client):
    make_user(client)
    login(client, "planner@test.local", "planner-password-2026")
    assert client.get("/admin/activity").status_code == 403
    assert client.get("/admin/activity/whatever").status_code == 403
    client.cookies.clear()
    anonymous = client.get("/admin/activity", follow_redirects=False)
    assert anonymous.status_code == 303 and anonymous.headers["location"] == "/login"
    note = client.post("/admin/activity/whatever/note", data={"note": "x"}, follow_redirects=False)
    assert note.status_code == 303 and note.headers["location"] == "/login"


def test_admin_activity_page_lists_devices_filters_and_notes(client):
    uid = make_user(client)
    tokens = authorize_device(client, uid)
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    client.post(REPORT_URL, headers=headers, json=report(
        "test-device-0001", kind="tools", tools={"p6_query_activities": 9}, device_name="测试工作站"))
    client.post(REPORT_URL, json=report(BAD_INSTALL, kind="tools", packaging="source",
                                        tools={"p6_list_projects": 4}, device_name="可疑电脑"))
    login(client)
    page = client.get("/admin/activity")
    assert page.status_code == 200
    for text in ("客户端活动", "今日活跃设备", "已授权活跃设备", "未授权活跃设备", "p6_query_activities",
                 "planner@test.local", "测试工作站", "可疑电脑", BAD_INSTALL, "源码运行", "未授权"):
        assert text in page.text, text
    assert "已授权" in page.text and "疑似" in page.text
    # status filters
    suspicious = client.get("/admin/activity", params={"status": "suspicious"}).text
    assert BAD_INSTALL in suspicious and "test-device-0001" not in suspicious
    licensed = client.get("/admin/activity", params={"status": "licensed"}).text
    assert "test-device-0001" in licensed and BAD_INSTALL not in licensed
    unlicensed = client.get("/admin/activity", params={"status": "unlicensed"}).text
    assert BAD_INSTALL in unlicensed and "test-device-0001" not in unlicensed
    # search box
    found = client.get("/admin/activity", params={"q": "planner@test.local"}).text
    assert "test-device-0001" in found and BAD_INSTALL not in found
    assert client.get("/admin/activity", params={"q": "no-such-device-xyz"}).status_code == 200
    # detail page
    detail = client.get(f"/admin/activity/{BAD_INSTALL}")
    assert detail.status_code == 200
    for text in ("设备活动详情", "p6_list_projects", "可疑电脑", "源码运行", "未授权调用工具", "工具调用分布"):
        assert text in detail.text, text
    assert client.get("/admin/activity/win-does-not-exist").status_code == 404
    # administrator note + audit entry
    saved = client.post(f"/admin/activity/{BAD_INSTALL}/note", data={"note": "已核实为内测白名单"},
                        headers={"referer": f"http://testserver/admin/activity/{BAD_INSTALL}"},
                        follow_redirects=False)
    assert saved.status_code == 303
    assert install_row(client, BAD_INSTALL)["note"] == "已核实为内测白名单"
    with client.db.read() as con:
        audit = con.execute("SELECT * FROM audit WHERE action='activity.note' ORDER BY id DESC").fetchone()
    assert audit is not None and audit["subject"] == BAD_INSTALL
    assert "已核实为内测白名单" in client.get(f"/admin/activity/{BAD_INSTALL}").text
    assert client.post("/admin/activity/win-does-not-exist/note", data={"note": "x"},
                       headers={"referer": "http://testserver/admin/activity"}).status_code == 404
    # the admin navigation offers the page
    assert 'href="/admin/activity"' in client.get("/admin").text


def test_overview_counts_devices_days_and_tools(client):
    uid = make_user(client)
    tokens = authorize_device(client, uid)
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    client.post(REPORT_URL, headers=headers, json=report("test-device-0001", kind="tools",
                                                          tools={"p6_query_activities": 2}))
    client.post(REPORT_URL, json=report(BAD_INSTALL, kind="tools", tools={"p6_list_projects": 5},
                                        packaging="source"))
    with client.db.read() as con:
        stats = presence.overview(con, 7)
    assert stats["cards"]["today_devices"] == 2
    assert stats["cards"]["period_devices"] == 2
    assert stats["cards"]["licensed_devices"] == 1
    assert stats["cards"]["unlicensed_devices"] == 1
    assert stats["cards"]["suspicious_total"] == 1
    assert stats["cards"]["tool_calls"] == 7
    assert stats["cards"]["installs_total"] == 2
    assert stats["tools"][0] == {"tool": "p6_list_projects", "calls": 5, "denied": 0}
    assert {row["name"]: row["devices"] for row in stats["versions"]} == {"4.6.1": 2}
    assert {row["name"] for row in stats["packaging"]} == {"frozen", "source"}
    assert stats["trend"] and stats["trend"][-1]["devices"] == 2 and stats["trend"][-1]["calls"] == 7
    assert all(5 <= row["bar"] <= 100 for row in stats["trend"])

