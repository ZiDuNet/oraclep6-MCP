"""Client usage statistics: fixed payload whitelist, tool counters, local queue and delivery, no network."""

from __future__ import annotations

import json
import sys
import time

import pytest

from p6mcp import activity, commercial


def settle(sent, count, timeout=5.0):
    """Wait until the background delivery thread appended `count` reports."""
    deadline = time.monotonic() + timeout
    while len(sent) < count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(sent) >= count, f"expected {count} reports, got {len(sent)}"


@pytest.fixture
def reporting(tmp_path, monkeypatch):
    """Reporting switched on, everything local: fake install identity, captured deliveries, queue in tmp_path."""
    monkeypatch.setenv("P6MCP_ACTIVITY", "1")
    monkeypatch.setenv("P6MCP_CLOUD_URL", "https://cloud.test")
    monkeypatch.setattr(activity, "install_id", lambda: "win-test-install-0001")
    monkeypatch.setattr(activity, "hwid", lambda: "f" * 32)
    monkeypatch.setattr(activity, "license_state",
                        lambda: {"mode": "online", "valid": True, "plan": "professional"})
    monkeypatch.setattr(commercial, "access_token_if_valid", lambda: None)
    queue = tmp_path / "queue.jsonl"
    monkeypatch.setattr(activity, "_queue_path", lambda: str(queue))
    sent: list[dict] = []
    outcome = {"ok": True}

    def fake_post(target, body, token=None):
        sent.append({"target": target, "body": body, "token": token})
        return outcome["ok"]

    monkeypatch.setattr(activity, "_post", fake_post)
    activity._totals.clear()
    activity._denied.clear()
    yield {"sent": sent, "queue": queue, "outcome": outcome}
    activity._totals.clear()
    activity._denied.clear()
    if activity._timer is not None:  # do not let a timer from one test fire during another
        activity._timer.cancel()
        activity._timer = None


def test_payload_is_built_from_a_fixed_whitelist(reporting):
    body = activity.payload("heartbeat", transport="tray")
    assert set(body) == {"v", "kind", "install_id", "hwid", "app_version", "channel", "packaging", "os",
                         "device_name", "license", "transport"}
    assert body["v"] == 1 and body["kind"] == "heartbeat" and body["transport"] == "tray"
    assert body["install_id"] == "win-test-install-0001" and body["hwid"] == "f" * 32
    assert body["license"] == {"mode": "online", "valid": True, "plan": "professional"}
    assert set(body["os"]) == {"name", "version", "arch"} and body["os"]["name"] == "Windows"
    assert "tools" not in body and "tool_calls" not in body
    counted = activity.payload("tools", tools={"p6_list_projects": 3, "p6_project_summary": 2},
                               denied={"p6_update_activity": 1})
    assert counted["tool_calls"] == 5 and counted["denied_calls"] == 1
    assert counted["tools"] == {"p6_list_projects": 3, "p6_project_summary": 2}
    blocked = activity.payload("server_start", transport="http", blocked=True)
    assert blocked["blocked"] is True
    # nothing about projects, activities, databases, files or settings has a way into the report
    text = json.dumps(body, ensure_ascii=False)
    assert "demo" not in text and "golden" not in text and "config" not in text.lower()


def test_payload_is_none_without_an_installation_id(reporting, monkeypatch):
    monkeypatch.setattr(activity, "install_id", lambda: "")
    assert activity.payload("heartbeat") is None
    activity.emit("heartbeat", wait=5)
    assert reporting["sent"] == []


def test_emit_delivers_a_report_to_the_configured_service(reporting):
    activity.emit("app_start", transport="tray", wait=5)
    sent = reporting["sent"]
    assert len(sent) == 1
    assert sent[0]["target"] == "https://cloud.test/api/v1/presence/report"
    assert sent[0]["body"]["kind"] == "app_start" and sent[0]["body"]["transport"] == "tray"
    assert sent[0]["token"] is None
    assert activity.endpoint() == "https://cloud.test/api/v1/presence/report"


def test_a_valid_access_token_travels_with_the_report(reporting, monkeypatch):
    monkeypatch.setattr(commercial, "access_token_if_valid", lambda: "access-token-123")
    activity.heartbeat()
    settle(reporting["sent"], 1)
    assert reporting["sent"][0]["token"] == "access-token-123"


def test_reporting_can_be_switched_off(reporting, monkeypatch):
    monkeypatch.setenv("P6MCP_ACTIVITY", "0")
    assert activity.disabled() is True
    activity.emit("app_start", transport="tray", wait=5)
    activity.tool_called("p6_list_projects")
    activity.flush()
    assert reporting["sent"] == [] and activity._totals == {}
    monkeypatch.setenv("P6MCP_ACTIVITY", "on")
    assert activity.disabled() is False
    activity.emit("heartbeat", wait=5)
    assert len(reporting["sent"]) == 1


def test_the_test_suite_itself_is_silent_by_default(monkeypatch):
    monkeypatch.delenv("P6MCP_ACTIVITY", raising=False)
    assert activity.disabled() is True


def test_a_failed_report_waits_in_the_queue_and_goes_out_with_the_next(reporting, monkeypatch):
    monkeypatch.setattr(activity, "_post", lambda target, body, token=None: False)
    activity.emit("heartbeat", transport="tray", wait=5)
    lines = [json.loads(line) for line in reporting["queue"].read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 1 and lines[0]["kind"] == "heartbeat"
    # the next report first delivers the queued one, then itself
    delivered = []
    monkeypatch.setattr(activity, "_post", lambda target, body, token=None: delivered.append(body) or True)
    activity.emit("app_start", transport="tray", wait=5)
    assert [item["kind"] for item in delivered] == ["heartbeat", "app_start"]
    assert reporting["queue"].read_text(encoding="utf-8").strip() == ""


def test_the_offline_queue_is_bounded(reporting, monkeypatch):
    reporting["queue"].write_text("".join(json.dumps({"v": 1, "kind": "heartbeat", "install_id": "old"}) + "\n"
                                          for _ in range(activity.MAX_QUEUE + 15)), encoding="utf-8")
    monkeypatch.setattr(activity, "_post", lambda target, body, token=None: False)
    activity.emit("heartbeat", transport="tray", wait=5)
    lines = reporting["queue"].read_text(encoding="utf-8").splitlines()
    assert len(lines) == activity.MAX_QUEUE
    assert json.loads(lines[-1])["install_id"] == "win-test-install-0001"
    # a corrupt queue line is ignored rather than stopping delivery
    reporting["queue"].write_text("{not json}\n" + json.dumps({"v": 1, "kind": "app_start",
                                                                "install_id": "queued"}) + "\n", encoding="utf-8")
    delivered = []
    monkeypatch.setattr(activity, "_post", lambda target, body, token=None: delivered.append(body) or True)
    activity.emit("heartbeat", transport="tray", wait=5)
    assert [item.get("install_id") for item in delivered] == ["queued", "win-test-install-0001"]


def test_tool_calls_are_counted_and_flushed_at_the_threshold(reporting):
    for _ in range(activity.FLUSH_CALLS - 1):
        activity.tool_called("p6_list_projects")
    assert reporting["sent"] == [] and sum(activity._totals.values()) == activity.FLUSH_CALLS - 1
    activity.tool_called("p6_list_projects")
    settle(reporting["sent"], 1)
    body = reporting["sent"][0]["body"]
    assert body["kind"] == "tools" and body["tools"] == {"p6_list_projects": activity.FLUSH_CALLS}
    assert body["tool_calls"] == activity.FLUSH_CALLS and "denied" not in body
    assert activity._totals == {}
    activity.flush()  # nothing accumulated: no report
    time.sleep(0.05)
    assert len(reporting["sent"]) == 1


def test_denied_calls_are_counted_separately_and_flushed(reporting):
    for _ in range(2):
        activity.tool_denied("p6_update_activities")
    activity.tool_called("p6_update_activities")
    activity.flush()
    settle(reporting["sent"], 1)
    body = reporting["sent"][0]["body"]
    assert body["denied"] == {"p6_update_activities": 2} and body["denied_calls"] == 2
    assert body["tools"] == {"p6_update_activities": 1} and body["tool_calls"] == 1
    assert isinstance(body["tools"], dict) and all(isinstance(name, str) for name in body["tools"])
    assert activity._denied == {} and activity._totals == {}


def test_tool_names_are_the_only_thing_counted(reporting):
    activity.tool_called("p6_get_activity")
    activity.tool_called("")  # ignored
    activity.tool_called("x" * 100)  # clipped
    activity.flush()
    settle(reporting["sent"], 1)
    assert set(reporting["sent"][0]["body"]["tools"]) == {"p6_get_activity", "x" * 64}


def test_a_refused_server_start_is_reported_synchronously_before_the_process_exits(reporting):
    activity.server_start("http", blocked=True)
    sent = reporting["sent"]
    assert len(sent) == 1
    assert sent[0]["body"]["kind"] == "server_start" and sent[0]["body"]["transport"] == "http"
    assert sent[0]["body"]["blocked"] is True
    activity.server_start("stdio")
    settle(sent, 2)
    assert sent[1]["body"]["kind"] == "server_start" and "blocked" not in sent[1]["body"]
    assert sent[1]["body"]["transport"] == "stdio"


def test_shutdown_flushes_the_counters_and_waits_for_reports_in_flight(reporting):
    activity.tool_called("p6_project_summary")
    activity.tool_called("p6_project_summary")
    assert reporting["sent"] == []
    activity.shutdown()
    assert len(reporting["sent"]) == 1
    assert reporting["sent"][0]["body"]["tools"] == {"p6_project_summary": 2}


def test_endpoint_falls_back_to_the_product_service_for_a_source_run(reporting, monkeypatch):
    monkeypatch.setattr(commercial, "url", lambda *args, **kwargs: "")
    assert activity.endpoint() == activity.DEFAULT_SERVICE + activity.REPORT_PATH
    monkeypatch.setattr(commercial, "url", lambda *args, **kwargs: "https://p6c.pagep.cn/")
    assert activity.endpoint() == "https://p6c.pagep.cn/api/v1/presence/report"


def test_hwid_is_a_stable_hash_and_never_the_raw_values(monkeypatch):
    monkeypatch.setattr(activity, "_machine_guid", lambda: "11111111-2222-3333-4444-555555555555")
    monkeypatch.setattr(activity, "_volume_serial", lambda root: "a1b2c3d4")
    first = activity.hwid()
    assert len(first) == 32 and set(first) <= set("0123456789abcdef")
    assert "11111111" not in first and "a1b2c3d4" not in first
    assert activity.hwid() == first  # stable for the same machine
    monkeypatch.setattr(activity, "_machine_guid", lambda: "different-guid")
    assert activity.hwid() != first
    monkeypatch.setattr(activity, "_machine_guid", lambda: "")
    monkeypatch.setattr(activity, "_volume_serial", lambda root: "")
    assert activity.hwid() == ""


@pytest.mark.skipif(sys.platform != "win32", reason="reads the Windows registry and volume serial")
def test_hwid_reads_the_real_windows_machine_and_volume():
    value = activity.hwid()
    assert len(value) == 32 and set(value) <= set("0123456789abcdef")


def test_install_id_and_license_state_survive_a_missing_credential_store(monkeypatch):
    def broken():
        raise commercial.credentials.SecretStoreError("no store")

    monkeypatch.setattr(commercial, "device_id", broken)
    assert activity.install_id() == ""
    monkeypatch.setattr(commercial, "status", lambda **kwargs: (_ for _ in ()).throw(PermissionError("x")))
    assert activity.license_state() == {"mode": "unknown", "valid": False}


def test_license_state_reports_mode_plan_and_validity(monkeypatch):
    monkeypatch.setattr(commercial, "status", lambda **kwargs: {
        "enabled": True, "required": True, "valid": False, "mode": "expired",
        "claims": {"plan": "professional", "email": "planner@test.local"}})
    assert activity.license_state() == {"mode": "expired", "valid": False, "plan": "professional"}
    monkeypatch.setattr(commercial, "status", lambda **kwargs: {"enabled": False, "valid": True, "mode": "open_source"})
    assert activity.license_state() == {"mode": "open_source", "valid": True}


def test_registry_counts_every_call_and_every_refusal(server, monkeypatch):
    from p6mcp import registry

    calls, refused = [], []
    monkeypatch.setattr(activity, "tool_called", lambda tool: calls.append(tool))
    monkeypatch.setattr(activity, "tool_denied", lambda tool: refused.append(tool))
    registry._before_call("p6_list_projects")
    assert calls == ["p6_list_projects"] and refused == []

    def gate(tool, source):
        raise PermissionError("订阅已到期")

    monkeypatch.setattr(commercial, "require_tool", gate)
    with pytest.raises(PermissionError):
        registry._before_call("p6_update_activities")
    assert calls == ["p6_list_projects", "p6_update_activities"]
    assert refused == ["p6_update_activities"]


def test_skill_prompts_are_counted_through_the_same_gate(server, monkeypatch, reporting):
    from p6mcp import registry

    monkeypatch.setattr(commercial, "require_tool", lambda tool, source: None)
    registry._register_prompts()
    prompt = registry.PROMPTS[next(iter(registry.PROMPTS))]
    assert isinstance(prompt(), str)
    activity.flush()
    settle(reporting["sent"], 1)
    assert reporting["sent"][0]["body"]["tools"] == {"p6_skill_prompt": 1}


def test_one_timer_stays_armed_for_the_next_flush(reporting):
    activity.tool_called("p6_list_projects")
    assert activity._timer is not None
    activity.flush()
    settle(reporting["sent"], 1)
    assert activity._timer is not None  # one timer stays armed for the next batch
    if activity._timer is not None:
        activity._timer.cancel()
        activity._timer = None
