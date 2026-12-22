"""Browser acceptance for public installer downloads and device seat management.

Starts the service on a temporary data directory and free port, seeds one member with two
device records and two releases, then walks the admin/member/public pages in Chromium.
It never reads or writes the real data directory. Screenshots are written to the OS temp dir.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(tempfile.gettempdir()) / "primapilot-download-review"
OUT.mkdir(parents=True, exist_ok=True)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def seed(data_dir: Path) -> None:
    sys.path.insert(0, str(ROOT))
    from app.db import iso, now
    from app.main import db, init
    from app.services import create_user

    init()
    with db.transaction(immediate=True) as con:
        plan_id = con.execute("SELECT id FROM plans WHERE code='professional'").fetchone()[0]
        member_id = create_user(con, "planner@test.local", "Planner-Review-2026!", "计划工程师", "user")
        con.execute(
            "INSERT INTO subscriptions(user_id,plan_id,starts_at,expires_at,created_at) VALUES(?,?,?,?,?)",
            (member_id, plan_id, iso(), iso(now() + timedelta(days=365)), iso()),
        )
        con.execute("INSERT INTO devices(user_id,device_uid,name,last_seen_at) VALUES(?,?,?,?)",
                    (member_id, "review-device-a1b2c3d4", "DESKTOP-P6-工作站", iso()))
        con.execute(
            "INSERT INTO devices(user_id,device_uid,name,last_seen_at,revoked_at) VALUES(?,?,?,?,?)",
            (member_id, "review-laptop-0f1e2d3c", "笔记本-P6-移动站", iso(), iso()),
        )
        for version, channel, public, notes in (
            (
                "4.4.8",
                "stable",
                1,
                "正式版：新增技能商店离线缓存与 MCP 客户端一键安装。\n修复：大型 WBS 下的进度计算耗时问题。",
            ),
            ("4.4.9", "beta", 0, "测试版：仅限站内更新灰度验证。"),
        ):
            file_name = f"PrimaPilot-Setup-{version}.exe"
            storage = f"files/releases/{channel}/{version}/{file_name}"
            path = data_dir / storage
            path.parent.mkdir(parents=True, exist_ok=True)
            content = b"MZ-fake-installer-" + version.encode()
            path.write_bytes(content)
            con.execute(
                """INSERT INTO releases(version,channel,notes,mandatory,file_name,sha256,size,storage_path,
                                        min_app_version,revoked,percent,public_download,published_at,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (version, channel, notes, 0, file_name, hashlib.sha256(content).hexdigest(), len(content),
                 storage, None, 0, 100, public, iso(), iso()),
            )


def wait_health(base_url: str) -> None:
    for _ in range(120):
        try:
            with urllib.request.urlopen(base_url + "/api/health", timeout=1) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(0.25)
    raise RuntimeError("service did not start")


def sign_in(page, base_url: str, email: str, password: str) -> None:
    page.goto(base_url + "/login")
    page.get_by_label("用户名或邮箱").fill(email)
    page.get_by_label("密码").fill(password)
    page.locator("button[type='submit']").click()
    page.wait_for_url("**/account")


def main() -> None:
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    data_dir = Path(tempfile.mkdtemp(prefix="primapilot-download-review-"))
    os.environ.update({
        "P6C_DATA": str(data_dir),
        "P6C_PUBLIC_URL": base_url,
        "P6C_BOOTSTRAP_EMAIL": "admin@test.local",
        "P6C_BOOTSTRAP_PASSWORD": "Admin-Review-2026!",
        "P6C_ENV": "development",
        "P6C_HOST": "127.0.0.1",
        "P6C_PORT": str(port),
        "PYTHONUTF8": "1",
    })
    seed(data_dir)
    log = (OUT / "server.log").open("w", encoding="utf-8")
    server = subprocess.Popen(
        [sys.executable, "-m", "app.main"], cwd=str(ROOT),
        stdout=log, stderr=subprocess.STDOUT, text=True,
    )
    errors: list[str] = []
    try:
        wait_health(base_url)
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)

            admin_ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
            admin = admin_ctx.new_page()
            admin.on("pageerror", lambda exc: errors.append(f"admin: {exc}"))
            admin.on("dialog", lambda dialog: dialog.accept())
            sign_in(admin, base_url, "admin@test.local", "Admin-Review-2026!")

            # 1. 版本与更新：后台下载按钮 + 公开下载开关 + 编辑弹窗开关
            admin.goto(base_url + "/admin/updates")
            admin.screenshot(path=str(OUT / "admin-updates.png"), full_page=True)
            assert admin.locator("tbody tr").count() == 2
            assert admin.locator("tbody a.btn", has_text="下载").count() == 2
            assert admin.get_by_role("button", name="开放下载").count() == 1
            assert admin.get_by_role("button", name="取消公开").count() == 1
            row_489 = admin.locator("tbody tr", has_text="4.4.9")
            with admin.expect_download() as download_info:
                row_489.locator("a.btn", has_text="下载").click()
            download = download_info.value
            assert download.suggested_filename == "PrimaPilot-Setup-4.4.9.exe"
            saved = download.path()
            assert saved and Path(saved).read_bytes() == b"MZ-fake-installer-4.4.9"
            admin.locator("tbody tr", has_text="4.4.8").get_by_role("button", name="编辑").click()
            editor = admin.locator("dialog[open]")
            assert editor.locator("input[type=checkbox][name=public_download]").is_checked()
            admin.screenshot(path=str(OUT / "admin-update-editor.png"))
            editor.locator("textarea[name=notes]").fill("正式版：编辑后的发行说明。")
            with admin.expect_navigation():
                editor.get_by_role("button", name="保存版本设置").click()
            assert "版本设置已保存" in admin.locator(".alert").inner_text()
            assert admin.locator("tbody tr", has_text="4.4.8").get_by_role("button", name="取消公开").count() == 1
            row_489 = admin.locator("tbody tr", has_text="4.4.9")
            with admin.expect_navigation():
                row_489.get_by_role("button", name="开放下载").click()
            assert "已开放官网公开下载" in admin.locator(".alert").inner_text()
            assert admin.get_by_role("button", name="开放下载").count() == 0
            assert admin.get_by_role("button", name="取消公开").count() == 2
            admin.screenshot(path=str(OUT / "admin-updates-public.png"), full_page=True)

            # 2. 用户与分组：设备席位列 + 设备管理弹窗 + 管理员解绑
            admin.goto(base_url + "/admin/users")
            member_row = admin.locator("tbody tr", has_text="planner@test.local")
            assert "1 / 1" in member_row.inner_text()
            assert "DESKTOP-P6-工作站" in member_row.inner_text()
            admin.screenshot(path=str(OUT / "admin-users.png"), full_page=True)
            member_row.get_by_role("button", name="设备管理").click()
            dialog = admin.locator("dialog[open]")
            text = dialog.inner_text()
            assert "DESKTOP-P6-工作站" in text and "笔记本-P6-移动站" in text
            assert "使用中" in text and "已解绑" in text and "1 / 1" in text
            admin.screenshot(path=str(OUT / "admin-users-device-dialog.png"))
            with admin.expect_navigation():
                dialog.get_by_role("button", name="解绑设备").click()
            assert "已解绑设备" in admin.locator(".alert").inner_text()
            member_row = admin.locator("tbody tr", has_text="planner@test.local")
            assert "0 / 1" in member_row.inner_text()
            admin.screenshot(path=str(OUT / "admin-users-after-unbind.png"), full_page=True)

            # 3. 用户个人中心：席位使用情况与已解绑状态
            member_ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
            member = member_ctx.new_page()
            member.on("pageerror", lambda exc: errors.append(f"member: {exc}"))
            sign_in(member, base_url, "planner@test.local", "Planner-Review-2026!")
            body = member.locator("body").inner_text()
            assert "设备席位" in body and "0 / 1" in body and "已解绑" in body
            assert "DESKTOP-P6-工作站" in body and "笔记本-P6-移动站" in body
            member.screenshot(path=str(OUT / "member-account.png"), full_page=True)

            # 4. 官网公开下载页（未登录访客）
            public_ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
            public = public_ctx.new_page()
            public.on("pageerror", lambda exc: errors.append(f"public: {exc}"))
            public.goto(base_url + "/download")
            text = public.locator("body").inner_text()
            assert "PrimaPilot 4.4.8" in text and "PrimaPilot 4.4.9" in text
            assert "最新正式版" in text
            assert text.index("PrimaPilot 4.4.8") < text.index("PrimaPilot 4.4.9")
            public.screenshot(path=str(OUT / "download-desktop.png"), full_page=True)
            with public.expect_download() as public_download:
                public.get_by_role("link", name="下载安装包").first.click()
            assert public_download.value.suggested_filename == "PrimaPilot-Setup-4.4.8.exe"

            # 首页菜单下载按钮
            home_ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
            home = home_ctx.new_page()
            home.on("pageerror", lambda exc: errors.append(f"home: {exc}"))
            home.goto(base_url + "/")
            assert home.locator("#home-nav a[href='/download']").count() == 1
            home.screenshot(path=str(OUT / "home-desktop.png"))
            mobile_ctx = browser.new_context(viewport={"width": 390, "height": 844})
            mobile = mobile_ctx.new_page()
            mobile.on("pageerror", lambda exc: errors.append(f"mobile-home: {exc}"))
            mobile.goto(base_url + "/")
            mobile.locator(".menu-btn").click()
            assert mobile.locator("#home-nav a[href='/download']").is_visible()
            assert mobile.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            mobile.screenshot(path=str(OUT / "home-mobile-nav.png"))
            mobile.goto(base_url + "/download")
            assert mobile.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            mobile.screenshot(path=str(OUT / "download-mobile.png"), full_page=True)

            # 5. 移动端后台与个人中心无横向溢出
            admin_mobile = admin_ctx.new_page()
            admin_mobile.set_viewport_size({"width": 390, "height": 844})
            for path, name in (
                ("/admin/updates", "admin-updates-mobile.png"),
                ("/admin/users", "admin-users-mobile.png"),
            ):
                admin_mobile.goto(base_url + path)
                assert admin_mobile.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), path
                admin_mobile.screenshot(path=str(OUT / name), full_page=True)
            member_mobile = member_ctx.new_page()
            member_mobile.set_viewport_size({"width": 390, "height": 844})
            member_mobile.goto(base_url + "/account")
            assert member_mobile.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            member_mobile.screenshot(path=str(OUT / "member-account-mobile.png"), full_page=True)

            browser.close()
        assert not errors, errors
        print("REVIEW_OK", OUT)
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except subprocess.TimeoutExpired:
            server.kill()
        log.close()
        shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
