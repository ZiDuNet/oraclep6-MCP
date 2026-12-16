"""A repeatable setup wizard which drives the application's existing configuration pages."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QButtonGroup, QDialog, QHBoxLayout, QLabel, QPushButton, QStackedWidget, QVBoxLayout,
                               QWidget)

from p6mcp import clients, i18n, skills
from p6mcp.i18n import tr
from p6mcp.settings_app import a11y
from p6mcp.settings_app.clients_page import ClientsPage
from p6mcp.settings_app.common import group, note, pill
from p6mcp.settings_app.pages import DatabasePage
from p6mcp.settings_app.workspace import connection_ready, source_name
from p6mcp.settings_app import theme


class SetupWizard(QDialog):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.setParent(win, Qt.WindowType.Dialog)
        self.setWindowTitle(tr("app.wizard"))
        self.setModal(True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(820, 680)
        self.setObjectName("settingsRoot")
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft if i18n.is_rtl() else Qt.LayoutDirection.LeftToRight)
        self.step = 0
        self.furthest = 0
        self.step_buttons = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 12, 16)
        layout.setSpacing(18)
        layout.addWidget(note(tr("wizard.intro")))

        steps = QHBoxLayout()
        steps.setSpacing(8)
        for index in range(4):
            button = QPushButton()
            button.setProperty("wizardStep", True)
            button.clicked.connect(lambda _checked=False, value=index: self.go(value))
            steps.addWidget(button, 1)
            self.step_buttons.append(button)
        layout.addLayout(steps)

        self.stack = QStackedWidget()
        self.pages = [self._connection(), self._clients(), self._skills(), self._finish()]
        for page in self.pages:
            self.stack.addWidget(page)
        layout.addWidget(self.stack, 1)

        controls = QHBoxLayout()
        self.back_btn = QPushButton(tr("wizard.back"))
        self.back_btn.clicked.connect(lambda: self.go(self.step - 1))
        self.next_btn = QPushButton(tr("wizard.next"))
        self.next_btn.setProperty("primary", True)
        self.next_btn.clicked.connect(self.next)
        self.close_btn = QPushButton(tr("wizard.close"))
        self.close_btn.clicked.connect(self.accept)
        controls.addWidget(self.close_btn)
        controls.addStretch(1)
        controls.addWidget(self.back_btn)
        controls.addWidget(self.next_btn)
        layout.addLayout(controls)
        self.go(0)
        theme.apply(self)
        from p6mcp.settings_app.cards import primary
        for button in (self.next_btn, self.save_btn, self.source_open, self.client_open, self.skill_open):
            primary(button)
        a11y.give_keys([self.next_btn, self.back_btn, self.close_btn, self.source_open, self.client_open,
                        self.client_register, self.skill_open, self.skill_install, self.save_btn,
                        *self.sources.values()],
                       set())
        a11y.tie_forms(self)

    def _step_page(self, key: str):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(14)
        box, body = group(tr("wizard." + key + ".title"))
        body.addWidget(note(tr("wizard." + key + ".text")))
        status = a11y.live(QLabel())
        status.setWordWrap(True)
        body.addWidget(status)
        layout.addWidget(box)
        return page, layout, body, status

    def _connection(self):
        page, layout, _body, self.source_state = self._step_page("source")
        box, choices = group(tr("wizard.source.choose"))
        self.sources = {}
        buttons = QButtonGroup(self)
        for key in ("database", "eppm", "xer", "pmdb"):
            from p6mcp.settings_app.common import Radio
            radio = Radio(tr("db.source." + key))
            radio.setProperty("source", key)
            radio.clicked.connect(lambda _checked=False, source=key: self._choose_source(source))
            buttons.addButton(radio)
            choices.addWidget(radio)
            self.sources[key] = radio
        layout.addWidget(box)
        self.source_open = QPushButton(tr("wizard.source.open"))
        self.source_open.setProperty("primary", True)
        self.source_open.clicked.connect(self._open_source)
        layout.addWidget(self.source_open, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch(1)
        return page

    def _clients(self):
        page, layout, _body, self.client_state = self._step_page("clients")
        row = QHBoxLayout()
        self.client_open = QPushButton(tr("wizard.clients.open"))
        self.client_open.setProperty("primary", True)
        self.client_open.clicked.connect(lambda: self.win.open_page("nav.clients"))
        self.client_register = QPushButton(tr("wizard.clients.register"))
        self.client_register.clicked.connect(self._register)
        row.addWidget(self.client_open)
        row.addWidget(self.client_register)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(note(tr("wizard.clients.note")))
        layout.addStretch(1)
        return page

    def _skills(self):
        page, layout, _body, self.skill_state = self._step_page("skills")
        row = QHBoxLayout()
        self.skill_open = QPushButton(tr("wizard.skills.open"))
        self.skill_open.setProperty("primary", True)
        self.skill_open.clicked.connect(self._open_skills)
        self.skill_install = QPushButton(tr("wizard.skills.install"))
        self.skill_install.clicked.connect(self._install)
        self.skill_install.setProperty("primary", True)
        row.addWidget(self.skill_open)
        row.addWidget(self.skill_install)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(note(tr("wizard.skills.note")))
        layout.addStretch(1)
        return page

    def _finish(self):
        page, layout, body, self.finish_state = self._step_page("finish")
        self.summary = note("")
        body.addWidget(self.summary)
        self.save_btn = QPushButton(tr("wizard.finish.save"))
        self.save_btn.setProperty("primary", True)
        self.save_btn.clicked.connect(self._save)
        body.addWidget(self.save_btn, 0, Qt.AlignmentFlag.AlignLeft)
        body.addWidget(note(tr("wizard.finish.note")))
        layout.addStretch(1)
        return page

    def access_keys(self):
        return [[*self.step_buttons, self.back_btn, self.next_btn, self.close_btn],
                [self.source_open, self.client_open, self.client_register],
                [self.skill_open, self.skill_install, self.save_btn]]

    def _choose_source(self, source):
        self.win.set_data(dict(self.win.data, data_source=source))
        self.win.page(DatabasePage).refresh()
        self.refresh()

    def _open_source(self):
        self.accept()
        self.win.open_page("nav.database")

    def _selected_client(self):
        page = self.win.page(ClientsPage)
        current = page.status()
        if current is not None and current.state != clients.NOT_INSTALLED:
            return current
        return next((s for s in page.statuses if s.state != clients.NOT_INSTALLED), None)

    def _register(self):
        status = self._selected_client()
        if status is None:
            self.accept()
            self.win.open_page("nav.clients")
            return
        page = self.win.page(ClientsPage)
        page.select(status.client)
        if page.register():
            pill(self.client_state, "ok", tr("wizard.clients.registered", name=status.name))
        self.refresh()

    def _open_skills(self):
        self.accept()
        self.win.open_page("nav.skills")

    def _install(self):
        status = self._selected_client()
        if status is None:
            self.accept()
            self.win.open_page("nav.clients")
            return
        page = self.win.page(ClientsPage)
        page.select(status.client)
        if page.skill_btn.isVisible() and page.skill_btn.isEnabled() and page.install_skills():
            pill(self.skill_state, "ok", tr("wizard.skills.installed", name=status.name))
        else:
            self.accept()
            self.win.open_page("nav.clients")
        self.refresh()

    def _save(self):
        if self.win.save():
            pill(self.finish_state, "ok", tr("wizard.finish.saved"))
            self.refresh()

    def go(self, step: int):
        self.step = max(0, min(step, 3))
        self.furthest = max(self.furthest, self.step)
        self.win._wizard_step = self.step
        self.stack.setCurrentIndex(self.step)
        self.back_btn.setEnabled(self.step > 0)
        self.next_btn.setVisible(self.step < 3)
        self.refresh()

    def next(self):
        self.go(self.step + 1)

    def refresh(self):
        for index, button in enumerate(self.step_buttons):
            button.setText(tr("wizard.step." + str(index)))
            button.setEnabled(index <= self.furthest)
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            button.setProperty("active", index == self.step)
            button.style().unpolish(button)
            button.style().polish(button)
        source = self.win.data.get("data_source", "database")
        self.sources[source].setChecked(True)
        ready = connection_ready(self.win.data)
        pill(self.source_state, "ok" if ready else "info",
             tr("wizard.source.ready", source=source_name(self.win.data)) if ready else tr("wizard.source.pending"))
        selected = self._selected_client()
        registered = selected is not None and selected.state == clients.REGISTERED
        pill(self.client_state, "ok" if registered else "info",
             tr("wizard.clients.ready", name=selected.name) if registered else tr("wizard.clients.pending"))
        self.client_register.setEnabled(selected is not None and selected.state in
                                         (clients.NOT_REGISTERED, clients.OUTDATED))
        offered = skills.offered(*skills.tool_settings(self.win.data), self.win.data)
        synced = selected is not None and selected.skills == clients.SKILLS_INSTALLED
        pill(self.skill_state, "ok" if synced else "info",
             tr("wizard.skills.ready", name=selected.name, n=len(offered)) if synced else
             tr("wizard.skills.pending", n=len(offered)))
        self.skill_install.setEnabled(selected is not None)
        pill(self.finish_state, "ok" if not self.win.dirty() else "warn",
             tr("app.saved") if not self.win.dirty() else tr("app.unsaved"))
        self.save_btn.setEnabled(self.win.dirty() and not self.win.load_error)
        self.summary.setText(tr("wizard.finish.summary", source=source_name(self.win.data),
                                client=selected.name if selected is not None else tr("wizard.none"),
                                skills=len(offered)))
