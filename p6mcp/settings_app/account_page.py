"""Account sign-in. Cryptographic settings belong to the installed service profile."""

from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QCheckBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from p6mcp import commercial, credentials, i18n
from p6mcp.settings_app import a11y
from p6mcp.settings_app.common import Job, note, pill, start


class AccountPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.pending: Optional[dict] = None
        self.job: Optional[Job] = None
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._poll)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 8, 16)
        root.setSpacing(11)

        card = QFrame()
        card.setObjectName("accountCard")
        card.setFrameShape(QFrame.Shape.StyledPanel)
        card.setMaximumWidth(880)
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        body = QVBoxLayout(card)
        body.setContentsMargins(22, 19, 22, 19)
        body.setSpacing(10)
        self.title = QLabel("登录 P6 MCP")
        self.title.setObjectName("accountTitle")
        body.addWidget(self.title)
        self.state = a11y.live(QLabel())
        self.state.setWordWrap(True)
        body.addWidget(self.state, 0, Qt.AlignmentFlag.AlignLeft)
        self.user = QLabel()
        self.user.setTextFormat(Qt.TextFormat.PlainText)
        self.user.setObjectName("accountIdentity")
        self.user.setWordWrap(True)
        self.user.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.addWidget(self.user)
        self.login_btn = QPushButton("通过浏览器安全登录")
        self.login_btn.setMinimumHeight(36)
        self.login_btn.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.login_btn.setProperty("primary", True)
        self.login_btn.clicked.connect(self.login)
        body.addWidget(self.login_btn, 0, Qt.AlignmentFlag.AlignLeft)
        actions = QHBoxLayout()
        self.account_btn = QPushButton("管理订阅与设备")
        self.account_btn.clicked.connect(self.open_account)
        self.logout_btn = QPushButton("退出登录")
        self.logout_btn.clicked.connect(self.logout)
        actions.addWidget(self.account_btn)
        actions.addWidget(self.logout_btn)
        actions.addStretch(1)
        body.addLayout(actions)
        self.code = QLabel()
        self.code.setObjectName("accountTitle")
        self.code.setTextFormat(Qt.TextFormat.PlainText)
        self.code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.code.setWordWrap(True)
        self.code.hide()
        body.addWidget(self.code)
        controls = QHBoxLayout()
        self.reopen = QPushButton("重新打开浏览器")
        self.reopen.clicked.connect(self.open_login)
        self.copy_link = QPushButton("复制登录链接")
        self.copy_link.clicked.connect(self.copy_login)
        self.cancel = QPushButton("取消登录")
        self.cancel.clicked.connect(self.cancel_login)
        self.database = QPushButton("连接 P6 数据")
        self.database.clicked.connect(lambda: self.win.open_page("nav.database"))
        self.clients = QPushButton("安装到 AI 客户端")
        self.clients.clicked.connect(lambda: self.win.open_page("nav.clients"))
        for button in (self.reopen, self.copy_link, self.cancel, self.database, self.clients):
            button.hide()
            controls.addWidget(button)
        controls.addStretch(1)
        body.addLayout(controls)
        root.addWidget(card)
        privacy = note("P6 数据库、XER 文件和计算结果保留在本机。云端仅用于账号、订阅、技能和软件更新。")
        privacy.setObjectName("accountLocalNote")
        privacy.setMaximumWidth(880)
        root.addWidget(privacy)

        # Private deployments can still be configured from source. Ordinary
        # users never need to see or obtain an Ed25519 public key.
        self.advanced_btn = QPushButton("服务连接设置")
        self.advanced_btn.setObjectName("advancedButton")
        self.advanced_btn.setMaximumWidth(880)
        self.advanced_btn.setCheckable(True)
        self.advanced_btn.setChecked(False)
        self.advanced_btn.toggled.connect(self._show_advanced)
        root.addWidget(self.advanced_btn)
        self.advanced = QWidget()
        self.advanced.setMaximumWidth(880)
        form = QFormLayout(self.advanced)
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://p6.example.com")
        self.url.editingFinished.connect(self._save_url)
        form.addRow("服务地址", self.url)
        self.public_key = QPlainTextEdit()
        self.public_key.setMaximumHeight(90)
        self.public_key.setPlaceholderText("由私有化部署管理员提供的验签公钥")
        form.addRow("部署验签公钥", self.public_key)
        self.required = QCheckBox("使用云服务时要求登录")
        self.required.toggled.connect(self._save_required)
        form.addRow("登录策略", self.required)
        self.advanced.hide()
        root.addWidget(self.advanced)
        if commercial.managed():
            self.advanced_btn.hide()
            self.advanced.hide()
        root.addStretch(1)
        self.refresh()

    def access_keys(self):
        return [[self.login_btn, self.account_btn, self.logout_btn, self.advanced_btn]]

    def _show_advanced(self, visible):
        self.advanced.setVisible(visible)
        a11y.retext(self.advanced_btn, i18n.tr("account.collapse" if visible else "account.connection"))

    def _apply_language(self):
        self._show_advanced(self.advanced_btn.isChecked())
        self.login_btn.setText(a11y.strip_amp(i18n.tr("account.browser")
                               if i18n.tr("account.browser") != "account.browser" else i18n.tr("account.login")))
        self.logout_btn.setText(a11y.strip_amp(i18n.tr("account.logout")))
        self.account_btn.setText(a11y.strip_amp(i18n.tr("account.manage")))
        self.required.setText(i18n.tr("account.required"))

    def refresh(self):
        self._apply_language()
        if hasattr(self.win, "save_btn"):
            self.win._access_keys()
        self.url.setText(self.win.data.get("cloud_url") or "")
        self.public_key.setPlainText(self.win.data.get("cloud_entitlement_public_key") or "")
        self.required.blockSignals(True)
        self.required.setChecked(commercial.required(self.win.data))
        self.required.blockSignals(False)
        if self.job is None:
            self.check_status()

    def _save_url(self):
        self.win.set_data(dict(self.win.data, cloud_url=self.url.text().strip() or None,
                               cloud_entitlement_public_key=self.public_key.toPlainText().strip() or None))
        self.check_status()

    def _save_required(self, value):
        self.win.set_data(dict(self.win.data, cloud_login_required=bool(value)))

    def check_status(self):
        if self.job is None and not self.pending:
            self.login_btn.setEnabled(False)
            self.job = start(Job(commercial.status, self._status))

    def showEvent(self, event):
        super().showEvent(event)
        self.check_status()

    def _status(self, result):
        self.job = None
        self.login_btn.setEnabled(True)
        if not isinstance(result, dict):
            self._failed(result)
            return
        claims = result.get("claims") or {}
        logged_in = bool(claims and ((result.get("valid") and result.get("mode") in ("online", "offline"))
                                    or result.get("mode") == "expired"))
        self.title.setText("我的账号" if logged_in else "登录 P6 MCP")
        self.login_btn.setVisible(not logged_in and (result.get("enabled", True) or commercial.managed()))
        self.logout_btn.setVisible(logged_in)
        self.account_btn.setVisible(logged_in)
        self.clients.setVisible(logged_in)
        self.database.setVisible(logged_in)
        if commercial.required() and hasattr(self.win, 'status'):
            if logged_in and result.get('valid'):
                pill(self.win.status, 'ok', '账号已登录')
            else:
                pill(self.win.status, 'warn', '订阅已到期' if logged_in else '请先登录')
        if not result.get("enabled"):
            pill(self.state, "info", "本地开源模式")
            self.user.setText("当前使用本地功能，无需登录。\nP6 数据、XER 文件和计划计算均在本机处理。")
        elif not logged_in:
            pill(self.state, "info", "尚未登录")
            self.user.setText("登录后自动同步订阅权益与分组技能。\n请在浏览器中输入用户名和密码，然后核对授权码。")
        elif result.get("mode") == "expired":
            pill(self.state, "warn", "订阅已到期 · 只读模式")
            self.user.setText(f"{claims.get('email', '')}\n续费后可恢复套餐内的写入功能。")
        elif result.get("valid"):
            pill(self.state, "ok", "已登录" + (" · 离线授权" if result.get("mode") == "offline" else ""))
            plan = claims.get('plan', '')
            if plan == 'professional':
                plan = '专业版'
            self.user.setText(f"{claims.get('email', '')}\n{plan}  ·  有效期至 "
                              f"{str(claims.get('subscription_expires_at', ''))[:10]}")
        else:
            pill(self.state, "warn", "登录状态需要重新验证")
            self.user.setText("请点击“登录”重新验证账号。\n云端无法验证时，可继续使用本地开源功能。")

    def login(self):
        if self.job is not None or self.poll_timer.isActive():
            return
        if not commercial.url():
            self.state.setText("此安装包尚未配置服务中心。私有化部署请在“服务连接设置”中填写管理员提供的连接信息。")
            self.advanced_btn.show()
            self.advanced_btn.setChecked(True)
            return
        if not commercial.public_key():
            self.state.setText("此安装包的服务配置不完整，请联系软件提供方，无需自行查找验签公钥。")
            return
        if not commercial.managed():
            self.win.set_data(dict(self.win.data, cloud_url=commercial.url(),
                                   cloud_entitlement_public_key=commercial.public_key()))
            if not self.win.save():
                return
        self.login_btn.setEnabled(False)
        pill(self.state, "info", "正在连接服务中心…")
        self.job = start(Job(commercial.begin_login, self._login_started))

    def _login_started(self, result):
        self.job = None
        if not isinstance(result, dict):
            self._failed(result)
            return
        self.pending = result
        self.deadline = time.monotonic() + int(result.get('expires_in', 600))
        self.login_btn.hide()
        self.user.setText("在浏览器中登录，核对下方授权码并点击“确认授权”。本页会自动更新。")
        self.code.setText(f"授权码  {result.get('user_code', '')}")
        for widget in (self.code, self.reopen, self.copy_link, self.cancel):
            widget.show()
        self.open_login()
        self.poll_timer.start(max(1, int(result.get("interval", 3))) * 1000)

    def open_login(self):
        if not self.pending:
            return
        if QDesktopServices.openUrl(QUrl(self.pending['verification_url'])):
            pill(self.state, 'info', '等待浏览器确认')
        else:
            pill(self.state, 'warn', '浏览器未打开，请复制登录链接并粘贴到浏览器地址栏。')

    def copy_login(self):
        if self.pending:
            QGuiApplication.clipboard().setText(self.pending['verification_url'])
            pill(self.state, 'info', '已复制登录链接，请在浏览器打开。')

    def _finish(self):
        self.poll_timer.stop()
        self.pending = None
        self.code.clear()
        for widget in (self.code, self.reopen, self.copy_link, self.cancel):
            widget.hide()
        self.login_btn.setEnabled(True)

    def cancel_login(self):
        self._finish()
        self.check_status()

    def _failed(self, error):
        self._finish()
        self.login_btn.show()
        self.user.setText('请按提示处理后重新登录。')
        if isinstance(error, (ConnectionError, TimeoutError)):
            text = f'无法连接 {commercial.url()}，请确认服务中心已启动。'
        elif isinstance(error, credentials.SecretStoreError):
            text = '无法访问 Windows 凭据管理器，请确认该服务可用。'
        elif isinstance(error, PermissionError):
            text = str(error)
        elif isinstance(error, FileNotFoundError):
            text = '缺少运行文件，请将便携版完整解压到一个新文件夹后重试。'
        else:
            text = '登录失败，请重新连接服务中心。'
        pill(self.state, 'warn', text)

    def _poll(self):
        if self.job is None and self.pending is not None:
            if time.monotonic() >= self.deadline:
                self._failed(PermissionError('授权码已过期，请重新登录。'))
                return
            pending = self.pending
            self.cancel.setEnabled(False)
            self.job = start(Job(lambda: commercial.complete_login(pending), self._logged_in))

    def _logged_in(self, result):
        self.job = None
        self.cancel.setEnabled(True)
        if isinstance(result, dict) and result.get("sub"):
            self._finish()
            self.check_status()
        elif isinstance(result, PermissionError) and "authorization_pending" in str(result):
            return
        elif isinstance(result, (ConnectionError, TimeoutError)):
            pill(self.state, 'warn', '连接暂时中断，正在自动重试…')
        else:
            self._failed(result)

    def logout(self):
        self.poll_timer.stop()
        commercial.logout()
        self.code.clear()
        self.check_status()

    def open_account(self):
        if commercial.url():
            QDesktopServices.openUrl(QUrl(commercial.url() + "/account"))
