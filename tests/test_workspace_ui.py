"""The redesigned home, sectioned navigation and executable setup guide."""

import os

import pytest

pytestmark = pytest.mark.qt
pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import Qt  # noqa: E402

from p6mcp import i18n  # noqa: E402
from p6mcp.settings_app import a11y  # noqa: E402
from p6mcp.settings_app.clients_page import ClientsPage  # noqa: E402
from p6mcp.settings_app.guidance_pages import SkillsPage  # noqa: E402
from p6mcp.settings_app.wizard import SetupWizard  # noqa: E402
from p6mcp.settings_app.workspace import DashboardPage, connection_ready  # noqa: E402
from test_settings_app import env, make  # noqa: E402, F401


def test_home_routes_and_navigation_skip_section_headers(qtbot, env):  # noqa: F811
    win = make(qtbot, {"language": "zh"})
    assert win.stack.currentIndex() == 0
    assert isinstance(win.pages[0], DashboardPage)
    assert win.page_title.text() == "工作台"
    assert win.page_title.isVisibleTo(win) and win.page_description.text()
    assert not connection_ready(win.data)
    home = win.page(DashboardPage)
    home.buttons["skills"].click()
    assert isinstance(win.pages[win.stack.currentIndex()], SkillsPage)
    assert win.nav.page_at(win.nav.currentRow()) == win.stack.currentIndex()
    assert win.nav.page_at(0) is None  # the WORKSPACE section is not a selectable page
    assert home.wizard_btn.text().replace("&", "") == "开始配置"
    assert a11y.problems(win.centralWidget()) == []


def test_wizard_changes_source_and_routes_to_real_pages(qtbot, env):  # noqa: F811
    win = make(qtbot, {"language": "zh"})
    wizard = SetupWizard(win)
    qtbot.addWidget(wizard)
    wizard.sources["xer"].click()
    assert win.data["data_source"] == "xer" and win.dirty()
    wizard.source_open.click()
    assert wizard.result() == wizard.DialogCode.Accepted
    assert win.pages[win.stack.currentIndex()].__class__.__name__ == "DatabasePage"


def test_wizard_uses_client_registration_and_saves(qtbot, env, tmp_path):  # noqa: F811
    os.makedirs(tmp_path / "User" / ".cursor")
    win = make(qtbot, {"language": "en", "tool_profile": "full"})
    client = win.page(ClientsPage)
    client.select("cursor")
    wizard = SetupWizard(win)
    qtbot.addWidget(wizard)
    wizard.sources["eppm"].click()
    wizard.go(1)
    wizard.client_register.click()
    qtbot.waitUntil(lambda: client.job is None, timeout=15000)
    assert client.status().state == "registered"
    wizard.go(3)
    assert wizard.save_btn.isEnabled()
    wizard.save_btn.click()
    assert not win.dirty()
    assert wizard.next_btn.isHidden() and wizard.step_buttons[-1].isEnabled()


def test_wizard_has_names_and_closes_with_escape(qtbot, env):  # noqa: F811
    win = make(qtbot, {"language": "zh"})
    wizard = SetupWizard(win)
    qtbot.addWidget(wizard)
    assert a11y.problems(wizard) == []
    wizard.show()
    qtbot.keyClick(wizard, Qt.Key.Key_Escape)
    assert not wizard.isVisible()
    i18n.set_language("en")


def test_home_cards_collapse_on_resize(qtbot, env, monkeypatch):  # noqa: F811
    win = make(qtbot, {"language": "zh"})
    home = win.page(DashboardPage)
    win.show()
    win.resize(1400, 900)
    qtbot.waitUntil(lambda: not home.hero.isHidden())
    assert not home.hero_logo.isHidden()
    client_card = home.status_grid.indexOf(home.buttons["clients"].parentWidget())
    assert home.status_grid.getItemPosition(client_card)[:2] == (0, 1)
    monkeypatch.setattr(home, "width", lambda: 560)  # exercise a narrow viewport without changing the top-level window
    home._sync_layout()
    assert not home.hero.isHidden()  # the setup actions remain available in a narrow window
    client_card = home.status_grid.indexOf(home.buttons["clients"].parentWidget())
    assert home.status_grid.getItemPosition(client_card)[:2] == (1, 0)
    i18n.set_language("en")


def test_tools_settings_use_two_columns_only_when_wide(qtbot, env):  # noqa: F811
    from p6mcp.settings_app.pages import ToolsPage

    win = make(qtbot, {"language": "zh"})
    page = win.page(ToolsPage)
    win.resize(1500, 900)
    win.show()
    win.open_page("nav.tools")
    qtbot.waitUntil(lambda: page.settings_grid.getItemPosition(
        page.settings_grid.indexOf(page.settings_boxes[1]))[:2] == (0, 1))
    win.resize(760, 850)
    qtbot.waitUntil(lambda: page.settings_grid.getItemPosition(
        page.settings_grid.indexOf(page.settings_boxes[1]))[:2] == (1, 0))
    i18n.set_language("en")
