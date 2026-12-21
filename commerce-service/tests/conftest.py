from __future__ import annotations

import tempfile

import pytest
from fastapi.testclient import TestClient

TEST_PASSWORD = "test-admin-password-2026"


@pytest.fixture()
def client(monkeypatch):
    import importlib

    main = importlib.import_module("app.main")
    settings_module = importlib.import_module("app.settings")

    with tempfile.TemporaryDirectory() as folder:
        saved = {name: getattr(main, name) for name in ("settings", "db", "signer")}
        monkeypatch.setenv("P6C_DATA", folder)
        monkeypatch.setenv("P6C_PUBLIC_URL", "http://testserver")
        monkeypatch.setenv("P6C_BOOTSTRAP_EMAIL", "admin@test.local")
        monkeypatch.setenv("P6C_BOOTSTRAP_PASSWORD", TEST_PASSWORD)
        monkeypatch.setenv("EPAY_GATEWAY", "https://pay.example.test")
        monkeypatch.setenv("EPAY_PID", "1001")
        monkeypatch.setenv("EPAY_KEY", "test-merchant-key")
        importlib.reload(settings_module)
        main = importlib.reload(main)
        app, db, init = main.app, main.db, main.init
        importlib.reload(importlib.import_module("app.api"))
        importlib.reload(importlib.import_module("app.web_admin"))
        # Most service tests use small fake packages to exercise signing, grants and storage.
        # The real PE parser is covered against the actual installer below; individual tests can
        # override this to simulate a mislabeled or corrupt package.
        monkeypatch.setattr(importlib.import_module("app.api"), "installer_product_version", lambda path: "4.5.0")
        monkeypatch.setattr(importlib.import_module("app.web_admin"), "installer_product_version", lambda path: "4.5.0")

        init()
        with TestClient(app) as test_client:
            test_client.db = db
            test_client.admin_email = "admin@test.local"
            test_client.admin_password = TEST_PASSWORD
            yield test_client
        for name, value in saved.items():
            setattr(main, name, value)
        importlib.reload(importlib.import_module("app.api"))
        importlib.reload(importlib.import_module("app.web_admin"))


def login(client, email=None, password=TEST_PASSWORD):
    response = client.post(
        "/login", data={"email": email or client.admin_email, "password": password}, follow_redirects=False
    )
    assert response.status_code == 303
    return response


def make_user(client, email="planner@test.local", groups=(), subscribe=True):
    from datetime import timedelta

    from app.db import iso, now
    from app.services import create_user

    with client.db.transaction(immediate=True) as con:
        uid = create_user(con, email, "planner-password-2026", "计划工程师")
        plan_id = con.execute("SELECT id FROM plans WHERE code='professional'").fetchone()[0]
        if subscribe:
            con.execute(
                """INSERT INTO subscriptions(user_id,plan_id,starts_at,expires_at,created_at)
                           VALUES(?,?,?,?,?)""",
                (uid, plan_id, iso(), iso(now() + timedelta(days=365)), iso()),
            )
        for name in groups:
            group = con.execute("SELECT id FROM groups WHERE name=?", (name,)).fetchone()
            if not group:
                group_id = con.execute("INSERT INTO groups(name,created_at) VALUES(?,?)", (name, iso())).lastrowid
            else:
                group_id = group[0]
            con.execute("INSERT INTO user_groups(user_id,group_id) VALUES(?,?)", (uid, group_id))
    return uid


def authorize_device(client, uid=None, device_id="test-device-0001"):
    if uid:
        login(client, "planner@test.local", "planner-password-2026")
    started = client.post("/api/v1/auth/device", json={"device_id": device_id, "device_name": "测试工作站"}).json()
    approved = client.post("/activate", data={"user_code": started["user_code"]}, follow_redirects=False)
    assert approved.status_code == 303
    response = client.post("/api/v1/auth/token", json={"device_code": started["device_code"], "device_id": device_id})
    assert response.status_code == 200, response.text
    return response.json()


def sample_skill(name="private-workflow"):
    return {
        "schema": 1,
        "kind": "p6mcp-skill",
        "name": name,
        "title": "定向计划检查",
        "description": "供指定用户组使用的计划质量检查工作流",
        "args": [],
        "template": "调用 p6_project_summary，检查项目 {project} 并输出摘要。",
        "files": [],
        "tools": ["p6_project_summary"],
        "writes": False,
        "min_app_version": "4.4.1",
        "version": 1,
    }
