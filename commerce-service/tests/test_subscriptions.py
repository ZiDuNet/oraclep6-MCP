from __future__ import annotations

import json
from datetime import datetime, timedelta

from app.db import iso, now
from app.subscriptions import (
    MODE_AFTER,
    MODE_AUTO,
    MODE_CARRY,
    MODE_RESET,
    apply_grant,
    cancel_scheduled,
    quote_grant,
    scheduled_subscriptions,
    subscription,
    subscription_view,
    terminate_subscriptions,
)
from tests.conftest import authorize_device, login, make_user


def add_plan(client, code, name, *, seats=1, writes=True, shop=True, data_sources=("database", "xer", "eppm")):
    with client.db.transaction(immediate=True) as con:
        return con.execute(
            "INSERT INTO plans(code,name,seats,features_json) VALUES(?,?,?,?)",
            (
                code,
                name,
                seats,
                json.dumps({"writes": writes, "shop": shop, "data_sources": list(data_sources)}),
            ),
        ).lastrowid


def plan_id(client, code):
    with client.db.read() as con:
        return con.execute("SELECT id FROM plans WHERE code=?", (code,)).fetchone()[0]


def set_expiry(client, user_id, days_left):
    with client.db.transaction(immediate=True) as con:
        target = iso(now() + timedelta(days=days_left))
        con.execute(
            "UPDATE subscriptions SET expires_at=? WHERE user_id=? AND status IN ('active','scheduled')",
            (target, user_id),
        )
    return datetime.fromisoformat(target)


def test_quote_and_apply_new_subscription(client):
    uid = make_user(client, "newbie@test.local", subscribe=False)
    prof = plan_id(client, "professional")
    at = now()
    with client.db.read() as con:
        quote = quote_grant(con, uid, prof, 30, at=at)
        assert quote["mode"] == "new"
        assert quote["chain_end_before"] is None
        assert quote["remaining_before_days"] == 0
        assert quote["remaining_after_days"] == 30
        assert quote["timeline_before"] == []
        assert [m["value"] for m in quote["allowed_modes"]] == ["auto"]
        assert "立即开通" in quote["summary"]

    login(client)
    page = client.post(
        f"/admin/users/{uid}/grant",
        data={"plan_id": str(prof), "days": "30", "note": "首开"},
        follow_redirects=True,
    )
    assert page.status_code == 200
    assert "立即开通" in page.text
    with client.db.read() as con:
        rows = con.execute("SELECT * FROM subscriptions WHERE user_id=?", (uid,)).fetchall()
        assert len(rows) == 1
        assert rows[0]["status"] == "active"
        assert rows[0]["granted_days"] == 30
        assert rows[0]["note"] == "首开"
        assert rows[0]["operator"] == "admin@test.local"
        grant = con.execute("SELECT * FROM subscription_grants WHERE user_id=?", (uid,)).fetchone()
        assert (grant["action"], grant["days"], grant["note"]) == ("new", 30, "首开")
        audit = con.execute("SELECT * FROM audit WHERE action='subscription.grant'").fetchone()
        detail = json.loads(audit["detail_json"])
        assert detail["mode"] == "new"
        assert detail["note"] == "首开"
        assert detail["after_expires_at"] == iso(datetime.fromisoformat(rows[0]["expires_at"]))


def test_same_plan_renewal_extends_expiry(client):
    uid = make_user(client)
    prof = plan_id(client, "professional")
    with client.db.read() as con:
        old = subscription(con, uid)
    old_expiry = datetime.fromisoformat(old["expires_at"])
    login(client)
    page = client.post(
        f"/admin/users/{uid}/grant",
        data={"plan_id": str(prof), "days": "30", "mode": "auto", "note": "老客户续费"},
        follow_redirects=True,
    )
    assert "顺延 30 天" in page.text
    with client.db.read() as con:
        rows = con.execute("SELECT * FROM subscriptions WHERE user_id=?", (uid,)).fetchall()
        assert len(rows) == 1
        assert rows[0]["status"] == "active"
        assert rows[0]["revision"] == 2
        assert rows[0]["granted_days"] == 30
        assert datetime.fromisoformat(rows[0]["expires_at"]) == old_expiry + timedelta(days=30)
        grant = con.execute("SELECT * FROM subscription_grants WHERE user_id=?", (uid,)).fetchone()
        assert grant["action"] == "extend"
        assert grant["before_expires_at"] == old["expires_at"]
        assert grant["after_expires_at"] == rows[0]["expires_at"]


def test_upgrade_auto_takes_effect_now_and_carries_remaining(client):
    """A 套餐还剩两个月，续一年更高级的 B 套餐：立即升级，到期日 = 原到期日 + 365 天。"""
    uid = make_user(client)
    old_expiry = set_expiry(client, uid, 60)
    enterprise = add_plan(
        client,
        "enterprise",
        "企业版",
        seats=3,
        data_sources=("database", "xer", "eppm", "pmdb"),
    )
    login(client)
    preview = client.post(
        f"/admin/users/{uid}/subscription/preview",
        data={"plan_id": str(enterprise), "days": "365", "mode": "auto"},
    )
    assert preview.status_code == 200
    payload = preview.json()
    assert payload["ok"] is True
    quote = payload["quote"]
    assert quote["mode"] == MODE_CARRY
    assert quote["lost"] == []
    assert "SQL Server / Oracle" in quote["gained"]
    assert any("设备席位" in item for item in quote["gained"])
    assert quote["expires_at"] == iso(old_expiry + timedelta(days=365))
    assert quote["remaining_after_days"] - quote["remaining_before_days"] == 365
    assert quote["warnings"] == []
    assert "立即切换" in quote["summary"]
    with client.db.read() as con:
        assert con.execute("SELECT COUNT(*) FROM subscriptions WHERE user_id=?", (uid,)).fetchone()[0] == 1

    page = client.post(
        f"/admin/users/{uid}/grant",
        data={"plan_id": str(enterprise), "days": "365", "mode": "auto", "note": "升级企业版"},
        follow_redirects=True,
    )
    assert "立即切换" in page.text
    with client.db.read() as con:
        rows = con.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY id", (uid,)).fetchall()
        assert len(rows) == 2
        old_row, new_row = rows
        assert old_row["status"] == "replaced"
        assert old_row["replaced_at"] is not None
        assert new_row["status"] == "active"
        assert new_row["plan_id"] == enterprise
        assert new_row["revision"] == 2
        assert new_row["granted_days"] == 365
        assert new_row["note"] == "升级企业版"
        assert datetime.fromisoformat(new_row["expires_at"]) == old_expiry + timedelta(days=365)
        started = datetime.fromisoformat(new_row["starts_at"])
        assert abs((started - now()).total_seconds()) < 10
        current = subscription(con, uid)
        assert current["code"] == "enterprise"
        assert current["seats"] == 3
        grant = con.execute("SELECT * FROM subscription_grants WHERE user_id=?", (uid,)).fetchone()
        assert grant["action"] == "immediate_carry"
        assert grant["before_plan"] == "专业版"
        assert grant["after_plan"] == "企业版"
        assert grant["before_expires_at"] == iso(old_expiry)
        assert grant["after_expires_at"] == iso(old_expiry + timedelta(days=365))
        audit = con.execute("SELECT * FROM audit WHERE action='subscription.grant'").fetchone()
        detail = json.loads(audit["detail_json"])
        assert detail["mode"] == "immediate_carry"
        assert detail["before_expires_at"] == iso(old_expiry)
        assert detail["after_expires_at"] == iso(old_expiry + timedelta(days=365))


def test_downgrade_auto_queues_after_expiry_and_switches_at_expiry(client):
    """A 套餐还剩两个月，续一年更低的 B 套餐：A 继续有效到期，之后 B 生效 365 天。"""
    uid = make_user(client)
    old_expiry = set_expiry(client, uid, 60)
    basic = add_plan(client, "basic", "基础版", writes=False, shop=False, data_sources=("database", "xer"))
    login(client)
    payload = client.post(
        f"/admin/users/{uid}/subscription/preview",
        data={"plan_id": str(basic), "days": "365", "mode": "auto"},
    ).json()
    quote = payload["quote"]
    assert quote["mode"] == MODE_AFTER
    assert quote["current"]["plan_code"] == "professional"
    assert "P6 写操作" in quote["lost"] and "技能商店" in quote["lost"] and "EPPM" in quote["lost"]
    assert quote["expires_at"] == iso(old_expiry + timedelta(days=365))
    assert quote["chain_end_after"] == iso(old_expiry + timedelta(days=365))
    assert any("保留至" in note for note in quote["notes"])
    assert "继续有效" in quote["summary"]

    page = client.post(
        f"/admin/users/{uid}/grant",
        data={"plan_id": str(basic), "days": "365", "mode": "auto"},
        follow_redirects=True,
    )
    assert "继续有效" in page.text
    with client.db.read() as con:
        rows = con.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY id", (uid,)).fetchall()
        assert [row["status"] for row in rows] == ["active", "scheduled"]
        active_row, queued_row = rows
        assert datetime.fromisoformat(active_row["expires_at"]) == old_expiry
        assert queued_row["plan_id"] == basic
        assert datetime.fromisoformat(queued_row["starts_at"]) == old_expiry
        assert datetime.fromisoformat(queued_row["expires_at"]) == old_expiry + timedelta(days=365)
        assert queued_row["revision"] == active_row["revision"] == 2
        # 现在仍按原套餐授权
        assert subscription(con, uid)["code"] == "professional"
        # 到期后自动切换到预约的新套餐，无需后台再次操作
        assert subscription(con, uid, at=old_expiry - timedelta(seconds=1))["code"] == "professional"
        assert subscription(con, uid, at=old_expiry + timedelta(seconds=1))["code"] == "basic"
        assert subscription(con, uid, at=old_expiry + timedelta(days=364))["code"] == "basic"
        assert subscription(con, uid, at=old_expiry + timedelta(days=366)) is None
        assert [row["id"] for row in scheduled_subscriptions(con, uid)] == [queued_row["id"]]
        assert scheduled_subscriptions(con, uid, at=old_expiry + timedelta(seconds=1)) == []
        grant = con.execute("SELECT * FROM subscription_grants WHERE user_id=?", (uid,)).fetchone()
        assert grant["action"] == "after_expiry"
        assert grant["after_plan"] == "专业版"


def test_extension_shifts_scheduled_segments_and_merges_same_tail_plan(client):
    uid = make_user(client)
    old_expiry = set_expiry(client, uid, 60)
    prof = plan_id(client, "professional")
    basic = add_plan(client, "basic", "基础版", writes=False, shop=False, data_sources=("database", "xer"))
    login(client)
    with client.db.transaction(immediate=True) as con:
        apply_grant(con, uid, basic, 365, MODE_AFTER, operator="admin@test.local")

    with client.db.read() as con:
        quote = quote_grant(con, uid, prof, 30, MODE_AUTO)
    assert quote["mode"] == "extend"
    assert any("整体顺延" in note for note in quote["notes"])
    shifted = quote["timeline_after"][1]
    assert shifted["starts_at"] == iso(old_expiry + timedelta(days=30))
    assert shifted["expires_at"] == iso(old_expiry + timedelta(days=30 + 365))

    client.post(f"/admin/users/{uid}/grant", data={"plan_id": str(prof), "days": "30", "mode": "auto"})
    with client.db.read() as con:
        rows = con.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY id", (uid,)).fetchall()
        active_row, queued_row = rows
        assert datetime.fromisoformat(active_row["expires_at"]) == old_expiry + timedelta(days=30)
        assert datetime.fromisoformat(queued_row["starts_at"]) == old_expiry + timedelta(days=30)
        assert datetime.fromisoformat(queued_row["expires_at"]) == old_expiry + timedelta(days=30 + 365)

    # 预约队列末尾已是同一套餐：追加天数合并到该预约段
    with client.db.read() as con:
        merged_quote = quote_grant(con, uid, basic, 30, MODE_AFTER)
    assert merged_quote["mode"] == MODE_AFTER
    assert any("合并" in note for note in merged_quote["notes"])
    client.post(f"/admin/users/{uid}/grant", data={"plan_id": str(basic), "days": "30", "mode": "after_expiry"})
    with client.db.read() as con:
        rows = con.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY id", (uid,)).fetchall()
        assert len(rows) == 2
        queued_row = rows[1]
        assert datetime.fromisoformat(queued_row["starts_at"]) == old_expiry + timedelta(days=30)
        assert datetime.fromisoformat(queued_row["expires_at"]) == old_expiry + timedelta(days=30 + 365 + 30)
        assert queued_row["granted_days"] == 365 + 30
        grant_actions = [
            row["action"]
            for row in con.execute("SELECT action FROM subscription_grants WHERE user_id=? ORDER BY id", (uid,))
        ]
        assert grant_actions == ["after_expiry", "extend", "after_expiry"]


def test_immediate_reset_warns_about_forfeited_days(client):
    uid = make_user(client)
    set_expiry(client, uid, 60)
    basic = add_plan(client, "basic", "基础版", writes=False, shop=False, data_sources=("database", "xer"))
    login(client)
    payload = client.post(
        f"/admin/users/{uid}/subscription/preview",
        data={"plan_id": str(basic), "days": "30", "mode": "immediate_reset"},
    ).json()
    quote = payload["quote"]
    assert quote["mode"] == MODE_RESET
    assert quote["remaining_after_days"] == 30
    assert quote["remaining_before_days"] >= 59
    assert quote["warnings"]
    assert any("放弃" in warning and "缩短" in warning for warning in quote["warnings"])
    assert any("收回" in warning for warning in quote["warnings"])

    client.post(
        f"/admin/users/{uid}/grant",
        data={"plan_id": str(basic), "days": "30", "mode": "immediate_reset", "note": "退款纠错"},
    )
    with client.db.read() as con:
        rows = con.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY id", (uid,)).fetchall()
        assert [row["status"] for row in rows] == ["replaced", "active"]
        new_row = rows[1]
        assert new_row["plan_id"] == basic
        assert new_row["note"] == "退款纠错"
        expires = datetime.fromisoformat(new_row["expires_at"])
        assert abs((expires - (now() + timedelta(days=30))).total_seconds()) < 20
        grant = con.execute("SELECT * FROM subscription_grants WHERE user_id=?", (uid,)).fetchone()
        assert grant["action"] == "immediate_reset"


def test_immediate_carry_can_be_forced_for_a_downgrade_with_warning(client):
    uid = make_user(client)
    old_expiry = set_expiry(client, uid, 60)
    basic = add_plan(client, "basic", "基础版", writes=False, shop=False, data_sources=("database", "xer"))
    login(client)
    payload = client.post(
        f"/admin/users/{uid}/subscription/preview",
        data={"plan_id": str(basic), "days": "365", "mode": "immediate_carry"},
    ).json()
    quote = payload["quote"]
    assert quote["mode"] == MODE_CARRY
    assert quote["warnings"] and any("收回" in warning for warning in quote["warnings"])
    assert quote["expires_at"] == iso(old_expiry + timedelta(days=365))

    client.post(
        f"/admin/users/{uid}/grant",
        data={"plan_id": str(basic), "days": "365", "mode": "immediate_carry"},
    )
    with client.db.read() as con:
        current = subscription(con, uid)
        assert current["code"] == "basic"
        assert datetime.fromisoformat(current["expires_at"]) == old_expiry + timedelta(days=365)


def test_cancel_scheduled_and_terminate_remove_access(client):
    uid = make_user(client)
    old_expiry = set_expiry(client, uid, 60)
    basic = add_plan(client, "basic", "基础版", writes=False, shop=False, data_sources=("database", "xer"))
    login(client, "planner@test.local", "planner-password-2026")
    token = authorize_device(client)
    headers = {"Authorization": "Bearer " + token["access_token"]}
    login(client)
    client.post(f"/admin/users/{uid}/grant", data={"plan_id": str(basic), "days": "365", "mode": "after_expiry"})
    with client.db.read() as con:
        queued = con.execute(
            "SELECT * FROM subscriptions WHERE user_id=? AND status='scheduled'", (uid,)
        ).fetchone()
    assert queued is not None
    cancelled = client.post(
        f"/admin/users/{uid}/subscriptions/{queued['id']}/cancel",
        data={"note": "客户取消"},
        follow_redirects=False,
    )
    assert cancelled.status_code == 303
    with client.db.read() as con:
        row = con.execute("SELECT * FROM subscriptions WHERE id=?", (queued["id"],)).fetchone()
        assert row["status"] == "cancelled"
        assert row["cancelled_at"] is not None
        current = subscription(con, uid)
        assert current["code"] == "professional"
        assert datetime.fromisoformat(current["expires_at"]) == old_expiry
        assert scheduled_subscriptions(con, uid) == []
        grant = con.execute("SELECT * FROM subscription_grants ORDER BY id DESC LIMIT 1").fetchone()
        assert grant["action"] == "cancel_scheduled"
        assert grant["note"] == "客户取消"
        audit = con.execute("SELECT * FROM audit WHERE action='subscription.cancel_scheduled'").fetchone()
        assert audit is not None

    # 取消已经生效的订阅会明确报错，不会误操作
    again = client.post(
        f"/admin/users/{uid}/subscriptions/{queued['id']}/cancel",
        follow_redirects=True,
    )
    assert "取消预约失败" in again.text

    terminated = client.post(
        f"/admin/users/{uid}/subscriptions/terminate",
        data={"note": "违规停用"},
        follow_redirects=True,
    )
    assert "已终止" in terminated.text
    with client.db.read() as con:
        assert subscription(con, uid) is None
        assert scheduled_subscriptions(con, uid) == []
        statuses = {
            row["status"]
            for row in con.execute("SELECT status FROM subscriptions WHERE user_id=?", (uid,)).fetchall()
        }
        assert statuses == {"cancelled"}
        audit = con.execute("SELECT * FROM audit WHERE action='subscription.terminate'").fetchone()
        assert audit is not None
        assert json.loads(audit["detail_json"])["note"] == "违规停用"
    assert client.get("/api/v1/auth/entitlement", headers=headers).status_code == 403
    refreshed = client.post("/api/v1/auth/refresh", json={"refresh_token": token["refresh_token"]})
    assert refreshed.status_code in (401, 403)


def test_preview_validation_and_background_does_not_mutate(client):
    uid = make_user(client)
    prof = plan_id(client, "professional")
    basic = add_plan(client, "basic", "基础版", writes=False, shop=False, data_sources=("database", "xer"))
    login(client)
    assert client.post(
        f"/admin/users/{uid}/subscription/preview", data={"plan_id": str(prof), "days": "0"}
    ).status_code == 400
    assert client.post(
        f"/admin/users/{uid}/subscription/preview", data={"plan_id": str(prof), "days": "365", "mode": "bogus"}
    ).status_code == 400
    assert client.post(
        "/admin/users/99999/subscription/preview", data={"plan_id": str(prof), "days": "365"}
    ).status_code == 404
    invalid = client.post(
        f"/admin/users/{uid}/subscription/preview", data={"plan_id": str(prof), "days": "99999"}
    )
    assert invalid.status_code == 400 and invalid.json()["ok"] is False
    with client.db.read() as con:
        before = con.execute("SELECT expires_at FROM subscriptions WHERE user_id=?", (uid,)).fetchone()[0]
    # 预览不改变任何数据
    client.post(f"/admin/users/{uid}/subscription/preview", data={"plan_id": str(prof), "days": "365"})
    with client.db.read() as con:
        assert con.execute("SELECT expires_at FROM subscriptions WHERE user_id=?", (uid,)).fetchone()[0] == before
        assert con.execute("SELECT COUNT(*) FROM subscription_grants").fetchone()[0] == 0
    # 同套餐续期接口拒绝用于不同套餐
    rejected = client.post(
        f"/admin/users/{uid}/grant",
        data={"plan_id": str(basic), "days": "30", "mode": "extend"},
        follow_redirects=True,
    )
    assert "订阅办理失败" in rejected.text
    with client.db.read() as con:
        assert con.execute("SELECT COUNT(*) FROM subscriptions WHERE user_id=?", (uid,)).fetchone()[0] == 1
    # 不存在的用户返回 404
    assert client.post(
        "/admin/users/99999/grant", data={"plan_id": str(prof), "days": "30"}, follow_redirects=False
    ).status_code == 404


def test_subscription_view_and_account_page_show_schedule(client):
    uid = make_user(client, groups=("精选用户",))
    set_expiry(client, uid, 10)
    basic = add_plan(client, "basic", "基础版", writes=False, shop=False, data_sources=("database", "xer"))
    login(client)
    client.post(f"/admin/users/{uid}/grant", data={"plan_id": str(basic), "days": "365", "mode": "after_expiry"})
    with client.db.read() as con:
        view = subscription_view(con, uid)
    assert view["state"] == "expiring"
    assert view["current"]["plan_code"] == "professional"
    assert view["current"]["remaining_days"] == 10
    assert [item["plan_code"] for item in view["scheduled"]] == ["basic"]
    assert view["remaining_days"] == 375
    assert view["segments"][0]["status_label"] == "待生效"
    assert view["segments"][1]["status_label"] == "生效中"
    assert view["grants"][0]["action_label"] == "预约到期后切换"
    assert view["grants"][0]["after_date"] != "—"

    users_page = client.get("/admin/users").text
    assert f'data-open="manage-sub-{uid}"' in users_page
    assert f'action="/admin/users/{uid}/grant"' in users_page
    assert f'data-preview-url="/admin/users/{uid}/subscription/preview"' in users_page
    assert f'action="/admin/users/{uid}/subscriptions/terminate"' in users_page
    assert "订阅段与办理历史" in users_page
    assert "预约" in users_page

    login(client, "planner@test.local", "planner-password-2026")
    account = client.get("/account").text
    assert "已预约后续订阅" in account
    assert "基础版" in account
    assert "专业版" in account
    assert "剩余 10 天" in account


def test_payment_fulfillment_records_grant_and_uses_engine(client):
    from app.security import epay_sign
    from tests.test_service import create_paid_order

    data = create_paid_order(client)
    data["sign"] = epay_sign(data, "test-merchant-key")
    data["sign_type"] = "MD5"
    assert client.get("/api/v1/payments/epay/notify", params=data).text == "success"
    with client.db.read() as con:
        rows = con.execute("SELECT * FROM subscriptions WHERE user_id=2 ORDER BY id").fetchall()
        assert len(rows) == 1
        assert rows[0]["status"] == "active"
        assert rows[0]["granted_days"] == 365
        grant = con.execute("SELECT * FROM subscription_grants WHERE user_id=2").fetchone()
        assert grant["action"] == "extend"
        assert grant["actor"] == "订单开通"
        assert "订单" in grant["note"]


def test_terminate_and_cancel_reject_when_nothing_to_cancel(client):
    import pytest

    uid = make_user(client, "nosub@test.local", subscribe=False)
    with client.db.transaction(immediate=True) as con:
        with pytest.raises(ValueError, match="没有可终止的订阅"):
            terminate_subscriptions(con, uid, actor="admin@test.local")
        with pytest.raises(LookupError, match="订阅记录不存在"):
            cancel_scheduled(con, uid, 12345, actor="admin@test.local")
