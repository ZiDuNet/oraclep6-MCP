"""手动续期 / 套餐变更后台界面的真实浏览器验收。

针对本地审核服务运行（会创建/修改审核库里的用户、套餐与订阅）::

    $env:P6C_REVIEW_BASE='http://127.0.0.1:8080'
    $env:P6C_REVIEW_DATA='C:\\temp\\p6c-review-data'
    ..\\.venv\\Scripts\\python tests\\renewal_ui_review.py

脚本结束时打印 JSON 摘要，页面脚本错误、预览文案不符或移动端横向溢出都会失败。
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.environ.get("P6C_REVIEW_BASE", "http://127.0.0.1:8080")
DATA = Path(os.environ.get("P6C_REVIEW_DATA", Path(__file__).resolve().parents[1] / "data"))
ADMIN = os.environ.get("P6C_REVIEW_ADMIN", "admin@example.com")
PASSWORD = os.environ.get("P6C_REVIEW_PASSWORD", "ChangeMe-2026!")
EMAIL = os.environ.get("P6C_REVIEW_USER", "renewal-demo@test.local")
USER_PASSWORD = "Renewal-Demo-2026!"
OUT = DATA / "renewal-review"
OUT.mkdir(parents=True, exist_ok=True)


def ensure_basic_plan() -> int:
    con = sqlite3.connect(DATA / "commerce.db", timeout=15)
    try:
        con.execute("PRAGMA busy_timeout=15000")
        row = con.execute("SELECT id FROM plans WHERE code='basic'").fetchone()
        if row:
            return int(row[0])
        cursor = con.execute(
            "INSERT INTO plans(code,name,seats,features_json) VALUES(?,?,?,?)",
            (
                "basic",
                "基础版",
                1,
                json.dumps({"writes": False, "shop": False, "data_sources": ["database", "xer"]}),
            ),
        )
        con.commit()
        return int(cursor.lastrowid)
    finally:
        con.close()


def login(page) -> None:
    page.goto(BASE + "/login")
    page.get_by_label("用户名或邮箱").fill(ADMIN)
    page.get_by_label("密码").fill(PASSWORD)
    page.locator("form[action='/login'] button[type='submit']").click()
    page.wait_for_url("**/account")


def wait_preview(page, needle: str | None = None, timeout: int = 8000) -> None:
    expression = """(needle) => {
        const box = document.querySelector('dialog[open] [data-sub-preview]');
        if (!box || box.dataset.state !== 'ready') return false;
        return !needle || box.textContent.includes(needle);
    }"""
    page.wait_for_function(expression, arg=needle, timeout=timeout)


def open_manage(page, email: str):
    row = page.locator("tbody tr").filter(has_text=email).first
    row.get_by_role("button", name="订阅管理", exact=True).click()
    dialog = page.locator("dialog[open]").first
    dialog.wait_for()
    wait_preview(page)
    return dialog


def main() -> dict:
    basic_id = ensure_basic_plan()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("dialog", lambda dialog: dialog.accept())
        login(page)
        page.goto(BASE + "/admin/users")

        if not page.locator("tbody tr").filter(has_text=EMAIL).count():
            page.get_by_role("button", name="新建用户", exact=True).click()
            create = page.locator("#create-user")
            create.locator("input[name='email']").fill(EMAIL)
            create.locator("input[name='name']").fill("续期验收用户")
            create.locator("input[name='password']").fill(USER_PASSWORD)
            create.get_by_role("button", name="创建用户", exact=True).click()
            page.wait_for_load_state("networkidle")
        row = page.locator("tbody tr").filter(has_text=EMAIL).first
        assert "未开通" in row.inner_text(), row.inner_text()

        # 1) 新用户：立即开通 90 天，再改回 365 天
        dialog = open_manage(page, EMAIL)
        assert "尚未开通订阅" in dialog.inner_text()
        assert "立即开通" in dialog.locator("[data-sub-preview]").inner_text()
        dialog.locator("[data-days='90']").click()
        wait_preview(page, "90 天")
        assert dialog.locator("input[name='days']").input_value() == "90"
        dialog.locator("[data-days='365']").click()
        wait_preview(page, "365 天")
        dialog.locator("input[name='note']").fill("UI验收-首次开通")
        dialog.get_by_role("button", name="确认办理", exact=True).click()
        page.wait_for_load_state("networkidle")
        assert "立即开通" in page.locator(".alert").inner_text()
        row = page.locator("tbody tr").filter(has_text=EMAIL).first
        assert "专业版" in row.inner_text() and "生效中" in row.inner_text()

        # 2) 降级套餐：智能推荐自动选择“到期后生效”
        dialog = open_manage(page, EMAIL)
        dialog.locator("select[name='plan_id']").select_option(value=str(basic_id))
        wait_preview(page, "继续有效至")
        preview_text = dialog.locator("[data-sub-preview]").inner_text()
        assert "到期后生效 · 预约" in preview_text
        assert "− P6 写操作" in preview_text and "− 技能商店" in preview_text
        page.screenshot(path=str(OUT / "renewal-dialog-auto.png"))
        dialog.locator("input[name='mode'][value='immediate_carry']").check()
        wait_preview(page, "立即切换为「基础版」")
        assert "收回" in dialog.locator("[data-sub-preview]").inner_text()
        dialog.locator("input[name='mode'][value='immediate_reset']").check()
        wait_preview(page, "重新计时")
        assert "放弃" in dialog.locator("[data-sub-preview]").inner_text()
        dialog.locator("input[name='mode'][value='auto']").check()
        wait_preview(page, "继续有效至")
        dialog.locator("input[name='note']").fill("UI验收-预约降级")
        page.screenshot(path=str(OUT / "renewal-dialog-scheduled.png"))
        dialog.get_by_role("button", name="确认办理", exact=True).click()
        page.wait_for_load_state("networkidle")
        assert "继续有效" in page.locator(".alert").inner_text()
        row = page.locator("tbody tr").filter(has_text=EMAIL).first
        assert "预约 基础版" in row.inner_text(), row.inner_text()

        # 3) 订阅历史：两段时间线、办理记录、取消预约
        dialog = open_manage(page, EMAIL)
        assert dialog.locator(".timeline-item").count() == 2
        assert "待生效" in dialog.locator(".sub-timeline").inner_text()
        dialog.locator(".sub-history summary").click()
        history_text = dialog.locator(".sub-history").inner_text()
        assert "预约到期后切换" in history_text and "UI验收-预约降级" in history_text
        dialog.get_by_role("button", name="取消预约", exact=True).click()
        page.wait_for_load_state("networkidle")
        assert "已取消预约" in page.locator(".alert").inner_text()
        row = page.locator("tbody tr").filter(has_text=EMAIL).first
        assert "预约 基础版" not in row.inner_text(), row.inner_text()
        page.screenshot(path=str(OUT / "renewal-users-after-cancel.png"), full_page=True)

        # 4) 终止全部订阅
        dialog = open_manage(page, EMAIL)
        dialog.locator(".sub-history summary").click()
        dialog.get_by_role("button", name="终止全部订阅", exact=True).click()
        page.wait_for_load_state("networkidle")
        assert "已终止" in page.locator(".alert").inner_text()
        dialog = open_manage(page, EMAIL)
        assert "尚未开通订阅" in dialog.inner_text()
        page.keyboard.press("Escape")

        # 5) 移动端：弹窗打开与预览不产生横向溢出
        mobile_context = browser.new_context(viewport={"width": 390, "height": 844})
        mobile = mobile_context.new_page()
        mobile_errors: list[str] = []
        mobile.on("pageerror", lambda error: mobile_errors.append(str(error)))
        mobile.on("dialog", lambda dialog: dialog.accept())
        mobile.goto(BASE + "/login")
        mobile.get_by_label("用户名或邮箱").fill(ADMIN)
        mobile.get_by_label("密码").fill(PASSWORD)
        mobile.locator("form[action='/login'] button[type='submit']").click()
        mobile.wait_for_url("**/account")
        mobile.goto(BASE + "/admin/users")
        mobile.locator("tbody tr").filter(has_text=EMAIL).first.get_by_role(
            "button", name="订阅管理", exact=True
        ).click()
        wait_preview(mobile)
        overflow = mobile.evaluate("document.documentElement.scrollWidth > window.innerWidth")
        assert not overflow, "移动端弹窗横向溢出"
        mobile.screenshot(path=str(OUT / "renewal-dialog-mobile.png"))
        assert not errors and not mobile_errors, (errors, mobile_errors)
        browser.close()
    return {
        "page_errors": errors,
        "mobile_errors": mobile_errors,
        "mobile_horizontal_overflow": False,
        "dialogs": "passed",
        "screenshots": str(OUT),
    }


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False))
