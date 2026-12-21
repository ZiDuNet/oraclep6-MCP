"""Remote access through the bundled NPS client and the user's HTTPS reverse proxy."""

from __future__ import annotations

import copy
import sqlite3
from typing import Optional

from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from p6mcp import config, credentials, runtime, settings_logic
from p6mcp.i18n import tr
from p6mcp.remote import manage
from p6mcp.settings_app import a11y
from p6mcp.settings_app.common import Check, ask, group, note, pill


def remote_status(data: dict, st=None) -> tuple[str, str]:
    if not data.get("remote_public_host"):
        return "idle", tr("remote.status.not_setup")
    if not data.get("remote_enabled"):
        return "idle", tr("remote.status.off")
    if st is None:
        f = runtime.read_status("remote")
        if f.get("state") == "running":
            return "ok", tr("remote.status.running_plain")
        if f.get("state") == "error":
            return "error", tr("remote.status.error", err=f.get("error") or "?")
        return "idle", tr("remote.status.no_tray")
    if st.state == "running":
        return "ok", tr("remote.status.running_plain")
    if st.state == "error":
        return "error", tr("remote.status.error", err=st.error or "?")
    if st.state == "disabled":
        return "warn", tr("remote.status.save_first")
    return "info", tr("remote.status.starting")


class RemotePage(QWidget):
    """One compact page: connection, status and the two remote permissions."""

    def __init__(self, win, show_section):
        super().__init__()
        self.win = win
        self.remote_state = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)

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
        lay.addLayout(switches)

        box, sl = group(tr("remote.setup"))
        sl.addWidget(note(tr("remote.nps.proxy", port=win.data.get("http_port", 39217))))
        form = QFormLayout()
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText(tr("remote.nps.command_placeholder"))
        a11y.name(self.token, tr("remote.nps.quickcommand"))
        vkey_row = QWidget()
        vkey_layout = QHBoxLayout(vkey_row)
        vkey_layout.setContentsMargins(0, 0, 0, 0)
        vkey_layout.addWidget(self.token, 1)
        self.reveal_token = QPushButton(tr("remote.nps.paste"))
        self.reveal_token.clicked.connect(self._paste_command)
        vkey_layout.addWidget(self.reveal_token)
        form.addRow(tr("remote.nps.quickcommand"), vkey_row)
        sl.addLayout(form)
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
        lay.addWidget(box)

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
        lay.addWidget(box)

        self.progress = a11y.live(note())
        self.progress.hide()
        lay.addWidget(self.progress)

    def access_keys(self) -> list[list[QWidget]]:
        return [[self.setup_btn, self.remove_btn, self.enabled, self.awake, self.reveal_token],
                [self.edits, self.files]]

    def show_section(self, key: str) -> None:
        self.progress.hide()
        if key != "remote":
            self.reveal_token.setChecked(False)

    def update_port(self, port: int) -> None:
        self.win.setProperty("remote_port", port)

    def _reveal_vkey(self, reveal: bool) -> None:
        self.token.setEchoMode(QLineEdit.EchoMode.Normal if reveal else QLineEdit.EchoMode.Password)

    def _paste_command(self) -> None:
        from PySide6.QtGui import QGuiApplication
        self.token.setText(QGuiApplication.clipboard().text().strip())
        self.reveal_token.setChecked(False)
        self._reveal_vkey(False)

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
        # The quick command is the input; never read the saved VKey back into the UI.
        self.reveal_token.setChecked(False)
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.clear()
        for box, key, default in ((self.enabled, "remote_enabled", False), (self.edits, "remote_allow_writes", False),
                                  (self.files, "remote_allow_files", False), (self.awake, "remote_keep_awake", True)):
            box.blockSignals(True)
            box.setChecked(bool(d.get(key, default)))
            box.blockSignals(False)
        self._render()

    def after_save(self) -> None:
        self._render()

    def _render(self) -> None:
        d = self.win.data
        set_up = bool(d.get("remote_public_host") and d.get("remote_nps_server") == config.NPS_BRIDGE)
        a11y.retext(self.setup_btn, tr("remote.setup.repair") if set_up else tr("remote.setup.run"))
        self.remove_btn.setEnabled(bool(d.get("remote_public_host")))
        for control in (self.enabled, self.edits, self.files, self.awake):
            control.setEnabled(set_up)
        level, text = remote_status(d, self.remote_state if getattr(self.win, "remote", None) is not None else None)
        if d.get("remote_nps_server") and not set_up:
            level, text = "warn", tr("remote.nps.changed")
        elif bool(d.get("remote_enabled")) != bool((self.win.saved or {}).get("remote_enabled")):
            level, text = "warn", tr("remote.status.save_first")
        pill(self.status, level, text)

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
        self.progress.setVisible(bool(text))
        if level:
            pill(self.progress, level, text)
        else:
            self.progress.setStyleSheet("")
            a11y.set_status(self.progress, text)

    def run_setup(self) -> None:
        if not self._can_commit():
            return
        encoded = self.token.text().strip()
        if not encoded:
            self._say(tr("remote.nps.command_missing"), "warn")
            return
        try:
            manage.apply_quickcommand(self.win.data, encoded,
                                      save=lambda d: self.commit(d, manage.NPC_CONFIG_KEYS))
        except (ValueError, OSError, sqlite3.Error, credentials.SecretStoreError) as e:
            self._say(tr("remote.setup.failed", err=e), "error")
            return
        self.refresh()
        self._say(tr("remote.setup.done"), "ok")
        if getattr(self.win, "remote", None) is not None:
            self.win.remote.restart()

    def run_remove(self) -> None:
        if not self.win.data.get("remote_public_host"):
            return
        if not self._can_commit() or not ask(self, tr("remote.remove.title"), tr("remote.remove.text")):
            return
        try:
            if self.win.remote is not None:
                self.win.remote.stop()
            manage.clear(self.win.data, save=lambda d: self.commit(d, ("remote_enabled", *manage.NPC_CONFIG_KEYS)))
        except (ValueError, OSError, sqlite3.Error, credentials.SecretStoreError) as e:
            self.refresh()
            self._say(tr("remote.setup.failed", err=e), "error")
            return
        self.refresh()
        self._say(tr("remote.remove.done"), "ok")
