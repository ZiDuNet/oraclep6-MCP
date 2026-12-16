"""Remote access through the bundled NPS client (NPC) and the user's HTTPS reverse proxy."""

from __future__ import annotations

import copy
import time
from typing import Optional

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from p6mcp import config, credentials, runtime, settings_logic
from p6mcp.i18n import tr
from p6mcp.settings_app import a11y
from p6mcp.remote import resource_url
from p6mcp.remote import manage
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
        if f.get("state") == "running":
            return "ok", tr("remote.status.running", url=resource_url(address))
        return "idle", tr("remote.status.no_tray")
    if st.state == "running":
        return "ok", tr("remote.status.running", url=resource_url(address))
    if st.state == "error":
        return "error", tr("remote.status.error", err=st.error or "?")
    if st.state == "disabled":
        return "warn", tr("remote.status.save_first")
    return "info", tr("remote.status.starting")


class RemotePage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.remote_state = None
        lay = QVBoxLayout(self)

        box, bl = group(tr("remote.about"))
        bl.addWidget(note(tr("remote.about.what")))
        bl.addWidget(note(tr("remote.about.privacy")))
        lay.addWidget(box)

        box, sl = group(tr("remote.setup"))
        form = QFormLayout()
        self.server = QLineEdit()
        self.server.setPlaceholderText("nps.example.com:8024")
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
        self.public_url.setPlaceholderText("https://p6.example.com")
        a11y.name(self.public_url, tr("remote.nps.public_url"))
        form.addRow(tr("remote.nps.public_url"), self.public_url)
        sl.addLayout(form)
        sl.addWidget(note(tr("remote.nps.note")))
        sl.addWidget(note(tr("remote.nps.proxy", port=self.win.data.get("remote_port", 39218))))
        sl.addWidget(note(tr("remote.nps.public_note")))
        brow = QHBoxLayout()
        self.setup_btn = QPushButton(tr("remote.setup.run"))
        self.setup_btn.clicked.connect(self.run_setup)
        self.remove_btn = QPushButton(tr("remote.setup.remove"))
        self.remove_btn.clicked.connect(self.run_remove)
        brow.addWidget(self.setup_btn)
        brow.addWidget(self.remove_btn)
        brow.addStretch(1)
        sl.addLayout(brow)
        self.progress = a11y.live(note())
        sl.addWidget(self.progress)
        lay.addWidget(box)

        box, al = group(tr("remote.address"))
        arow = QHBoxLayout()
        self.address = QLineEdit()
        self.address.setReadOnly(True)
        a11y.name(self.address, tr("remote.address"))
        self.copy_btn = QPushButton(tr("common.copy"))
        self.copy_btn.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.address.text()))
        arow.addWidget(self.address, 1)
        arow.addWidget(self.copy_btn)
        al.addLayout(arow)
        al.addWidget(note(tr("remote.howto.claude")))
        al.addWidget(note(tr("remote.howto.chatgpt")))
        lay.addWidget(box)

        box, wl = group(tr("remote.access"))
        self.enabled = Check(tr("remote.enabled"))
        self.enabled.toggled.connect(self._enabled)
        self.edits = Check(tr("remote.edits"))
        self.edits.toggled.connect(self._edits)
        self.files = Check(tr("remote.files"))
        self.files.toggled.connect(self._files)
        self.awake = Check(tr("remote.awake"))
        self.awake.toggled.connect(lambda on: self._set(remote_keep_awake=bool(on)))
        for w in (self.enabled, self.edits, self.files, self.awake):
            wl.addWidget(w)
        wl.addWidget(note(tr("remote.edits.note")))
        wl.addWidget(note(tr("remote.files.note")))
        lay.addWidget(box)

        box, cl = group(tr("remote.clients"))
        self.clients = QTableWidget(0, 4)
        self.clients.setHorizontalHeaderLabels([tr("remote.clients.app"), tr("remote.clients.approved"),
                                                tr("remote.clients.used"), tr("remote.clients.access")])
        self.clients.verticalHeader().setVisible(False)
        self.clients.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.clients.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.clients.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.clients.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.clients.horizontalHeader().setStretchLastSection(True)
        self.clients.itemSelectionChanged.connect(self._render_buttons)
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
        lay.addWidget(box)

        box, tl = group(tr("remote.status"))
        self.status = a11y.live(QLabel())
        self.status.setWordWrap(True)
        tl.addWidget(self.status)
        lay.addWidget(box)
        lay.addStretch(1)
        self.grants: list[dict] = []
        self.refresh()

    def access_keys(self) -> list[list[QWidget]]:
        return [[self.setup_btn, self.remove_btn, self.copy_btn, self.enabled, self.edits, self.files, self.awake,
                 self.revoke_btn, self.revoke_all_btn, self.reload_btn, self.server, self.token, self.public_url]]

    def _reveal_vkey(self, reveal: bool) -> None:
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
        self.refresh()

    def refresh(self) -> None:
        d = self.win.data
        self.server.setText(d.get("remote_nps_server") or "")
        self.public_url.setText(d.get("remote_public_url") or "")
        for box, key, default in ((self.enabled, "remote_enabled", False), (self.edits, "remote_allow_writes", False),
                                  (self.files, "remote_allow_files", False), (self.awake, "remote_keep_awake", True)):
            box.blockSignals(True)
            box.setChecked(bool(d.get(key, default)))
            box.blockSignals(False)
        self.load_clients()
        self._render()

    def _render(self) -> None:
        d = self.win.data
        set_up = bool(d.get("remote_public_host") and d.get("remote_nps_server"))
        address = manage.public_address(d)
        a11y.retext(self.setup_btn, tr("remote.setup.repair") if set_up else tr("remote.setup.run"))
        self.remove_btn.setEnabled(set_up)
        self.address.setText(resource_url(address) if set_up else "")
        self.copy_btn.setEnabled(set_up)
        for control in (self.enabled, self.edits, self.files, self.awake):
            control.setEnabled(set_up)
        level, text = remote_status(d, self.remote_state if getattr(self.win, "remote", None) is not None else None)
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

    def _files(self, on: bool) -> None:
        if on and not ask(self, tr("remote.files.title"), tr("remote.files.warn")):
            self.files.blockSignals(True)
            self.files.setChecked(False)
            self.files.blockSignals(False)
            return
        self._set(remote_allow_files=bool(on))

    def _say(self, text: str, level: Optional[str] = None) -> None:
        if level:
            pill(self.progress, level, text)
        else:
            self.progress.setStyleSheet("")
            a11y.set_status(self.progress, text)

    def run_setup(self) -> None:
        server = self.server.text().strip().lower()
        vkey = self.token.text().strip()
        public_url = self.public_url.text().strip()
        if not config.nps_server_ok(server):
            self._say(tr("remote.nps.server_bad"), "warn")
            return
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
            data = manage.apply_setup(self.win.data, server, vkey, public_url)
        except (ValueError, credentials.SecretStoreError) as e:
            self._say(tr("remote.setup.failed", err=e), "error")
            return
        self.token.clear()
        self.reveal_token.setChecked(False)
        self.commit(data, manage.NPC_CONFIG_KEYS)
        self._say(tr("remote.setup.done", url=resource_url(manage.public_address(data))), "ok")
        if getattr(self.win, "remote", None) is not None:
            self.win.remote.restart()

    def run_remove(self) -> None:
        if not self.win.data.get("remote_public_host"):
            return
        if not ask(self, tr("remote.remove.title"), tr("remote.remove.text")):
            return
        if getattr(self.win, "remote", None) is not None:
            self.win.remote.stop()
        self._revoke(lambda s: s.revoke_all())
        self.commit(manage.clear(self.win.data), ("remote_enabled", *manage.NPC_CONFIG_KEYS))
        self.token.clear()
        self._say(tr("remote.remove.done"), "ok")

    def _store(self):
        from p6mcp.remote.store import Store
        return Store()

    def load_clients(self) -> None:
        try:
            self.grants = self._store().grants() if self.win.data.get("remote_public_host") else []
        except Exception as e:
            self.grants = []
            self._say(tr("remote.clients.error", err=e), "error")
        self.clients.setRowCount(len(self.grants))
        for r, g in enumerate(self.grants):
            access = tr("remote.clients.edit") if "p6:write" in g["scopes"] else tr("remote.clients.read")
            name = f"{g['client_name']} ({g['redirect_host']})" if g.get("redirect_host") else g["client_name"]
            for c, text in enumerate((name, _when(g["created"]), _when(g["last_used"]), access)):
                self.clients.setItem(r, c, QTableWidgetItem(text))
        self._render_buttons()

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
