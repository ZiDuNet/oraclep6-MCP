"""Manual browser acceptance against the local review service, not the test database."""

from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8080"
OUT = Path(__file__).parents[1] / "data"


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(BASE + "/login")
    page.get_by_label("邮箱").fill("admin@example.com")
    page.get_by_label("密码").fill("ChangeMe-2026!")
    page.locator("button[type='submit']").click()
    page.wait_for_url("**/account")
    page.goto(BASE + "/admin/users")
    if not page.get_by_text("demo@p6.local", exact=True).count():
        page.get_by_role("button", name="新建用户", exact=True).click()
        dialog = page.locator("#create-user")
        dialog.get_by_label("邮箱").fill("demo@p6.local")
        dialog.get_by_label("姓名").fill("计划工程师（审核）")
        dialog.get_by_label("初始密码").fill("Demo-Review-2026!")
        dialog.get_by_role("button", name="创建用户", exact=True).click()
        page.wait_for_load_state("networkidle")
    row = page.locator("tr").filter(has_text="demo@p6.local")
    row.get_by_text("精选用户", exact=True).check()
    row.get_by_role("button", name="保存权限", exact=True).click()
    page.wait_for_load_state("networkidle")
    row = page.locator("tr").filter(has_text="demo@p6.local")
    if "未开通" in row.inner_text():
        row.get_by_role("button", name="续期", exact=True).click()
        page.wait_for_load_state("networkidle")
    page.screenshot(path=str(OUT / "admin-users.png"), full_page=True)
    row = page.locator("tr").filter(has_text="demo@p6.local")
    print("DEMO", row.inner_text())

    user = browser.new_page(viewport={"width": 1440, "height": 1000})
    user.goto(BASE + "/login")
    user.get_by_label("邮箱").fill("demo@p6.local")
    user.get_by_label("密码").fill("Demo-Review-2026!")
    user.locator("button[type='submit']").click()
    user.wait_for_url("**/account")
    print("USER", user.locator("h1").inner_text())
    user.screenshot(path=str(OUT / "demo-account.png"), full_page=True)
    mobile = browser.new_page(viewport={"width": 390, "height": 844})
    mobile.goto(BASE + "/login")
    mobile.screenshot(path=str(OUT / "login-mobile.png"), full_page=True)
    print("MOBILE_WIDTH_OK", mobile.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
    print("PAGE_ERRORS", errors)
    square = browser.new_page(viewport={"width": 1440, "height": 1000})
    square.goto(BASE + "/skills")
    square.screenshot(path=str(OUT / "skill-square.png"), full_page=True)
    assert square.locator(".plaza-card").count() >= 1
    mobile_square = browser.new_page(viewport={"width": 390, "height": 844})
    mobile_square.goto(BASE + "/skills")
    mobile_square.screenshot(path=str(OUT / "skill-square-mobile.png"), full_page=True)
    print("SQUARE_MOBILE_WIDTH_OK",
          mobile_square.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
    browser.close()
