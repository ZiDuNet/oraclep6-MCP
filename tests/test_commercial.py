"""Optional cloud login and update integration, without network access."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from p6mcp import commercial, core_skills, skills
# Freeze the server settings on the session configuration during collection. Imported lazily by a test, the
# module would otherwise be bound to the temporary "basic" configuration a cloud_env test points P6MCP_CONFIG at.
from p6mcp.core import state as _state  # noqa: E402

assert _state.STARTUP.tool_profile == "full" and _state.STARTUP.allow_writes  # session configuration from conftest


def entitlement_claims(device="device-test", days=30, **features):
    stamp = datetime.now(UTC)
    return {"sub": "2", "email": "planner@test.local", "device_id": device, "issued_at": stamp.isoformat(),
            "subscription_expires_at": (stamp + timedelta(days=days)).isoformat(),
            "offline_until": (stamp + timedelta(days=7)).isoformat(),
            "features": features or {"writes": True, "shop": True, "data_sources": ["database", "xer", "eppm"]}}


@pytest.fixture
def cloud_env(tmp_path, monkeypatch):
    from p6mcp import commercial as live_commercial, config

    monkeypatch.setenv("P6MCP_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    key = Ed25519PrivateKey.generate()
    pem = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    monkeypatch.setenv("P6MCP_CLOUD_URL", "https://cloud.test")
    monkeypatch.setenv("P6MCP_CLOUD_PUBLIC_KEY", pem)
    saved = {}
    monkeypatch.setattr(commercial.credentials, "get",
                        lambda name: "device-test" if name == commercial.DEVICE_KEY else saved.get(name))
    monkeypatch.setattr(commercial.credentials, "set", lambda name, value: saved.__setitem__(name, value))
    commercial._STATUS_CACHE.clear()
    config.save({})
    assert live_commercial is commercial
    assert commercial.url() == "https://cloud.test"
    return key


def envelope(key, claims):
    body = json.dumps(claims, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return {"payload": base64.urlsafe_b64encode(body).decode().rstrip("="),
            "signature": base64.b64encode(key.sign(body)).decode(), "algorithm": "Ed25519", "key_id": "test"}


def test_login_link_preserves_device_after_browser_login(cloud_env, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    monkeypatch.setattr(commercial, 'request', lambda path, data: {
        'user_code': '1234-ABCD', 'device_code': 'private-poll-code'})
    pending = commercial.begin_login()
    dest = urlsplit(pending['verification_url'])
    assert dest.path == '/login' and parse_qs(dest.query)['next'] == ['/activate?code=1234-ABCD']
    assert 'private-poll-code' not in pending['verification_url']


def test_device_login_verifies_signature_and_device(cloud_env, monkeypatch):
    claims = {"sub": "2", "email": "planner@test.local", "device_id": "device-test",
              "issued_at": datetime.now(UTC).isoformat(),
              "subscription_expires_at": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
              "offline_until": (datetime.now(UTC) + timedelta(days=7)).isoformat()}
    monkeypatch.setattr(commercial, "request", lambda path, data: {
        "refresh_token": "new-refresh", "entitlement": envelope(cloud_env, claims)})
    saved = commercial.complete_login({"device_code": "pending"})
    assert saved["email"] == "planner@test.local"
    wrong = dict(claims, device_id="other-device")
    with pytest.raises(PermissionError):
        commercial.verify_envelope(envelope(cloud_env, wrong))
    tampered = envelope(cloud_env, claims)
    tampered["signature"] = base64.b64encode(b"0" * 64).decode()
    with pytest.raises(PermissionError):
        commercial.verify_envelope(tampered)


def test_login_gate_preserves_open_source_mode(tmp_path, monkeypatch):
    from p6mcp import config

    monkeypatch.setenv("P6MCP_CONFIG", str(tmp_path / "config.json"))
    config.save({})
    commercial._STATUS_CACHE.clear()
    monkeypatch.delenv("P6MCP_CLOUD_URL", raising=False)
    assert not commercial.required()
    assert commercial.status()["valid"]
    monkeypatch.setenv("P6MCP_CLOUD_URL", "https://cloud.test")
    monkeypatch.setenv("P6MCP_CLOUD_LOGIN_REQUIRED", "1")
    monkeypatch.setattr(commercial.credentials, "get", lambda name: None)
    state = commercial.status()
    assert state["required"] and not state["valid"]


def test_revoked_unedited_cloud_skill_removed_not_user_edit(cloud_env):
    assert commercial.url() == "https://cloud.test"
    assert core_skills.updates.__module__ == "p6mcp.core_skills"
    base = {"title": "Workflow", "description": "desc", "args": [], "template": "Run p6_project_summary.",
            "files": [], "enabled": True, "source": {"shop": "private", "version": 1, "sha256": "old"}}
    edited = dict(base, name="mine", source=dict(base["source"], content_sha="changed"))
    installed = dict(base, name="private", source=dict(base["source"], content_sha=""))
    installed["source"]["content_sha"] = skills.content_sha(installed)
    data = {"custom_skills": [installed, edited], "shop_enabled": True}
    updated, report = core_skills.updates(data, index={"skills": [], "error": None})
    assert report["revoked"] == ["private"]
    assert [x["name"] for x in updated["custom_skills"]] == ["mine"]


def test_expired_subscription_is_read_only_and_plan_features_are_enforced(cloud_env, monkeypatch):
    monkeypatch.setattr(commercial, "status", lambda: {
        "enabled": True, "required": True, "valid": False, "mode": "expired", "claims": entitlement_claims(days=-1)})
    commercial.require_tool("p6_list_projects", "database")
    with pytest.raises(PermissionError, match="只读"):
        commercial.require_tool("p6_update_activities", "database")
    monkeypatch.setattr(commercial, "status", lambda: {
        "enabled": True, "required": True, "valid": True, "mode": "online", "claims": entitlement_claims(writes=False)})
    with pytest.raises(PermissionError, match="写入权限"):
        commercial.require_tool("p6_update_activities", "database")
    commercial.require_tool("p6_list_projects", "database")
    monkeypatch.setattr(commercial, "status", lambda: {
        "enabled": True, "required": True, "valid": True, "mode": "online",
        "claims": entitlement_claims(data_sources=["database", "xer"])})
    commercial.require_tool("p6_list_projects", "xer")
    with pytest.raises(PermissionError, match="eppm"):
        commercial.require_tool("p6_eppm_status", "eppm")


def test_old_signed_entitlement_cannot_replace_newer_one(cloud_env, monkeypatch):
    saved = {}
    monkeypatch.setattr(commercial.credentials, "set", lambda name, value: saved.__setitem__(name, value))
    monkeypatch.setattr(commercial.credentials, "get",
                        lambda name: "device-test" if name == commercial.DEVICE_KEY else saved.get(name))
    commercial.save_session({"refresh_token": "new", "entitlement": envelope(cloud_env, entitlement_claims(days=60))})
    old = entitlement_claims(days=10)
    old["issued_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    with pytest.raises(PermissionError, match="拒绝覆盖"):
        commercial.save_session({"refresh_token": "stolen", "entitlement": envelope(cloud_env, old)})
    assert saved[commercial.REFRESH_KEY] == "new"


def test_higher_revision_entitlement_wins_after_admin_shortens_expiry(cloud_env, monkeypatch):
    saved = {}
    monkeypatch.setattr(commercial.credentials, "set", lambda name, value: saved.__setitem__(name, value))
    monkeypatch.setattr(commercial.credentials, "get",
                        lambda name: "device-test" if name == commercial.DEVICE_KEY else saved.get(name))
    first = entitlement_claims(days=60)
    first["revision"] = 3
    commercial.save_session({"refresh_token": "r1", "entitlement": envelope(cloud_env, first)})
    shortened = entitlement_claims(days=10)
    shortened["revision"] = 4
    commercial.save_session({"refresh_token": "r2", "entitlement": envelope(cloud_env, shortened)})
    assert saved[commercial.REFRESH_KEY] == "r2"
    assert json.loads(saved[commercial.ENTITLEMENT_TRUST_KEY])["revision"] == 4
    replay = entitlement_claims(days=90)
    replay["revision"] = 3
    with pytest.raises(PermissionError, match="拒绝覆盖"):
        commercial.save_session({"refresh_token": "r3", "entitlement": envelope(cloud_env, replay)})
    assert saved[commercial.REFRESH_KEY] == "r2"


def test_same_revision_entitlement_still_rejects_shorter_expiry(cloud_env, monkeypatch):
    saved = {}
    monkeypatch.setattr(commercial.credentials, "set", lambda name, value: saved.__setitem__(name, value))
    monkeypatch.setattr(commercial.credentials, "get",
                        lambda name: "device-test" if name == commercial.DEVICE_KEY else saved.get(name))
    first = entitlement_claims(days=60)
    first["revision"] = 5
    commercial.save_session({"refresh_token": "r1", "entitlement": envelope(cloud_env, first)})
    tampered = entitlement_claims(days=10)
    tampered["revision"] = 5
    with pytest.raises(PermissionError, match="拒绝覆盖"):
        commercial.save_session({"refresh_token": "r2", "entitlement": envelope(cloud_env, tampered)})
    assert saved[commercial.REFRESH_KEY] == "r1"


def test_commercial_build_pins_cloud_and_requires_login(cloud_env, monkeypatch):
    from p6mcp import config

    monkeypatch.setenv("P6MCP_COMMERCIAL_BUILD", "1")
    assert commercial.managed() and commercial.required()
    with pytest.raises(config.ConfigError, match="安装策略"):
        config.save({"cloud_url": "https://attacker.invalid"})
    config.save({"cloud_entitlement_public_key": "previous local setting"})
    assert commercial.public_key() == os.environ["P6MCP_CLOUD_PUBLIC_KEY"]


def test_explicit_service_rejection_does_not_fall_back_to_offline_entitlement(cloud_env, monkeypatch):
    claims = entitlement_claims(days=30)
    commercial.save_session({"refresh_token": "refresh", "entitlement": envelope(cloud_env, claims)})
    monkeypatch.setattr(commercial, "_refresh_session", lambda *args, **kwargs: (_ for _ in ()).throw(
        PermissionError("设备已解绑，请重新登录")))
    commercial._STATUS_CACHE.clear()
    state = commercial.status(refresh=True)
    assert state["valid"] is False
    assert state["mode"] == "login"
    assert "解绑" in state["error"]
    # A subsequent stdio process or ordinary tool call must not regain access
    # from the entitlement cache that the service just rejected.
    assert commercial.status()["valid"] is False


def test_real_network_failure_keeps_a_verified_offline_window(cloud_env, monkeypatch):
    claims = entitlement_claims(days=30)
    commercial.save_session({"refresh_token": "refresh", "entitlement": envelope(cloud_env, claims)})
    monkeypatch.setattr(commercial, "_refresh_session", lambda *args, **kwargs: (_ for _ in ()).throw(
        ConnectionError("network unavailable")))
    commercial._STATUS_CACHE.clear()
    state = commercial.status(refresh=True)
    assert state["valid"] is True
    assert state["mode"] == "offline"


@pytest.mark.parametrize("status_code", [429, 500, 503])
def test_transient_service_failure_keeps_a_verified_offline_window(cloud_env, monkeypatch, status_code):
    claims = entitlement_claims(days=30)
    commercial.save_session({"refresh_token": "refresh", "entitlement": envelope(cloud_env, claims)})
    error = commercial.ServiceResponseError(status_code, "service unavailable")
    monkeypatch.setattr(commercial, "_refresh_session", lambda *args, **kwargs: (_ for _ in ()).throw(error))
    commercial._STATUS_CACHE.clear()
    state = commercial.status(refresh=True)
    assert state["valid"] is True
    assert state["mode"] == "offline"


def test_startup_uses_a_verified_offline_entitlement_without_rotating_refresh(cloud_env, monkeypatch):
    claims = entitlement_claims(days=30)
    commercial.save_session({"refresh_token": "refresh", "entitlement": envelope(cloud_env, claims)})
    commercial._STATUS_CACHE.clear()
    monkeypatch.setattr(commercial, "_refresh_session",
                        lambda *args, **kwargs: pytest.fail("startup must not rotate the refresh token"))
    state = commercial.status()
    assert state["valid"] is True
    assert state["mode"] == "offline"
    assert state["claims"]["sub"] == "2"


def test_explicit_account_check_rotates_the_refresh_token(cloud_env, monkeypatch):
    claims = entitlement_claims(days=30)
    commercial.save_session({"refresh_token": "old-refresh", "entitlement": envelope(cloud_env, claims)})
    commercial._STATUS_CACHE.clear()
    calls = []

    def fake_refresh(force=False):
        calls.append(force)
        commercial.save_session({"refresh_token": "new-refresh",
                                 "entitlement": envelope(cloud_env, entitlement_claims(days=31))})
        return "access", claims

    monkeypatch.setattr(commercial, "_refresh_session", fake_refresh)
    state = commercial.status(refresh=True)
    assert state["mode"] == "online" and calls == [True]


def test_expired_offline_window_requires_a_refresh(cloud_env, monkeypatch):
    monkeypatch.setenv("P6MCP_CLOUD_LOGIN_REQUIRED", "1")
    claims = entitlement_claims(days=30)
    claims["offline_until"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    commercial.save_session({"refresh_token": "refresh", "entitlement": envelope(cloud_env, claims)})
    commercial._STATUS_CACHE.clear()
    calls = []

    def fake_refresh(force=False):
        calls.append(force)
        return None, None

    monkeypatch.setattr(commercial, "_refresh_session", fake_refresh)
    state = commercial.status()
    assert not state["valid"] and state["mode"] == "login"
    assert calls == [False]


@pytest.mark.parametrize("status_code", [401, 403])
def test_authoritative_http_rejection_does_not_fall_back_to_offline_entitlement(
        cloud_env, monkeypatch, status_code):
    claims = entitlement_claims(days=30)
    commercial.save_session({"refresh_token": "refresh", "entitlement": envelope(cloud_env, claims)})
    error = commercial.ServiceResponseError(status_code, "access denied")
    monkeypatch.setattr(commercial, "_refresh_session", lambda *args, **kwargs: (_ for _ in ()).throw(error))
    commercial._STATUS_CACHE.clear()
    state = commercial.status(refresh=True)
    assert state["valid"] is False
    assert state["mode"] == "login"


def test_missing_refresh_token_discards_a_cached_successful_status(cloud_env, monkeypatch):
    claims = entitlement_claims(days=30)
    commercial.save_session({"refresh_token": "refresh", "entitlement": envelope(cloud_env, claims)})
    commercial._STATUS_CACHE[commercial.url()] = (float("inf"), {
        "enabled": True, "valid": True, "mode": "online", "claims": claims})
    monkeypatch.setattr(commercial.credentials, "get",
                        lambda name: "device-test" if name == commercial.DEVICE_KEY else None)
    state = commercial.status()
    assert state["valid"] is False
    assert state["mode"] == "login"


def test_authorized_request_refreshes_once_after_access_token_expires(cloud_env, monkeypatch):
    calls = []
    tokens = iter(["expired-access", "fresh-access"])
    monkeypatch.setattr(commercial, "access_token", lambda: next(tokens))
    monkeypatch.setattr(commercial, "invalidate_access", lambda: calls.append("invalidate"))

    def fake_request(path, payload=None, token=None, method=None, timeout=12):
        calls.append((path, token))
        if token == "expired-access":
            raise commercial.ServiceResponseError(401, "access token expired")
        return {"ok": True}

    monkeypatch.setattr(commercial, "request", fake_request)
    assert commercial.request_authorized("/api/v1/updates/check", {}) == {"ok": True}
    assert calls == [("/api/v1/updates/check", "expired-access"), "invalidate",
                     ("/api/v1/updates/check", "fresh-access")]


def test_authorized_request_does_not_loop_when_refresh_cannot_replace_the_token(cloud_env, monkeypatch):
    calls = []
    monkeypatch.setattr(commercial, "access_token", lambda: "same-token")
    monkeypatch.setattr(commercial, "invalidate_access", lambda: calls.append("invalidate"))

    def fake_request(*args, **kwargs):
        calls.append("request")
        raise commercial.ServiceResponseError(401, "access token expired")

    monkeypatch.setattr(commercial, "request", fake_request)
    with pytest.raises(commercial.ServiceResponseError, match="expired"):
        commercial.request_authorized("/api/v1/updates/check", {})
    assert calls == ["request", "invalidate", "request"]


def test_refresh_reloads_the_latest_token_after_waiting_for_the_session_lock(cloud_env, monkeypatch):
    saved = {"cloud:refresh": "initial"}
    monkeypatch.setattr(commercial.credentials, "get",
                        lambda name: "device-test" if name == commercial.DEVICE_KEY else saved.get(name))
    monkeypatch.setattr(commercial.credentials, "set", lambda name, value: saved.__setitem__(name, value))
    seen = []

    def fake_request(path, payload):
        seen.append(payload["refresh_token"])
        return {"refresh_token": "rotated", "entitlement": envelope(cloud_env, entitlement_claims())}

    monkeypatch.setattr(commercial, "request", fake_request)
    first = commercial._refresh_session()
    saved["cloud:refresh"] = "rotated"
    second = commercial._refresh_session(force=True)
    assert seen == ["initial", "rotated"]
    assert first[1]["sub"] == second[1]["sub"] == "2"


@pytest.mark.skipif(os.name != "nt", reason="The tray and stdio processes share this Windows file lock.")
def test_session_lock_serializes_windows_processes(tmp_path):
    counter = tmp_path / "counter.txt"
    env = dict(os.environ, LOCALAPPDATA=str(tmp_path / "local"), LOCK_COUNTER=str(counter))
    code = (
        "import os, time\n"
        "from p6mcp import commercial\n"
        "with commercial._session_lock():\n"
        "    p = os.environ['LOCK_COUNTER']\n"
        "    try:\n"
        "        n = int(open(p, encoding='utf-8').read())\n"
        "    except FileNotFoundError:\n"
        "        n = 0\n"
        "    time.sleep(0.3)\n"
        "    open(p, 'w', encoding='utf-8').write(str(n + 1))\n"
    )
    first = subprocess.Popen([sys.executable, "-c", code], env=env)
    try:
        second = subprocess.Popen([sys.executable, "-c", code], env=env)
        assert first.wait(timeout=15) == 0
        assert second.wait(timeout=15) == 0
    finally:
        for process in (first,):
            if process.poll() is None:
                process.kill()
    assert counter.read_text(encoding="utf-8") == "2"


def test_logout_revokes_the_remote_session_before_deleting_credentials(cloud_env, monkeypatch):
    calls = []
    monkeypatch.setattr(commercial, "_refresh_session", lambda: ("access-token", {}))
    def fake_request(path, payload, token, method):
        calls.append((path, payload, token, method))
        return {"ok": True}

    monkeypatch.setattr(commercial, "request", fake_request)
    commercial.logout()
    assert calls == [("/api/v1/auth/logout", {}, "access-token", "POST")]


def test_logout_still_clears_local_credentials_when_the_service_is_unavailable(cloud_env, monkeypatch):
    monkeypatch.setattr(commercial, "_refresh_session",
                        lambda: (_ for _ in ()).throw(ConnectionError("offline")))
    commercial.logout()
    assert commercial.credentials.get(commercial.REFRESH_KEY) is None


def test_managed_login_opens_browser_without_saving_service_settings(qtbot, cloud_env, monkeypatch):
    from p6mcp import config
    from p6mcp.settings_app import account_page
    from test_settings_app import make

    monkeypatch.setenv("P6MCP_COMMERCIAL_BUILD", "1")
    opened = []
    monkeypatch.setattr(commercial, "begin_login", lambda: {"verification_url": "https://cloud.test/device"})
    monkeypatch.setattr(account_page.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    window = make(qtbot, {"language": "zh"})
    page = window.page(account_page.AccountPage)
    qtbot.waitUntil(lambda: page.job is None)
    assert window.stack.currentWidget().widget() is page and page.advanced_btn.isHidden()
    monkeypatch.setattr(window, "save", lambda: pytest.fail("managed login must not save settings"))
    page.login_btn.click()
    qtbot.waitUntil(lambda: page.job is None)
    page.poll_timer.stop()
    assert opened == ["https://cloud.test/device"]
    saved = config.read_file()[0]
    assert not saved["cloud_url"] and not saved["cloud_entitlement_public_key"]


def test_entitlement_gate_is_applied_by_registry(server, cloud_env, monkeypatch):
    from p6mcp import registry

    assert registry._state.STARTUP is server.STARTUP
    monkeypatch.setattr(commercial, "status", lambda: {
        "enabled": True, "required": True, "valid": True, "mode": "online",
        "claims": entitlement_claims(writes=False)})
    with pytest.raises(PermissionError, match="写入权限"):
        registry._before_call("p6_update_activities")


def test_skill_prompt_uses_the_same_entitlement_gate(server, monkeypatch):
    from p6mcp import registry

    calls = []
    monkeypatch.setattr(commercial, "require_tool", lambda tool, source: calls.append((tool, source)))
    registry._register_prompts()
    prompt = registry.PROMPTS[next(iter(registry.PROMPTS))]
    prompt()
    assert ("p6_skill_prompt", "skill") in calls


def test_skill_prompt_passes_the_real_entitlement_gate_for_a_paid_plan(server, monkeypatch):
    from p6mcp import policy, registry

    monkeypatch.setattr(commercial, "status", lambda: {
        "enabled": True, "required": True, "valid": True, "mode": "online", "claims": entitlement_claims()})
    text = registry.PROMPTS[next(iter(registry.PROMPTS))]()
    assert isinstance(text, str) and text.strip()
    # The prompt callable stays outside the tool registry: read-only classification only, never a listed tool.
    assert policy.is_write("p6_skill_prompt") is False
    assert "p6_skill_prompt" not in policy.TOOL_KIND
    assert "p6_skill_prompt" not in server.REGISTERED and "p6_skill_prompt" not in server.LISTED


@pytest.mark.parametrize(("mode", "valid"), [("online", True), ("offline", True), ("expired", False)])
def test_skill_prompt_is_not_limited_by_writes_shop_or_data_sources(server, monkeypatch, mode, valid):
    from p6mcp import registry

    claims = {"features": {"writes": False, "shop": False, "data_sources": ["database"]}}
    monkeypatch.setattr(commercial, "status", lambda: {
        "enabled": True, "required": True, "valid": valid, "mode": mode, "claims": claims})
    commercial.require_tool("p6_skill_prompt", "skill")
    assert registry.PROMPTS[next(iter(registry.PROMPTS))]()
    commercial.require_tool("p6_list_projects", "database")
    if mode == "expired":
        with pytest.raises(PermissionError, match="只读"):
            commercial.require_tool("p6_update_activities", "database")
    else:
        with pytest.raises(PermissionError, match="写入权限"):
            commercial.require_tool("p6_update_activities", "database")
        with pytest.raises(PermissionError, match="数据源权限"):
            commercial.require_tool("p6_eppm_status", "eppm")
        with pytest.raises(PermissionError, match="技能商店权限"):
            commercial.require_tool("p6_shop_search", "database")


def test_skill_prompt_still_requires_login_when_the_build_requires_it(server, monkeypatch):
    monkeypatch.setenv("P6MCP_CLOUD_URL", "https://cloud.test")
    monkeypatch.setenv("P6MCP_CLOUD_LOGIN_REQUIRED", "1")
    monkeypatch.setattr(commercial, "status", lambda: {
        "enabled": True, "required": True, "valid": False, "mode": "login"})
    with pytest.raises(PermissionError, match="请先"):
        commercial.require_tool("p6_skill_prompt", "skill")


def test_skill_prompt_is_untouched_without_a_cloud_service(server, monkeypatch):
    from p6mcp import registry

    monkeypatch.delenv("P6MCP_CLOUD_URL", raising=False)
    monkeypatch.setattr(commercial, "status", lambda: {
        "enabled": False, "required": False, "valid": True, "mode": "open_source"})
    assert registry.PROMPTS[next(iter(registry.PROMPTS))]()


@pytest.mark.parametrize("argv", [[], ["--http"], ["--remote"]])
def test_commercial_entry_points_refuse_to_start_without_a_valid_entitlement(
        argv, cloud_env, monkeypatch, capsys):
    import importlib
    import sys

    monkeypatch.setattr(commercial, "require_runtime",
                        lambda: (_ for _ in ()).throw(PermissionError("设备已解绑")))
    monkeypatch.setattr(sys, "argv", ["p6mcp-server", *argv])
    main_module = importlib.import_module("p6mcp.__main__")
    with pytest.raises(SystemExit) as raised:
        main_module.main()
    assert raised.value.code == 3
    assert "设备已解绑" in capsys.readouterr().err


def test_account_does_not_show_verified_without_complete_claims(qtbot, monkeypatch):
    from p6mcp.settings_app.account_page import AccountPage
    from types import SimpleNamespace

    monkeypatch.setattr(commercial, "managed", lambda: True)
    monkeypatch.setattr(commercial, "status", lambda: {"enabled": True, "valid": True, "mode": "login", "claims": {}})
    window = SimpleNamespace(data={}, error=lambda *_args: None)
    page = AccountPage(window)
    qtbot.addWidget(page)
    page._status(commercial.status())
    assert page.login_btn.isVisibleTo(page)
    assert not page.logout_btn.isVisibleTo(page)
    assert "登录后自动同步" in page.user.text()


def test_account_shows_signed_display_name_and_plan_name(qtbot, monkeypatch):
    from types import SimpleNamespace

    from p6mcp.settings_app.account_page import AccountPage

    monkeypatch.setattr(commercial, "managed", lambda: True)
    monkeypatch.setattr(commercial, "status", lambda: {"enabled": True, "valid": False, "mode": "login",
                                                       "claims": {}})
    page = AccountPage(SimpleNamespace(data={}, error=lambda *_args: None))
    qtbot.addWidget(page)
    claims = {**entitlement_claims(), "plan": "ceshi", "display_name": "郑永强", "plan_name": "测试版"}
    page._status({"enabled": True, "valid": True, "mode": "online", "claims": claims})
    assert "郑永强" in page.user.text()
    assert page.plan_value.text() == "测试版"


def test_account_maps_legacy_plan_code_to_chinese(qtbot, monkeypatch):
    from types import SimpleNamespace

    from p6mcp.settings_app.account_page import AccountPage

    monkeypatch.setattr(commercial, "managed", lambda: True)
    monkeypatch.setattr(commercial, "status", lambda: {"enabled": True, "valid": False, "mode": "login",
                                                       "claims": {}})
    page = AccountPage(SimpleNamespace(data={}, error=lambda *_args: None))
    qtbot.addWidget(page)
    page._status({"enabled": True, "valid": True, "mode": "online",
                  "claims": {**entitlement_claims(), "plan": "ceshi"}})
    assert page.plan_value.text() == "测试版"


def test_account_has_no_stray_shortcut_buttons(qtbot, monkeypatch):
    from types import SimpleNamespace

    from PySide6.QtWidgets import QPushButton

    from p6mcp.settings_app.account_page import AccountPage

    monkeypatch.setattr(commercial, "managed", lambda: True)
    monkeypatch.setattr(commercial, "status", lambda: {"enabled": True, "valid": False, "mode": "login",
                                                       "claims": {}})
    page = AccountPage(SimpleNamespace(data={}, error=lambda *_args: None))
    qtbot.addWidget(page)

    assert not hasattr(page, "database")
    assert not hasattr(page, "clients")
    texts = {button.text() for button in page.findChildren(QPushButton)}
    assert "连接 P6 数据" not in texts
    assert "安装到 AI 客户端" not in texts


def test_navigation_shows_all_destinations_without_scrolling(qtbot, cloud_env, monkeypatch):
    from test_settings_app import make

    monkeypatch.setenv("P6MCP_COMMERCIAL_BUILD", "1")
    window = make(qtbot, {"language": "zh"})
    assert window.nav.verticalScrollBar().maximum() == 0
    assert window.nav.verticalScrollBarPolicy() == window.nav.verticalScrollBarPolicy().ScrollBarAlwaysOff
    assert window.nav.height() >= window.nav.sizeHintForRow(0) * window.nav.count()


def test_commercial_start_uses_authorization_gate_before_the_workspace(qtbot, monkeypatch):
    from p6mcp import commercial
    from p6mcp.settings_app.auth_gate import AuthorizationWindow
    from p6mcp.settings_app.tray import TrayApp

    required = [True]
    monkeypatch.setattr(commercial, "required", lambda *_args: required[0])
    monkeypatch.setattr(commercial, "status", lambda: {"enabled": True, "required": True, "valid": False,
                                                       "mode": "login", "claims": {}})
    from p6mcp import config
    config.save({"language": "zh"})
    app = type("App", (), {"setQuitOnLastWindowClosed": lambda *a: None})()
    tray = TrayApp.__new__(TrayApp)
    tray.window = None
    tray._auth_gate = None
    tray._auth_approved = False
    tray.tray = None
    tray.app = app
    tray.supervisor = type("Sup", (), {"state": None, "restart": lambda self: None})()
    tray.remote = type("Remote", (), {"state": None})()
    tray.updater = None
    tray._window_closed = lambda: True
    from p6mcp.settings_app import window as settings_window
    monkeypatch.setattr(settings_window, "SettingsWindow", lambda **kwargs: _StubSettingsWindow())
    tray.show_window()
    assert isinstance(tray._auth_gate, AuthorizationWindow)
    assert tray.window is None
    gate = tray._auth_gate
    gate.authorized.emit()
    assert tray.window is not None
    assert tray._auth_gate is None
    tray.window.hide()
    # An uninitialized Qt wrapper cannot receive signals. The window stub keeps
    # the slot this test installed; calling it models the account page's signal.
    tray._session_ended()
    assert isinstance(tray._auth_gate, AuthorizationWindow)
    assert tray._auth_gate is not gate
    assert tray.window.isHidden()
    tray._auth_gate.close()


def test_authorization_restarts_a_failed_http_supervisor():
    from p6mcp.settings_app.tray import TrayApp

    calls = []
    tray = TrayApp.__new__(TrayApp)
    tray._auth_gate = object()
    tray._auth_approved = False
    tray._account_refresh_pending = False
    tray.supervisor = type("Sup", (), {
        "state": None,
        "restart": lambda self: calls.append("restart"),
    })()
    tray.tick = lambda: calls.append("tick")
    tray.show_window = lambda: calls.append("show")
    tray._authorized()
    assert calls == ["restart", "tick", "show"]
    assert tray._auth_gate is None
    assert tray._auth_approved is True


def test_cold_start_checks_authorization_before_starting_http_or_npc(monkeypatch):
    from p6mcp import commercial
    from p6mcp.settings_app.tray import TrayApp

    calls = []
    tray = TrayApp.__new__(TrayApp)
    tray._auth_approved = False
    tray._auth_gate = None
    tray.window = None
    tray.supervisor = type("Sup", (), {"state": "disabled", "tick": lambda self: calls.append("http")})()
    tray.remote = type("Remote", (), {"tick": lambda self: calls.append("npc")})()
    tray.show_window = lambda: calls.append("gate")
    monkeypatch.setattr(commercial, "required", lambda: True)
    monkeypatch.setattr(commercial, "status", lambda: {"valid": False})
    tray.tick()
    assert calls == ["gate"]


def test_cold_start_with_verified_entitlement_starts_http(monkeypatch):
    from p6mcp import commercial, supervisor
    from p6mcp.settings_app.tray import TrayApp

    calls = []
    tray = TrayApp.__new__(TrayApp)
    tray._auth_approved = False
    tray._auth_gate = None
    tray.window = None
    tray.tray = None
    tray.remote = type("Remote", (), {"tick": lambda self: calls.append("npc") or None})()
    tray.supervisor = type("Sup", (), {
        "state": supervisor.State(supervisor.DISABLED),
        "tick": lambda self: calls.append("http") or supervisor.State(supervisor.DISABLED),
    })()
    tray.show_window = lambda: calls.append("gate")
    monkeypatch.setattr(commercial, "required", lambda: True)
    monkeypatch.setattr(commercial, "status", lambda: {"valid": True})
    tray.tick()
    assert tray._auth_approved is True and calls == ["http", "npc"]


class _StubAccountPage:
    def __init__(self):
        class Signal:
            def __init__(self):
                self.slots = []

            def connect(self, slot):
                self.slots.append(slot)

            def emit(self):
                for slot in list(self.slots):
                    slot()

        self.session_ended = Signal()
        self.refreshed = 0

    def refresh(self):
        self.refreshed += 1


class _StubSettingsWindow:
    def __init__(self):
        self.account = _StubAccountPage()
        self.visible = False

    def page(self, cls):
        from p6mcp.settings_app.account_page import AccountPage
        assert cls is AccountPage
        return self.account

    def server_state(self, _state):
        pass

    def remote_state(self, _state):
        pass

    def show(self):
        self.visible = True

    def hide(self):
        self.visible = False

    def isHidden(self):
        return not self.visible

    def windowState(self):
        from PySide6.QtCore import Qt
        return Qt.WindowState.WindowNoState

    def setWindowState(self, _state):
        pass

    def raise_(self):
        pass

    def activateWindow(self):
        pass


def test_managed_about_and_update_copy_use_the_configured_service(qtbot, cloud_env, monkeypatch):
    from p6mcp.settings_app.about_pages import AboutPage, LogsPage
    from PySide6.QtWidgets import QLabel
    from test_settings_app import make

    monkeypatch.setenv("P6MCP_COMMERCIAL_BUILD", "1")
    window = make(qtbot, {"language": "zh"})
    about = window.page(AboutPage)
    text = " ".join(label.text() for label in about.findChildren(QLabel))
    assert "github.com" not in text.lower()
    assert "软件服务" not in text
    logs = window.page(LogsPage)
    assert "GitHub" not in " ".join(label.text() for label in logs.findChildren(QLabel))


def test_managed_skills_page_has_no_github_share_or_links(qtbot, cloud_env, monkeypatch):
    from p6mcp import settings_logic
    from p6mcp.settings_app.guidance_pages import SkillsPage
    from p6mcp.settings_app.skill_details import SkillDetails
    from test_settings_app import make

    monkeypatch.setenv("P6MCP_COMMERCIAL_BUILD", "1")
    mine = {"name": "float-watch", "title": "Float watch", "description": "Low float. Use when asked.",
            "args": [], "template": "Run p6_float_analysis.", "author": "planner"}
    window = make(qtbot, settings_logic.put_skill({"language": "zh"}, mine))
    page = window.page(SkillsPage)
    page.refresh("float-watch")
    assert not page.allowed(page.current())["share"][0]
    actions = [action.objectName() for action in page.menu_for("float-watch", page).actions()]
    assert "share" not in actions
    assert not page.share()
    info = page.info(page.current())
    info["author"] = "planner"
    details = SkillDetails(page, info, [])
    qtbot.addWidget(details)
    assert details.author.text() == "planner"
    assert "href=" not in details.author.text()
    assert not window.v4_notice
    details.close()


def test_cloud_shop_login_gate_keeps_login_action_available(qtbot, monkeypatch):
    from p6mcp import i18n
    from p6mcp.settings_app.shop_page import ShopPage
    from test_settings_app import make

    monkeypatch.setenv("P6MCP_CLOUD_URL", "http://127.0.0.1:8080")
    monkeypatch.setattr("p6mcp.shop.fetch_index", lambda *a, **k: {
        "skills": [], "error": "请先登录云服务中心", "url": "http://127.0.0.1:8080/skills"})
    monkeypatch.setattr(commercial, "status", lambda: {"enabled": True, "valid": False, "mode": "login"})
    window = make(qtbot, {"language": "zh", "custom_skills": [
        {"name": "mine", "title": "本地技能", "description": "本地工作流", "template": "调用 p6_list_projects",
         "enabled": True}]})
    window.show()
    window.open_page("nav.shop")
    shop_page = window.page(ShopPage)
    qtbot.waitUntil(lambda: shop_page.gate.isVisibleTo(window)
                    and shop_page.index is not None and bool(shop_page.index.get("error")))
    assert window.page_description.text() == i18n.tr("page.shop.intro")
    assert not shop_page.toolbar.isVisibleTo(window)
    assert not shop_page.view.isVisibleTo(window)
    assert not shop_page.rows
    shop_page.gate_login_btn.click()
    assert window.stack.currentIndex() == 1
    window.open_page("nav.instructions")
    assert window.page_title.text() == i18n.tr("nav.instructions") == "AI指令"
    i18n.set_language("en")


def test_commercial_shop_install_uses_signed_skill_endpoint(cloud_env, monkeypatch):
    from p6mcp import config, shop

    monkeypatch.setattr(commercial, "status", lambda: {"enabled": True, "valid": True, "claims": {"sub": "2"}})
    monkeypatch.setattr(commercial, "access_token", lambda: "access")
    item = {"schema": 1, "kind": "p6mcp-skill", "name": "cloud-skill", "title": "云端技能",
            "description": "云端目录", "version": 1, "template": "只读检查 p6_list_projects",
            "files": [], "args": [], "tools": ["p6_list_projects"], "writes": False}
    body = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    digest = __import__("hashlib").sha256(body).hexdigest()
    signed = envelope(cloud_env, {"name": "cloud-skill", "version": 1, "sha256": digest})

    class Response:
        def __init__(self, payload):
            self.data = payload

        def read(self, _limit):
            return self.data

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def opener(req, timeout):
        assert req.full_url == "https://cloud.test/api/v1/skills/cloud-skill"
        assert req.headers.get("Authorization") == "Bearer access"
        return Response(json.dumps(dict(item, signature=signed)).encode())

    config.save({})
    result = shop.install(config.read_file()[0], shop.fetch_skill({"name": "cloud-skill", "version": 1,
                                                                   "sha256": digest}, opener))
    assert result["custom_skills"][0]["source"]["sha256"] == digest


def test_shop_only_shows_account_catalog_and_library_keeps_local_skills(qtbot, monkeypatch):
    from p6mcp.settings_app.guidance_pages import SkillsPage
    from p6mcp.settings_app.shop_page import ShopPage
    from test_settings_app import make

    monkeypatch.setenv("P6MCP_CLOUD_URL", "http://127.0.0.1:8080")
    monkeypatch.setattr("p6mcp.shop.fetch_index", lambda *a, **k: {
        "skills": [{"name": "cloud-skill", "title": "云端技能", "description": "云端目录", "version": 1}],
        "error": None, "url": "http://127.0.0.1:8080/skills"})
    monkeypatch.setattr(commercial, "status", lambda: {"enabled": True, "valid": False, "mode": "login"})
    window = make(qtbot, {"language": "zh", "custom_skills": [
        {"name": "mine", "title": "我的技能", "description": "本地工作流", "template": "调用 p6_list_projects",
         "enabled": True}]})
    shop_page = window.page(ShopPage)
    shop_page.index = {"skills": [{"name": "cloud-skill", "title": "云端技能", "description": "云端目录",
                                    "version": 1}], "error": None}
    shop_page.refresh()
    assert [(row["name"], row["status"]) for row in shop_page.rows] == [("cloud-skill", "available")]
    assert shop_page.entry("mine") is None and not hasattr(shop_page, "remove")
    assert [row["name"] for row in window.page(SkillsPage).rows] == ["mine"]
    shop_page.filter.buttons["installed"].click()
    assert not shop_page.rows


def test_shop_merges_renamed_install_and_keeps_same_name_conflict(qtbot, monkeypatch):
    from p6mcp import shop
    from p6mcp.settings_app.shop_page import ShopPage
    from test_settings_app import make

    monkeypatch.setenv("P6MCP_CLOUD_URL", "http://127.0.0.1:8080")
    window = make(qtbot, {"language": "zh", "custom_skills": [
        {"name": "my-copy", "title": "我的副本", "description": "本地已安装", "template": "只读检查",
         "enabled": True, "source": {"shop": "cloud-skill", "version": 1, "sha256": "v1"}},
        {"name": "other-skill", "title": "同名自定义", "description": "本地自定义", "template": "只读检查",
         "enabled": True}]})
    page = window.page(ShopPage)
    page.index = {"skills": [
        {"name": "cloud-skill", "title": "云端技能", "description": "云端目录", "version": 1, "sha256": "v1"},
        {"name": "other-skill", "title": "同名云端", "description": "另一个技能", "version": 1, "sha256": "v2"}],
        "error": None}
    page.refresh()
    assert len(page.rows) == 2
    assert page.row("cloud-skill")["status"] == shop.INSTALLED
    assert page.row("other-skill")["status"] == shop.CONFLICT
    page.filter.buttons["installed"].click()
    assert [row["name"] for row in page.rows] == ["cloud-skill"]
    page.filter.buttons["available"].click()
    assert [row["name"] for row in page.rows] == ["other-skill"]


def test_cloud_shop_uses_versioned_api_and_verifies_signed_skill(cloud_env, monkeypatch):
    from p6mcp import shop

    monkeypatch.setattr(commercial, "status", lambda: {"enabled": True, "valid": True, "claims": {"sub": "2"}})
    monkeypatch.setattr(commercial, "access_token", lambda: "access")
    item = {"schema": 1, "kind": "p6mcp-skill", "name": "cloud-skill", "title": "云端技能",
            "description": "云端目录", "version": 1, "template": "只读检查 p6_list_projects",
            "files": [], "args": [], "tools": ["p6_list_projects"], "writes": False}
    body = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    digest = __import__("hashlib").sha256(body).hexdigest()
    signed = envelope(cloud_env, {"name": "cloud-skill", "version": 1, "sha256": digest})
    calls = []

    class Response:
        def __init__(self, payload):
            self.data = payload

        def read(self, _limit):
            return self.data

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def opener(req, timeout):
        calls.append((req.full_url, req.headers.get("Authorization")))
        if req.full_url.endswith("/api/v1/skills?app_version=" + __import__("p6mcp").__version__):
            return Response(json.dumps({"skills": [{"name": "cloud-skill", "version": 1,
                                                      "sha256": digest, "title": "云端技能"}]}).encode())
        if req.full_url == "https://cloud.test/api/v1/skills/cloud-skill":
            return Response(json.dumps(dict(item, signature=signed)).encode())
        raise AssertionError(req.full_url)

    index = shop.fetch_index(opener)
    assert index["error"] is None and index["skills"][0]["name"] == "cloud-skill"
    loaded = shop.fetch_skill(index["skills"][0], opener)
    assert loaded["name"] == "cloud-skill" and loaded["sha256"] == digest
    assert all(url.startswith("https://cloud.test/api/v1/skills") and auth == "Bearer access"
               for url, auth in calls)
    signed["signature"] = base64.b64encode(b"0" * 64).decode()
    with pytest.raises(PermissionError):
        commercial.verify_envelope(signed, expected_device=False)


def test_shop_tools_report_the_cloud_catalog_when_one_is_configured(monkeypatch):
    """p6_diagnose and p6_shop_search must not send a commercial user to GitHub."""
    from p6mcp import commercial, shop

    monkeypatch.setattr(commercial, "url", lambda: "https://cloud.test")
    assert shop.catalog_url() == "https://cloud.test/skills"
    monkeypatch.setattr(commercial, "url", lambda: "")
    assert shop.catalog_url() == shop.REPO_URL
    # The MCP tools and the diagnose report use the same helper, so neither can drift back to GitHub.
    from p6mcp.tools import database as db_tools, shop as shop_tools

    monkeypatch.setattr(commercial, "url", lambda: "https://cloud.test")
    monkeypatch.setattr(shop, "fetch_index", lambda opener=None: {"skills": [], "error": None, "url": "x"})
    monkeypatch.setattr(shop_tools, "_shop_settings", lambda: ("/tmp/config.json", {"custom_skills": []}))
    assert shop_tools.p6_shop_search(query="")["catalog"] == "https://cloud.test/skills"
    monkeypatch.setattr(db_tools, "_shop_on", lambda st: True)
    monkeypatch.setattr(db_tools, "_p6_running", lambda: False)
    assert db_tools.p6_diagnose()["shop"]["catalog"] == "https://cloud.test/skills"


def test_cloud_shop_reports_service_address_and_hides_github_links(cloud_env):
    from p6mcp import shop

    monkeypatch = pytest.MonkeyPatch()
    try:
        from p6mcp import commercial
        monkeypatch.setattr(commercial, "url", lambda: "http://127.0.0.1:8080")
        assert shop.fetch_index(lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("offline")))["url"] == \
            "http://127.0.0.1:8080/skills"
    finally:
        monkeypatch.undo()

