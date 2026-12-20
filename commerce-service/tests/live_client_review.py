"""Live review of the actual client against the local service on port 8080.

Uses a temporary client configuration and in-memory credentials. It never touches
the user's P6 configuration or database. Run after browser_review.py creates the
review user. Device secrets and access tokens are deliberately not printed.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).parents[1]
BASE = "http://127.0.0.1:8080"
sys.path.insert(0, str(ROOT.parent / "P6-MCP-CN"))

with urllib.request.urlopen(BASE + "/api/v1/config", timeout=10) as response:
    service = json.load(response)

with tempfile.TemporaryDirectory(prefix="PrimaPilot-live-review-") as temporary:
    os.environ["P6MCP_CONFIG"] = str(Path(temporary) / "config.json")
    os.environ["P6MCP_CLOUD_URL"] = BASE
    os.environ["P6MCP_CLOUD_PUBLIC_KEY"] = service["entitlement_public_key"]
    os.environ["P6MCP_CLOUD_LOGIN_REQUIRED"] = "1"

    try:
        urllib.request.urlopen(urllib.request.Request(BASE + "/api/v1/updates/check", data=b"{}",
                                                      headers={"Content-Type": "application/json"}), timeout=10)
    except urllib.error.HTTPError as error:
        assert error.code == 401, error.code
    else:
        raise AssertionError("Anonymous update check was accepted")

    from p6mcp import commercial, config, shop, updates

    secrets = {}
    review_device = "review-device-" + uuid.uuid4().hex
    commercial.credentials.get = lambda name: review_device if name == commercial.DEVICE_KEY else secrets.get(name)
    commercial.credentials.set = lambda name, value: secrets.__setitem__(name, value)
    commercial.credentials.delete = lambda name: secrets.pop(name, None)
    config.save({})
    commercial._STATUS_CACHE.clear()

    pending = commercial.begin_login()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        page.goto(BASE + "/login")
        page.get_by_label("邮箱").fill("demo@p6.local")
        page.get_by_label("密码").fill("Demo-Review-2026!")
        page.locator("button[type='submit']").click()
        page.wait_for_url("**/account")
        # A previous interrupted acceptance may have occupied the single review seat.
        page.on("dialog", lambda dialog: dialog.accept())
        while True:
            active = page.locator(".device-row").filter(
                has=page.get_by_role("button", name="解绑设备", exact=True))
            if not active.count():
                break
            active.first.get_by_role("button", name="解绑设备", exact=True).click()
            page.wait_for_load_state("networkidle")
        page.goto(pending["verification_url"])
        page.get_by_role("button", name="确认授权", exact=True).click()
        page.wait_for_url("**/activate**")
        assert page.get_by_text("设备授权成功，请返回 PrimaPilot", exact=True).count()

        claims = commercial.complete_login(pending)
        assert claims["email"] == "demo@p6.local"
        assert claims["device_id"] == review_device
        assert commercial.status()["mode"] == "online"
        index = shop.fetch_index()
        assert not index["error"], index["error"]
        assert index["skills"], "The review user should see at least one assigned skill"
        downloaded = shop.fetch_skill(index["skills"][0])
        assert downloaded["name"] == index["skills"][0]["name"]

        package = b"PrimaPilot local review package - not an installer"
        database = ROOT / "data" / "commerce.db"
        with sqlite3.connect(database, timeout=10) as connection:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("DELETE FROM releases WHERE version='99.0.0-review'")
            relative = "files/releases/review-package.exe"
            target = ROOT / "data" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(package)
            connection.execute(
                """INSERT INTO releases(version,channel,file_name,sha256,size,storage_path,published_at,created_at)
                   VALUES('99.0.0-review','stable','review-package.exe',?,?,?,datetime('now'),datetime('now'))""",
                (hashlib.sha256(package).hexdigest(), len(package), relative),
            )
        try:
            info = updates.check("4.4.1")
            assert info["newer"] and info["cloud"] and not info["error"], info
            downloaded_update = updates.download(info, temporary)
            assert Path(downloaded_update).read_bytes() == package
        finally:
            with sqlite3.connect(database, timeout=10) as connection:
                connection.execute("DELETE FROM releases WHERE version='99.0.0-review'")
            target.unlink(missing_ok=True)

        page.goto(BASE + "/account")
        row = page.locator(".device-row").filter(has=page.get_by_role("button", name="解绑设备", exact=True))
        row.get_by_role("button", name="解绑设备", exact=True).click()
        page.wait_for_url("**/account")
        page.screenshot(path=str(ROOT / "data" / "device-revoked.png"), full_page=True)
        browser.close()

    try:
        commercial.request("/api/v1/auth/refresh", {"refresh_token": secrets[commercial.REFRESH_KEY]})
    except PermissionError as error:
        assert "失效" in str(error) or "拒绝" in str(error), error
    else:
        raise AssertionError("Revoked device could still refresh its session")

    print(json.dumps({
        "device_login": "passed",
        "entitlement_email": claims["email"],
        "assigned_groups": claims.get("groups", []),
        "visible_skills": len(index["skills"]),
        "skill_download": "passed",
        "authenticated_signed_update": "passed",
        "revoked_device_refresh_rejected": True,
    }, ensure_ascii=False, indent=2))

