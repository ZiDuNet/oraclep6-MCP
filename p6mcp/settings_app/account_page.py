"""Account authorization and subscription workspace."""

from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QCheckBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from p6mcp import commercial, credentials, i18n
from p6mcp.settings_app import a11y
from p6mcp.settings_app.common import Job, note, pill, start

_LEGACY_PLAN_NAMES = {"professional": "专业版", "ceshi": "测试版"}


def _identity(claims: dict) -> tuple[str, str]:
    """Resolve presentation fields while keeping old signed entitlements readable."""
    user = str(claims.get("display_name") or claims.get("email") or "").strip()
    code = str(claims.get("plan") or "").strip()
    plan = str(claims.get("plan_name") or _LEGACY_PLAN_NAMES.get(code, code) or "—").strip()
    return user, plan


def _metric(parent: QWidget, title: str) -> tuple[QFrame, QLabel, QLabel]:
    card = QFrame(parent)
    card.setProperty("accountMetric", True)
    card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    layout = QVBoxLayout(card)
    layout.setContentsMargins(18, 15, 18, 16)
    layout.setSpacing(7)
    heading = QLabel(title)
    heading.setObjectName("accountMetricTitle")
    layout.addWidget(heading)
    value = QLabel("—")
    value.setObjectName("accountMetricValue")
    layout.addWidget(value)
    detail = note()
    detail.setObjectName("accountMetricDetail")
    layout.addWidget(detail)
    return card, value, detail


class AccountPage(QWidget):
    """Sign in, inspect the entitlement and manage the connected account."""

    authorized = Signal()
    session_ended = Signal()

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.pending: Optional[dict] = None
        self.job: Optional[Job] = None
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._poll)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 8, 16)
        root.setSpacing(14)

        self.hero = QFrame()
        self.hero.setObjectName("accountHero")
        self.hero.setMaximumWidth(1080)
        hero = QVBoxLayout(self.hero)
        hero.setContentsMargins(28, 24, 28, 25)
        hero.setSpacing(11)
        eyebrow = QLabel("PRIMAPILOT  /  ACCOUNT & ENTITLEMENT")
        eyebrow.setObjectName("accountEyebrow")
        hero.addWidget(eyebrow)
        top = QHBoxLayout()
        top.setSpacing(18)
        title_col = QVBoxLayout()
        title_col.setSpacing(8)
        self.title = QLabel("登录 PrimaPilot")
        self.title.setObjectName("accountTitle")
        title_col.addWidget(self.title)
        self.user = QLabel()
        self.user.setTextFormat(Qt.TextFormat.PlainText)
        self.user.setObjectName("accountIdentity")
        self.user.setWordWrap(True)
        self.user.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        title_col.addWidget(self.user)
        top.addLayout(title_col, 1)
        self.state = a11y.live(QLabel())
        self.state.setWordWrap(True)
        self.state.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        top.addWidget(self.state, 0, Qt.AlignmentFlag.AlignTop)
        hero.addLayout(top)
        self.login_btn = QPushButton("通过浏览器安全登录")
        self.login_btn.setMinimumHeight(40)
        self.login_btn.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.login_btn.setProperty("primary", True)
        self.login_btn.clicked.connect(self.login)
        hero.addWidget(self.login_btn, 0, Qt.AlignmentFlag.AlignLeft)
        actions = QHBoxLayout()
        actions.setSpacing(9)
        self.account_btn = QPushButton("管理订阅与设备")
        self.account_btn.clicked.connect(self.open_account)
        self.logout_btn = QPushButton("退出登录")
        self.logout_btn.clicked.connect(self.logout)
        actions.addWidget(self.account_btn)
        actions.addWidget(self.logout_btn)
        actions.addStretch(1)
        hero.addLayout(actions)

        self.pending_panel = QFrame()
        self.pending_panel.setObjectName("accountPending")
        pending = QVBoxLayout(self.pending_panel)
        pending.setContentsMargins(18, 16, 18, 16)
        pending.setSpacing(8)
        pending_title = QLabel("浏览器授权")
        pending_title.setObjectName("accountPanelTitle")
        pending.addWidget(pending_title)
        self.code = QLabel()
        self.code.setObjectName("accountCode")
        self.code.setTextFormat(Qt.TextFormat.PlainText)
        self.code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.code.setWordWrap(True)
        pending.addWidget(self.code)
        self.pending_text = note("在浏览器中登录并确认授权，本页会自动完成验证。")
        pending.addWidget(self.pending_text)
        controls = QHBoxLayout()
        self.reopen = QPushButton("重新打开浏览器")
        self.reopen.clicked.connect(self.open_login)
        self.copy_link = QPushButton("复制登录链接")
        self.copy_link.clicked.connect(self.copy_login)
        self.cancel = QPushButton("取消登录")
        self.cancel.clicked.connect(self.cancel_login)
        controls.addWidget(self.reopen)
        controls.addWidget(self.copy_link)
        controls.addStretch(1)
        controls.addWidget(self.cancel)
        pending.addLayout(controls)
        self.pending_panel.hide()
        hero.addWidget(self.pending_panel)
        root.addWidget(self.hero)

        metrics = QHBoxLayout()
        metrics.setSpacing(12)
        auth_card, self.auth_value, self.auth_detail = _metric(self, "授权状态")
        plan_card, self.plan_value, self.plan_detail = _metric(self, "当前方案")
        data_card, self.data_value, self.data_detail = _metric(self, "数据边界")
        for card in (auth_card, plan_card, data_card):
            metrics.addWidget(card, 1)
        root.addLayout(metrics)

        # These are shortcut actions on the account page. Give them an
        # explicit parent so Qt never promotes the hidden buttons to
        # top-level windows before they are added to the page layout.
        self.database = QPushButton("连接 P6 数据", self)
        self.database.clicked.connect(lambda: self.win.open_page("nav.database"))
        self.clients = QPushButton("安装到 AI 客户端", self)
        self.clients.clicked.connect(lambda: self.win.open_page("nav.clients"))
        self.database.hide()
        self.clients.hide()

        privacy = note("P6 数据库、XER 文件和计划计算保留在本机。云端仅用于账号、订阅、技能和软件更新。")
        privacy.setObjectName("accountLocalNote")
        privacy.setMaximumWidth(1080)
        root.addWidget(privacy)

        # Source deployments can still configure a private service. Managed
        # installations never ask ordinary users to obtain a signing key.
        self.advanced_btn = QPushButton("服务连接设置")
        self.advanced_btn.setObjectName("advancedButton")
        self.advanced_btn.setMaximumWidth(1080)
        self.advanced_btn.setCheckable(True)
        self.advanced_btn.setChecked(False)
        self.advanced_btn.toggled.connect(self._show_advanced)
        root.addWidget(self.advanced_btn)
        self.advanced = QWidget()
        self.advanced.setMaximumWidth(1080)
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
        return [[self.login_btn, self.account_btn, self.logout_btn, self.reopen, self.copy_link, self.cancel,
                 self.advanced_btn, self.database, self.clients]]

    def _show_advanced(self, visible):
        self.advanced.setVisible(visible)
        a11y.retext(self.advanced_btn, i18n.tr("account.collapse" if visible else "account.connection"))

    def _apply_language(self):
        self._show_advanced(self.advanced_btn.isChecked())
        self.login_btn.setText(a11y.strip_amp(i18n.tr("account.browser")
                                              if i18n.tr("account.browser") != "account.browser"
                                              else i18n.tr("account.login")))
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
        self.title.setText("我的账号" if logged_in else "登录 PrimaPilot")
        self.login_btn.setVisible(not logged_in and (result.get("enabled", True) or commercial.managed()))
        self.logout_btn.setVisible(logged_in)
        self.account_btn.setVisible(logged_in)
        self.clients.setVisible(logged_in and hasattr(self.win, "open_page"))
        self.database.setVisible(logged_in and hasattr(self.win, "open_page"))
        if commercial.required() and hasattr(self.win, "status"):
            if logged_in and result.get("valid"):
                pill(self.win.status, "ok", "账号已登录")
            else:
                pill(self.win.status, "warn", "订阅已到期" if logged_in else "请先登录")
        if not result.get("enabled"):
            pill(self.state, "info", "本地模式")
            self.user.setText("当前使用本地功能，无需登录。\nP6 数据、XER 文件和计划计算均在本机处理。")
            self.auth_value.setText("本地模式")
            self.auth_detail.setText("未连接账号服务，本机功能可直接使用。")
            self.plan_value.setText("本地")
            self.plan_detail.setText("不受云端订阅限制。")
            self.data_value.setText("仅本机")
            self.data_detail.setText("计划数据不会因授权而上传。")
        elif not logged_in:
            pill(self.state, "info", "尚未授权")
            self.user.setText("登录后自动同步订阅权益与分组技能。\n请在浏览器中输入用户名和密码，然后核对授权码。")
            self.auth_value.setText("等待登录")
            self.auth_detail.setText("完成浏览器授权后即可进入主界面。")
            self.plan_value.setText("待验证")
            self.plan_detail.setText("登录后读取当前方案与有效期。")
            self.data_value.setText("保留在本机")
            self.data_detail.setText("账号服务只处理身份、订阅与更新。")
        elif result.get("mode") == "expired":
            user, plan = _identity(claims)
            pill(self.state, "warn", "订阅已到期 · 只读模式")
            self.user.setText(f"{user}\n续费后可恢复套餐内的写入功能。")
            self.auth_value.setText("已到期")
            self.auth_detail.setText("当前仅保留只读查询能力。")
            self.plan_value.setText(plan)
            self.plan_detail.setText(f"有效期至 {str(claims.get('subscription_expires_at', ''))[:10]}")
            self.data_value.setText("保留在本机")
            self.data_detail.setText("计划文件不会自动上传。")
        elif result.get("valid"):
            user, plan = _identity(claims)
            pill(self.state, "ok", "连接正常" + (" · 离线授权" if result.get("mode") == "offline" else ""))
            self.user.setText(f"{user}\n{plan}  ·  有效期至 "
                              f"{str(claims.get('subscription_expires_at', ''))[:10]}")
            self.auth_value.setText("已授权")
            self.auth_detail.setText("设备与当前账号绑定，连接状态正常。")
            self.plan_value.setText(plan or "—")
            self.plan_detail.setText(f"有效期至 {str(claims.get('subscription_expires_at', ''))[:10]}")
            self.data_value.setText("保留在本机")
            self.data_detail.setText("账号、订阅和更新由服务中心处理。")
            self.authorized.emit()
        else:
            pill(self.state, "warn", "需要重新验证")
            self.user.setText("请点击“登录”重新验证账号。\n云端无法验证时，可继续使用本地功能。")
            self.auth_value.setText("需验证")
            self.auth_detail.setText("重新登录以恢复受信任的连接。")
            self.plan_value.setText("—")
            self.plan_detail.setText("验证后读取方案信息。")
            self.data_value.setText("保留在本机")
            self.data_detail.setText("计划数据不会因登录自动上传。")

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
        self.deadline = time.monotonic() + int(result.get("expires_in", 600))
        self.login_btn.hide()
        self.account_btn.hide()
        self.logout_btn.hide()
        self.user.setText("在浏览器中登录，核对授权码并确认授权。完成后本页会自动进入工作台。")
        self.code.setText(f"授权码  {result.get('user_code', '')}")
        self.pending_panel.show()
        self.open_login()
        self.poll_timer.start(max(1, int(result.get("interval", 3))) * 1000)

    def open_login(self):
        if not self.pending:
            return
        if QDesktopServices.openUrl(QUrl(self.pending["verification_url"])):
            pill(self.state, "info", "等待浏览器确认")
        else:
            pill(self.state, "warn", "浏览器未打开，请复制登录链接并粘贴到浏览器地址栏。")

    def copy_login(self):
        if self.pending:
            QGuiApplication.clipboard().setText(self.pending["verification_url"])
            pill(self.state, "info", "已复制登录链接，请在浏览器打开。")

    def _finish(self):
        self.poll_timer.stop()
        self.pending = None
        self.code.clear()
        self.pending_panel.hide()
        self.login_btn.setEnabled(True)

    def cancel_login(self):
        self._finish()
        self.check_status()

    def _failed(self, error):
        self._finish()
        self.login_btn.show()
        self.user.setText("请按提示处理后重新登录。")
        if isinstance(error, (ConnectionError, TimeoutError)):
            text = f"无法连接 {commercial.url()}，请确认服务中心已启动。"
        elif isinstance(error, credentials.SecretStoreError):
            text = "无法访问 Windows 凭据管理器，请确认该服务可用。"
        elif isinstance(error, PermissionError):
            text = str(error)
        elif isinstance(error, FileNotFoundError):
            text = "缺少运行文件，请将便携版完整解压到一个新文件夹后重试。"
        else:
            text = "登录失败，请重新连接服务中心。"
        pill(self.state, "warn", text)

    def _poll(self):
        if self.job is None and self.pending is not None:
            if time.monotonic() >= self.deadline:
                self._failed(PermissionError("授权码已过期，请重新登录。"))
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
            pill(self.state, "warn", "连接暂时中断，正在自动重试…")
        else:
            self._failed(result)

    def logout(self):
        self.poll_timer.stop()
        commercial.logout()
        self.code.clear()
        self.check_status()
        if commercial.managed():
            self.session_ended.emit()

    def open_account(self):
        if commercial.url():
            QDesktopServices.openUrl(QUrl(commercial.url() + "/account"))
