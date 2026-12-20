"""The commercial authorization screen shown before the main workspace."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMainWindow, QPushButton, QVBoxLayout, QWidget

from p6mcp import i18n
from p6mcp.settings_app import a11y, theme
from p6mcp.settings_app.account_page import AccountPage
from p6mcp.settings_app.tray import app_icon


class AuthorizationWindow(QMainWindow):
    """A focused first screen: the user signs in before the workspace is shown."""

    authorized = Signal()
    closed = Signal()

    def __init__(self, data: dict, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.data = dict(data)
        self.account: AccountPage | None = None
        self._accepted = False
        i18n.set_language(self.data.get("language", "zh"))
        self.setWindowTitle("PrimaPilot 授权")
        self.setWindowIcon(app_icon())
        self.setMinimumSize(820, 620)
        self.resize(1080, 760)
        self._build()

    def _build(self) -> None:
        root = QWidget()
        root.setObjectName("authorizationRoot")
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        brand = QFrame()
        brand.setObjectName("authorizationBrand")
        brand.setFixedWidth(340)
        left = QVBoxLayout(brand)
        left.setContentsMargins(38, 42, 34, 36)
        left.setSpacing(18)
        mark = QLabel()
        mark.setPixmap(app_icon().pixmap(54, 54))
        left.addWidget(mark)
        name = QLabel("PrimaPilot")
        name.setObjectName("authorizationName")
        left.addWidget(name)
        caption = QLabel("工程计划智能工作台")
        caption.setObjectName("authorizationCaption")
        left.addWidget(caption)
        left.addSpacing(24)
        headline = QLabel("让专业计划工作，\n从可信连接开始。")
        headline.setObjectName("authorizationHeadline")
        headline.setWordWrap(True)
        left.addWidget(headline)
        body = QLabel("登录后验证您的设备与订阅，安全同步账号权益、专业技能和版本更新。")
        body.setObjectName("authorizationBody")
        body.setWordWrap(True)
        left.addWidget(body)
        left.addStretch(1)
        local = QLabel("计划数据与工程文件保留在本机。\n仅账号、授权与更新需要连接服务中心。")
        local.setObjectName("authorizationFoot")
        local.setWordWrap(True)
        left.addWidget(local)
        outer.addWidget(brand)

        right = QFrame()
        right.setObjectName("authorizationPane")
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(46, 30, 46, 30)
        right_lay.setSpacing(16)
        top = QHBoxLayout()
        top.addStretch(1)
        self.close_btn = QPushButton("退出")
        self.close_btn.setObjectName("authorizationExit")
        self.close_btn.clicked.connect(self.close)
        top.addWidget(self.close_btn)
        right_lay.addLayout(top)
        right_lay.addStretch(1)
        self.account_host = QWidget()
        self.account_layout = QVBoxLayout(self.account_host)
        self.account_layout.setContentsMargins(0, 0, 0, 0)
        self.account_layout.setSpacing(0)
        right_lay.addWidget(self.account_host)
        right_lay.addStretch(1)
        footer = QLabel(f"PrimaPilot  ·  v{__import__('p6mcp').__version__}")
        footer.setObjectName("authorizationVersion")
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        right_lay.addWidget(footer)
        outer.addWidget(right, 1)
        self.setCentralWidget(root)
        theme.apply(root)
        self._install_account()
        a11y.tie_forms(root)

    def _install_account(self) -> None:
        # AccountPage only needs data/save/open_page from its host. The gate
        # deliberately supplies no navigation methods, so it cannot expose the workspace.
        host = _AuthorizationHost(self)
        page = AccountPage(host)
        page.gate_mode = True
        page.authorized.connect(self._accept)
        self.account = page
        self.account_layout.addWidget(page)
        page.setMinimumWidth(520)
        page.refresh()

    def _accept(self) -> None:
        if not self._accepted:
            self._accepted = True
            self.authorized.emit()
            self.close()

    def closeEvent(self, event):
        if self.account is not None:
            self.account.poll_timer.stop()
        self.closed.emit()
        super().closeEvent(event)


class _AuthorizationHost:
    """Narrow host adapter used by AccountPage while it lives in the gate."""

    def __init__(self, gate: AuthorizationWindow):
        self._gate = gate
        self.data = gate.data
        self.saved = None
        self.win = gate
        self.authorized = gate.authorized

    def set_data(self, data: dict) -> None:
        self.data = dict(data)
        self._gate.data = dict(data)

    def save(self) -> bool:
        return False

    def open_page(self, _key: str) -> None:
        return

    def error(self, _message: str) -> None:
        return

    def flash(self, _message: str) -> None:
        return
