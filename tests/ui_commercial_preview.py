"""Launch a disposable desktop preview for manual acceptance, without real user credentials.

Client paths and installation state are read from this PC. All PrimaPilot state stays in a temporary
folder, and every client registration or skill write is blocked.
"""

import argparse
import json
import os
import tempfile
import urllib.request
from pathlib import Path

from PySide6.QtWidgets import QApplication

from p6mcp import clients, commercial, config, core_skills, i18n, settings_logic, shop, startup
from p6mcp.settings_app import a11y, theme
from p6mcp.settings_app.clients_page import ClientsPage
from p6mcp.settings_app.shop_page import ShopPage
from p6mcp.settings_app.tray import app_icon
from p6mcp.settings_app.window import SettingsWindow


args = argparse.ArgumentParser()
args.add_argument("--shot")
args.add_argument("--page", default="nav.shop")
args.add_argument("--width", type=int, default=1380)
args.add_argument("--height", type=int, default=900)
options = args.parse_args()

temporary = tempfile.TemporaryDirectory(prefix="p6mcp-commercial-ui-")
os.environ["P6MCP_CONFIG"] = str(Path(temporary.name) / "config.json")
os.environ["P6MCP_CLOUD_URL"] = "http://127.0.0.1:8080"
os.environ["P6MCP_COMMERCIAL_BUILD"] = "0"
# Do not redirect APPDATA, LOCALAPPDATA or USERPROFILE: the client adapters use them for their
# real config paths. Redirect only this preview's own state and skill backups.
config.localdata_dir = lambda: str(Path(temporary.name) / "local")
settings_logic.load_ui_state = lambda: {}
settings_logic.save_ui_state = lambda **_changes: True


def client_write_blocked(*_args, **_kwargs):
    raise AssertionError("界面验收预览为只读模式，不会修改真实客户端配置或技能目录")


for adapter in clients.ADAPTERS:
    for action in ("register", "unregister", "install_skills", "remove_skills"):
        setattr(adapter, action, client_write_blocked)
core_skills.refresh_clients = lambda _data: []
startup.sync = lambda _data: None

config.save({"language": "zh"})
data, _report = core_skills.first_start(config.DEFAULTS, index={"skills": [], "error": "offline preview"})
config.save(data)
try:
    with urllib.request.urlopen("http://127.0.0.1:8080/api/v1/config", timeout=3) as response:
        service = json.load(response)
    os.environ["P6MCP_CLOUD_PUBLIC_KEY"] = service["entitlement_public_key"]
except (OSError, ValueError, KeyError):
    pass
commercial.credentials.get = lambda name: None
commercial.credentials.set = lambda name, value: None
commercial.credentials.delete = lambda name: None
i18n.set_language("zh")
app = QApplication([])
app.setWindowIcon(app_icon())
theme.install_fonts(app)
a11y.FocusRing.install(app)
window = SettingsWindow(auto_update_check=False)
window.setWindowTitle("PrimaPilot - 商业化界面验收（只读客户端路径）")
client_page = window.page(ClientsPage)
client_page._act = lambda *_args, **_kwargs: False
original_show_selected = client_page._show_selected


def show_readonly_selection():
    original_show_selected()
    for button in (client_page.reg_btn, client_page.unreg_btn, client_page.ignore_btn,
                   client_page.skill_btn, client_page.skill_remove_btn, client_page.legacy_btn):
        button.setEnabled(False)
        if button is client_page.skill_btn:
            button.setText("安装技能（正式版可用）")
    client_page.state.setText("当前为只读验收预览，按钮已禁用。正式版请选择客户端后点击“安装技能”；"
                              "未列出的客户端使用下方“安装技能到指定目录”。")
    client_page.state.setToolTip(client_page.state.text())


client_page._show_selected = show_readonly_selection
client_page._show_selected()
cloud = []
for name in core_skills.names()[:5]:
    item = core_skills.bundled(name)
    cloud.append({key: value for key, value in item.items() if key not in ("args", "template", "files")})
for name, title in (("cloud-review", "云端进度审查"), ("cloud-lookahead", "云端滚动计划")):
    item = shop.meta({"name": name, "title": title, "description": title + "示例工作流。",
                      "args": [], "template": "调用 p6_lookahead 分析进度。", "files": []},
                     version=1, author="P6 计划团队")
    cloud.append({key: value for key, value in item.items() if key not in ("args", "template", "files")}
                 | {"sha256": "preview-" + name})
installed_name = core_skills.names()[0]
cloud[0]["sha256"] = "preview-new-version"
page = window.page(ShopPage)
page.index = {"skills": cloud, "error": None, "url": "http://127.0.0.1:8080/skills"}
page.refresh()
window.open_page(options.page)
window.resize(options.width, options.height)
window.show()
window.raise_()
window.activateWindow()
if options.shot:
    from PySide6.QtCore import QTimer

    def capture():
        shot = Path(options.shot).resolve()
        shot.parent.mkdir(parents=True, exist_ok=True)
        if not window.grab().save(str(shot)):
            raise RuntimeError(f"无法保存界面截图：{shot}")
        print(f"preview screenshot: {shot}")
        for row in range(client_page.table.rowCount()):
            print("client config:", client_page.table.item(row, 0).text(), client_page.table.item(row, 2).text())
        window.close()
        app.quit()

    QTimer.singleShot(1500, capture)

raise SystemExit(app.exec())
