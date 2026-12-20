"""Remote access through the bundled NPS client (NPC) and the user's HTTPS reverse proxy."""

from __future__ import annotations

import copy
import sqlite3
import time
from typing import Optional

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from p6mcp import config, credentials, runtime, settings_logic
from p6mcp.i18n import tr
from p6mcp.settings_app import a11y
from p6mcp.remote import WRITE_SCOPE, manage, resource_url
from p6mcp.remote.supervise import NPC_VKEY_KEY
from p6mcp.settings_app.common import Check, ask, group, note, pill


def _when(ts: Optional[int]) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else tr("remote.clients.never")


def remote_status(data: dict, st=None) -> tuple[str, str]:
    address = manage.public_address(data)
    if not data.get("remote_public_host"):
        return "idle", tr("remote.status.not_setup")
    if not data.get("remote_enabled"):
        return "idle", tr("remote.status.off")
    if st is None:
        f = runtime.read_status("remote")
        if f.get("state") == "running" and f.get("url") == resource_url(address):
            return "ok", tr("remote.status.ready", url=resource_url(address))
        if f.get("state") == "error":
            return "error", tr("remote.status.error", err=f.get("error") or "?")
        return "idle", tr("remote.status.no_tray")
    if st.state == "running":
        return "ok", tr("remote.status.running", url=resource_url(address))
    if st.state == "error":
        return "error", tr("remote.status.error", err=st.error or "?")
    if st.state == "disabled":
        return "warn", tr("remote.status.save_first")
    return "info", tr("remote.status.starting")


class RemotePage(QWidget):
    def __init__(self, win, show_section):
        super().__init__()
        self.win = win
        self.remote_state = None
        self.grants: list[dict] = []
        self.bearer = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.connection = QWidget()
        connection = QVBoxLayout(self.connection)
        connection.setContentsMargins(0, 0, 0, 0)
        self.access = QWidget()
        access = QVBoxLayout(self.access)
        access.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.connection)
        lay.addWidget(self.access)
        self.progress = a11y.live(note())
        self.progress.hide()
        lay.addWidget(self.progress)

        switches = QHBoxLayout()
        switches.setSpacing(24)
        self.enabled = Check(tr("remote.enabled"))
        self.enabled.toggled.connect(self._enabled)
        self.awake = Check(tr("remote.awake"))
        self.awake.toggled.connect(lambda on: self._set(remote_keep_awake=bool(on)))
        switches.addWidget(self.enabled)
        switches.addWidget(self.awake)
        self.status = a11y.live(QLabel())
        self.status.setWordWrap(True)
        switches.addWidget(self.status, 1)
        connection.addLayout(switches)

        box, sl = group(tr("remote.setup"))
        form = QFormLayout()
        self.server = QLineEdit()
        self.server.setReadOnly(True)
        self.server.setText(config.NPS_URL)
        form.addRow(tr("remote.nps.server"), self.server)
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText(tr("remote.token.placeholder"))
        a11y.name(self.token, tr("remote.nps.vkey"))
        vkey_row = QWidget()
        vkey_layout = QHBoxLayout(vkey_row)
        vkey_layout.setContentsMargins(0, 0, 0, 0)
        vkey_layout.addWidget(self.token, 1)
        self.reveal_token = QPushButton(tr("remote.nps.show_vkey"))
        self.reveal_token.setCheckable(True)
        self.reveal_token.toggled.connect(self._reveal_vkey)
        vkey_layout.addWidget(self.reveal_token)
        form.addRow(tr("remote.nps.vkey"), vkey_row)
        self.public_url = QLineEdit()
        self.public_url.setPlaceholderText(tr("remote.nps.placeholder", url=config.NPS_URL.rstrip("/")))
        a11y.name(self.public_url, tr("remote.nps.public_url"))
        form.addRow(tr("remote.nps.public_url"), self.public_url)
        sl.addLayout(form)
        sl.addWidget(note(tr("remote.nps.note")))
        self.proxy = note()
        sl.addWidget(self.proxy)
        sl.addWidget(note(tr("remote.nps.public_note")))
        brow = QHBoxLayout()
        self.setup_btn = QPushButton(tr("remote.setup.run"))
        self.setup_btn.clicked.connect(self.run_setup)
        self.setup_btn.setProperty("primary", True)
        self.remove_btn = QPushButton(tr("remote.setup.remove"))
        self.remove_btn.clicked.connect(self.run_remove)
        brow.addWidget(self.setup_btn)
        brow.addWidget(self.remove_btn)
        brow.addStretch(1)
        sl.addLayout(brow)
        connection.addWidget(box)

        box, al = group(tr("remote.address"))
        arow = QHBoxLayout()
        self.address = QLineEdit()
        self.address.setReadOnly(True)
        a11y.name(self.address, tr("remote.address"))
        self.copy_btn = QPushButton(tr("srv.address.copy"))
        self.copy_btn.clicked.connect(self._copy_address)
        self.manage_btn = QPushButton(tr("remote.bearer.manage"))
        self.manage_btn.clicked.connect(lambda: show_section("access"))
        arow.addWidget(self.address, 1)
        arow.addWidget(self.copy_btn)
        arow.addWidget(self.manage_btn)
        al.addLayout(arow)
        al.addWidget(note(tr("remote.about.what")))
        connection.addWidget(box)

        box, wl = group(tr("remote.access"))
        self.edits = Check(tr("remote.edits"))
        self.edits.toggled.connect(self._edits)
        self.files = Check(tr("remote.files"))
        self.files.toggled.connect(self._files)
        policies = QHBoxLayout()
        policies.setSpacing(24)
        policies.addWidget(self.edits)
        policies.addWidget(self.files)
        policies.addStretch(1)
        wl.addLayout(policies)
        wl.addWidget(note(tr("remote.edits.note")))
        wl.addWidget(note(tr("remote.files.note")))
        access.addWidget(box)

        box, tl = group(tr("remote.bearer.title"))
        self.bearer_status = a11y.live(note())
        tl.addWidget(self.bearer_status)
        actions = QHBoxLayout()
        self.bearer_edits = Check(tr("remote.bearer.edits"))
        self.issue_btn = QPushButton(tr("remote.bearer.issue"))
        self.issue_btn.setProperty("primary", True)
        self.issue_btn.clicked.connect(self.issue_bearer)
        self.copy_auth = QPushButton(tr("remote.bearer.copy"))
        self.copy_auth.clicked.connect(self.copy_bearer)
        self.copy_token = QPushButton(tr("remote.bearer.raw"))
        self.copy_token.clicked.connect(lambda: self.copy_bearer(raw=True))
        for w in (self.issue_btn, self.copy_auth, self.copy_token, self.bearer_edits):
            actions.addWidget(w)
        actions.addStretch(1)
        tl.addLayout(actions)
        tl.addWidget(note(tr("remote.bearer.note")))
        access.addWidget(box)

        box, cl = group(tr("remote.clients"))
        self.clients = QTableWidget(0, 4)
        self.clients.setHorizontalHeaderLabels([tr("remote.clients.app"), tr("remote.clients.approved"),
                                                tr("remote.clients.used"), tr("remote.clients.access")])
        self.clients.verticalHeader().setVisible(False)
        self.clients.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.clients.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.clients.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.clients.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.clients.itemSelectionChanged.connect(self._render_buttons)
        self.clients.setShowGrid(False)
        self.clients.setAlternatingRowColors(True)
        a11y.name(self.clients, tr("remote.clients"))
        cl.addWidget(self.clients)
        crow = QHBoxLayout()
        self.revoke_btn = QPushButton(tr("remote.clients.revoke"))
        self.revoke_btn.clicked.connect(self.revoke_selected)
        self.revoke_all_btn = QPushButton(tr("remote.clients.revoke_all"))
        self.revoke_all_btn.clicked.connect(self.revoke_all)
        self.reload_btn = QPushButton(tr("remote.clients.reload"))
        self.reload_btn.clicked.connect(self.load_clients)
        for b in (self.revoke_btn, self.revoke_all_btn, self.reload_btn):
            crow.addWidget(b)
        crow.addStretch(1)
        cl.addLayout(crow)
        cl.addWidget(note(tr("remote.clients.note")))
        access.addWidget(box)

    def access_keys(self) -> list[list[QWidget]]:
        return [[self.setup_btn, self.remove_btn, self.copy_btn, self.manage_btn, self.enabled, self.awake,
                 self.reveal_token], [self.issue_btn, self.copy_auth, self.copy_token, self.bearer_edits,
                 self.revoke_btn, self.revoke_all_btn, self.reload_btn, self.edits, self.files]]

    def show_section(self, key: str) -> None:
        self.connection.setVisible(key == "remote")
        self.access.setVisible(key == "access")
        self.progress.hide()
        if key != "remote":
            self.reveal_token.setChecked(False)
        if key == "access":
            self.load_clients()

    def update_port(self, port: int) -> None:
        self.proxy.setText(tr("remote.nps.proxy", port=port))

    def _copy_address(self) -> None:
        QGuiApplication.clipboard().setText(self.address.text())
        self.win.flash(tr("srv.address.copied"))

    def _reveal_vkey(self, reveal: bool) -> None:
        a11y.retext(self.reveal_token, tr("srv.token.hide") if reveal else tr("remote.nps.show_vkey"))
        if reveal and not self.token.text():
            try:
                saved = credentials.get(NPC_VKEY_KEY)
            except credentials.SecretStoreError as e:
                self._say(tr("remote.setup.failed", err=e), "error")
                saved = None
            if saved:
                self.token.setText(saved)
        self.token.setEchoMode(QLineEdit.EchoMode.Normal if reveal else QLineEdit.EchoMode.Password)

    def _set(self, **changes) -> None:
        if any(self.win.data.get(k) != v for k, v in changes.items()):
            self.win.set_data(dict(self.win.data, **changes))
        self._render()

    def commit(self, data: dict, keys) -> None:
        saved = copy.deepcopy(self.win.saved if self.win.saved is not None else self.win.data)
        saved.update({k: data.get(k) for k in keys})
        config.save(saved)
        self.win.saved = saved
        self.win.data = dict(self.win.data, **{k: data.get(k) for k in keys})
        self.win.disk = settings_logic.file_stamp()
        self.win.page_changed()

    def _can_commit(self) -> bool:
        if self.win.load_error:
            self._say(tr("app.broken.save_first"), "error")
            return False
        if self.win.disk == settings_logic.file_stamp():
            return True
        answer = self.win.ask_changed()
        if answer == "reload":
            self.win.reload()
        return answer == "overwrite"

    def refresh(self) -> None:
        d = self.win.data
        self.server.setText(config.NPS_URL)
        self.token.clear()
        self.reveal_token.setChecked(False)
        self.public_url.setText(d.get("remote_public_url") or "")
        for box, key, default in ((self.enabled, "remote_enabled", False), (self.edits, "remote_allow_writes", False),
                                  (self.files, "remote_allow_files", False), (self.awake, "remote_keep_awake", True)):
            box.blockSignals(True)
            box.setChecked(bool(d.get(key, default)))
            box.blockSignals(False)
        self._render()
        self.load_clients()

    def after_save(self) -> None:
        self._render()
        self._render_bearer()

    def _render(self) -> None:
        d = self.win.data
        set_up = bool(d.get("remote_public_host") and d.get("remote_nps_server") == config.NPS_BRIDGE)
        address = manage.public_address(d)
        a11y.retext(self.setup_btn, tr("remote.setup.repair") if set_up else tr("remote.setup.run"))
        self.remove_btn.setEnabled(bool(d.get('remote_public_host')))
        url = resource_url(address) if set_up else ""
        if self.address.text() != url:
            self.address.setText(url)
        self.copy_btn.setEnabled(set_up)
        self.manage_btn.setEnabled(set_up)
        for control in (self.enabled, self.edits, self.files, self.awake):
            control.setEnabled(set_up)
        level, text = remote_status(d, self.remote_state if getattr(self.win, "remote", None) is not None else None)
        if d.get("remote_nps_server") and not set_up:
            level, text = "warn", tr("remote.nps.changed")
        elif bool(d.get("remote_enabled")) != bool((self.win.saved or {}).get("remote_enabled")):
            level, text = "warn", tr("remote.status.save_first")
        pill(self.status, level, text)
        self._render_buttons()

    def _render_buttons(self) -> None:
        self.revoke_btn.setEnabled(bool(self.clients.selectedItems()))
        self.revoke_all_btn.setEnabled(bool(self.grants))

    def set_state(self, st) -> None:
        self.remote_state = st
        self._render()

    def _enabled(self, on: bool) -> None:
        if on and not self.win.data.get("remote_privacy_ack"):
            if not ask(self, tr("remote.privacy.title"), tr("remote.privacy.text"), warning=False):
                self.enabled.blockSignals(True)
                self.enabled.setChecked(False)
                self.enabled.blockSignals(False)
                return
            self._set(remote_privacy_ack=True)
        self._set(remote_enabled=bool(on))

    def _edits(self, on: bool) -> None:
        if on and not ask(self, tr("remote.edits.title"), tr("remote.edits.warn")):
            self.edits.blockSignals(True)
            self.edits.setChecked(False)
            self.edits.blockSignals(False)
            return
        self._set(remote_allow_writes=bool(on))
        self._render_bearer()

    def _files(self, on: bool) -> None:
        if on and not ask(self, tr("remote.files.title"), tr("remote.files.warn")):
            self.files.blockSignals(True)
            self.files.setChecked(False)
            self.files.blockSignals(False)
            return
        self._set(remote_allow_files=bool(on))

    def _say(self, text: str, level: Optional[str] = None) -> None:
        self.progress.setVisible(bool(text))
        if level:
            pill(self.progress, level, text)
        else:
            self.progress.setStyleSheet("")
            a11y.set_status(self.progress, text)

    def run_setup(self) -> None:
        if not self._can_commit():
            return
        server = config.NPS_BRIDGE
        vkey = self.token.text().strip()
        public_url = self.public_url.text().strip()
        if not vkey:
            try:
                vkey = credentials.get(NPC_VKEY_KEY) if server == self.win.data.get("remote_nps_server") else None
            except credentials.SecretStoreError as e:
                self._say(tr("remote.setup.failed", err=e), "error")
                return
        if not vkey:
            self._say(tr("remote.nps.vkey_missing"), "warn")
            return
        try:
            origin = manage.public_origin(public_url) or manage.nps_default_origin(server)
            if self.address.text() and self.address.text() != resource_url(origin) and self._store().grants():
                if not ask(self, tr("remote.address"), tr("remote.address.change")):
                    return
            data = manage.apply_setup(self.win.data, server, vkey, public_url,
                                      save=lambda d: self.commit(d, manage.NPC_CONFIG_KEYS))
            self._store().revoke_other_resources(resource_url(origin))
        except (ValueError, OSError, sqlite3.Error, credentials.SecretStoreError) as e:
            if manage.public_address(self.win.data) != self.address.text().removesuffix("/mcp"):
                self.refresh()
            self._say(tr("remote.setup.failed", err=e), "error")
            return
        self.refresh()
        self._say(tr("remote.setup.done", url=resource_url(manage.public_address(data))), "ok")
        if getattr(self.win, "remote", None) is not None:
            self.win.remote.restart()

    def run_remove(self) -> None:
        if not self.win.data.get("remote_public_host"):
            return
        if not self._can_commit() or not ask(self, tr("remote.remove.title"), tr("remote.remove.text")):
            return
        try:
            self._store().revoke_all()
            if self.win.remote is not None:
                self.win.remote.stop()
            manage.clear(self.win.data, save=lambda d: self.commit(d, ("remote_enabled", *manage.NPC_CONFIG_KEYS)))
        except (ValueError, OSError, sqlite3.Error, credentials.SecretStoreError) as e:
            self.refresh()
            self._say(tr("remote.setup.failed", err=e), "error")
            return
        self.refresh()
        self._say(tr("remote.remove.done"), "ok")

    def _store(self):
        from p6mcp.remote.store import Store
        return Store()

    def load_clients(self) -> None:
        selected = self.clients.currentRow()
        old_id = self.grants[selected]["id"] if 0 <= selected < len(self.grants) else None
        try:
            self.grants = self._store().grants() if self.win.data.get("remote_public_host") else []
        except Exception as e:
            self.grants = []
            self._say(tr("remote.clients.error", err=e), "error")
        self.clients.setRowCount(0)
        self.clients.setRowCount(len(self.grants))
        for r, g in enumerate(self.grants):
            access = tr("remote.clients.edit") if "p6:write" in g["scopes"] else tr("remote.clients.read")
            name = f"{g['client_name']} ({g['redirect_host']})" if g.get("redirect_host") else g["client_name"]
            for c, text in enumerate((name, _when(g["created"]), _when(g["last_used"]), access)):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.clients.setItem(r, c, item)
            if g["id"] == old_id:
                self.clients.selectRow(r)
        rows = max(1, min(3, len(self.grants)))
        self.clients.setFixedHeight(self.clients.horizontalHeader().sizeHint().height() +
                                    self.clients.verticalHeader().defaultSectionSize() * rows + 4)
        self._render_buttons()
        self.bearer = next((g for g in self.grants if g["via"] == "bearer" and g["resource"] == self.address.text()),
                           None)
        self._render_bearer()

    def _render_bearer(self) -> None:
        ready = bool(self.address.text())
        writable = ready and all(d.get("remote_allow_writes") and d.get("allow_writes")
                                 and d.get("tool_profile") == "full" for d in (self.win.saved or {}, self.win.data))
        self.bearer_edits.setEnabled(writable)
        if not writable:
            self.bearer_edits.setChecked(False)
        self.issue_btn.setEnabled(ready)
        a11y.retext(self.issue_btn, tr("remote.bearer.rotate") if self.bearer else tr("remote.bearer.issue"))
        token = None
        if self.bearer:
            try:
                token = self._store().saved_bearer(self.bearer["id"])
            except (OSError, sqlite3.Error, credentials.SecretStoreError) as e:
                self._say(tr("remote.clients.error", err=e), "error")
        if token:
            edits = WRITE_SCOPE in self.bearer["scopes"]
            scope = tr("remote.clients.edit") if edits else tr("remote.clients.read")
            if edits and not writable:
                scope = tr("remote.bearer.restricted")
            text = tr("remote.bearer.active", token=credentials.mask(token), scope=scope)
        elif self.bearer:
            text = tr("remote.bearer.missing")
        else:
            text = tr("remote.bearer.empty") if ready else tr("remote.bearer.setup")
        self.bearer_status.setText(text)
        self.copy_auth.setEnabled(bool(token))
        self.copy_token.setEnabled(bool(token))

    def issue_bearer(self) -> None:
        if not self.address.text() or not self._can_commit():
            return
        edits = self.bearer_edits.isChecked() and self.bearer_edits.isEnabled()
        if self.bearer or edits:
            scope = tr("remote.clients.edit") if edits else tr("remote.clients.read")
            if not ask(self, tr("remote.bearer.title"), tr("remote.bearer.confirm", scope=scope)):
                return
        try:
            self._store().issue_bearer(self.address.text(), edits=edits)
        except (OSError, sqlite3.Error, credentials.SecretStoreError) as e:
            self._say(tr("remote.clients.error", err=e), "error")
            return
        self.bearer_edits.setChecked(False)
        self.progress.hide()
        self.load_clients()
        self.win.flash(tr("remote.bearer.created"))

    def copy_bearer(self, *, raw: bool = False) -> None:
        try:
            token = self._store().saved_bearer(self.bearer["id"]) if self.bearer else None
        except (OSError, sqlite3.Error, credentials.SecretStoreError) as e:
            self._say(tr("remote.clients.error", err=e), "error")
            return
        if not token:
            self.load_clients()
            self._say(tr("remote.bearer.missing"), "warn")
            return
        QGuiApplication.clipboard().setText(token if raw else f"Bearer {token}")
        self.win.flash(tr("srv.token.copied") if raw else tr("remote.bearer.copied"))

    def _revoke(self, fn) -> None:
        try:
            fn(self._store())
        except Exception as e:
            self._say(tr("remote.clients.error", err=e), "error")
        self.load_clients()

    def revoke_selected(self) -> None:
        rows = {i.row() for i in self.clients.selectedItems()}
        if not rows:
            return
        g = self.grants[min(rows)]
        if ask(self, tr("remote.clients.revoke"), tr("remote.clients.revoke_ask", name=g["client_name"])):
            self._revoke(lambda s: s.revoke(g["id"]))

    def revoke_all(self) -> None:
        if self.grants and ask(self, tr("remote.clients.revoke_all"), tr("remote.clients.revoke_all_ask")):
            self._revoke(lambda s: s.revoke_all())
