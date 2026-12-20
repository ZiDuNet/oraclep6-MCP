"""Clients page: MCP clients found on this PC and the p6mcp entry in their config files.

Registering writes the client's own file at once (backup first, minimal edit); only the list of
clients whose offer was declined ('Do not offer again') waits for Save, like every other setting.
"""

from __future__ import annotations

import os
from typing import Optional

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

from p6mcp import clients, commercial, config, credentials, runtime, skills
from p6mcp.clients import files
from p6mcp.i18n import tr
from p6mcp.settings_app import a11y
from p6mcp.settings_app.cards import mono_font
from p6mcp.jsonc import JsoncError
from p6mcp.settings_app.common import Job, ask, group, note, pill, start

STATE_LEVEL = {"registered": "ok", "outdated": "warn", "error": "error", "not_registered": "info"}


class SkillFolderAdapter(clients.Adapter):
    """Install the standard skill-folder layout in a directory chosen by the user."""

    id, name = "custom_folder", "自定义技能目录"

    def __init__(self, folder: str):
        self.folder = folder

    def skills_dir(self) -> str:
        return self.folder


class ClientsPage(QWidget):
    KINDS = (("stdio", "cl.snippet.stdio"), ("http", "cl.snippet.http"), ("vscode", "cl.snippet.vscode"))

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.statuses: list = []
        self.job: Optional[Job] = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 8, 16)
        lay.setSpacing(16)
        intro = note(tr("cl.intro"))
        intro.setObjectName("pageLead")
        lay.addWidget(intro)

        clients_section = QFrame()
        clients_section.setProperty("clientsPanel", True)
        section_layout = QVBoxLayout(clients_section)
        section_layout.setContentsMargins(18, 16, 18, 16)
        section_layout.setSpacing(12)
        heading = QHBoxLayout()
        title = QLabel(tr("cl.detected"))
        title.setObjectName("sectionTitle")
        heading.addWidget(title)
        heading.addStretch(1)
        self.scan_btn = QPushButton(tr("cl.rescan"))
        self.scan_btn.clicked.connect(self.rescan)
        heading.addWidget(self.scan_btn)
        section_layout.addLayout(heading)

        self.table = QListWidget()
        self.table.setObjectName("clientList")
        self.table.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.table.setMinimumHeight(self.fontMetrics().height() * 9)
        self.table.setMaximumHeight(self.fontMetrics().height() * 15)
        self.table.currentItemChanged.connect(lambda _current, _previous: self._show_selected())
        a11y.name(self.table, tr("cl.detected"))
        section_layout.addWidget(self.table)

        self.detail_panel = QFrame()
        self.detail_panel.setObjectName("clientDetail")
        detail_layout = QVBoxLayout(self.detail_panel)
        detail_layout.setContentsMargins(18, 15, 18, 15)
        detail_layout.setSpacing(10)
        detail_top = QHBoxLayout()
        self.detail_title = QLabel()
        self.detail_title.setObjectName("clientDetailTitle")
        detail_top.addWidget(self.detail_title)
        detail_top.addStretch(1)
        self.detail_badge = a11y.live(QLabel())
        detail_top.addWidget(self.detail_badge)
        detail_layout.addLayout(detail_top)
        self.state = a11y.live(QLabel())
        self.state.setWordWrap(True)
        detail_layout.addWidget(self.state)
        row = QHBoxLayout()
        self.reg_btn = QPushButton(tr("cl.register"))
        self.reg_btn.clicked.connect(self.register)
        self.unreg_btn = QPushButton(tr("cl.unregister"))
        self.unreg_btn.clicked.connect(self.unregister)
        self.ignore_btn = QPushButton(tr("cl.ignore"))
        self.ignore_btn.clicked.connect(self.toggle_ignore)
        self.open_btn = QPushButton(tr("cl.open_folder"))
        self.open_btn.clicked.connect(self._open_folder)
        for b in (self.reg_btn, self.unreg_btn, self.ignore_btn, self.open_btn):
            row.addWidget(b)
        row.addStretch(1)
        detail_layout.addLayout(row)
        self.connector = QWidget()
        connector_row = QHBoxLayout(self.connector)
        connector_row.setContentsMargins(0, 0, 0, 0)
        self.endpoint = QLabel()
        self.endpoint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.endpoint.setWordWrap(True)
        self.copy_url = QPushButton('复制地址')
        self.copy_url.clicked.connect(lambda: QGuiApplication.clipboard().setText(self._doubao_url()))
        self.copy_auth = QPushButton('复制授权头')
        self.copy_auth.setToolTip('Authorization 的值，包含 Bearer 前缀')
        self.copy_auth.clicked.connect(self._copy_auth)
        connector_row.addWidget(self.endpoint, 1)
        connector_row.addWidget(self.copy_url)
        connector_row.addWidget(self.copy_auth)
        self.connector.hide()
        detail_layout.addWidget(self.connector)
        self.connector_timer = QTimer(self, interval=2000)
        self.connector_timer.timeout.connect(self._update_connector)
        self.skill_state = a11y.live(QLabel())  # P6 skills (p6mcp.skills) as folders in the client's skills folder
        self.skill_state.setWordWrap(True)
        detail_layout.addWidget(self.skill_state)
        crow = QHBoxLayout()
        self.skill_btn = QPushButton(tr("cl.skill.install"))
        self.skill_btn.clicked.connect(self.install_skills)
        self.skill_remove_btn = QPushButton(tr("cl.skill.remove"))
        self.skill_remove_btn.clicked.connect(self.remove_skills)
        crow.addWidget(self.skill_btn)
        crow.addWidget(self.skill_remove_btn)
        crow.addStretch(1)
        detail_layout.addLayout(crow)
        lrow = QHBoxLayout()
        self.legacy = a11y.live(QLabel())
        self.legacy.setWordWrap(True)
        self.legacy_btn = QPushButton()
        self.legacy_btn.clicked.connect(self.remove_legacy)
        self.legacy.hide()  # shown with its text when the selected client has a v2 entry
        self.legacy_btn.hide()
        lrow.addWidget(self.legacy, 1)
        lrow.addWidget(self.legacy_btn)
        detail_layout.addLayout(lrow)
        detail_layout.addWidget(note(tr("cl.restart_note")))
        section_layout.addWidget(self.detail_panel)
        lay.addWidget(clients_section)

        box, sl = group(tr("cl.snippet"))
        if commercial.managed():
            box.setTitle("接入其他客户端")
        srow = QHBoxLayout()
        self.kind = QComboBox()
        for code, key in self.KINDS:
            self.kind.addItem(tr(key), code)
        self.kind.currentIndexChanged.connect(lambda _i: self.show_snippet())
        a11y.name(self.kind, tr("cl.snippet.kind"))
        self.copy_btn = QPushButton(tr("common.copy"))
        self.copy_btn.clicked.connect(self.copy_snippet)
        srow.addWidget(self.kind, 1)
        srow.addWidget(self.copy_btn)
        sl.addLayout(srow)
        manual = QHBoxLayout()
        self.manual_skill_btn = QPushButton(tr("cl.skill.custom.install"))
        self.manual_skill_btn.clicked.connect(self.install_skills_to_folder)
        manual.addWidget(self.manual_skill_btn)
        manual.addWidget(note(tr("cl.skill.custom.note")), 1)
        sl.addLayout(manual)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setFont(mono_font(self.font()))  # the size of the UI font (large Windows text)
        self.text.setMinimumHeight(self.fontMetrics().height() * 9)
        a11y.name(self.text, tr("cl.snippet.text"))
        sl.addWidget(self.text)
        snippet_note = note(
            "选择目标客户端支持的配置格式，复制后粘贴到其 MCP 配置中。"
            if commercial.managed() else tr("cl.snippet.note")
        )
        sl.addWidget(snippet_note)
        lay.addWidget(box)
        lay.addStretch(1)
        self.show_snippet()
        self.rescan()

    def access_keys(self) -> list[list[QWidget]]:
        return [[self.reg_btn, self.unreg_btn, self.skill_btn, self.scan_btn, self.copy_btn, self.ignore_btn,
                 self.open_btn, self.skill_remove_btn, self.manual_skill_btn]]

    # -- scanning
    def rescan(self) -> None:
        if self.job is not None:
            return
        self.scan_btn.setEnabled(False)
        data = dict(self.win.data)
        self.job = start(Job(lambda: clients.scan(http=self.target(data)), self._scanned))

    @staticmethod
    def target(data: dict):
        """HTTP target of these settings; without a reachable Credential Manager, stdio entries."""
        try:
            return clients.target(data)
        except credentials.SecretStoreError:
            return None

    def _scanned(self, res) -> None:
        self.job = None
        self.scan_btn.setEnabled(True)
        if isinstance(res, Exception):
            self.win.error(tr("cl.scan_failed", err=res))
            return
        self.statuses = sorted(res, key=lambda st: (st.state == clients.NOT_INSTALLED,
                                                    st.client not in ('workbuddy', 'doubao')))
        self.win.client_statuses = res
        self.refresh()
        self.win.page_changed()

    def refresh(self) -> None:
        keep = self.selected()
        self.table.blockSignals(True)
        self.table.clear()
        for st in self.statuses:
            text = tr("cl.state." + st.state) + (" " + tr("cl.running") if st.running else "")
            connector = st.client == 'doubao' and st.transport == 'http'
            if connector and st.state == clients.REGISTERED:
                text = '已启用本机 HTTP'
            item = QListWidgetItem(f"{st.name}    {text}")
            item.setData(Qt.ItemDataRole.UserRole, st.client)
            item.setToolTip(st.path or "")
            self.table.addItem(item)
            if st.client == keep:
                self.table.setCurrentItem(item)
        if self.selected() is None:
            first = next((item for item, st in zip(
                (self.table.item(i) for i in range(self.table.count())), self.statuses, strict=True
            ) if st.state != clients.NOT_INSTALLED), None)
            if first is not None:
                self.table.setCurrentItem(first)
        self.table.blockSignals(False)
        self._show_selected()

    def selected(self) -> Optional[str]:
        item = self.table.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def select(self, client_id: str) -> None:
        for row in range(self.table.count()):
            item = self.table.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == client_id:
                self.table.setCurrentItem(item)
                return

    def status(self):
        cid = self.selected()
        return next((s for s in self.statuses if s.client == cid), None)

    def _show_selected(self) -> None:
        st = self.status()
        installed = bool(st and st.state != clients.NOT_INSTALLED)
        self.detail_title.setText(st.name if st else "选择一个 AI 客户端")
        if st:
            pill(self.detail_badge, STATE_LEVEL.get(st.state, "idle"), tr("cl.state." + st.state))
        else:
            self.detail_badge.clear()
            self.detail_badge.setStyleSheet("")
        self.reg_btn.setEnabled(bool(st and st.state in (clients.NOT_REGISTERED, clients.OUTDATED)))
        a11y.retext(self.reg_btn, tr("cl.repair") if st and st.state == clients.OUTDATED else tr("cl.register"))
        is_doubao = bool(st and st.client == 'doubao' and st.transport == 'http')
        if installed and st.client in ('workbuddy', 'doubao'):
            a11y.retext(self.reg_btn, '一键安装' if st.state != clients.OUTDATED else '修复安装')
        a11y.retext(self.unreg_btn, '停用豆包连接' if is_doubao else tr('cl.unregister'))
        prepared = is_doubao and st.state == clients.REGISTERED
        self.connector.setVisible(prepared)
        if prepared:
            self._update_connector()
            self.connector_timer.start()
        else:
            self.connector_timer.stop()
        self.unreg_btn.setEnabled(bool(st and st.state in (clients.REGISTERED, clients.OUTDATED)))
        self.ignore_btn.setEnabled(bool(st and st.state == clients.NOT_REGISTERED))
        ignored = bool(st and st.client in self.win.data.get("clients_ignored", []))
        a11y.retext(self.ignore_btn, tr("cl.unignore") if ignored else tr("cl.ignore"))
        self.open_btn.setEnabled(installed)
        if st is None:
            self.state.clear()
            self.state.setStyleSheet("")
        else:
            text = tr("cl.detail." + st.state, name=st.name)
            if st.message:
                text += " " + st.message
            if st.running and installed:
                text += " " + tr("cl.detail.running", name=st.name)
            if installed and clients.get(st.client).note:  # a remark about this client (cl.note.<id>)
                text += " " + tr(clients.get(st.client).note, name=st.name)
            if installed and self.win.data.get("transport") == "http":
                ad = clients.get(st.client)
                if not ad.supports_http:
                    text += " " + tr("cl.detail.stdio_only", name=st.name)
                elif ad.token_in_file:
                    text += " " + tr("cl.detail.token_in_file", name=st.name)
                else:
                    text += " " + tr("cl.detail.token_prompt", name=st.name)
            if is_doubao and installed:
                text = ('豆包工作 › 技能·连接器·伙伴 › 新建自定义连接器  ·  HTTP  ·  请求头 Authorization'
                        if prepared else '将启用本机 HTTP 并安装可用技能，连接器需在豆包内确认。')
            elif is_doubao:
                text = '未检测到豆包工作目录，请先打开豆包工作模式，然后重新检测。'
            elif st.client == 'workbuddy' and st.state == clients.NOT_REGISTERED:
                text = '将安装本地 MCP 和可用技能。重启 WorkBuddy 后生效。'
            pill(self.state, STATE_LEVEL.get(st.state, "idle"), text)
        self._show_skills(st, installed)
        others = st.others if st else []
        self.legacy.setVisible(bool(others))
        self.legacy_btn.setVisible(bool(others))
        if others:
            pill(self.legacy, "warn", tr("cl.legacy", name=st.name, keys=", ".join(others)))
            self.legacy_btn.setText(tr("cl.legacy.remove", key=others[0]))

    # -- P6 skills
    def _doubao_url(self) -> str:
        status = runtime.read_status()
        if status.get('state') == 'running' and status.get('port'):
            return clients.http_url(status['port'])
        return clients.http_url(int((self.win.saved or {}).get('http_port', 39217)))

    def _update_connector(self) -> None:
        status = runtime.read_status()
        local = config.local_http_enabled((self.win.saved or {}).get('transport', 'stdio'))
        ready = local and status.get('state') == 'running' and bool(status.get('port'))
        self.copy_url.setEnabled(ready)
        self.copy_auth.setEnabled(ready)
        if ready:
            self.endpoint.setText(f'服务运行中  {self._doubao_url()}')
        elif not local:
            self.endpoint.setText('请在“MCP 服务”开启本机 HTTP，或安装豆包工作连接器。')
        elif status.get('state') == 'error':
            self.endpoint.setText('服务启动失败，请到“MCP 服务”检查端口。')
        else:
            self.endpoint.setText(f'等待本机服务  {self._doubao_url()}')

    def _copy_auth(self) -> None:
        try:
            token = credentials.http_token(create=False)
        except credentials.SecretStoreError:
            token = None
        if not token:
            self.win.error('授权信息暂不可用，请重启本机 HTTP 服务。')
            return
        QGuiApplication.clipboard().setText(f'Bearer {token}')
        self.win.flash('已复制 Authorization 请求头的值。')

    @staticmethod
    def saved_tools() -> tuple[str, bool]:
        """Tool profile and writes of the saved settings: the ones the server offers its tools under
        (an unreadable file: the defaults, as the server)."""
        try:
            data = config.read_file()[0] or config.DEFAULTS
        except config.ConfigError:
            data = config.DEFAULTS
        return skills.tool_settings(data)

    def _show_skills(self, st, installed: bool) -> None:
        ad = clients.get(st.client) if st else None
        folder_ok = bool(installed and ad and ad.skills_dir())
        offered = skills.offered(*self.saved_tools(), skills.saved_config())
        state = st.skills if st else clients.SKILLS_UNSUPPORTED
        self.skill_btn.setEnabled(folder_ok and bool(offered) and state != clients.SKILLS_INSTALLED)
        a11y.retext(self.skill_btn,
                    tr("cl.skill.update") if state == clients.SKILLS_OUTDATED else tr("cl.skill.install"))
        self.skill_remove_btn.setEnabled(folder_ok and state in (clients.SKILLS_INSTALLED, clients.SKILLS_OUTDATED))
        if not folder_ok:
            tip = tr("cl.skill.custom.hint")
        elif state == clients.SKILLS_INSTALLED:
            tip = tr("cl.skill.current")
        else:
            tip = ""
        self.skill_btn.setToolTip(tip)
        self.skill_remove_btn.setToolTip(tip)
        self.skill_state.setVisible(installed)
        if not installed:
            return
        if not offered:
            text, level = tr("cl.skill.basic"), "info"
        elif not ad.skills_dir():
            text, level = tr("cl.skill.native" if ad.prompts_native else "cl.skill.unsupported", name=st.name), "info"
        else:
            text = tr("cl.skill." + state, name=st.name, folder=ad.skills_dir(), first=skills.PREFIX + offered[0].name)
            level = {clients.SKILLS_INSTALLED: "ok", clients.SKILLS_OUTDATED: "warn"}.get(state, "info")
        pill(self.skill_state, level, text)

    def install_skills(self) -> bool:
        profile, writes = self.saved_tools()
        return self._act(lambda ad: ad.install_skills(profile, writes), "cl.skill.done.install")

    def remove_skills(self) -> bool:
        st = self.status()
        if st and ask(self, tr("cl.skill.remove"), tr("cl.skill.remove.ask", name=st.name), warning=False):
            return self._act(lambda ad: ad.remove_skills(), "cl.skill.done.remove")
        return False

    def choose_skills_folder(self) -> Optional[str]:
        """The Agent Skills folder of an unlisted client (the tests replace the native dialog)."""
        start_dir = os.path.join(os.path.expanduser("~"), ".agents", "skills")
        if not os.path.isdir(start_dir):
            start_dir = os.path.expanduser("~")
        return QFileDialog.getExistingDirectory(self, tr("cl.skill.custom.install"), start_dir) or None

    def install_skills_to_folder(self) -> bool:
        """Install all currently offered P6 skills for a client without a built-in adapter.

        Adapter.install_skills keeps unrelated folders and the user's same-name skills intact.
        """
        folder = self.choose_skills_folder()
        if not folder:
            return False
        profile, writes = self.saved_tools()
        try:
            res = SkillFolderAdapter(folder).install_skills(profile, writes)
        except (ValueError, files.ClientFileError, OSError) as e:
            self.win.error(tr("cl.skill.custom.failed", err=e))
            return False
        message = tr("cl.skill.custom.done", n=len(res["written"]), folder=folder)
        if res["skipped"]:
            message += " " + tr("cl.skill.skipped", files=", ".join(res["skipped"]))
        self.win.flash(message)
        self.state.setText(message)
        return True

    # -- actions on the client's file
    def _act(self, fn, done_key: str) -> bool:
        st = self.status()
        if st is None:
            return False
        try:
            res = fn(clients.get(st.client))
        except (ValueError, files.ClientFileError, JsoncError, OSError) as e:
            self.win.error(tr("cl.failed", name=st.name, err=e))
            return False
        msg = res.get('notice') or tr(done_key, name=st.name, folder=res.get("folder") or "")
        if res.get("backup"):
            msg += " " + tr("cl.backup", path=res["backup"])
        if res.get("skipped"):
            msg += " " + tr("cl.skill.skipped", files=", ".join(res["skipped"]))
        self.win.flash(msg)
        self.rescan()
        return True

    def register(self) -> bool:
        http = self.target(self.win.data)

        def install(ad):
            result = ad.register(http=http)
            if ad.id not in ('workbuddy', 'doubao'):
                return result
            if ad.id == 'doubao' and result['path'] == config.doubao_http_path():
                result['notice'] = '本机连接已启用，请在豆包工作中确认连接器。'
            else:
                result['notice'] = f'{ad.name} 已配置，请重启 {ad.name}。'
            profile, writes = self.saved_tools()
            if skills.offered(profile, writes, skills.saved_config()):
                try:
                    report = ad.install_skills(profile, writes)
                except (OSError, ValueError, files.ClientFileError) as exc:
                    result['notice'] += f' 技能安装失败，请点击“安装技能”重试。{exc}'
                else:
                    result['skipped'] = report['skipped']
                    if report['written']:
                        result['notice'] += f" 已写入 {len(report['written'])} 项技能。"
                    elif not report['skipped']:
                        result['notice'] += ' 技能已是最新。'
            return result

        return self._act(install, "cl.done.register")

    def unregister(self) -> bool:
        st = self.status()
        if st and ask(self, tr("cl.unregister"), tr("cl.unregister.ask", name=st.name), warning=False):
            return self._act(lambda ad: ad.unregister(), "cl.done.unregister")
        return False

    def remove_legacy(self) -> bool:
        st = self.status()
        if not st or not st.others:
            return False
        key = st.others[0]
        if ask(self, tr("cl.legacy.title"), tr("cl.legacy.ask", key=key, name=st.name)):
            return self._act(lambda ad: ad.unregister(key), "cl.done.legacy")
        return False

    def toggle_ignore(self) -> None:
        st = self.status()
        if not st:
            return
        current = self.win.data.get("clients_ignored", [])
        ignored = [c for c in current if c != st.client] + ([] if st.client in current else [st.client])
        self.win.set_data(dict(self.win.data, clients_ignored=ignored))
        self._show_selected()

    def _open_folder(self) -> None:
        st = self.status()
        if st and st.path:
            connector = st.client == 'doubao' and st.transport == 'http'
            folder = clients.get(st.client).skills_dir() if connector else os.path.dirname(st.path)
            while folder and not os.path.isdir(folder):
                folder = os.path.dirname(folder)
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    # -- snippets for other clients
    def show_snippet(self) -> None:
        port = int(self.win.data.get("http_port", 39217))
        self.text.setPlainText(clients.snippet(self.kind.currentData(), port=port))

    def copy_snippet(self) -> str:
        text = self.text.toPlainText()
        if self.kind.currentData() == "http":
            try:
                text = clients.snippet("http", port=int(self.win.data.get("http_port", 39217)),
                                       token=credentials.http_token(create=True))
            except credentials.SecretStoreError as e:
                self.win.error(tr("srv.token.error", err=e))
        QGuiApplication.clipboard().setText(text)
        self.win.flash(tr("cl.snippet.copied"))
        return text
