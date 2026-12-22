"""Clients page: MCP clients found on this PC and the p6mcp entry in their config files.

Registering writes the client's own file at once (backup first, minimal edit); only the list of
clients whose offer was declined ('Do not offer again') waits for Save, like every other setting.
"""

from __future__ import annotations

import os
from typing import Optional

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont, QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QPlainTextEdit, QPushButton, QSizePolicy, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from p6mcp import clients, commercial, config, credentials, runtime, skills
from p6mcp.clients import files
from p6mcp.i18n import language, tr
from p6mcp.settings_app import a11y
from p6mcp.settings_app.cards import mono_font
from p6mcp.jsonc import JsoncError
from p6mcp.settings_app.common import COLORS, Job, ask, group, note, pill, start

STATE_LEVEL = {"registered": "ok", "outdated": "warn", "error": "error", "not_registered": "info",
               "not_installed": "idle"}


class SkillFolderAdapter(clients.Adapter):
    """Install the standard skill-folder layout in a directory chosen by the user."""

    id, name = "custom_folder", "自定义技能目录"

    def __init__(self, folder: str):
        self.folder = folder

    def skills_dir(self) -> str:
        return self.folder


class ClientsPage(QWidget):
    KINDS = (("ai", "cl.snippet.ai"), ("stdio", "cl.snippet.stdio"), ("http", "cl.snippet.http"),
             ("vscode", "cl.snippet.vscode"))
    MIN_ROWS = 4  # rows shown while the scan runs or when few clients are installed
    MAX_ROWS = 8  # rows shown at once; further clients scroll inside the table

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.statuses: list = []
        self.visible_statuses: list = []
        self.show_all = False   # collapsed: only the clients found on this PC; the toggle shows every supported one
        self.query = ""         # the search text; a search looks through every supported client
        self.job: Optional[Job] = None
        self.last_install_report: list = []  # records of the last one-click install (clients.install_all)
        fm = self.fontMetrics()
        self.row_height = fm.height() + 16
        self.header_height = fm.height() + 20
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 8, 16)
        lay.setSpacing(16)
        intro = note(tr("cl.intro"))
        intro.setObjectName("pageLead")
        lay.addWidget(intro)

        clients_section = QFrame()
        clients_section.setProperty("clientsPanel", True)
        section_layout = QVBoxLayout(clients_section)
        section_layout.setContentsMargins(18, 14, 18, 16)
        section_layout.setSpacing(10)
        heading = QHBoxLayout()
        heading.setSpacing(10)
        title = QLabel(tr("cl.detected"))
        title.setObjectName("sectionTitle")
        heading.addWidget(title)
        self.summary = QLabel()
        self.summary.setObjectName("clientSummary")
        heading.addWidget(self.summary)
        heading.addStretch(1)
        self.search = QLineEdit()
        self.search.setObjectName("clientSearch")
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText(tr("cl.search.placeholder"))
        self.search.setFixedWidth(190)
        self.search.textChanged.connect(self._search_changed)
        a11y.name(self.search, tr("cl.search.placeholder"))
        heading.addWidget(self.search)
        self.scan_btn = QPushButton(tr("cl.rescan"))
        self.scan_btn.clicked.connect(self.rescan)
        heading.addWidget(self.scan_btn)
        self.install_all_btn = QPushButton(tr("cl.install_all", n=0))
        self.install_all_btn.setObjectName("installAll")
        self.install_all_btn.setProperty("primary", True)
        self.install_all_btn.clicked.connect(self.install_all)
        heading.addWidget(self.install_all_btn)
        section_layout.addLayout(heading)

        self.table = QTableWidget(0, 4)
        self.table.setObjectName("clientTable")
        self.table.setHorizontalHeaderLabels([tr("cl.col.client"), tr("cl.col.status"),
                                              tr("cl.col.skills"), tr("cl.col.file")])
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        vh = self.table.verticalHeader()
        vh.setVisible(False)
        vh.setDefaultSectionSize(self.row_height)
        hh = self.table.horizontalHeader()
        hh.setFixedHeight(self.header_height)
        hh.setHighlightSections(False)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._show_selected)
        a11y.name(self.table, tr("cl.detected"))
        self._fit_table()
        section_layout.addWidget(self.table)

        row = QHBoxLayout()
        row.setSpacing(8)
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
        self.toggle_btn = QPushButton()
        self.toggle_btn.setObjectName("clientToggle")
        self.toggle_btn.clicked.connect(self._toggle_all)
        row.addWidget(self.toggle_btn)
        section_layout.addLayout(row)

        self.detail_panel = QFrame()
        self.detail_panel.setObjectName("clientDetail")
        detail_layout = QVBoxLayout(self.detail_panel)
        detail_layout.setContentsMargins(14, 12, 14, 12)
        detail_layout.setSpacing(8)
        self.state = a11y.live(QLabel())
        self.state.setWordWrap(True)
        detail_layout.addWidget(self.state)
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
        skill_row = QHBoxLayout()
        skill_row.setSpacing(8)
        self.skill_state = a11y.live(QLabel())  # P6 skills (p6mcp.skills) as folders in the client's skills folder
        self.skill_state.setWordWrap(True)
        self.skill_btn = QPushButton(tr("cl.skill.install"))
        self.skill_btn.clicked.connect(self.install_skills)
        self.skill_remove_btn = QPushButton(tr("cl.skill.remove"))
        self.skill_remove_btn.clicked.connect(self.remove_skills)
        skill_buttons = QWidget()  # its natural width also when skill_state is hidden
        skill_buttons.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        skill_buttons_row = QHBoxLayout(skill_buttons)
        skill_buttons_row.setContentsMargins(0, 0, 0, 0)
        skill_buttons_row.setSpacing(8)
        skill_buttons_row.addWidget(self.skill_btn)
        skill_buttons_row.addWidget(self.skill_remove_btn)
        self.skill_buttons = skill_buttons
        skill_row.addWidget(self.skill_state, 1)
        skill_row.addWidget(skill_buttons, 0, Qt.AlignmentFlag.AlignTop)
        detail_layout.addLayout(skill_row)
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
            "选择目标客户端支持的格式：“AI 安装说明”可直接发给其他 AI 安装连接器和技能；JSON 配置已包含本机访问令牌，"
            "请勿分享给他人。"
            if commercial.managed() else tr("cl.snippet.note")
        )
        sl.addWidget(snippet_note)
        lay.addWidget(box)
        lay.addStretch(1)
        self.show_snippet()
        self.rescan()

    def access_keys(self) -> list[list[QWidget]]:
        return [[self.reg_btn, self.unreg_btn, self.skill_btn, self.scan_btn, self.copy_btn, self.ignore_btn,
                 self.open_btn, self.skill_remove_btn, self.manual_skill_btn, self.toggle_btn, self.search,
                 self.install_all_btn]]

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

    def _search_changed(self, text: str) -> None:
        self.query = text or ""
        self.refresh()

    def _toggle_all(self) -> None:
        """Show every supported client beside the ones found on this PC, or fold the missing ones away again."""
        self.show_all = not self.show_all
        self.refresh()

    def shown_statuses(self) -> list:
        """Rows for the table: the search hits across every supported client; otherwise the clients found on this
        PC, or every supported client while 'show all' is on (or while none was found yet)."""
        q = self.query.strip().lower()
        if q:
            return [st for st in self.statuses if q in f"{st.name} {st.client} {st.path or ''}".lower()]
        if self.show_all:
            return list(self.statuses)
        installed = [st for st in self.statuses if st.state != clients.NOT_INSTALLED]
        return installed if installed else list(self.statuses)

    def refresh(self) -> None:
        keep = self.selected()
        visible = self.shown_statuses()
        self.visible_statuses = visible
        self.table.blockSignals(True)
        self.table.setRowCount(len(visible))
        plain = not a11y.high_contrast()  # high contrast: the system's text colour only
        muted = QBrush(a11y.muted_color(self.palette()))
        name_font = QFont(self.font())
        name_font.setWeight(QFont.Weight.DemiBold)
        path_font = mono_font(self.font())
        for r, st in enumerate(visible):
            installed = st.state != clients.NOT_INSTALLED
            connector = st.client == 'doubao' and st.transport == 'http'
            name = QTableWidgetItem(st.name)
            name.setData(Qt.ItemDataRole.UserRole, st.client)
            name.setFont(name_font)
            if plain and not installed:
                name.setForeground(muted)
            self.table.setItem(r, 0, name)
            text = tr("cl.state." + st.state)
            if connector and st.state == clients.REGISTERED:
                text = '已启用本机 HTTP'
            elif st.running:
                text += ("" if language() == "zh" else " ") + tr("cl.running")  # （运行中） needs no space
            status = QTableWidgetItem(text)
            if plain:
                level = STATE_LEVEL.get(st.state, "idle")
                status.setForeground(muted if not installed else QBrush(QColor(COLORS[level][0])))
            self.table.setItem(r, 1, status)
            skills_text, skills_level = self._skills_cell(st)
            skills_item = QTableWidgetItem(skills_text)
            if plain:
                skills_item.setForeground(muted if skills_level == "idle"
                                          else QBrush(QColor(COLORS[skills_level][0])))
            self.table.setItem(r, 2, skills_item)
            display = clients.get(st.client).skills_dir() if connector else st.path
            path = QTableWidgetItem(display or "")
            path.setFont(path_font)
            path.setToolTip(display or "")
            if plain:
                path.setForeground(muted)
            self.table.setItem(r, 3, path)
            if st.client == keep:
                self.table.selectRow(r)
        if self.selected() is None and visible:
            first = next((r for r, st in enumerate(visible) if st.state != clients.NOT_INSTALLED), 0)
            self.table.selectRow(first)
        self.table.blockSignals(False)
        self._fit_table()
        self._update_summary()
        self._show_selected()

    def _fit_table(self) -> None:
        """Height for the rows found: MIN_ROWS at least, MAX_ROWS at most (the rest scrolls inside)."""
        rows = max(self.MIN_ROWS, min(len(self.visible_statuses), self.MAX_ROWS))
        self.table.setFixedHeight(self.header_height + rows * self.row_height + 4)

    def _update_summary(self) -> None:
        installed = sum(st.state != clients.NOT_INSTALLED for st in self.statuses)
        registered = sum(st.state == clients.REGISTERED for st in self.statuses)
        self.summary.setText(tr("cl.summary", installed=installed, registered=registered) if self.statuses else "")
        missing = len(self.statuses) - installed
        self.toggle_btn.setVisible(bool(self.statuses) and missing > 0)
        self.toggle_btn.setEnabled(not self.query.strip())
        a11y.retext(self.toggle_btn, tr("cl.collapse", n=missing) if self.show_all else tr("cl.expand", n=missing))
        todo = self.pending_install_count()
        self.install_all_btn.setEnabled(todo > 0 and self.job is None)
        a11y.retext(self.install_all_btn, tr("cl.install_all", n=todo))

    def pending_install_count(self) -> int:
        """Clients found on this PC that still need the MCP entry or the P6 skills (the one-click install's work)."""
        offered = bool(skills.offered(*self.saved_tools(), skills.saved_config()))
        count = 0
        for st in self.statuses:
            if st.state == clients.NOT_INSTALLED:
                continue
            ad = clients.get(st.client)
            if (st.state in (clients.NOT_REGISTERED, clients.OUTDATED)
                    or (offered and ad.skills_dir() and st.skills in (clients.SKILLS_NONE, clients.SKILLS_OUTDATED))):
                count += 1
        return count

    def install_all(self) -> bool:
        """One-click install: every client found on this PC gets the PrimaPilot MCP entry and, when it reads a
        skills folder, the P6 skills (in the background; the page is scanned again when it ends)."""
        if self.job is not None:
            return False
        todo = self.pending_install_count()
        if not todo or not ask(self, tr("cl.install_all.title"), tr("cl.install_all.ask", n=todo)):
            return False
        profile, writes = self.saved_tools()
        try:
            http = self.target(dict(self.win.data))
        except credentials.SecretStoreError:
            http = None
        self.install_all_btn.setEnabled(False)
        self.job = start(Job(lambda: clients.install_all(profile, writes, http=http), self._installed_all))
        return True

    def _installed_all(self, res) -> None:
        self.job = None
        if isinstance(res, Exception):
            self.win.error(tr("cl.install_all.failed", err=res))
            self.rescan()
            return
        self.last_install_report = res
        mcp = sum(r["mcp"] in ("installed", "updated") for r in res)
        skills = sum(r["skills"] == "installed" for r in res)
        msg = tr("cl.install_all.done", clients=len(res), mcp=mcp, skills=skills)
        failed = [r for r in res if r["error"]]
        if failed:
            self.win.error(tr("cl.install_all.errors", names=", ".join(r["name"] for r in failed)))
        self.win.flash(msg)
        self.rescan()

    @staticmethod
    def _skills_cell(st) -> tuple[str, str]:
        """Short text and status level of the P6 skills column of a client row."""
        if st.state == clients.NOT_INSTALLED:
            return "-", "idle"
        if st.skills == clients.SKILLS_INSTALLED:
            return tr("cl.tbl.skills.installed"), "ok"
        if st.skills == clients.SKILLS_OUTDATED:
            return tr("cl.tbl.skills.outdated"), "warn"
        if st.skills == clients.SKILLS_NONE:
            return tr("cl.tbl.skills.none"), "idle"
        if clients.get(st.client).prompts_native:
            return tr("cl.tbl.skills.native"), "info"
        return "-", "idle"

    def selected(self) -> Optional[str]:
        rows = self.table.selectionModel().selectedRows()
        item = self.table.item(rows[0].row(), 0) if rows else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def select(self, client_id: str) -> None:
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).data(Qt.ItemDataRole.UserRole) == client_id:
                self.table.selectRow(row)
                return

    def status(self):
        cid = self.selected()
        return next((s for s in self.statuses if s.client == cid), None)

    def _show_selected(self) -> None:
        st = self.status()
        installed = bool(st and st.state != clients.NOT_INSTALLED)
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
        self.skill_buttons.setVisible(installed)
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
        kind = self.kind.currentData()
        port = int(self.win.data.get("http_port", 39217))
        if kind == "ai":
            self.text.setPlainText(self._ai_instruction(port))
            return
        token = None
        if kind == "http":  # the token this PC's HTTP server requires: shown by default, never a placeholder
            try:
                token = credentials.http_token(create=True)
            except credentials.SecretStoreError as e:
                self.win.error(tr("srv.token.error", err=e))
        self.text.setPlainText(clients.snippet(kind, port=port, token=token))

    def _ai_instruction(self, port: int) -> str:
        """The message for another AI agent: the connector in the transport this app uses, and the folder of
        exported P6 skills for the agent to install into its own skills directory (exported now)."""
        transport = self.win.data.get("transport") or "stdio"
        token = None
        if transport == "http":
            try:
                token = credentials.http_token(create=True)
            except credentials.SecretStoreError as e:
                self.win.error(tr("srv.token.error", err=e))
        try:
            exported = clients.export_skills()
        except OSError as e:
            self.win.error(tr("cl.ai.export_failed", err=e))
            exported = {"root": None, "written": []}
        return clients.agent_instruction(port=port, token=token, transport=transport,
                                         skills_root=exported["root"], skill_names=exported["written"])

    def copy_snippet(self) -> str:
        text = self.text.toPlainText()
        QGuiApplication.clipboard().setText(text)
        self.win.flash(tr("cl.snippet.copied"))
        return text
