from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8080"
OUT = Path(r"C:\Users\wushuo\Desktop\P6开源\技能商店与程序更新-服务端\data")

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE + "/login")
    page.get_by_label("邮箱").fill("admin@example.com")
    page.get_by_label("密码").fill("ChangeMe-2026!")
    page.locator("button[type='submit']").click()
    page.wait_for_url("**/account")
    page.screenshot(path=str(OUT / "ui-account.png"), full_page=True)
    for name in ("dashboard", "users", "skills", "commerce", "updates", "audit"):
        page.goto(BASE + ("/admin" if name == "dashboard" else "/admin/" + name))
        page.wait_for_load_state("networkidle")
        page.screenshot(path=str(OUT / f"ui-admin-{name}.png"), full_page=True)
        assert page.locator("h1").count() == 1
    page.goto(BASE + "/admin/users")
    page.get_by_role("button", name="新建用户", exact=True).click()
    assert page.locator("#create-user").evaluate("el => el.open")
    page.locator("#create-user [data-close]").click()
    assert not page.locator("#create-user").evaluate("el => el.open")
    page.goto(BASE + "/admin/commerce")
    page.get_by_role("button", name="新建套餐", exact=True).click()
    assert page.locator("#create-plan").evaluate("el => el.open")
    page.keyboard.press("Escape")
    mobile_context = browser.new_context(viewport={"width": 390, "height": 844})
    mobile = mobile_context.new_page()
    mobile.goto(BASE + "/login")
    mobile.get_by_label("邮箱").fill("admin@example.com")
    mobile.get_by_label("密码").fill("ChangeMe-2026!")
    mobile.locator("button[type='submit']").click()
    mobile.wait_for_url("**/account")
    mobile.screenshot(path=str(OUT / "ui-mobile-account.png"), full_page=True)
    mobile.goto(BASE + "/login")
    mobile.screenshot(path=str(OUT / "ui-mobile-login.png"), full_page=True)
    mobile.goto(BASE + "/skills")
    mobile.screenshot(path=str(OUT / "ui-mobile-skills.png"), full_page=True)
    mobile.get_by_label("搜索技能介绍").fill("XER")
    mobile.get_by_role("button", name="筛选", exact=True).click()
    mobile.wait_for_load_state("networkidle")
    assert mobile.locator(".plaza-card").count() == 1
    mobile.goto(BASE + "/admin/users")
    mobile.wait_for_load_state("networkidle")
    mobile.screenshot(path=str(OUT / "ui-mobile-users.png"), full_page=True)
    assert mobile.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    mobile.locator("[data-nav-toggle]").click()
    assert mobile.locator("[data-nav-toggle]").get_attribute("aria-expanded") == "true"
    mobile.screenshot(path=str(OUT / "ui-mobile-menu.png"), full_page=True)
    print({"page_errors": errors, "mobile_horizontal_overflow": False, "dialogs": "passed", "skill_filter": "passed"})
    browser.close()
