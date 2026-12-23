"""The Database, Server and Tools pages of the Settings window.

Each page edits win.data (the config dict) through win.set_data(); nothing is written to disk until
the user clicks Save in the window.
"""

from __future__ import annotations

import os
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QComboBox, QFileDialog, QFormLayout, QGridLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QPushButton, QSpinBox,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from p6mcp import config, credentials, dbcheck, policy, runtime, settings_logic, startup, supervisor
from p6mcp.i18n import tr
from p6mcp.settings_app import a11y
from p6mcp.settings_app.cards import ChoiceTabs
from p6mcp.settings_app.common import Check, Job, Radio, ask, fit_spin, group, note, pill, start
from p6mcp.settings_app.remote_page import RemotePage


def _mb(n: Optional[int]) -> str:
    if n is None:
        return ""
    v = f"{n / 1048576:,.1f}".replace(",", " ").replace(".", tr("num.decimal"))
    return tr("unit.mb", v=v)


# ----------------------------------------------------------------- Database

class DatabasePage(QWidget):
    COLS = ("db.col.name", "db.col.file", "db.col.status")

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.results: dict[str, dict] = {}  # last test result per database name
        self.job: Optional[Job] = None
        lay = QVBoxLayout(self)
        lay.addWidget(note(tr("db.intro")))

        box, sl = group(tr("db.source"), QHBoxLayout)
        self.src_db = Radio(tr("db.source.database"))
        self.src_xer = Radio(tr("db.source.xer"))
        self.src_eppm = Radio(tr("db.source.eppm"))
        self.src_pmdb = Radio(tr("db.source.pmdb"))
        self.src_grp = QButtonGroup(self)
        for b in (self.src_db, self.src_xer, self.src_eppm, self.src_pmdb):
            self.src_grp.addButton(b)
            sl.addWidget(b)
        sl.addStretch(1)
        self.src_grp.buttonClicked.connect(self._source)
        lay.addWidget(box)

        box, bl = group(tr("db.profiles"))
        self.profiles_box = box
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels([tr(c) for c in self.COLS])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._show_selected)
        a11y.name(self.table, tr("db.profiles"))
        bl.addWidget(self.table)
        row = QHBoxLayout()
        self.add_btn = QPushButton(tr("db.add"))
        self.add_menu = QMenu(self)
        self.add_btn.setMenu(self.add_menu)
        self.add_menu.aboutToShow.connect(self._fill_add_menu)
        self.remove_btn = QPushButton(tr("db.remove"))
        self.remove_btn.clicked.connect(self._remove)
        self.active_btn = QPushButton(tr("db.make_active"))
        self.active_btn.clicked.connect(self._make_active)
        for b in (self.add_btn, self.remove_btn, self.active_btn):
            row.addWidget(b)
        row.addStretch(1)
        bl.addLayout(row)
        lay.addWidget(box)

        box, dl = group(tr("db.selected"))
        self.detail = box
        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.name_edit.editingFinished.connect(self._rename)
        form.addRow(tr("db.name"), self.name_edit)
        self.kind = QComboBox()
        self.kind.addItem(tr("db.kind.sqlite"), "sqlite")  # SQL Server and Oracle: the data source of their own
        form.addRow(tr("db.kind"), self.kind)
        prow = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText(tr("db.path.placeholder"))
        self.path_edit.editingFinished.connect(self._repoint)
        browse = QPushButton(tr("common.browse"))
        browse.clicked.connect(self._browse_path)
        prow.addWidget(self.path_edit, 1)
        prow.addWidget(browse)
        form.addRow(tr("db.file"), prow)
        dl.addLayout(form)
        trow = QHBoxLayout()
        self.test_btn = QPushButton(tr("db.test"))
        self.test_btn.clicked.connect(self.run_test)
        self.state = a11y.live(QLabel())
        trow.addWidget(self.test_btn)
        trow.addWidget(self.state, 1)
        dl.addLayout(trow)
        self.result = QLabel()
        self.result.setWordWrap(True)
        self.result.setTextFormat(Qt.TextFormat.RichText)
        self.result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        dl.addWidget(self.result)
        self.trust = Check(tr("db.trust"))
        self.trust.clicked.connect(self._trust_clicked)
        dl.addWidget(self.trust)
        crow = QHBoxLayout()
        self.use_btn = QPushButton(tr("db.use"))
        self.use_btn.clicked.connect(self._confirm)
        crow.addWidget(self.use_btn)
        crow.addStretch(1)
        dl.addLayout(crow)
        lay.addWidget(box)
        from p6mcp.settings_app.xer_panel import XerPanel
        self.xer = XerPanel(win)
        lay.addWidget(self.xer)
        from p6mcp.settings_app.eppm_panel import EppmPanel
        self.eppm = EppmPanel(win)
        lay.addWidget(self.eppm)
        from p6mcp.settings_app.pmdb_panel import PmdbPanel
        self.pmdb = PmdbPanel(win)
        lay.addWidget(self.pmdb)
        lay.addStretch(1)
        self.refresh()

    def access_keys(self) -> list[list[QWidget]]:
        """Access key groups (window._access_keys): the source choice, then each source's panel."""
        return [[self.src_db, self.src_xer, self.src_eppm, self.src_pmdb],
                [self.add_btn, self.test_btn, self.use_btn, self.remove_btn, self.active_btn],
                self.xer.access_keys(), self.eppm.access_keys(), self.pmdb.access_keys()]

    def _source(self, *_args) -> None:
        src = ("xer" if self.src_xer.isChecked() else "eppm" if self.src_eppm.isChecked()
               else "pmdb" if self.src_pmdb.isChecked() else "database")
        self.win.set_data(dict(self.win.data, data_source=src))
        self.refresh()
        self.win.page_changed()

    # -- table
    def selected(self) -> Optional[str]:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def refresh(self, select: Optional[str] = None) -> None:
        keep = select or self.selected()
        data = self.win.data
        src = data.get("data_source", "database")
        xer, ep, pm = src == "xer", src == "eppm", src == "pmdb"
        {"xer": self.src_xer, "eppm": self.src_eppm, "pmdb": self.src_pmdb}.get(src, self.src_db).setChecked(True)
        self.profiles_box.setVisible(not (xer or ep or pm))
        self.detail.setVisible(not (xer or ep or pm))
        if hasattr(self, "xer"):
            self.xer.setVisible(xer)
            self.xer.refresh()
        if hasattr(self, "eppm"):
            self.eppm.setVisible(ep)
            self.eppm.refresh()
        if hasattr(self, "pmdb"):
            self.pmdb.setVisible(pm)
            self.pmdb.refresh()
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for d in data.get("databases", []):
            r = self.table.rowCount()
            self.table.insertRow(r)
            name = QTableWidgetItem(d["name"])
            name.setData(Qt.ItemDataRole.UserRole, d["name"])
            if d["name"] == data.get("active_database"):
                f = name.font()
                f.setBold(True)
                name.setFont(f)
                status = tr("db.status.active")
            else:
                status = tr("db.status.confirmed") if d.get("confirmed") else tr("db.status.untested")
            self.table.setItem(r, 0, name)
            path = QTableWidgetItem(d.get("path", ""))
            path.setToolTip(d.get("path", ""))
            self.table.setItem(r, 1, path)
            self.table.setItem(r, 2, QTableWidgetItem(status))
            if d["name"] == keep:
                self.table.selectRow(r)
        if self.selected() is None and self.table.rowCount():
            self.table.selectRow(0)
        self.table.blockSignals(False)
        self._show_selected()

    def _entry(self) -> Optional[dict]:
        name = self.selected()
        return settings_logic.find(self.win.data, name) if name else None

    def _show_selected(self) -> None:
        e = self._entry()
        self.detail.setEnabled(e is not None)
        self.remove_btn.setEnabled(e is not None)
        self.active_btn.setEnabled(bool(e and e.get("confirmed") and e["name"] != self.win.data.get("active_database")))
        self.name_edit.setText(e["name"] if e else "")
        self.path_edit.setText(e.get("path", "") if e else "")
        self._show_result()

    # -- adding
    def _fill_add_menu(self) -> None:
        self.add_menu.clear()
        self.add_menu.addAction(tr("db.add.browse"), lambda: self._add(self._pick_file()))
        sugg = dbcheck.suggestions()
        if sugg:
            self.add_menu.addSection(tr("db.add.suggested"))
        known = {os.path.normcase(os.path.abspath(d.get("path", ""))) for d in self.win.data.get("databases", [])}
        for s in sugg:
            size = _mb(s["size_bytes"]) if s["exists"] else tr("db.missing")
            label = f"{s['path']}  ({s['source']}, {size})"
            act = self.add_menu.addAction(label, lambda p=s["path"]: self._add(p))
            act.setEnabled(s["exists"] and os.path.normcase(s["path"]) not in known)

    def _pick_file(self) -> Optional[str]:
        start_dir = os.path.dirname(self.path_edit.text()) or os.path.join(os.path.expanduser("~"), "Documents")
        path, _ = QFileDialog.getOpenFileName(self, tr("db.pick.title"), start_dir, tr("db.pick.filter"))
        return path or None

    def _add(self, path: Optional[str]) -> None:
        if not path:
            return
        data, name = settings_logic.add_database(self.win.data, os.path.normpath(path))
        self.win.set_data(data)
        self.refresh(select=name)

    def _browse_path(self) -> None:
        path = self._pick_file()
        if path:
            self.path_edit.setText(os.path.normpath(path))
            self._repoint()

    # -- editing
    def _rename(self) -> None:
        e = self._entry()
        new = self.name_edit.text().strip()
        if not e or new == e["name"]:
            return
        try:
            data = settings_logic.update_database(self.win.data, e["name"], new_name=new)
        except config.ConfigError as err:
            self.win.error(str(err))
            self.name_edit.setText(e["name"])
            return
        if e["name"] in self.results:
            self.results[new] = self.results.pop(e["name"])
        self.win.set_data(data)
        self.refresh(select=new)

    def _repoint(self) -> None:
        e = self._entry()
        path = self.path_edit.text().strip()
        if not e or not path or os.path.normcase(os.path.abspath(path)) == \
                os.path.normcase(os.path.abspath(e.get("path", ""))):
            return
        self.results.pop(e["name"], None)
        self.win.set_data(settings_logic.update_database(self.win.data, e["name"], path=os.path.normpath(path)))
        self.refresh(select=e["name"])

    def _remove(self) -> None:
        e = self._entry()
        if e and ask(self, tr("db.remove"), tr("db.remove.ask", name=e["name"]), warning=False):
            self.results.pop(e["name"], None)
            self.win.set_data(settings_logic.remove_database(self.win.data, e["name"]))
            self.refresh()

    def _make_active(self) -> None:
        e = self._entry()
        if e:
            self.win.set_data(settings_logic.set_active(self.win.data, e["name"]))
            self.refresh(select=e["name"])

    # -- test and confirmation
    def run_test(self) -> None:
        e = self._entry()
        if not e or self.job is not None:
            return
        self._repoint()
        e = self._entry()
        name, path, trusted = e["name"], e["path"], tuple(self.win.data.get("trusted_schemas", []))
        self.test_btn.setEnabled(False)
        pill(self.state, "info", tr("db.testing"))
        self.job = start(Job(lambda: dbcheck.test_connection(path, trusted), lambda r: self._tested(name, r)))

    def _tested(self, name: str, res) -> None:
        self.job = None
        self.test_btn.setEnabled(True)
        if isinstance(res, Exception):
            res = {"ok": False, "error": f"{type(res).__name__}: {res}", "path": ""}
        self.results[name] = res
        if self.selected() == name:
            self._show_result()
        self.win.page_changed()

    def _show_result(self) -> None:
        e = self._entry()
        res = self.results.get(e["name"]) if e else None
        self.trust.setVisible(False)
        self.use_btn.setEnabled(False)
        if e is None:
            self.state.clear()
            self.state.setStyleSheet("")
            self.result.clear()
            return
        if res is None:
            if e.get("confirmed"):
                pill(self.state, "ok", tr("db.state.confirmed", at=e.get("tested_at") or "?"))
            else:
                pill(self.state, "idle", tr("db.state.untested"))
            self.result.setText(tr("db.hint.test") if not e.get("confirmed") else
                                tr("db.summary.saved", label=e.get("schema_label") or "?",
                                   n=e.get("projects") if e.get("projects") is not None else "?"))
            return
        if not res.get("ok"):
            pill(self.state, "error", tr("db.state.failed"))
            self.result.setText(f"<b>{tr('db.error')}</b> {_esc(res.get('error'))}")
            return
        sch = res["schema"]
        level = "ok" if res["writes_possible"] else "warn"
        pill(self.state, level, tr("db.state.ok"))
        if not sch["known"] and not sch["trusted"]:
            writes = tr("db.writes.unknown_schema")
        elif not res["file_writable"]:
            writes = tr("db.writes.file_read_only")
        else:
            writes = tr("db.writes.possible")
        lines = [
            (tr("db.r.version"), res.get("p6_version") or tr("db.r.unknown")),
            (tr("db.r.schema"), sch["label"] if sch["known"] else tr(
                "db.r.schema_trusted" if sch["trusted"] else "db.r.schema_untested",
                v=res.get("p6_version") or "?", fp=sch["fingerprint"][:12])),
            (tr("db.r.projects"), tr("db.projects", n=res["projects"], eps=res["eps_nodes"], bl=res["baselines"])),
            (tr("db.r.size"), _mb(res.get("size_bytes"))),
            (tr("db.r.writes"), writes),
        ]
        html = "<table cellspacing='2'>" + "".join(
            f"<tr><td><b>{_esc(k)}</b>&nbsp;&nbsp;</td><td>{_esc(v)}</td></tr>" for k, v in lines) + "</table>"
        if res.get("p6_running"):
            html += f"<p>{_esc(tr('db.warn.p6_running'))}</p>"
        self.result.setText(html)
        if not sch["known"]:
            self.trust.setVisible(True)
            self.trust.setChecked(sch["fingerprint"] in self.win.data.get("trusted_schemas", []))
        same = os.path.normcase(res["path"]) == os.path.normcase(os.path.abspath(e["path"]))
        self.use_btn.setEnabled(same and not (e.get("confirmed") and e["name"] == self.win.data.get("active_database")
                                              and e.get("schema_fingerprint") == sch["fingerprint"]))

    def _trust_clicked(self, checked: bool) -> None:
        e = self._entry()
        res = self.results.get(e["name"]) if e else None
        if not res or not res.get("ok"):
            return
        fp = res["schema"]["fingerprint"]
        if checked and not ask(self, tr("db.trust.title"), tr("db.trust.ask")):
            self.trust.setChecked(False)
            return
        self.win.set_data(settings_logic.trust_schema(self.win.data, fp, checked))
        res["schema"]["trusted"] = checked
        res["schema"]["writable"] = res["schema"]["readable"] and (res["schema"]["known"] or checked)
        res["writes_possible"] = res["schema"]["writable"] and res["file_writable"]
        self._show_result()

    def _confirm(self) -> None:
        e = self._entry()
        res = self.results.get(e["name"]) if e else None
        if not res:
            return
        try:
            data = settings_logic.confirm(self.win.data, e["name"], res)
        except config.ConfigError as err:
            self.win.error(str(err))
            return
        self.win.set_data(data)
        self.refresh(select=e["name"])


def _esc(text) -> str:
    return (str(text) if text is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ----------------------------------------------------------------- Server

def server_status(data: dict, st=None) -> tuple[str, str]:
    """(level, text) of the server status: the tray app's supervisor state when given, else the
    status file the HTTP server writes."""
    if not config.local_http_enabled(data.get("transport", "stdio")):
        return "info", tr("srv.status.stdio")
    if st is None:
        f = runtime.read_status()
        if f.get("state") == "running":
            return "ok", tr("srv.status.running", port=f.get("port"))
        return "idle", tr("srv.status.no_tray") + (" " + tr("srv.status.last_error", err=f["error"])
                                                   if f.get("error") else "")
    if st.state == "running":
        return "ok", tr("srv.status.running", port=st.port)
    if st.state == "starting":
        return "info", tr("srv.status.starting", port=st.port)
    if st.state == "error":
        err = st.error or "?"
        if supervisor.PORT_BUSY in err.lower() and st.port:  # say which program holds the port and what to do
            if not settings_logic.port_free(int(st.port)):
                from p6mcp import portinfo
                holder = portinfo.listener(int(st.port))
                if holder is not None and holder.ours:
                    return "warn", tr("srv.status.busy_ours", port=st.port, pid=holder.pid)
                if holder is not None and holder.path:
                    return "error", tr("srv.status.busy_by", port=st.port, name=holder.name, pid=holder.pid)
                return "error", tr("srv.status.busy", port=st.port)
        return "error", tr("srv.status.error", err=err)
    if st.state == "disabled":  # the saved settings still say stdio
        return "warn", tr("srv.status.save_first")
    return "idle", tr("srv.status.stopped")


class ServerPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.token: Optional[str] = None
        self.token_error: Optional[str] = None
        self.setObjectName("mcpService")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 6, 0)
        self.tabs = ChoiceTabs([("local", tr("srv.local")), ("remote", tr("nav.remote"))], self.show_section)
        lay.addWidget(self.tabs)
        self.local_page = QWidget()
        local = QVBoxLayout(self.local_page)
        local.setContentsMargins(0, 0, 0, 0)

        box, bl = group(tr("srv.transport"))
        self.stdio = Radio(tr("srv.stdio"))
        self.http = Radio(tr("srv.http"))
        self.grp = QButtonGroup(self)
        modes = QHBoxLayout()
        modes.setSpacing(24)
        for b in (self.stdio, self.http):
            self.grp.addButton(b)
            modes.addWidget(b)
        modes.addStretch(1)
        bl.addLayout(modes)
        self.transport_note = note()
        bl.addWidget(self.transport_note)
        self.grp.buttonClicked.connect(self._transport)
        local.addWidget(box)

        self.port_row = QWidget()
        prow = QHBoxLayout(self.port_row)
        prow.setContentsMargins(0, 0, 0, 0)
        prow.setSpacing(10)
        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        self.port.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        fit_spin(self.port)
        self.port.valueChanged.connect(self._port)
        self.port_check = QPushButton(tr("srv.port.check"))
        self.port_check.clicked.connect(self.check_port)
        self.port_state = a11y.live(QLabel())
        port_label = QLabel(tr("srv.port"))
        port_label.setBuddy(self.port)
        prow.addWidget(port_label)
        prow.addWidget(self.port)
        prow.addWidget(self.port_check)
        prow.addWidget(self.port_state)
        prow.addWidget(note(tr("srv.shared")), 1)
        lay.addWidget(self.port_row)

        self.http_box, hl = group(tr("srv.http.box"))
        form = QFormLayout()
        address_row = QHBoxLayout()
        self.address = QLineEdit()
        self.address.setReadOnly(True)
        self.copy_address = QPushButton(tr("srv.address.copy"))
        self.copy_address.clicked.connect(self._copy_address)
        address_row.addWidget(self.address, 1)
        address_row.addWidget(self.copy_address)
        form.addRow(tr("srv.address"), address_row)
        trow = QHBoxLayout()
        self.token_edit = QLineEdit()
        self.token_edit.setReadOnly(True)
        self.show_btn = QPushButton(tr("srv.token.show"))
        self.show_btn.setCheckable(True)
        self.show_btn.toggled.connect(self._show_token)
        self.copy_btn = QPushButton(tr("common.copy"))
        self.copy_btn.clicked.connect(self._copy_token)
        self.regen_btn = QPushButton(tr("srv.token.regenerate"))
        self.regen_btn.clicked.connect(self._regenerate)
        trow.addWidget(self.token_edit, 1)
        for b in (self.show_btn, self.copy_btn, self.regen_btn):
            trow.addWidget(b)
        form.addRow(tr("srv.token"), trow)
        hl.addLayout(form)
        self.token_note = note(tr("srv.token.note"))
        hl.addWidget(self.token_note)
        local.addWidget(self.http_box)

        box, sl = group(tr("srv.status"))
        self.status = a11y.live(QLabel())
        self.status.setWordWrap(True)
        brow = QHBoxLayout()
        brow.addWidget(self.status, 1)
        self.restart_btn = QPushButton(tr("srv.restart"))
        self.restart_btn.clicked.connect(self._restart)
        self.logs_btn = QPushButton(tr("srv.open_logs"))
        self.logs_btn.clicked.connect(self._open_logs)
        brow.addWidget(self.restart_btn)
        brow.addWidget(self.logs_btn)
        sl.addLayout(brow)
        local.addWidget(box)
        lay.addWidget(self.local_page)
        self.remote_page = RemotePage(win, self.show_section)
        lay.addWidget(self.remote_page)
        lay.addStretch(1)
        self.sup_state = None
        self.show_section("local")
        self.refresh()

    def access_keys(self) -> list[list[QWidget]]:
        return [[self.port_check, *self.tabs.buttons.values()],
                [self.stdio, self.http, self.copy_address, self.show_btn, self.copy_btn, self.regen_btn,
                 self.restart_btn, self.logs_btn], *self.remote_page.access_keys()]

    def show_section(self, key: str) -> None:
        if key == "access":
            key = "remote"
        self.tabs.set_current(key)
        self.port_row.setVisible(key != "remote")
        self.local_page.setVisible(key == "local")
        self.remote_page.setVisible(key != "local")
        if key != "local":
            self.show_btn.setChecked(False)
        self.remote_page.show_section(key)

    def after_save(self) -> None:
        self._render_status()
        self.remote_page.after_save()

    def refresh(self) -> None:
        d = self.win.data
        http = d.get("transport", "stdio") == "http"
        (self.http if http else self.stdio).setChecked(True)
        self.port.blockSignals(True)
        self.port.setValue(int(d.get("http_port", config.DEFAULTS["http_port"])))
        self.port.blockSignals(False)
        self._update_address()
        self.remote_page.refresh()
        self._render_status()

    def set_state(self, st) -> None:
        self.sup_state = st
        self._render_status()

    def _render_status(self) -> None:
        d = self.win.data
        state = self.sup_state if self.win.supervisor is not None else None
        level, text = server_status(d, state)
        doubao = config.doubao_http_enabled()
        http_active = d.get("transport") == "http" or doubao
        saved = self.win.saved or {}
        if http_active and ((saved.get("transport") != "http" and not doubao)
                            or self.port.value() != saved.get("http_port", 39217)):
            level, text = "warn", tr("srv.status.save_first")
        elif not http_active and d.get("remote_enabled"):
            level, text = "info", tr("srv.status.remote_only")
        pill(self.status, level, text)
        self.transport_note.setText(tr("srv.transport.doubao") if doubao else tr("srv.transport.note"))
        self.http_box.setEnabled(http_active)
        if http_active and self.token is None and self.token_error is None:
            self._load_token()
            self._render_token()
        if not http_active:
            self.show_btn.setChecked(False)
        self.restart_btn.setEnabled(self.win.supervisor is not None and (http_active or bool(d.get("remote_enabled"))))

    def _restart(self) -> None:
        if self.win.supervisor is not None:
            self.set_state(self.win.supervisor.restart())

    def _open_logs(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        os.makedirs(runtime.logs_dir(), exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(runtime.logs_dir()))

    def _transport(self, *_):
        self.win.set_data(dict(self.win.data, transport="http" if self.http.isChecked() else "stdio"))
        self._render_status()

    def _update_address(self) -> None:
        from p6mcp.clients import http_url
        self.address.setText(http_url(self.port.value()))
        self.remote_page.update_port(self.port.value())

    def _copy_address(self) -> None:
        QGuiApplication.clipboard().setText(self.address.text())
        self.win.flash(tr("srv.address.copied"))

    def _port(self, value: int) -> None:
        self.port_state.clear()
        self.port_state.setStyleSheet("")
        self.win.set_data(dict(self.win.data, http_port=int(value)))
        self._update_address()
        self._render_status()

    def check_port(self) -> bool:
        state = self.sup_state
        running = (state is not None and state.state == "running" and state.port == self.port.value())
        if state is None:
            status = runtime.read_status()
            running = status.get("state") == "running" and status.get("port") == self.port.value()
        if running:
            pill(self.port_state, "ok", tr("srv.port.ours"))
            return True
        port = self.port.value()
        if settings_logic.port_free(port):
            pill(self.port_state, "ok", tr("srv.port.free"))
            return True
        from p6mcp import portinfo
        holder = portinfo.listener(port)
        if holder is not None and holder.ours:
            pill(self.port_state, "warn", tr("srv.port.ours_stale", pid=holder.pid))
        elif holder is not None and holder.path:
            pill(self.port_state, "error", tr("srv.port.busy_by", name=holder.name, pid=holder.pid))
        else:
            pill(self.port_state, "error", tr("srv.port.busy"))
        return False

    def _load_token(self) -> None:
        try:
            self.token = credentials.http_token(create=True)
        except credentials.SecretStoreError as e:
            self.token_error = str(e)

    def _render_token(self) -> None:
        ok = self.token is not None
        for b in (self.show_btn, self.copy_btn, self.regen_btn):
            b.setEnabled(ok)
        if self.token_error:
            self.token_edit.setText("")
            self.token_note.setText(tr("srv.token.error", err=self.token_error))
        elif ok:
            self.token_edit.setText(self.token if self.show_btn.isChecked() else credentials.mask(self.token))

    def _show_token(self, _checked: bool) -> None:
        a11y.retext(self.show_btn, tr("srv.token.hide") if self.show_btn.isChecked() else tr("srv.token.show"))
        self._render_token()

    def _copy_token(self) -> None:
        if self.token:
            QGuiApplication.clipboard().setText(self.token)
            self.win.flash(tr("srv.token.copied"))

    def _regenerate(self) -> None:
        if not ask(self, tr("srv.token.regenerate"), tr("srv.token.regenerate.ask")):
            return
        try:
            self.token = credentials.regenerate_http_token()
        except credentials.SecretStoreError as e:
            self.win.error(str(e))
            return
        self.show_btn.setChecked(False)
        self._render_token()
        from p6mcp.settings_app.clients_page import ClientsPage
        self.win.page(ClientsPage).rescan()
        self.win.flash(tr("srv.token.regenerated"))


# ----------------------------------------------------------------- Startup

class StartupPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        lay = QVBoxLayout(self)
        box, bl = group(tr("st.box"))
        self.run = Check(tr("st.run"))
        self.run.clicked.connect(lambda c: self._set(run_at_startup=bool(c)))
        self.minimized = Check(tr("st.minimized"))
        self.minimized.clicked.connect(lambda c: self._set(start_minimized=bool(c)))
        bl.addWidget(self.run)
        bl.addWidget(self.minimized)
        bl.addWidget(note(tr("st.note")))
        self.registry = a11y.live(QLabel())
        self.registry.setWordWrap(True)
        bl.addWidget(self.registry)
        lay.addWidget(box)
        lay.addStretch(1)
        self.refresh()

    def access_keys(self) -> list[list[QWidget]]:
        return [[self.run, self.minimized]]

    def _set(self, **changes) -> None:
        self.win.set_data(dict(self.win.data, **changes))
        self.refresh()

    def refresh(self) -> None:
        d = self.win.data
        run = bool(d.get("run_at_startup"))
        self.run.setChecked(run)
        self.minimized.setChecked(bool(d.get("start_minimized", True)))
        self.minimized.setEnabled(run)
        current = startup.current()
        saved = (self.win.saved or {}).get("run_at_startup")
        if bool(current) != bool(saved) and self.win.saved is not None:
            pill(self.registry, "warn", tr("st.mismatch"))
        elif current:
            pill(self.registry, "ok", tr("st.registered", cmd=current))
        else:
            pill(self.registry, "idle", tr("st.not_registered"))


# ----------------------------------------------------------------- Tools and safety

class ToolsPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        n_basic, n_review, n_all = len(policy.BASIC_TOOLS), len(policy.REVIEW_TOOLS), len(policy.TOOL_KIND)
        self.settings_grid = QGridLayout()
        self.settings_grid.setHorizontalSpacing(12)
        self.settings_grid.setVerticalSpacing(10)
        self.settings_boxes = []
        lay.addLayout(self.settings_grid)

        box, bl = group(tr("tools.profile"))
        self.basic = Radio(tr("tools.basic", n=n_basic))
        self.review = Radio(tr("tools.review", n=n_review))
        self.full = Radio(tr("tools.full", n=n_all))
        self.grp = QButtonGroup(self)
        for b in (self.basic, self.review, self.full):
            self.grp.addButton(b)
            bl.addWidget(b)
        self.grp.buttonClicked.connect(self._profile)
        self.settings_boxes.append(box)
        self.settings_boxes[-1].setProperty("a11y_grid_column", 0)

        box, wl = group(tr("tools.writes"))
        self.allow = Check(tr("tools.allow"))
        self.allow.clicked.connect(self._allow)
        self.backup = Check(tr("tools.backup"))
        self.backup.clicked.connect(self._backup)
        self.block = Check(tr("tools.block"))
        self.block.clicked.connect(self._block)
        for w in (self.allow, self.backup, self.block):
            wl.addWidget(w)
        wl.addWidget(note(tr("tools.writes.note")))
        self.settings_boxes.append(box)
        self.settings_boxes[-1].setProperty("a11y_grid_column", 1)

        box, sl = group(tr("tools.shop"))
        self.shop = Check(tr("tools.shop.allow"))
        self.shop.clicked.connect(lambda checked: self._set(shop_enabled=checked))
        sl.addWidget(self.shop)
        from p6mcp import commercial

        if commercial.managed():
            self.shop.setText("允许访问技能商店")
            sl.addWidget(note("仅访问当前软件服务中心提供的技能目录。安装技能前仍会显示确认。"))
        else:
            sl.addWidget(note(tr("tools.shop.note")))
        self.settings_boxes.append(box)
        self.settings_boxes[-1].setProperty("a11y_grid_column", 0)

        box, kl = group(tr("tools.backups"))
        form = QFormLayout()
        frow = QHBoxLayout()
        self.folder = QLineEdit()
        self.folder.setPlaceholderText(settings_logic.default_backup_dir())
        self.folder.editingFinished.connect(self._folder)
        browse = QPushButton(tr("common.browse"))
        browse.clicked.connect(self._browse)
        default = QPushButton(tr("tools.backups.default"))
        default.clicked.connect(self._default_folder)
        frow.addWidget(self.folder, 1)
        frow.addWidget(browse)
        frow.addWidget(default)
        form.addRow(tr("tools.backups.folder"), frow)
        self.keep = QSpinBox()
        self.keep.setRange(0, 1000)
        self.keep.setSuffix(" " + tr("tools.backups.unit"))
        self.keep.setSpecialValueText(tr("tools.backups.keep_all"))
        fit_spin(self.keep)
        self.keep.valueChanged.connect(self._keep)
        form.addRow(tr("tools.backups.keep"), self.keep)
        kl.addLayout(form)
        kl.addWidget(note(tr("tools.backups.note")))
        self.settings_boxes.append(box)
        self.settings_boxes[-1].setProperty("a11y_grid_column", 1)

        box, tl = group(tr("tools.list"))
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([tr("tools.col.tool"), tr("tools.col.kind"), tr("tools.col.offered")])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in (1, 2):
            self.table.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumHeight(self.fontMetrics().height() * 10)
        a11y.name(self.table, tr("tools.list"))
        tl.addWidget(self.table)
        self.count = note()
        tl.addWidget(self.count)
        lay.addWidget(box, 1)
        self.tools_table = box
        self._layout_settings()
        self.refresh()

    def _layout_settings(self) -> None:
        wide = self.width() >= 960
        for index, box in enumerate(self.settings_boxes):
            column = index % 2 if wide else 0
            box.setProperty("a11y_grid_column", column if wide else None)
            self.settings_grid.addWidget(box, index // 2 if wide else index, column)
        self.settings_grid.addWidget(self.settings_boxes[0], 0, 0)
        self._set_tab_order()

    def _set_tab_order(self) -> None:
        ordered = [widget for box in self.settings_boxes for widget in a11y.tab_chain(box)]
        ordered = [widget for widget in ordered if not widget.isHidden()]
        ordered.extend(a11y.tab_chain(self.tools_table))
        for previous, following in zip(ordered, ordered[1:], strict=False):
            QWidget.setTabOrder(previous, following)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_settings()

    def access_keys(self) -> list[list[QWidget]]:
        return [[self.basic, self.review, self.full, self.allow, self.backup, self.block, self.shop]]

    def refresh(self) -> None:
        d = self.win.data
        full = d.get("tool_profile") == "full"
        (self.full if full else self.review if d.get("tool_profile") == "review" else self.basic).setChecked(True)
        src = d.get("data_source")
        # XER-only mode and a P6 Professional SQL Server / Oracle copy never write; P6 EPPM mode writes its local
        # working copy (sent to the server only by a push)
        xer = src in ("xer", "pmdb")
        self.allow.setChecked(bool(d.get("allow_writes")))
        self.allow.setEnabled(full and not xer)
        self.allow.setToolTip(tr("tools.allow.xer") if src == "xer" else tr("tools.allow.pmdb") if xer
                              else tr("tools.allow.eppm") if src == "eppm" and full
                              else ("" if full else tr("tools.allow.needs_full")))
        self.backup.setChecked(bool(d.get("backup_before_write", True)))
        self.block.setChecked(bool(d.get("block_when_p6_running", True)))
        self.shop.setChecked(d.get("shop_enabled", True) is not False)
        self.folder.setText(d.get("backup_dir") or "")
        self.keep.blockSignals(True)
        self.keep.setValue(int(d.get("backup_retention", config.DEFAULTS["backup_retention"])))
        self.keep.blockSignals(False)
        rows = settings_logic.tool_rows(d.get("tool_profile", "basic"), bool(d.get("allow_writes")) and not xer,
                                        d.get("shop_enabled", True) is not False)
        self.table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            self.table.setItem(i, 0, QTableWidgetItem(r["tool"]))
            self.table.setItem(i, 1, QTableWidgetItem(tr("kind." + r["kind"])))
            self.table.setItem(i, 2, QTableWidgetItem(tr("common.yes") if r["available"] else tr("common.no")))
        self.count.setText(tr("tools.count", n=sum(r["available"] for r in rows), total=len(rows)))

    def _set(self, **changes) -> None:
        self.win.set_data(dict(self.win.data, **changes))
        self.refresh()

    def _profile(self, *_):
        self._set(tool_profile="full" if self.full.isChecked() else "review" if self.review.isChecked() else "basic")

    def _allow(self, checked: bool) -> None:
        if checked and not ask(self, tr("tools.allow"), tr("tools.allow.ask")):
            self.allow.setChecked(False)
            return
        self._set(allow_writes=checked)

    def _backup(self, checked: bool) -> None:
        if not checked and self.win.data.get("allow_writes") and not ask(self, tr("tools.backup"),
                                                                          tr("tools.backup.ask")):
            self.backup.setChecked(True)
            return
        self._set(backup_before_write=checked)

    def _block(self, checked: bool) -> None:
        if not checked and not ask(self, tr("tools.block"), tr("tools.block.ask")):
            self.block.setChecked(True)
            return
        self._set(block_when_p6_running=checked)

    def _folder(self) -> None:
        text = self.folder.text().strip()
        if (text or None) != self.win.data.get("backup_dir"):
            self._set(backup_dir=os.path.normpath(text) if text else None)

    def _browse(self) -> None:
        start_dir = self.folder.text() or settings_logic.default_backup_dir()
        path = QFileDialog.getExistingDirectory(self, tr("tools.backups.folder"), start_dir)
        if path:
            self._set(backup_dir=os.path.normpath(path))

    def _default_folder(self) -> None:
        self._set(backup_dir=None)

    def _keep(self, value: int) -> None:
        self.win.set_data(dict(self.win.data, backup_retention=int(value)))
