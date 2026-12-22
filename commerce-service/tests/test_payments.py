from __future__ import annotations

import importlib
import json
import urllib.error
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from app import payments
from app.db import iso
from app.security import epay_sign, epay_verify
from tests.conftest import login, make_user

PAGE = "/admin/payments"
PAGE_HEADERS = {"referer": "http://testserver/admin/payments"}
NEW_KEY = "new-merchant-key-2026"


def save_config(client, **overrides):
    data = {"gateway": "https://newpay.example.test", "pid": "2002", "key": NEW_KEY, "enabled": "1"}
    data.update(overrides)
    return client.post("/admin/payments/save", data=data, headers=PAGE_HEADERS, follow_redirects=True)


def pending_order(client, uid, amount_fen=19900, order_no="P6PAY0001"):
    with client.db.transaction(immediate=True) as con:
        product_id = con.execute("SELECT id FROM products LIMIT 1").fetchone()[0]
        con.execute("UPDATE products SET price_fen=? WHERE id=?", (amount_fen, product_id))
        con.execute(
            """INSERT INTO orders(order_no,user_id,product_id,product_name,amount_fen,duration_days,
                                  created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)""",
            (order_no, uid, product_id, "专业版年度订阅", amount_fen, 365, iso(), iso()),
        )
        return int(con.execute("SELECT id FROM orders WHERE order_no=?", (order_no,)).fetchone()[0])


def callback(order_no="P6PAY0001", trade_no="EPAY-NEW-1"):
    return {
        "pid": "2002",
        "out_trade_no": order_no,
        "trade_no": trade_no,
        "trade_status": "TRADE_SUCCESS",
        "money": "199.00",
        "name": "专业版年度订阅",
        "type": "alipay",
    }


def setting_rows(client):
    with client.db.read() as con:
        return dict(con.execute("SELECT key,value FROM settings WHERE key LIKE 'epay.%'").fetchall())


def test_payment_settings_page_requires_admin_and_never_shows_the_secret(client):
    assert client.get(PAGE, follow_redirects=False).status_code == 303
    make_user(client)
    login(client, "planner@test.local", "planner-password-2026")
    assert client.get(PAGE, follow_redirects=False).status_code == 403
    blocked = client.post(
        "/admin/payments/save",
        data={"gateway": "https://evil.example.test", "pid": "1", "key": "attacker-key-2026", "enabled": "1"},
        follow_redirects=False,
    )
    assert blocked.status_code == 403
    assert setting_rows(client) == {}
    login(client)
    page = client.get(PAGE)
    assert page.status_code == 200
    assert "支付设置" in page.text
    assert "已就绪" in page.text
    assert "服务器环境变量" in page.text
    assert "https://pay.example.test" in page.text
    assert "http://testserver/api/v1/payments/epay/notify" in page.text
    assert "test-merchant-key" not in page.text
    assert "/admin/payments" in client.get("/admin").text


def test_admin_saved_config_overrides_environment_for_checkout_and_callback(client):
    login(client)
    uid = make_user(client, "buyer@test.local", subscribe=False)
    page = save_config(client, gateway="https://newpay.example.test/submit.php/")
    assert page.status_code == 200
    assert "支付配置已保存并立即生效" in page.text
    config = payments.load_epay(client.db)
    assert (config.source, config.gateway, config.pid, config.enabled) == (
        "database",
        "https://newpay.example.test",
        "2002",
        True,
    )
    assert config.key == NEW_KEY and config.configured and not config.key_broken
    rows = setting_rows(client)
    assert rows["epay.gateway"] == "https://newpay.example.test"
    assert rows["epay.pid"] == "2002" and rows["epay.enabled"] == "1"
    assert rows["epay.updated_by"] == "admin@test.local" and rows["epay.updated_at"]
    assert NEW_KEY not in rows["epay.key_enc"]
    for suffix in ("", "-wal", "-shm"):
        path = client.db.path.with_name(client.db.path.name + suffix)
        if path.exists():
            assert NEW_KEY.encode() not in path.read_bytes()
    assert importlib.import_module("app.api").epay_config() == ("https://newpay.example.test", "2002", NEW_KEY)
    with client.db.read() as con:
        audit = con.execute("SELECT * FROM audit WHERE action='payment.update'").fetchone()
    assert audit["actor"] == "admin@test.local" and audit["subject"] == "epay"
    assert json.loads(audit["detail_json"]) == {
        "gateway": "https://newpay.example.test",
        "pid": "2002",
        "enabled": True,
        "key_changed": True,
    }
    assert "修改支付配置" in client.get("/admin/audit").text
    admin_page = client.get(PAGE)
    assert NEW_KEY not in admin_page.text
    assert "管理后台" in admin_page.text and "已就绪" in admin_page.text
    assert "已加密保存，留空表示不修改" in admin_page.text

    login(client, "buyer@test.local", "planner-password-2026")
    order_id = pending_order(client, uid)
    order_page = client.get(f"/account/orders/{order_id}")
    assert "前往收银台" in order_page.text and 'disabled title="管理员尚未开通在线支付"' not in order_page.text
    response = client.post(f"/account/orders/{order_id}/pay", follow_redirects=False)
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("https://newpay.example.test/submit.php?")
    params = {key: value[0] for key, value in parse_qs(urlsplit(location).query).items()}
    assert params["pid"] == "2002" and params["out_trade_no"] == "P6PAY0001"
    assert params["notify_url"] == "http://testserver/api/v1/payments/epay/notify"
    assert params["return_url"] == f"http://testserver/account/orders/{order_id}"
    assert params["money"] == "199.00" and params["type"] == "alipay" and params["sign_type"] == "MD5"
    assert epay_verify(params, NEW_KEY)
    assert not epay_verify(params, "test-merchant-key")

    data = callback()
    stale = dict(data, sign=epay_sign(data, "test-merchant-key"))
    assert client.get("/api/v1/payments/epay/notify", params=stale).status_code == 400
    data["sign"] = epay_sign(data, NEW_KEY)
    assert client.get("/api/v1/payments/epay/notify", params=data).text == "success"
    with client.db.read() as con:
        assert con.execute("SELECT status FROM orders WHERE id=?", (order_id,)).fetchone()[0] == "paid"


def test_blank_key_keeps_secret_and_disabled_blocks_checkout_but_not_callbacks(client):
    login(client)
    uid = make_user(client, "buyer@test.local", subscribe=False)
    assert "支付配置已保存并立即生效" in save_config(client).text
    page = save_config(client, gateway="https://pay2.example.test/", pid="2002", key="", enabled="0")
    assert "支付配置已保存并立即生效" in page.text
    config = payments.load_epay(client.db)
    assert config.key == NEW_KEY and config.gateway == "https://pay2.example.test"
    assert config.enabled is False and not config.configured
    with client.db.read() as con:
        details = [
            json.loads(row["detail_json"])
            for row in con.execute("SELECT detail_json FROM audit WHERE action='payment.update' ORDER BY id").fetchall()
        ]
    assert [item["key_changed"] for item in details] == [True, False]
    assert details[1]["enabled"] is False
    admin_page = client.get(PAGE)
    assert "已停用" in admin_page.text and "已加密保存，留空表示不修改" in admin_page.text

    order_id = pending_order(client, uid)
    login(client, "buyer@test.local", "planner-password-2026")
    order_page = client.get(f"/account/orders/{order_id}")
    assert "在线支付尚未开通，可联系管理员人工确认收款后开通。" in order_page.text
    assert 'disabled title="管理员尚未开通在线支付"' in order_page.text
    assert client.post(f"/account/orders/{order_id}/pay", follow_redirects=False).status_code == 503
    data = callback()
    data["sign"] = epay_sign(data, NEW_KEY)
    assert client.get("/api/v1/payments/epay/notify", params=data).text == "success"
    with client.db.read() as con:
        assert con.execute("SELECT status FROM orders WHERE id=?", (order_id,)).fetchone()[0] == "paid"


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"gateway": "http://pay.example.test"}, "必须以 https:// 开头"),
        ({"gateway": "https://pay.example.test/?a=1"}, "只填根地址"),
        ({"gateway": "https://user:pass@pay.example.test"}, "格式无效"),
        ({"gateway": "https://"}, "格式无效"),
        ({"gateway": "https://pay example.test"}, "不能包含空格"),
        ({"pid": ""}, "请填写易支付商户 ID"),
        ({"pid": "商户 1"}, "只能包含字母、数字"),
        ({"key": "short"}, "长度应为 8 至 256"),
        ({"key": "has space key"}, "不能包含空格"),
        ({"key": ""}, "请填写易支付商户密钥"),
    ],
)
def test_invalid_payment_settings_are_rejected_without_writing(client, payload, message):
    login(client)
    page = save_config(client, **payload)
    assert page.status_code == 200
    assert "支付配置保存失败" in page.text and message in page.text
    assert setting_rows(client) == {}
    with client.db.read() as con:
        assert con.execute("SELECT COUNT(*) FROM audit WHERE action='payment.update'").fetchone()[0] == 0
    config = payments.load_epay(client.db)
    assert config.source == "environment" and config.key == "test-merchant-key"


def test_lost_key_file_is_reported_and_admin_can_reenter_the_secret(client):
    login(client)
    save_config(client)
    key_file = client.db.path.parent / "keys" / "epay-secret.key"
    assert key_file.exists()
    key_file.unlink()
    config = payments.load_epay(client.db)
    assert config.key_broken and not config.configured and config.key == ""
    page = client.get(PAGE)
    assert "商户密钥需要重新填写" in page.text and "无法解密" in page.text
    assert "请填写易支付商户密钥" in save_config(client, key="").text
    recovered = save_config(client, key="recovered-key-2026")
    assert "支付配置已保存并立即生效" in recovered.text
    config = payments.load_epay(client.db)
    assert config.key == "recovered-key-2026" and config.configured and not config.key_broken


def test_clearing_saved_config_falls_back_to_environment_or_disables_payments(client, monkeypatch):
    login(client)
    save_config(client)
    assert payments.load_epay(client.db).source == "database"
    page = client.post("/admin/payments/clear", headers=PAGE_HEADERS, follow_redirects=True)
    assert page.status_code == 200 and "当前改用服务器环境变量中的易支付配置" in page.text
    assert setting_rows(client) == {}
    with client.db.read() as con:
        assert con.execute("SELECT COUNT(*) FROM audit WHERE action='payment.clear'").fetchone()[0] == 1
    assert "清除支付配置" in client.get("/admin/audit").text
    config = payments.load_epay(client.db)
    assert (config.source, config.gateway, config.pid, config.key) == (
        "environment",
        "https://pay.example.test",
        "1001",
        "test-merchant-key",
    )
    assert config.configured
    assert "清除后台配置" not in client.get(PAGE).text

    save_config(client)
    for name in ("EPAY_GATEWAY", "EPAY_PID", "EPAY_KEY"):
        monkeypatch.delenv(name, raising=False)
    page = client.post("/admin/payments/clear", headers=PAGE_HEADERS, follow_redirects=True)
    assert "在线支付已关闭" in page.text
    config = payments.load_epay(client.db)
    assert config.source == "none" and not config.configured and not config.has_credentials
    admin_page = client.get(PAGE)
    assert "尚未配置" in admin_page.text and "网关地址未设置" in admin_page.text
    assert "尚未填写任何配置" in admin_page.text


def test_gateway_probe_uses_form_address_without_saving(client, monkeypatch):
    login(client)
    calls = []

    def reachable(gateway, timeout=6.0):
        calls.append(gateway)
        return True, "网关可访问（HTTP 200）"

    monkeypatch.setattr(payments, "probe_gateway", reachable)
    page = client.post(
        "/admin/payments/probe",
        data={"gateway": "https://probe.example.test/submit.php"},
        headers=PAGE_HEADERS,
        follow_redirects=True,
    )
    assert "网关可访问（HTTP 200）" in page.text
    assert calls == ["https://probe.example.test"]
    assert setting_rows(client) == {}

    monkeypatch.setattr(payments, "probe_gateway", lambda gateway, timeout=6.0: (False, "无法连接网关：timed out"))
    page = client.post(
        "/admin/payments/probe",
        data={"gateway": "https://probe.example.test"},
        headers=PAGE_HEADERS,
        follow_redirects=True,
    )
    assert "网关检测失败：无法连接网关：timed out" in page.text

    page = client.post(
        "/admin/payments/probe",
        data={"gateway": "http://insecure.example.test"},
        headers=PAGE_HEADERS,
        follow_redirects=True,
    )
    assert "网关检测失败：网关地址必须以 https:// 开头" in page.text

    seen = []
    monkeypatch.setattr(payments, "probe_gateway", lambda gateway, timeout=6.0: (seen.append(gateway) or True, "ok")[1])
    client.post("/admin/payments/probe", data={"gateway": ""}, headers=PAGE_HEADERS, follow_redirects=True)
    assert seen == ["https://pay.example.test"]


class _FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_probe_gateway_classifies_reachability(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout=6.0):
        calls.append((request.full_url, request.get_method(), timeout))
        return _FakeResponse()

    monkeypatch.setattr(payments.urllib.request, "urlopen", fake_urlopen)
    assert payments.probe_gateway("https://pay.example.test") == (True, "网关可访问（HTTP 200）")
    assert calls == [("https://pay.example.test/", "GET", 6.0)]

    def forbidden(request, timeout=6.0):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", None, None)

    monkeypatch.setattr(payments.urllib.request, "urlopen", forbidden)
    ok, message = payments.probe_gateway("https://pay.example.test")
    assert ok and "HTTP 403" in message

    def unreachable(request, timeout=6.0):
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(payments.urllib.request, "urlopen", unreachable)
    ok, message = payments.probe_gateway("https://pay.example.test")
    assert not ok and "timed out" in message


def test_environment_gateway_is_normalized_and_account_explains_missing_payment(client, monkeypatch):
    login(client)
    make_user(client)
    monkeypatch.setenv("EPAY_GATEWAY", "https://envpay.example.test/submit.php/")
    config = payments.load_epay(client.db)
    assert config.gateway == "https://envpay.example.test" and config.configured
    monkeypatch.setenv("EPAY_GATEWAY", "http://envpay.example.test")
    config = payments.load_epay(client.db)
    assert not config.configured and config.has_credentials
    admin_page = client.get(PAGE)
    assert "网关地址不安全" in admin_page.text
    assert "服务器环境变量中的网关地址不是 https://" in admin_page.text
    login(client, "planner@test.local", "planner-password-2026")
    account = client.get("/account")
    assert "在线支付尚未开通" in account.text
    monkeypatch.setenv("EPAY_GATEWAY", "https://envpay.example.test")
    account = client.get("/account")
    assert "在线支付尚未开通" not in account.text


def test_enabled_checkbox_payload_from_browser_keeps_last_value(client):
    login(client)
    base = [("gateway", "https://newpay.example.test"), ("pid", "2002"), ("key", NEW_KEY)]
    form_headers = {**PAGE_HEADERS, "content-type": "application/x-www-form-urlencoded"}
    page = client.post(
        "/admin/payments/save",
        content=urlencode([*base, ("enabled", "0"), ("enabled", "1")]),
        headers=form_headers,
        follow_redirects=True,
    )
    assert "支付配置已保存并立即生效" in page.text
    assert payments.load_epay(client.db).enabled is True
    page = client.post(
        "/admin/payments/save",
        content=urlencode([*base, ("key", ""), ("enabled", "0")]),
        headers=form_headers,
        follow_redirects=True,
    )
    assert "支付配置已保存并立即生效" in page.text
    config = payments.load_epay(client.db)
    assert config.enabled is False and config.key == NEW_KEY
