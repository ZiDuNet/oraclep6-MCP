from __future__ import annotations

import hashlib
import json
import sqlite3

from app.db import Database, iso
from tests.conftest import authorize_device, login, make_user


def insert_release(
    client,
    version="4.5.0",
    channel="stable",
    *,
    content=b"installer-bytes",
    public_download=0,
    revoked=0,
    file_name=None,
    published=True,
    storage_path=None,
):
    from app.main import settings

    file_name = file_name or f"PrimaPilot-Setup-{version}.exe"
    storage = storage_path or f"files/releases/{channel}/{version}/{file_name}"
    path = (settings.data_dir / storage).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    with client.db.transaction(immediate=True) as con:
        cur = con.execute(
            """INSERT INTO releases(version,channel,notes,mandatory,file_name,sha256,size,storage_path,
                                    min_app_version,revoked,percent,public_download,published_at,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                version,
                channel,
                "测试版本说明",
                0,
                file_name,
                hashlib.sha256(content).hexdigest(),
                len(content),
                storage,
                None,
                revoked,
                100,
                public_download,
                iso() if published else None,
                iso(),
            ),
        )
        return cur.lastrowid


def test_public_download_page_and_endpoint_follow_release_flag(client):
    open_id = insert_release(client, "4.5.0", public_download=1, content=b"public package")
    closed_id = insert_release(client, "4.5.1", public_download=0, content=b"internal package")
    unpublished_id = insert_release(client, "4.5.2", public_download=1, published=False)

    home = client.get("/")
    assert home.status_code == 200
    assert 'href="/download"' in home.text

    page = client.get("/download")
    assert page.status_code == 200
    assert "PrimaPilot-Setup-4.5.0.exe" in page.text
    assert "PrimaPilot 4.5.0" in page.text
    assert "PrimaPilot-Setup-4.5.1.exe" not in page.text
    assert "PrimaPilot-Setup-4.5.2.exe" not in page.text
    assert f'href="/download/{open_id}"' in page.text

    download = client.get(f"/download/{open_id}")
    assert download.status_code == 200
    assert download.content == b"public package"
    assert download.headers["content-type"] == "application/octet-stream"
    assert "PrimaPilot-Setup-4.5.0.exe" in download.headers["content-disposition"]
    assert client.get(f"/download/{closed_id}").status_code == 404
    assert client.get(f"/download/{unpublished_id}").status_code == 404
    assert client.get("/download/999999").status_code == 404

    with client.db.transaction(immediate=True) as con:
        con.execute("UPDATE releases SET revoked=1 WHERE id=?", (open_id,))
    assert "PrimaPilot-Setup-4.5.0.exe" not in client.get("/download").text
    assert client.get(f"/download/{open_id}").status_code == 404


def test_admin_can_download_release_and_control_public_download(client):
    login(client)
    content = b"admin release package"
    release_id = insert_release(client, "4.5.2", content=content, public_download=0)

    page = client.get("/admin/updates")
    assert f'href="/admin/releases/{release_id}/download"' in page.text
    assert f'data-open="edit-release-{release_id}"' in page.text
    assert f'action="/admin/releases/{release_id}/public-download"' in page.text

    downloaded = client.get(f"/admin/releases/{release_id}/download")
    assert downloaded.status_code == 200
    assert downloaded.content == content
    assert "PrimaPilot-Setup-4.5.2.exe" in downloaded.headers["content-disposition"]
    assert client.get("/download").text.count("PrimaPilot-Setup-4.5.2.exe") == 0
    assert client.get(f"/download/{release_id}").status_code == 404

    opened = client.post(
        f"/admin/releases/{release_id}/public-download",
        data={"public_download": "1"},
        follow_redirects=False,
    )
    assert opened.status_code == 303
    with client.db.read() as con:
        assert con.execute("SELECT public_download FROM releases WHERE id=?", (release_id,)).fetchone()[0] == 1
        audit = con.execute(
            "SELECT * FROM audit WHERE action='release.download_policy' ORDER BY id DESC"
        ).fetchone()
    assert audit["actor"] == "admin@test.local" and audit["subject"] == str(release_id)
    assert json.loads(audit["detail_json"])["public_download"] == 1
    assert "PrimaPilot-Setup-4.5.2.exe" in client.get("/download").text
    assert client.get(f"/download/{release_id}").content == content

    # 在编辑弹窗保存其他字段时，公开下载开关随表单一起保存
    edited = client.post(
        f"/admin/releases/{release_id}/update",
        data={
            "channel": "stable",
            "notes": "更新后的说明",
            "percent": "100",
            "mandatory": ["0", "1"],
            "revoked": "0",
            "public_download": ["0", "1"],
        },
        follow_redirects=False,
    )
    assert edited.status_code == 303
    with client.db.read() as con:
        row = con.execute("SELECT notes,mandatory,public_download FROM releases WHERE id=?", (release_id,)).fetchone()
    assert tuple(row) == ("更新后的说明", 1, 1)

    hidden = client.post(
        f"/admin/releases/{release_id}/public-download",
        data={"public_download": "0"},
        follow_redirects=False,
    )
    assert hidden.status_code == 303
    assert client.get(f"/download/{release_id}").status_code == 404
    assert "PrimaPilot-Setup-4.5.2.exe" not in client.get("/download").text

    invalid = client.post(
        f"/admin/releases/{release_id}/public-download",
        data={"public_download": "2"},
        follow_redirects=False,
    )
    assert invalid.status_code == 303
    with client.db.read() as con:
        assert con.execute("SELECT public_download FROM releases WHERE id=?", (release_id,)).fetchone()[0] == 0


def test_revoked_release_cannot_be_opened_for_public_download(client):
    login(client)
    release_id = insert_release(client, "4.5.3", public_download=0, revoked=1)
    response = client.post(
        f"/admin/releases/{release_id}/public-download",
        data={"public_download": "1"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    edited = client.post(
        f"/admin/releases/{release_id}/update",
        data={
            "channel": "stable",
            "notes": "保持撤回",
            "percent": "100",
            "mandatory": "0",
            "revoked": "1",
            "public_download": "1",
        },
        follow_redirects=False,
    )
    assert edited.status_code == 303
    with client.db.read() as con:
        row = con.execute("SELECT revoked,public_download FROM releases WHERE id=?", (release_id,)).fetchone()
    assert tuple(row) == (1, 0)
    assert client.get(f"/download/{release_id}").status_code == 404


def test_release_upload_can_open_public_download_immediately(client):
    login(client)
    response = client.post(
        "/admin/updates/upload",
        data={
            "version": "4.5.0",
            "channel": "stable",
            "notes": "公开下载版本",
            "percent": "100",
            "public_download": "1",
        },
        files={"file": ("PrimaPilot-Setup-4.5.0.exe", b"uploaded installer", "application/octet-stream")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    with client.db.read() as con:
        row = con.execute("SELECT id,public_download,sha256 FROM releases WHERE version='4.5.0'").fetchone()
        audit = con.execute("SELECT detail_json FROM audit WHERE action='release.publish'").fetchone()
    assert row["public_download"] == 1
    assert json.loads(audit["detail_json"])["public_download"] == 1
    page = client.get("/download").text
    assert "PrimaPilot-Setup-4.5.0.exe" in page and "PrimaPilot 4.5.0" in page
    download = client.get(f"/download/{row['id']}")
    assert download.status_code == 200
    assert download.content == b"uploaded installer"


def test_release_download_endpoints_reject_tampered_or_missing_files(client):
    login(client)
    release_id = insert_release(client, "4.5.4", public_download=1, content=b"original bytes")
    from app.main import settings

    with client.db.read() as con:
        storage = con.execute("SELECT storage_path FROM releases WHERE id=?", (release_id,)).fetchone()[0]
    (settings.data_dir / storage).write_bytes(b"tampered bytes")
    assert client.get(f"/admin/releases/{release_id}/download").status_code == 500
    assert client.get(f"/download/{release_id}").status_code == 500

    escape_id = insert_release(
        client, "4.5.5", public_download=1, content=b"outside", storage_path="../outside.exe"
    )
    (settings.data_dir.parent / "outside.exe").write_bytes(b"outside")
    assert client.get(f"/admin/releases/{escape_id}/download").status_code == 404
    assert client.get(f"/download/{escape_id}").status_code == 404
    (settings.data_dir.parent / "outside.exe").unlink(missing_ok=True)
    assert client.get("/admin/releases/999999/download").status_code == 404


def test_release_download_routes_require_admin(client):
    release_id = insert_release(client, "4.5.6", public_download=0)
    anonymous = client.get(f"/admin/releases/{release_id}/download", follow_redirects=False)
    assert anonymous.status_code == 303 and anonymous.headers["location"] == "/login"
    uid = make_user(client)
    authorize_device(client, uid)
    assert client.get(f"/admin/releases/{release_id}/download", follow_redirects=False).status_code == 403
    assert client.post(
        f"/admin/releases/{release_id}/public-download", data={"public_download": "1"}, follow_redirects=False
    ).status_code == 403
    with client.db.read() as con:
        assert con.execute("SELECT public_download FROM releases WHERE id=?", (release_id,)).fetchone()[0] == 0


def test_admin_unbinds_device_and_releases_seat(client):
    uid = make_user(client)
    token = authorize_device(client, uid)
    login(client)
    with client.db.read() as con:
        device = con.execute("SELECT * FROM devices WHERE user_id=?", (uid,)).fetchone()
    page = client.get("/admin/users")
    assert "测试工作站" in page.text
    assert f'data-open="devices-{uid}"' in page.text
    assert "1 / 1" in page.text
    headers = {"Authorization": "Bearer " + token["access_token"]}
    assert client.get("/api/v1/auth/entitlement", headers=headers).status_code == 200

    response = client.post(f"/admin/users/{uid}/devices/{device['id']}/revoke", follow_redirects=False)
    assert response.status_code == 303
    with client.db.read() as con:
        assert con.execute("SELECT revoked_at FROM devices WHERE id=?", (device["id"],)).fetchone()[0]
        assert con.execute(
            "SELECT COUNT(*) FROM sessions WHERE device_id=? AND revoked_at IS NULL", (device["id"],)
        ).fetchone()[0] == 0
        audit = con.execute("SELECT * FROM audit WHERE action='device.revoke' ORDER BY id DESC").fetchone()
    assert audit["actor"] == "admin@test.local"
    detail = json.loads(audit["detail_json"])
    assert detail["by"] == "admin" and detail["user_id"] == uid and detail["device_uid"] == "test-device-0001"
    assert client.get("/api/v1/auth/entitlement", headers=headers).status_code == 401
    assert client.post(f"/admin/users/{uid}/devices/{device['id']}/revoke").status_code == 404

    # 席位已释放，第二台设备可以完成授权
    second = authorize_device(client, uid, device_id="second-device-0002")
    assert second["access_token"]
    with client.db.read() as con:
        active = con.execute(
            "SELECT COUNT(*) FROM devices WHERE user_id=? AND revoked_at IS NULL", (uid,)
        ).fetchone()[0]
    assert active == 1


def test_admin_cannot_unbind_device_through_another_users_path(client):
    uid = make_user(client)
    other = make_user(client, "other@test.local")
    authorize_device(client, uid)
    login(client)
    with client.db.read() as con:
        device_id = con.execute("SELECT id FROM devices WHERE user_id=?", (uid,)).fetchone()[0]
    response = client.post(f"/admin/users/{other}/devices/{device_id}/revoke", follow_redirects=False)
    assert response.status_code == 404
    with client.db.read() as con:
        assert con.execute("SELECT revoked_at FROM devices WHERE id=?", (device_id,)).fetchone()[0] is None
        assert con.execute("SELECT COUNT(*) FROM audit WHERE action='device.revoke'").fetchone()[0] == 0


def test_device_admin_routes_require_admin(client):
    uid = make_user(client)
    authorize_device(client, uid)
    with client.db.read() as con:
        device_id = con.execute("SELECT id FROM devices WHERE user_id=?", (uid,)).fetchone()[0]
    # 当前浏览器会话是普通用户
    denied = client.post(f"/admin/users/{uid}/devices/{device_id}/revoke", follow_redirects=False)
    assert denied.status_code == 403
    client.post("/logout")
    anonymous = client.post(f"/admin/users/{uid}/devices/{device_id}/revoke", follow_redirects=False)
    assert anonymous.status_code == 303 and anonymous.headers["location"] == "/login"
    with client.db.read() as con:
        assert con.execute("SELECT revoked_at FROM devices WHERE id=?", (device_id,)).fetchone()[0] is None


def test_account_shows_seat_usage_and_self_unbind(client):
    uid = make_user(client)
    token = authorize_device(client, uid)
    with client.db.read() as con:
        device_id = con.execute("SELECT id FROM devices WHERE user_id=?", (uid,)).fetchone()[0]
    page = client.get("/account")
    assert page.status_code == 200
    assert "设备席位" in page.text and "1 / 1" in page.text
    assert "测试工作站" in page.text and "使用中" in page.text
    assert 'action="/account/devices/' in page.text and "解绑设备" in page.text
    assert "席位已用满" in page.text

    revoked = client.post(f"/account/devices/{device_id}/revoke", follow_redirects=False)
    assert revoked.status_code == 303
    page = client.get("/account")
    assert "0 / 1" in page.text and "已解绑" in page.text
    assert 'action="/account/devices/' not in page.text
    with client.db.read() as con:
        audit = con.execute("SELECT * FROM audit WHERE action='device.revoke' ORDER BY id DESC").fetchone()
    detail = json.loads(audit["detail_json"])
    assert detail["by"] == "self" and detail["user_id"] == uid
    assert client.get(
        "/api/v1/auth/entitlement", headers={"Authorization": "Bearer " + token["access_token"]}
    ).status_code == 401


def test_release_table_migration_adds_public_download_idempotently(tmp_path):
    path = tmp_path / "legacy.db"
    con = sqlite3.connect(path)
    con.execute(
        """CREATE TABLE releases (
            id INTEGER PRIMARY KEY, version TEXT NOT NULL, channel TEXT NOT NULL DEFAULT 'stable',
            notes TEXT NOT NULL DEFAULT '', mandatory INTEGER NOT NULL DEFAULT 0,
            file_name TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL,
            storage_path TEXT NOT NULL, min_app_version TEXT, revoked INTEGER NOT NULL DEFAULT 0,
            percent INTEGER NOT NULL DEFAULT 100, published_at TEXT, created_at TEXT NOT NULL,
            UNIQUE(version, channel)
        )"""
    )
    con.execute(
        """INSERT INTO releases(version,channel,file_name,sha256,size,storage_path,published_at,created_at)
           VALUES('4.4.0','stable','old.exe','0',1,'old.exe',?,?)""",
        (iso(), iso()),
    )
    con.commit()
    con.close()

    db = Database(path)
    db.init()
    db.init()
    with db.read() as con:
        columns = {row["name"] for row in con.execute("PRAGMA table_info(releases)")}
        assert "public_download" in columns
        assert con.execute("SELECT public_download FROM releases WHERE version='4.4.0'").fetchone()[0] == 0
