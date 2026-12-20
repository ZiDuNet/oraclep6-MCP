from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8080"
OUT = Path(__file__).parents[1] / "data"

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(viewport={"width": 390, "height": 844})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(BASE + "/login")
    page.get_by_label("邮箱").fill("admin@example.com")
    page.get_by_label("密码").fill("ChangeMe-2026!")
    page.locator("button[type='submit']").click()
    page.wait_for_url("**/account")
    page.screenshot(path=str(OUT / "ui-mobile-account.png"), full_page=True)
    for name in ("users", "skills"):
        page.goto(BASE + "/admin/" + name)
        page.screenshot(path=str(OUT / f"ui-mobile-{name}.png"), full_page=True)
        assert page.locator(".admin-layout").count() == 1
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name
    page.locator("[data-nav-toggle]").click()
    assert page.locator("[data-nav-toggle]").get_attribute("aria-expanded") == "true"
    page.screenshot(path=str(OUT / "ui-mobile-menu.png"), full_page=True)
    print({"page_errors": errors, "mobile_horizontal_overflow": False, "mobile_navigation": "passed"})
    browser.close()
