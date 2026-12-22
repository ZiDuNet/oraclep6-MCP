from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from app.db import iso
from app.security import epay_sign, epay_verify, verify_signed_envelope
from app.web_admin import save_skill
from tests.conftest import authorize_device, login, make_user, sample_skill


def test_username_and_device_return_after_login(client):
    from urllib.parse import parse_qs, urlsplit

    make_user(client, 'local-user')
    client.post('/logout')
    challenge = client.post('/api/v1/auth/device', json={
        'device_id': 'test-browser-device', 'device_name': 'desktop'}).json()
    code = challenge['user_code']
    resp = client.get('/activate', params={'code': code})
    target = parse_qs(urlsplit(str(resp.url)).query)['next'][0]
    assert target == '/activate?code=' + code
    page = client.post('/login', data={'email': 'local-user', 'password': 'planner-password-2026', 'next': target})
    assert code in page.text and '确认授权' in page.text
    confirmed = client.post('/activate', data={'user_code': code.replace('-', '')})
    assert '已确认本机授权' in confirmed.text
    assert client.post('/api/v1/auth/token', json={
        'device_id': 'test-browser-device', 'device_code': challenge['device_code']}).status_code == 200


def test_login_skips_the_form_when_the_browser_is_already_signed_in(client):
    from urllib.parse import urlencode

    make_user(client, "local-user")
    login(client, "local-user", "planner-password-2026")
    target = "/activate?" + urlencode({"code": "ABCD-1234"})
    skipped = client.get("/login", params={"next": target}, follow_redirects=False)
    assert skipped.status_code == 303
    assert skipped.headers["location"] == target
    # switch=1 asks for the form anyway: the way to sign in as another account.
    form = client.get("/login", params={"next": target, "switch": 1})
    assert form.status_code == 200 and 'name="password"' in form.text
    assert 'name="next" value="/activate?code=ABCD-1234"' in form.text


def test_login_next_stays_on_this_site(client):
    login(client)
    for bad in ("//evil.example", "https://evil.example/", "/\\evil.example", "evil"):
        skipped = client.get("/login", params={"next": bad}, follow_redirects=False)
        assert skipped.status_code == 303
        assert skipped.headers["location"] == "/account"


def test_device_login_from_a_browser_that_is_already_signed_in(client):
    make_user(client, "local-user")
    login(client, "local-user", "planner-password-2026")
    started = client.post("/api/v1/auth/device", json={
        "device_id": "signed-in-browser-device", "device_name": "desktop"}).json()
    target = "/activate?code=" + started["user_code"]
    opened = client.get("/login", params={"next": target}, follow_redirects=False)
    assert opened.status_code == 303 and opened.headers["location"] == target
    page = client.get(opened.headers["location"])
    assert page.status_code == 200 and started["user_code"] in page.text and "确认授权" in page.text
    # The confirm page still offers signing in as another account.
    assert "/login?switch=1&amp;next=" in page.text
    confirmed = client.post("/activate", data={"user_code": started["user_code"]})
    assert "已确认本机授权" in confirmed.text
    token = client.post("/api/v1/auth/token", json={
        "device_code": started["device_code"], "device_id": "signed-in-browser-device"})
    assert token.status_code == 200


def test_device_start_rejects_invalid_identifier_with_400(client):
    response = client.post(
        "/api/v1/auth/device",
        json={"device_id": "valid-length-but-bad!", "device_name": "desktop"},
    )
    assert response.status_code == 400
    assert "device_id" in response.json()["error"]


def test_catalog_seed_preserves_admin_edits(client):
    from app.skills_seed import seed_skills

    with client.db.transaction(immediate=True) as con:
        con.execute("UPDATE skills SET visibility='hidden', description='已编辑' WHERE name='plan-cn'")
        seed_skills(con)
        assert con.execute('SELECT COUNT(DISTINCT name) FROM skills').fetchone()[0] == 33
        row = con.execute("SELECT visibility,description FROM skills WHERE name='plan-cn'").fetchone()
        assert tuple(row) == ('hidden', '已编辑')
    assert '中文施工计划编制' not in client.get('/skills').text


def test_pages_and_admin_authentication(client):
    assert client.get("/").status_code == 200
    for path in ("/account", "/admin", "/admin/users"):
        protected = client.get(path, follow_redirects=False)
        assert protected.status_code == 303
        assert protected.headers["location"] == "/login"
    login(client)
    for path in (
        "/account",
        "/admin",
        "/admin/users",
        "/admin/skills",
        "/admin/commerce",
        "/admin/payments",
        "/admin/updates",
        "/admin/audit",
        "/download",
        "/api/health",
    ):
        response = client.get(path)
        assert response.status_code == 200, (path, response.text)
        assert "服务中心" in response.text or path == "/api/health"


def test_public_skill_square_only_contains_admin_metadata(client):
    login(client)
    with client.db.transaction(immediate=True) as con:
        group_id = con.execute("SELECT id FROM groups WHERE name='精选用户'").fetchone()[0]
        skill_id = save_skill_for_square(con, group_id)
    response = client.get("/skills")
    assert response.status_code == 200
    assert "后台公开简介" in response.text
    assert "分组授权" in response.text
    assert "PRIVATE-TEMPLATE-CONTENT" not in response.text
    assert "private-workflow" not in response.text
    assert client.get("/skills?q=没有匹配内容").text.count("plaza-card") == 0
    assert client.get("/skills", params={"category": "不存在的分类"}).status_code == 200
    updated = client.post(
        f"/admin/skills/{skill_id}/visibility",
        data={"description": "管理员修改后的简介", "category": "项目交付", "visibility": "groups",
              "groups": str(group_id), "published": "1"},
        follow_redirects=False,
    )
    assert updated.status_code == 303
    response = client.get("/skills")
    assert "管理员修改后的简介" in response.text
    assert "PRIVATE-TEMPLATE-CONTENT" not in response.text
    assert client.get("/v4/skills/private-workflow/p6mcp.json").status_code == 401


def save_skill_for_square(con, group_id):
    save_skill(
        con,
        item=dict(sample_skill(), template="PRIVATE-TEMPLATE-CONTENT"),
        title="广场展示技能",
        description="后台公开简介",
        author="平台管理员",
        category="计划检查",
        visibility="groups",
        featured=True,
        group_ids=[group_id],
        min_app="4.4.1",
        max_app=None,
        publish=True,
    )
    return con.execute("SELECT id FROM skills WHERE name='private-workflow'").fetchone()[0]


def test_admin_http_user_group_and_subscription_workflow(client):
    login(client)
    created = client.post(
        "/admin/users/create",
        data={"email": "http-user@test.local", "name": "网页创建用户", "password": "http-password-2026"},
        follow_redirects=False,
    )
    assert created.status_code == 303, created.text
    group = client.post(
        "/admin/groups/create",
        data={"name": "网页测试分组", "description": "验证后台表单"},
        follow_redirects=False,
    )
    assert group.status_code == 303, group.text
    with client.db.read() as con:
        uid = con.execute("SELECT id FROM users WHERE email='http-user@test.local'").fetchone()[0]
        group_id = con.execute("SELECT id FROM groups WHERE name='网页测试分组'").fetchone()[0]
        plan_id = con.execute("SELECT id FROM plans WHERE code='professional'").fetchone()[0]
    updated = client.post(
        f"/admin/users/{uid}/update",
        data={"active": "1", "role": "user", "groups": str(group_id)},
        follow_redirects=False,
    )
    assert updated.status_code == 303, updated.text
    granted = client.post(
        f"/admin/users/{uid}/grant",
        data={"plan_id": str(plan_id), "days": "365"},
        follow_redirects=False,
    )
    assert granted.status_code == 303, granted.text
    login(client, "http-user@test.local", "http-password-2026")
    token = authorize_device(client)
    catalog = client.get(
        "/api/v1/skills", headers={"Authorization": f"Bearer {token['access_token']}"}
    ).json()
    assert catalog["groups"] == ["网页测试分组"]
    with client.db.read() as con:
        sub = con.execute("SELECT * FROM subscriptions WHERE user_id=?", (uid,)).fetchone()
        assert sub["plan_id"] == plan_id


def test_admin_edits_user_group_plan_and_product(client):
    from app.security import verify_password

    login(client)
    uid = make_user(client, "edit-me@test.local")
    profile = client.post(
        f"/admin/users/{uid}/profile",
        data={"email": "edited@test.local", "name": "修改后的姓名", "password": "new-password-2026"},
        follow_redirects=False,
    )
    assert profile.status_code == 303
    with client.db.read() as con:
        user = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    assert (user["email"], user["name"]) == ("edited@test.local", "修改后的姓名")
    assert verify_password("new-password-2026", user["password_hash"])
    login(client, "edited@test.local", "new-password-2026")
    login(client)

    group = client.post(
        "/admin/groups/create",
        data={"name": "编辑前分组", "description": "旧说明"},
        follow_redirects=False,
    )
    assert group.status_code == 303
    with client.db.read() as con:
        group_id = con.execute("SELECT id FROM groups WHERE name='编辑前分组'").fetchone()[0]
    group = client.post(
        f"/admin/groups/{group_id}/update",
        data={"name": "编辑后分组", "description": "新说明"},
        follow_redirects=False,
    )
    assert group.status_code == 303
    with client.db.read() as con:
        assert tuple(con.execute("SELECT name,description FROM groups WHERE id=?", (group_id,)).fetchone()) == (
            "编辑后分组",
            "新说明",
        )

    plan = client.post(
        "/admin/plans/create",
        data={"code": "editable", "name": "旧套餐", "seats": "1", "shop": "1", "data_sources": ["database"]},
        follow_redirects=False,
    )
    assert plan.status_code == 303
    with client.db.read() as con:
        plan_id = con.execute("SELECT id FROM plans WHERE code='editable'").fetchone()[0]
    plan = client.post(
        f"/admin/plans/{plan_id}/update",
        data={
            "code": "edited-plan",
            "name": "新套餐",
            "seats": "3",
            "writes": ["0", "1"],
            "shop": ["0"],
            "data_sources": ["database", "eppm"],
        },
        follow_redirects=False,
    )
    assert plan.status_code == 303
    with client.db.read() as con:
        plan_row = con.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
    assert (plan_row["code"], plan_row["name"], plan_row["seats"]) == ("edited-plan", "新套餐", 3)
    assert json.loads(plan_row["features_json"]) == {
        "writes": True,
        "shop": False,
        "data_sources": ["database", "eppm"],
    }

    product = client.post(
        "/admin/products/create",
        data={
            "sku": "editable-365",
            "name": "旧商品",
            "description": "旧说明",
            "price_yuan": "19.90",
            "duration_days": "365",
            "plan_id": str(plan_id),
            "sort_order": "1",
        },
        follow_redirects=False,
    )
    assert product.status_code == 303
    with client.db.read() as con:
        product_id = con.execute("SELECT id FROM products WHERE sku='editable-365'").fetchone()[0]
    product = client.post(
        f"/admin/products/{product_id}/update",
        data={
            "sku": "edited-30",
            "name": "新商品",
            "description": "新说明",
            "price_yuan": "29.90",
            "duration_days": "30",
            "plan_id": str(plan_id),
            "sort_order": "2",
            "active": ["0"],
        },
        follow_redirects=False,
    )
    assert product.status_code == 303
    with client.db.read() as con:
        product_row = con.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
    assert (
        product_row["sku"],
        product_row["name"],
        product_row["price_fen"],
        product_row["duration_days"],
        product_row["active"],
    ) == ("edited-30", "新商品", 2990, 30, 0)

    users_page = client.get("/admin/users").text
    assert f'data-open="edit-user-{uid}"' in users_page
    assert f'data-open="edit-group-{group_id}"' in users_page
    commerce_page = client.get("/admin/commerce").text
    assert f'data-open="edit-plan-{plan_id}"' in commerce_page
    assert f'data-open="edit-product-{product_id}"' in commerce_page


def test_admin_edits_skill_and_release_metadata(client, monkeypatch):
    login(client)
    item = sample_skill("editable-skill")
    uploaded = client.post(
        "/admin/skills/upload",
        data={"visibility": "public", "min_app_version": "4.4.1", "publish": "1"},
        files={"file": ("skill.json", json.dumps(item).encode(), "application/json")},
        follow_redirects=False,
    )
    assert uploaded.status_code == 303
    with client.db.read() as con:
        skill_id = con.execute("SELECT id FROM skills WHERE name='editable-skill'").fetchone()[0]
    edited = client.post(
        f"/admin/skills/{skill_id}/visibility",
        data={
            "title": "编辑后的技能",
            "author": "计划管理团队",
            "category": "进度控制",
            "description": "编辑后的公开简介",
            "visibility": "public",
            "min_app_version": "4.5.0",
            "max_app_version": "4.9.9",
            "featured": ["0", "1"],
            "published": ["0"],
        },
        follow_redirects=False,
    )
    assert edited.status_code == 303
    with client.db.read() as con:
        skill = con.execute("SELECT * FROM skills WHERE id=?", (skill_id,)).fetchone()
    assert (skill["title"], skill["author"], skill["category"], skill["description"]) == (
        "编辑后的技能",
        "计划管理团队",
        "进度控制",
        "编辑后的公开简介",
    )
    assert (skill["min_app_version"], skill["max_app_version"], skill["featured"], skill["published_at"]) == (
        "4.5.0",
        "4.9.9",
        1,
        None,
    )
    assert json.loads(skill["content_json"])["title"] == "编辑后的技能"
    assert json.loads(skill["content_json"])["author"] == "计划管理团队"
    assert json.loads(skill["content_json"])["description"] == "编辑后的公开简介"

    from app import web_admin

    monkeypatch.setattr(web_admin, "installer_product_version", lambda path: "4.6.0")
    upload = client.post(
        "/admin/updates/upload",
        data={"version": "4.6.0", "channel": "stable", "notes": "初版说明", "percent": "100"},
        files={"file": ("PrimaPilot-Setup-4.6.0.exe", b"installer", "application/octet-stream")},
        follow_redirects=False,
    )
    assert upload.status_code == 303
    with client.db.read() as con:
        release_id = con.execute("SELECT id FROM releases WHERE version='4.6.0'").fetchone()[0]
    edited_release = client.post(
        f"/admin/releases/{release_id}/update",
        data={
            "channel": "beta",
            "notes": "编辑后的说明",
            "mandatory": ["0", "1"],
            "percent": "25",
            "min_app_version": "4.5.0",
            "revoked": ["0"],
        },
        follow_redirects=False,
    )
    assert edited_release.status_code == 303
    with client.db.read() as con:
        release = con.execute("SELECT * FROM releases WHERE id=?", (release_id,)).fetchone()
    assert (
        release["channel"],
        release["notes"],
        release["mandatory"],
        release["percent"],
        release["min_app_version"],
        release["revoked"],
    ) == ("beta", "编辑后的说明", 1, 25, "4.5.0", 0)
    assert f'data-open="edit-skill-{skill_id}"' in client.get("/admin/skills").text
    assert f'data-open="edit-release-{release_id}"' in client.get("/admin/updates").text


def test_admin_skill_list_shows_only_the_latest_version(client):
    login(client)
    item = sample_skill("versioned-skill")
    ids = []
    for title in ("第一版", "第二版"):
        uploaded = client.post(
            "/admin/skills/upload",
            data={"title": title, "author": "武硕", "visibility": "public", "min_app_version": "4.4.1", "publish": "1"},
            files={"file": ("versioned-skill.json", json.dumps(dict(item, title=title)).encode(), "application/json")},
            follow_redirects=False,
        )
        assert uploaded.status_code == 303
        with client.db.read() as con:
            ids.append(
                con.execute(
                    "SELECT id FROM skills WHERE name='versioned-skill' ORDER BY version DESC LIMIT 1"
                ).fetchone()[0]
            )
    assert ids[0] != ids[1]
    page = client.get("/admin/skills").text
    assert f'data-open="edit-skill-{ids[1]}"' in page
    assert f'data-open="edit-skill-{ids[0]}"' not in page
    with client.db.read() as con:
        latest = con.execute("SELECT * FROM skills WHERE id=?", (ids[1],)).fetchone()
    assert (latest["version"], latest["author"]) == (2, "武硕")
    assert json.loads(latest["content_json"])["author"] == "武硕"


def test_device_flow_signed_entitlement_and_refresh_reuse(client):
    uid = make_user(client)
    first = authorize_device(client, uid)
    from app.main import signer

    claims = verify_signed_envelope(first["entitlement"], signer.public_pem())
    assert claims["device_id"] == "test-device-0001"
    assert claims["plan"] == "professional"
    assert claims["display_name"] == "计划工程师"
    assert claims["plan_name"] == "专业版"
    assert claims["features"]["writes"] is True
    assert (
        client.post("/api/v1/auth/token", json={"device_code": "wrong", "device_id": "test-device-0001"}).status_code
        == 400
    )
    headers = {"Authorization": f"Bearer {first['access_token']}"}
    assert client.get("/api/v1/skills", headers=headers).status_code == 200
    second = client.post("/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]}).json()
    assert second["refresh_token"] != first["refresh_token"]
    replay = client.post("/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert replay.status_code == 401
    revoked = client.post("/api/v1/auth/refresh", json={"refresh_token": second["refresh_token"]})
    assert revoked.status_code == 401


def test_plan_management_limits_client_entitlements(client):
    login(client)
    response = client.post(
        "/admin/plans/create",
        data={"code": "personal", "name": "个人版", "seats": "1", "shop": "1",
              "data_sources": ["database", "xer"]},
        follow_redirects=False,
    )
    assert response.status_code == 303
    make_user(client)
    with client.db.read() as con:
        plan = con.execute("SELECT * FROM plans WHERE code='personal'").fetchone()
        uid = con.execute("SELECT id FROM users WHERE email='planner@test.local'").fetchone()[0]
    response = client.post(
        f"/admin/users/{uid}/grant",
        data={"plan_id": plan["id"], "days": "365", "mode": "immediate_carry"},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    login(client, "planner@test.local", "planner-password-2026")
    token = authorize_device(client)
    from app.main import signer

    claims = verify_signed_envelope(token["entitlement"], signer.public_pem())
    assert claims["features"] == {"writes": False, "shop": True, "data_sources": ["database", "xer"]}
    login(client)
    assert "个人版" in client.get("/admin/commerce").text


def test_device_requires_subscription_and_seat(client):
    make_user(client, subscribe=False)
    login(client, "planner@test.local", "planner-password-2026")
    started = client.post("/api/v1/auth/device", json={"device_id": "unsubscribed-device"}).json()
    client.post("/activate", data={"user_code": started["user_code"]})
    response = client.post(
        "/api/v1/auth/token", json={"device_code": started["device_code"], "device_id": "unsubscribed-device"}
    )
    assert response.status_code == 403
    make_user(client, "second@test.local")
    login(client, "second@test.local", "planner-password-2026")
    authorize_device(client)
    login(client, "second@test.local", "planner-password-2026")
    started = client.post("/api/v1/auth/device", json={"device_id": "second-device-0002"}).json()
    client.post("/activate", data={"user_code": started["user_code"]})
    full = client.post(
        "/api/v1/auth/token", json={"device_code": started["device_code"], "device_id": "second-device-0002"}
    )
    assert full.status_code == 403


def test_disabled_user_cannot_refresh_entitlement(client):
    make_user(client)
    login(client, "planner@test.local", "planner-password-2026")
    token = authorize_device(client)
    login(client)
    with client.db.read() as con:
        uid = con.execute("SELECT id FROM users WHERE email='planner@test.local'").fetchone()[0]
    response = client.post(
        f"/admin/users/{uid}/update", data={"active": "0", "role": "user"}, follow_redirects=False
    )
    assert response.status_code == 303, response.text
    refresh = client.post("/api/v1/auth/refresh", json={"refresh_token": token["refresh_token"]})
    assert refresh.status_code == 401
    assert client.get(
        "/api/v1/skills", headers={"Authorization": f"Bearer {token['access_token']}"}
    ).status_code == 401


def test_revoked_device_cannot_refresh_or_use_access_token(client):
    make_user(client)
    login(client, "planner@test.local", "planner-password-2026")
    token = authorize_device(client)
    with client.db.read() as con:
        device_id = con.execute("SELECT id FROM devices WHERE device_uid='test-device-0001'").fetchone()[0]
    response = client.post(f"/account/devices/{device_id}/revoke", follow_redirects=False)
    assert response.status_code == 303
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": token["refresh_token"]}).status_code == 401
    assert client.get(
        "/api/v1/skills", headers={"Authorization": f"Bearer {token['access_token']}"}
    ).status_code == 401


def test_member_can_revoke_device_from_account_page(client):
    make_user(client)
    login(client, "planner@test.local", "planner-password-2026")
    token = authorize_device(client)
    with client.db.read() as con:
        device_id = con.execute("SELECT id FROM devices WHERE device_uid='test-device-0001'").fetchone()[0]
    response = client.post(
        f"/account/devices/{device_id}/revoke",
        headers={"Origin": "http://testserver", "Referer": "http://testserver/account"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/account"
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": token["refresh_token"]}).status_code == 401


def test_revoked_device_can_reactivate_with_a_new_browser_approval(client):
    make_user(client)
    login(client, "planner@test.local", "planner-password-2026")
    old = authorize_device(client)
    with client.db.read() as con:
        device_id = con.execute("SELECT id FROM devices WHERE device_uid='test-device-0001'").fetchone()[0]
    assert client.post(
        f"/account/devices/{device_id}/revoke",
        headers={"Origin": "http://testserver", "Referer": "http://testserver/account"},
        follow_redirects=False,
    ).status_code == 303
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": old["refresh_token"]}).status_code == 401
    assert client.get(
        "/api/v1/skills", headers={"Authorization": f"Bearer {old['access_token']}"}
    ).status_code == 401

    new = authorize_device(client)
    assert new["access_token"] != old["access_token"]
    assert client.get(
        "/api/v1/skills", headers={"Authorization": f"Bearer {new['access_token']}"}
    ).status_code == 200
    assert client.get(
        "/api/v1/skills", headers={"Authorization": f"Bearer {old['access_token']}"}
    ).status_code == 401
    with client.db.read() as con:
        active = con.execute(
            "SELECT COUNT(*) FROM devices WHERE user_id=(SELECT id FROM users WHERE email='planner@test.local') "
            "AND revoked_at IS NULL"
        ).fetchone()[0]
    assert active == 1


def test_group_catalog_cannot_be_accessed_by_name(client):
    make_user(client)
    make_user(client, "member@test.local", groups=("乙烯项目",))
    with client.db.transaction(immediate=True) as con:
        group_id = con.execute("SELECT id FROM groups WHERE name='乙烯项目'").fetchone()[0]
        save_skill(
            con,
            item=sample_skill(),
            title="定向计划检查",
            description="定向工作流",
            author="测试",
            category="精选",
            visibility="groups",
            featured=True,
            group_ids=[group_id],
            min_app="4.4.1",
            max_app=None,
            publish=True,
        )
    login(client, "member@test.local", "planner-password-2026")
    member_token = authorize_device(client)
    member_headers = {"Authorization": f"Bearer {member_token['access_token']}"}
    assert client.get("/v4/skills/private-workflow/p6mcp.json", headers=member_headers).status_code == 200
    login(client, "planner@test.local", "planner-password-2026")
    outsider_token = authorize_device(client)
    outsider_headers = {"Authorization": f"Bearer {outsider_token['access_token']}"}
    catalog = client.get("/v4/index.json", headers=outsider_headers).json()
    assert "private-workflow" not in [x["name"] for x in catalog["skills"]]
    assert client.get("/v4/skills/private-workflow/p6mcp.json", headers=outsider_headers).status_code == 404
    assert client.get("/api/v1/skills/private-workflow", headers=outsider_headers).status_code == 404


def test_new_private_version_does_not_fall_back_to_old_public_version(client):
    login(client)
    with client.db.transaction(immediate=True) as con:
        save_skill(
            con, item=sample_skill(), title="公开版", description="公开版", author="测试", category="精选",
            visibility="public", featured=False, group_ids=[], min_app="4.4.1", max_app=None, publish=True,
        )
        group_id = con.execute("SELECT id FROM groups WHERE name='精选用户'").fetchone()[0]
        save_skill(
            con, item=sample_skill(), title="分组版", description="分组版", author="测试", category="精选",
            visibility="groups", featured=False, group_ids=[group_id], min_app="4.4.1", max_app=None, publish=True,
        )
    assert client.get("/v4/skills/private-workflow/p6mcp.json").status_code == 401
    make_user(client, "selected@test.local", groups=("精选用户",))
    login(client, "selected@test.local", "planner-password-2026")
    token = authorize_device(client)
    response = client.get(
        "/v4/skills/private-workflow/p6mcp.json",
        headers={"Authorization": f"Bearer {token['access_token']}"},
    )
    assert response.status_code == 200
    assert response.json()["version"] == 2
    make_user(client, "outsider@test.local")
    login(client, "outsider@test.local", "planner-password-2026")
    token = authorize_device(client)
    assert client.get(
        "/v4/skills/private-workflow/p6mcp.json",
        headers={"Authorization": f"Bearer {token['access_token']}"},
    ).status_code == 404


def test_skill_upload_version_and_legacy_hash(client):
    login(client)
    item = sample_skill("uploaded-skill")
    response = client.post(
        "/admin/skills/upload",
        data={
            "title": "上传技能",
            "category": "精选",
            "visibility": "public",
            "min_app_version": "4.4.1",
            "publish": "1",
        },
        files={"file": ("skill.json", json.dumps(item).encode(), "application/json")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    make_user(client)
    login(client, "planner@test.local", "planner-password-2026")
    token = authorize_device(client)
    headers = {"Authorization": f"Bearer {token['access_token']}"}
    index = client.get("/v4/index.json", headers=headers).json()
    entry = next(row for row in index["skills"] if row["name"] == "uploaded-skill")
    content = client.get("/v4/skills/uploaded-skill/p6mcp.json", headers=headers).content
    assert hashlib.sha256(content).hexdigest() == entry["sha256"]
    item["description"] = "第二版"
    login(client)
    client.post(
        "/admin/skills/upload",
        data={"visibility": "public", "min_app_version": "4.4.1", "publish": "1"},
        files={"file": ("skill.json", json.dumps(item).encode(), "application/json")},
    )
    assert client.get("/v4/skills/uploaded-skill/p6mcp.json", headers=headers).json()["version"] == 2


def create_paid_order(client):
    login(client)
    make_user(client)
    with client.db.transaction() as con:
        product_id = con.execute("SELECT id FROM products LIMIT 1").fetchone()[0]
        con.execute("UPDATE products SET price_fen=19900 WHERE id=?", (product_id,))
        con.execute(
            """INSERT INTO orders(order_no,user_id,product_id,product_name,amount_fen,duration_days,
                                created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)""",
            ("P6TESTORDER1", 2, product_id, "专业版年度订阅", 19900, 365, iso(), iso()),
        )
    return {
        "pid": "1001",
        "out_trade_no": "P6TESTORDER1",
        "trade_no": "EPAY-1",
        "trade_status": "TRADE_SUCCESS",
        "money": "199.00",
        "name": "专业版年度订阅",
        "type": "alipay",
    }


def test_admin_cancels_pending_order(client):
    create_paid_order(client)
    with client.db.read() as con:
        order_id = con.execute("SELECT id FROM orders WHERE order_no='P6TESTORDER1'").fetchone()[0]
    assert f"/admin/orders/{order_id}/cancel" in client.get("/admin/commerce").text
    response = client.post(f"/admin/orders/{order_id}/cancel", follow_redirects=False)
    assert response.status_code == 303
    with client.db.read() as con:
        assert con.execute("SELECT status FROM orders WHERE id=?", (order_id,)).fetchone()[0] == "cancelled"


def test_epay_callback_is_signed_and_idempotent(client):
    data = create_paid_order(client)
    data["sign"] = epay_sign(data, "test-merchant-key")
    data["sign_type"] = "MD5"
    assert epay_verify(data, "test-merchant-key")
    assert client.get("/api/v1/payments/epay/notify", params=data).text == "success"
    with client.db.read() as con:
        first = con.execute("SELECT expires_at FROM subscriptions WHERE user_id=2").fetchone()[0]
    assert client.get("/api/v1/payments/epay/notify", params=data).text == "success"
    with client.db.read() as con:
        assert con.execute("SELECT expires_at FROM subscriptions WHERE user_id=2").fetchone()[0] == first
        assert con.execute("SELECT COUNT(*) FROM orders WHERE trade_no='EPAY-1'").fetchone()[0] == 1
    wrong = dict(data, money="0.01")
    wrong["sign"] = epay_sign(wrong, "test-merchant-key")
    assert client.get("/api/v1/payments/epay/notify", params=wrong).status_code == 400
    forged = dict(data, sign="0" * 32)
    assert client.get("/api/v1/payments/epay/notify", params=forged).status_code == 400


def test_signed_update_channel_and_hash(client):
    make_user(client)
    login(client, "planner@test.local", "planner-password-2026")
    token = authorize_device(client)
    headers = {"Authorization": "Bearer " + token["access_token"]}
    package = b"test signed installer content"
    with client.db.transaction() as con:
        path = __import__("app.main", fromlist=["settings"]).settings.data_dir / "files/releases/test.exe"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(package)
        con.execute(
            """INSERT INTO releases(version,channel,notes,file_name,sha256,size,storage_path,published_at,created_at)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                "4.5.0",
                "stable",
                "测试版本",
                "test.exe",
                hashlib.sha256(package).hexdigest(),
                len(package),
                "files/releases/test.exe",
                iso(),
                iso(),
            ),
        )
    payload = {"app_version": "4.4.1", "channel": "stable", "device_id": "test-device-0001"}
    assert client.post("/api/v1/updates/check", json=payload).status_code == 401
    assert client.post(
        "/api/v1/updates/check", json=dict(payload, device_id="another-device"), headers=headers
    ).status_code == 403
    result = client.post(
        "/api/v1/updates/check", json=payload, headers=headers
    ).json()
    assert result["newer"] and result["latest"] == "4.5.0"
    from app.main import signer

    claims = verify_signed_envelope(result["manifest_signature"], signer.public_pem())
    assert claims["sha256"] == hashlib.sha256(package).hexdigest()
    assert client.get(result["url"]).status_code == 401
    response = client.get(result["url"], headers=headers)
    assert response.content == package
    assert (
        client.post(
            "/api/v1/updates/check",
            json={"app_version": "4.4.1", "channel": "beta", "device_id": "test-device-0001"},
            headers=headers,
        ).json()["newer"]
        is False
    )


def test_real_client_login_catalog_and_signed_update_download(client, tmp_path, monkeypatch):
    make_user(client)
    login(client, "planner@test.local", "planner-password-2026")
    assert client.get("/account").status_code == 200
    device_id = "integration-device-0001"
    started = client.post("/api/v1/auth/device", json={"device_id": device_id}).json()
    client.cookies.clear()
    login(client, "planner@test.local", "planner-password-2026")
    activated = client.post("/activate", data={"user_code": started["user_code"]}, follow_redirects=False)
    assert activated.status_code == 303, activated.text
    from app.main import signer

    def api(path, data, token=None):
        headers = {"Authorization": "Bearer " + token} if token else {}
        response = client.post(path, json=data, headers=headers)
        if response.status_code >= 400:
            import urllib.error

            raise urllib.error.HTTPError(
                response.url if hasattr(response, "url") else "http://testserver" + path,
                response.status_code,
                response.text,
                response.headers,
                __import__("io").BytesIO(response.content),
            )
        return response.json()

    def opener(request, timeout=0):
        import io

        response = client.request(
            request.get_method(), request.full_url, data=request.data, headers=dict(request.header_items())
        )
        if response.status_code >= 400:
            raise AssertionError((request.full_url, response.status_code, response.text))
        stream = io.BytesIO(response.content)
        stream.__enter__ = lambda: stream
        stream.__exit__ = lambda *args: None
        return stream

    sys.path.insert(0, str(Path(__file__).parents[2] / "P6-MCP-CN"))
    try:
        from p6mcp import commercial, config, shop, updates

        secrets = {}
        monkeypatch.setenv("P6MCP_CONFIG", str(tmp_path / "client-config.json"))
        monkeypatch.setenv("P6MCP_CLOUD_URL", "http://testserver")
        monkeypatch.setenv("P6MCP_CLOUD_PUBLIC_KEY", signer.public_pem())
        monkeypatch.setattr(commercial.credentials, "get", lambda name: secrets.get(name, device_id))
        monkeypatch.setattr(commercial.credentials, "set", lambda name, value: secrets.__setitem__(name, value))
        config.save({})
        commercial._STATUS_CACHE.clear()
        monkeypatch.setattr(commercial, "request", api)
        result = commercial.complete_login({"device_code": started["device_code"]})
        assert result["email"] == "planner@test.local"
        index = shop.fetch_index(opener)
        assert index["skills"] and index["error"] is None
        first = index["skills"][0]
        content = shop.fetch_skill(first, opener)
        assert content["name"] == first["name"]
    finally:
        sys.path.pop(0)
    package = b"client integration signed installer"
    target_version = "4.5.0"
    with client.db.transaction() as con:
        path = (__import__("app.main", fromlist=["settings"]).settings.data_dir
                / f"files/releases/PrimaPilot-Setup-{target_version}.exe")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(package)
        con.execute(
            """INSERT INTO releases(version,channel,file_name,sha256,size,storage_path,published_at,created_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                target_version,
                "stable",
                f"PrimaPilot-Setup-{target_version}.exe",
                hashlib.sha256(package).hexdigest(),
                len(package),
                f"files/releases/PrimaPilot-Setup-{target_version}.exe",
                iso(),
                iso(),
            ),
        )
    monkeypatch.setattr(commercial, "request", api)
    # This integration test exercises signing, authorization and download with a small
    # synthetic payload. The real PE version parser and client rejection are tested separately.
    monkeypatch.setattr(updates, "__version__", "4.4.1")
    monkeypatch.setattr(updates, "installer_version", lambda path, expected=None: expected)
    info = updates.check("4.4.1")
    assert info["newer"] and info["cloud"] and info["error"] is None, (
        info,
        commercial.request("/api/v1/updates/check",
                           {"app_version": "4.4.1", "channel": "stable", "device_id": device_id},
                           token=info["access_token"]),
    )
    downloaded = updates.download(info, str(tmp_path / "updates"), opener)
    assert Path(downloaded).read_bytes() == package


def test_successful_login_is_not_counted_and_failures_are_limited(client):
    for _ in range(7):
        response = client.post(
            "/login", data={"email": client.admin_email, "password": "wrong-password"}, follow_redirects=False
        )
        assert response.status_code == 200
    ok = client.post(
        "/login", data={"email": client.admin_email, "password": client.admin_password}, follow_redirects=False
    )
    assert ok.status_code == 303
    client.post("/logout")
    for _ in range(8):
        client.post("/login", data={"email": client.admin_email, "password": "wrong-password"})
    blocked = client.post(
        "/login", data={"email": client.admin_email, "password": client.admin_password}, follow_redirects=False
    )
    assert blocked.status_code == 200
    assert "频繁" in blocked.text


def test_login_attempt_state_is_bounded_and_successful_attempt_is_released(client):
    from app.main import app

    for index in range(1100):
        client.post("/login", data={"email": f"unknown-{index}", "password": "wrong-password"})
    assert len(app.state.attempts) <= 1024
    assert client.post(
        "/login",
        data={"email": client.admin_email, "password": client.admin_password},
        follow_redirects=False,
    ).status_code == 303
    assert not any(key.endswith(":" + client.admin_email) for key in app.state.attempts)


def test_cross_origin_web_forms_are_rejected(client):
    login(client)
    rejected = client.post(
        "/admin/groups/create",
        data={"name": "跨站分组"},
        headers={"Origin": "https://evil.example"},
        follow_redirects=False,
    )
    assert rejected.status_code == 403
    same_site = client.post(
        "/admin/groups/create",
        data={"name": "同站子域"},
        headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-site"},
        follow_redirects=False,
    )
    assert same_site.status_code == 403
    with client.db.read() as con:
        assert con.execute("SELECT COUNT(*) FROM groups WHERE name IN ('跨站分组','同站子域')").fetchone()[0] == 0
    accepted = client.post(
        "/admin/groups/create",
        data={"name": "同源分组"},
        headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
        follow_redirects=False,
    )
    assert accepted.status_code == 303


def test_cloud_catalog_requires_bearer_and_active_subscription(client):
    assert client.get("/v4/index.json").status_code == 401
    make_user(client)
    login(client, "planner@test.local", "planner-password-2026")
    token = authorize_device(client)
    headers = {"Authorization": f"Bearer {token['access_token']}"}
    assert client.get("/v4/index.json", headers=headers).status_code == 200
    assert client.get("/api/v1/skills", headers=headers).status_code == 200
    with client.db.transaction() as con:
        con.execute("UPDATE subscriptions SET expires_at='2000-01-01T00:00:00+00:00' WHERE user_id=2")
    assert client.get("/v4/index.json", headers=headers).status_code == 403
    assert client.get("/api/v1/skills", headers=headers).status_code == 403
    assert client.get("/api/v1/skills/plan-cn", headers=headers).status_code == 403


def test_update_download_grant_is_bound_to_device_channel_and_revocation(client):
    make_user(client)
    make_user(client, "other@test.local")
    login(client, "other@test.local", "planner-password-2026")
    started = client.post(
        "/api/v1/auth/device", json={"device_id": "other-device-0001", "device_name": "另一台工作站"}
    ).json()
    client.post("/activate", data={"user_code": started["user_code"]})
    other = client.post(
        "/api/v1/auth/token", json={"device_code": started["device_code"], "device_id": "other-device-0001"}
    ).json()
    other_headers = {"Authorization": f"Bearer {other['access_token']}"}
    login(client, "planner@test.local", "planner-password-2026")
    token = authorize_device(client, device_id="test-device-0001")
    headers = {"Authorization": f"Bearer {token['access_token']}"}
    package = b"signed grant update package"
    with client.db.transaction() as con:
        path = __import__("app.main", fromlist=["settings"]).settings.data_dir / "files/releases/grant.exe"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(package)
        con.execute(
            """INSERT INTO releases(version,channel,file_name,sha256,size,storage_path,published_at,created_at)
                       VALUES(?,?,?,?,?,?,?,?)""",
            (
                "4.5.0",
                "stable",
                "grant.exe",
                hashlib.sha256(package).hexdigest(),
                len(package),
                "files/releases/grant.exe",
                iso(),
                iso(),
            ),
        )
        release_id = con.execute("SELECT id FROM releases WHERE file_name='grant.exe'").fetchone()[0]
    payload = {"app_version": "4.4.1", "channel": "stable", "device_id": "test-device-0001"}
    result = client.post("/api/v1/updates/check", json=payload, headers=headers).json()
    assert client.get(result["url"], headers=headers).content == package
    assert client.get(result["url"], headers=other_headers).status_code == 403
    from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

    parts = urlsplit(result["url"])
    query = {key: values[0] for key, values in parse_qs(parts.query).items()}
    tampered = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode({**query, "channel": "beta"}), ""))
    assert client.get(tampered, headers=headers).status_code == 403
    no_grant = urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode({k: v for k, v in query.items() if k != "grant"}), "")
    )
    assert client.get(no_grant, headers=headers).status_code == 422
    with client.db.transaction() as con:
        con.execute("UPDATE releases SET revoked=1 WHERE id=?", (release_id,))
    assert client.get(result["url"], headers=headers).status_code == 404


def test_release_upload_validates_version_and_never_overwrites_existing_file(client):
    login(client)
    from app import web_admin

    def upload(version, content, minimum=""):
        return client.post(
            "/admin/updates/upload",
            data={
                "version": version,
                "channel": "stable",
                "notes": "验证发布",
                "percent": "100",
                "min_app_version": minimum,
            },
            files={"file": ("PrimaPilot-Setup.exe", content, "application/octet-stream")},
            follow_redirects=True,
        )

    versions = iter(["4.5.0", "4.5.0-rc.1"])
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(web_admin, "installer_product_version", lambda path: next(versions))
    try:
        rejected = upload("4.5.0/../../escape", b"bad")
        assert "发布失败" in rejected.text
        assert upload("4.5.0", b"bad-minimum", minimum="not-a-version").text.count("发布失败") == 1
        assert upload("4.5.0", b"first package").status_code == 200
    finally:
        monkeypatch.undo()
    from app.main import settings

    with client.db.read() as con:
        first = con.execute("SELECT id,sha256,storage_path FROM releases WHERE version='4.5.0'").fetchone()
    path = settings.data_dir / first["storage_path"]
    assert path.read_bytes() == b"first package"
    duplicate = upload("4.5.0", b"second package")
    assert "已经存在" in duplicate.text
    with client.db.read() as con:
        again = con.execute("SELECT id,sha256,storage_path FROM releases WHERE version='4.5.0'").fetchone()
    assert again["id"] == first["id"]
    assert again["sha256"] == first["sha256"]
    assert again["storage_path"] == first["storage_path"]
    assert path.read_bytes() == b"first package"
    assert upload("4.5.0-rc.1", b"release candidate").status_code == 200


@pytest.mark.parametrize("filename", ["payload.zip", "payload.msi", "payload.bat"])
def test_release_upload_accepts_only_exe(client, filename):
    login(client)
    response = client.post(
        "/admin/updates/upload",
        data={"version": "4.6.0", "channel": "stable", "notes": "验证格式", "percent": "100"},
        files={"file": (filename, b"not an installer", "application/octet-stream")},
        follow_redirects=True,
    )
    assert "发布失败" in response.text
    with client.db.read() as con:
        assert con.execute("SELECT COUNT(*) FROM releases").fetchone()[0] == 0


def test_release_upload_rejects_a_mislabeled_installer(client, monkeypatch):
    login(client)
    from app import web_admin

    monkeypatch.setattr(web_admin, "installer_product_version", lambda path: "4.4.6")
    response = client.post(
        "/admin/updates/upload",
        data={"version": "4.6.0", "channel": "stable", "notes": "错标版本", "percent": "100"},
        files={"file": ("PrimaPilot-Setup-4.4.6.exe", b"installer", "application/octet-stream")},
        follow_redirects=True,
    )
    assert "版本号与安装包不符" in response.text
    with client.db.read() as con:
        assert con.execute("SELECT COUNT(*) FROM releases").fetchone()[0] == 0


def test_update_check_skips_an_existing_mislabeled_release(client, monkeypatch):
    make_user(client)
    login(client, "planner@test.local", "planner-password-2026")
    token = authorize_device(client)
    headers = {"Authorization": "Bearer " + token["access_token"]}
    with client.db.transaction() as con:
        con.execute(
            """INSERT INTO releases(version,channel,file_name,sha256,size,storage_path,published_at,created_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            ("4.6.0", "stable", "PrimaPilot-Setup-4.4.6.exe", "0" * 64, 1,
             "files/releases/PrimaPilot-Setup-4.4.6.exe", iso(), iso()),
        )
    monkeypatch.setattr("app.api.installer_product_version", lambda path: "4.4.6")
    result = client.post(
        "/api/v1/updates/check",
        json={"app_version": "4.4.8", "channel": "stable", "device_id": "test-device-0001"},
        headers=headers,
    ).json()
    assert result["newer"] is False


def test_real_installer_product_version_parser():
    installer = Path(__file__).parents[2] / "packaging" / "dist" / "PrimaPilot-Setup-4.4.8.exe"
    if not installer.is_file():
        pytest.skip("built installer is not present")
    from app.services import installer_product_version

    assert installer_product_version(installer) == "4.4.8"


def test_release_upload_removes_the_file_when_database_commit_fails(client, monkeypatch):
    login(client)
    from contextlib import contextmanager

    from app import web_admin
    from app.main import settings

    monkeypatch.setattr(web_admin, "installer_product_version", lambda path: "4.7.0")

    original_transaction = client.db.transaction

    def transaction(*, immediate=False):
        if immediate:
            @contextmanager
            def fail_after_body():
                with original_transaction(immediate=True) as con:
                    yield con
                    raise OSError("simulated commit failure")

            return fail_after_body()
        return original_transaction(immediate=immediate)

    monkeypatch.setattr(client.db, "transaction", transaction)
    response = client.post(
        "/admin/updates/upload",
        data={"version": "4.7.0", "channel": "stable", "notes": "提交失败", "percent": "100"},
        files={"file": ("PrimaPilot-Setup.exe", b"installer", "application/octet-stream")},
        follow_redirects=True,
    )
    assert "发布失败" in response.text
    files = list((settings.data_dir / "files" / "releases" / "stable" / "4.7.0").glob("*"))
    assert files == []
