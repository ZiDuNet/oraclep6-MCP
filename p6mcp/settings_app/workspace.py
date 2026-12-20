"""The home workspace: live setup state and direct routes to the next useful action."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from p6mcp import clients, config, settings_logic, skills
from p6mcp.i18n import tr
from p6mcp.settings_app import a11y
from p6mcp.settings_app.common import brand_pixmap, note, pill


def connection_ready(data: dict) -> bool:
    source = data.get("data_source", "database")
    if source == "xer":
        return bool(data.get("xer_files") and data.get("xer_confirmed"))
    if source == "eppm":
        return bool((settings_logic.find_eppm(data, data.get("eppm_active") or "") or {}).get("confirmed"))
    if source == "pmdb":
        return bool((settings_logic.find_pmdb(data, data.get("pmdb_active") or "") or {}).get("confirmed"))
    return bool(data.get("active_database") and settings_logic.find(data, data["active_database"]))


def source_name(data: dict) -> str:
    return tr("home.source." + data.get("data_source", "database"))


class DashboardPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.statuses = {}
        self.details = {}
        self.buttons = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 8, 12)
        layout.setSpacing(12)

        hero = QFrame()
        hero.setObjectName("homeHero")
        row = QHBoxLayout(hero)
        row.setContentsMargins(24, 20, 24, 20)
        row.setSpacing(26)
        text = QVBoxLayout()
        eyebrow = QLabel(tr("home.eyebrow"))
        eyebrow.setObjectName("homeEyebrow")
        eyebrow.setVisible(False)
        text.addWidget(eyebrow)
        title = QLabel(tr("home.title"))
        title.setObjectName("homeTitle")
        title.setWordWrap(True)
        text.addWidget(title)
        subtitle = note(tr("home.intro"))
        subtitle.setObjectName("homeIntro")
        subtitle.setMaximumWidth(720)
        text.addWidget(subtitle)
        actions = QHBoxLayout()
        self.wizard_btn = QPushButton(tr("home.wizard"))
        self.wizard_btn.setProperty("primary", True)
        self.wizard_btn.clicked.connect(win.open_wizard)
        self.guide_btn = QPushButton(tr("home.guide"))
        self.guide_btn.clicked.connect(lambda: win.open_page("nav.instructions"))
        actions.addWidget(self.wizard_btn)
        actions.addWidget(self.guide_btn)
        actions.addStretch(1)
        text.addLayout(actions)
        text.addSpacing(4)
        row.addLayout(text, 1)
        logo = QLabel()
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pm = brand_pixmap("p6mcp-lockup-on-dark", 58, self.devicePixelRatioF())
        if pm is not None:
            logo.setPixmap(pm)
            logo.setMinimumWidth(min(310, pm.width()))
        logo.setVisible(pm is not None)
        row.addWidget(logo)
        layout.addWidget(hero)
        self.hero = hero
        self.hero_logo = logo

        section_title = QLabel(tr("home.next.title"))
        section_title.setObjectName("homeSectionTitle")
        layout.addWidget(section_title)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        for index, (key, target) in enumerate((("source", "nav.database"), ("clients", "nav.clients"),
                                               ("skills", "nav.skills"), ("service", "nav.server"))):
            card = QFrame()
            card.setProperty("card", True)
            box = QVBoxLayout(card)
            box.setContentsMargins(16, 13, 16, 13)
            box.setSpacing(7)
            heading = QHBoxLayout()
            number = QLabel(f"{index + 1:02d}")
            number.setObjectName("stepNumber")
            number.setAlignment(Qt.AlignmentFlag.AlignCenter)
            number.setFixedSize(28, 24)
            heading.addWidget(number)
            label = QLabel(tr("home.card." + key))
            label.setObjectName("cardTitle")
            heading.addWidget(label)
            heading.addStretch(1)
            state = a11y.live(QLabel())
            state.setWordWrap(True)
            heading.addWidget(state)
            box.addLayout(heading)
            detail = note("")
            detail.setMinimumHeight(self.fontMetrics().height() * 2)
            box.addWidget(detail, 1)
            button = QPushButton(tr("home.open." + key))
            button.setProperty("secondary", True)
            button.clicked.connect(lambda _checked=False, page=target: self.win.open_page(page))
            box.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
            self.statuses[key] = state
            self.details[key] = detail
            self.buttons[key] = button
            grid.addWidget(card, index // 2, index % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        self.status_grid = grid

        capabilities = note(tr("home.capabilities.text"))
        capabilities.setObjectName("homeCapability")
        layout.addWidget(capabilities)
        layout.addStretch(1)
        self._narrow = None
        self._show_logo = None
        self._sync_layout()
        self.refresh()
        ordered = [self.wizard_btn, self.guide_btn, *self.buttons.values()]
        for previous, following in zip(ordered, ordered[1:], strict=False):
            QWidget.setTabOrder(previous, following)

    def access_keys(self):
        return [[self.wizard_btn, self.guide_btn, *self.buttons.values()]]

    def _sync_layout(self) -> None:
        narrow = self.width() < 680
        show_logo = not narrow and self.width() >= 1020
        columns = 1 if narrow else 2
        if self._narrow != columns:
            self._narrow = columns
            for index, key in enumerate(("source", "clients", "skills", "service")):
                card = self.buttons[key].parentWidget()
                self.status_grid.addWidget(card, index // columns, index % columns)
        if self._show_logo != show_logo:
            self.hero_logo.setVisible(show_logo)
            self._show_logo = show_logo

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_layout()

    def refresh(self) -> None:
        ready = connection_ready(self.win.data)
        pill(self.statuses["source"], "ok" if ready else "warn",
             tr("home.ready") if ready else tr("home.action.required"))
        self.details["source"].setText(tr("home.source.ready" if ready else "home.source.missing",
                                         source=source_name(self.win.data)))

        installed = [s for s in self.win.client_statuses if s.state != clients.NOT_INSTALLED]
        configured = [s for s in installed if s.state == clients.REGISTERED]
        client_ready = bool(configured)
        pill(self.statuses["clients"], "ok" if client_ready else "info",
             tr("home.ready") if client_ready else tr("home.action.required"))
        self.details["clients"].setText(tr("home.clients.detail", configured=len(configured), found=len(installed)))

        offered = skills.offered(*skills.tool_settings(self.win.data), self.win.data)
        synced = [s for s in installed if s.skills == clients.SKILLS_INSTALLED]
        pill(self.statuses["skills"], "ok" if synced else "info",
             tr("home.skill.count", n=len(offered)))
        self.details["skills"].setText(tr("home.skills.detail", synced=len(synced), found=len(installed)))

        data = self.win.data
        local = config.local_http_enabled(data.get("transport", "stdio"))
        remote = data.get("remote_enabled") and data.get("remote_privacy_ack") and data.get("remote_public_host")
        if remote:
            label = tr("home.service.shared") if local else tr("nav.remote")
            detail = "both" if local else "remote"
        else:
            label = tr("home.service.local")
            detail = "http" if local else "stdio"
        pill(self.statuses["service"], "ok", label)
        self.details["service"].setText(tr("home.service." + detail, port=data.get("http_port", 39217)))
