"""Notification area (tray) app: one instance per user, hosts and supervises the HTTP server, opens
the Settings window. Started by p6mcp-settings (with --minimized at Windows startup)."""

from __future__ import annotations

import getpass
from typing import Optional

from PySide6.QtCore import QObject, QRect, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from p6mcp import config, runtime, supervisor
from p6mcp.i18n import tr
from p6mcp.settings_app.common import brand_file
from p6mcp.settings_app.updater import Updater

TICK_MS = 2000
MUTEX = "P6MCP-Tray"  # the installer's AppMutex: setup asks to close the app while it runs


def instance_name() -> str:
    return f"{config.APP_DIR_NAME.lower()}-tray-{getpass.getuser()}"


def signal_running_instance() -> bool:
    """True when another instance answered: it shows its window and this one can exit."""
    sock = QLocalSocket()
    sock.connectToServer(instance_name())
    if not sock.waitForConnected(500):
        return False
    sock.write(b"show\n")
    sock.flush()
    sock.waitForBytesWritten(500)
    sock.disconnectFromServer()
    return True


def _named_mutex(name: str):
    """A named mutex held while the app runs (None outside Windows)."""
    import sys
    if sys.platform != "win32":
        return None
    import ctypes
    return ctypes.windll.kernel32.CreateMutexW(None, False, name)


def acquire_instance_mutex(name: str = "P6MCP-Tray-Singleton", user: Optional[str] = None):
    """Atomically claim the single tray instance. Return (handle, True) to the winner.

    A local socket alone races when two starts overlap (for example setup's --after-setup start
    and a user clicking the shortcut at the same moment). CreateMutexW + ERROR_ALREADY_EXISTS is
    atomic, so one process always owns the tray and its server.
    """
    import sys
    if sys.platform != "win32":
        return None, True
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.CreateMutexW(None, False, f"Local\\{name}-{user or getpass.getuser()}")
    error = ctypes.get_last_error()
    if not handle:
        return None, False
    if error == 183:  # ERROR_ALREADY_EXISTS: this handle refers to the winner's mutex
        kernel32.CloseHandle(handle)
        return None, False
    return handle, True


BRAND_SIZES = (16, 24, 32, 48, 64, 128, 256)  # assets/brand/png/p6mcp-icon-<size>.png (16 and 24 simplified)


def badge(size: int, dot: Optional[str] = None) -> QPixmap:
    """The app icon (assets/brand; a drawn "P6" tile when the files are absent) with an optional state dot."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    path = brand_file(f"png/p6mcp-icon-{next((s for s in BRAND_SIZES if s >= size), BRAND_SIZES[-1])}.png")
    icon = QPixmap(path) if path else QPixmap()
    if not icon.isNull():
        p.drawPixmap(QRect(0, 0, size, size), icon)
    else:
        p.setBrush(QColor("#0a1a33"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(0, 0, size, size, size * 0.2, size * 0.2)
        f = QFont("Segoe UI")
        f.setBold(True)
        f.setPixelSize(int(size * 0.5))
        p.setFont(f)
        p.setPen(QColor("white"))
        p.drawText(QRect(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, "P6")
    if dot:
        r = max(4, size // 4)
        p.setBrush(QColor(dot))
        p.setPen(QColor("white"))
        p.drawEllipse(size - r - 1, size - r - 1, r, r)
    p.end()
    return pm


def app_icon() -> QIcon:
    """Window and taskbar icon: assets/brand/ico/p6mcp.ico (the badge when absent)."""
    path = brand_file("ico/p6mcp.ico")
    return QIcon(path) if path else make_icon()


def make_icon(state: str = supervisor.DISABLED) -> QIcon:
    """The app icon; its dot shows the HTTP server state (green running, red error)."""
    icon = QIcon()
    dot = {supervisor.RUNNING: "#2e9d57", supervisor.ERROR: "#c62828", supervisor.STARTING: "#e0a000"}.get(state)
    for size in (16, 20, 24, 32, 40, 48, 64):
        icon.addPixmap(badge(size, dot))
    return icon


class TrayApp(QObject):
    def __init__(self, app: QApplication, sup: Optional[supervisor.Supervisor] = None, remote=None):
        super().__init__()
        self.app = app
        self.supervisor = sup or supervisor.Supervisor()
        from p6mcp.remote.supervise import RemoteHost
        self.remote = remote or RemoteHost(self.supervisor)
        self._mutex = _named_mutex(MUTEX)
        self.window = None
        self._auth_gate = None
        self._auth_approved = False
        self.notified = False
        self.server = QLocalServer(self)
        QLocalServer.removeServer(instance_name())  # a stale name left by a crash
        self.server.listen(instance_name())
        self.server.newConnection.connect(self._other_instance)
        self.tray: Optional[QSystemTrayIcon] = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(make_icon(), self)
            menu = QMenu()
            self.open_act = QAction(tr("tray.open"), menu)
            self.open_act.triggered.connect(self.show_window)
            self.status_act = QAction("", menu)
            self.status_act.setEnabled(False)
            self.restart_act = QAction(tr("tray.restart"), menu)
            self.restart_act.triggered.connect(self.restart_server)
            self.quit_act = QAction(tr("tray.quit"), menu)
            self.quit_act.triggered.connect(self.quit)
            self.remote_status_act = QAction("", menu)
            self.remote_status_act.setEnabled(False)
            self.remote_stop_act = QAction(tr("tray.remote.stop"), menu)
            self.remote_stop_act.triggered.connect(self.stop_remote)
            for a in (self.open_act, self.status_act, self.restart_act):
                menu.addAction(a)
            menu.addSeparator()
            menu.addAction(self.remote_status_act)
            menu.addAction(self.remote_stop_act)
            menu.addSeparator()
            menu.addAction(self.quit_act)
            self.menu = menu
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(self._activated)
            self.tray.show()
            app.setQuitOnLastWindowClosed(False)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(TICK_MS)
        self.updater = Updater(self._quit_for_update, self)
        self.updater.skills_changed.connect(self._skills_updated)
        if self.tray is not None:
            self.updater.start()
        self.tick()
        # Usage statistics (install id, version, licence state only; never P6 data): one report at start,
        # then a heartbeat every HEARTBEAT_SECONDS while the tray runs. They leave on a worker thread.
        from p6mcp import activity
        self._activity_timer = QTimer(self)
        self._activity_timer.timeout.connect(activity.heartbeat)
        self._activity_timer.start(int(activity.HEARTBEAT_SECONDS * 1000))
        activity.app_start()

    # -- status
    def status_text(self, st: supervisor.State) -> str:
        if st.state == supervisor.DISABLED:
            return tr("tray.status.stdio")
        if st.state == supervisor.RUNNING:
            return tr("tray.status.running", port=st.port)
        if st.state == supervisor.STARTING:
            return tr("tray.status.starting", port=st.port)
        if st.state == supervisor.ERROR:
            return tr("tray.status.error", err=st.error or "?")
        return tr("tray.status.stopped")

    def tick(self) -> supervisor.State:
        from p6mcp import commercial

        if (commercial.required() and not self._auth_approved and self._auth_gate is None
                and (self.window is None or self.window.isHidden())):
            # The account service is a prerequisite for the workspace, including
            # after a cold start. Do not start HTTP/NPC and expose MCP before the
            # signed entitlement has been checked; retry in case a previous
            # failed refresh has since been renewed in another process.
            try:
                auth_state = commercial.status()
            except Exception:
                auth_state = {}
            if auth_state.get("valid"):
                self._auth_approved = True
            else:
                self.show_window()
                return self.supervisor.state
        try:
            st = self.supervisor.tick()
        except Exception as e:  # a supervisor bug must not kill the tray app
            st = supervisor.State(supervisor.ERROR, error=f"{type(e).__name__}: {e}")
        try:
            rst = self.remote.tick()
            self._remote_ui(rst)
        except Exception:  # nor a remote access problem
            runtime.logging.getLogger("p6mcp.tray").exception("remote access supervisor failed")
        if self.tray is not None:
            text = self.status_text(st)
            self.status_act.setText(text)
            self.restart_act.setEnabled(st.state != supervisor.DISABLED)
            self.tray.setToolTip(tr("app.title") + "\n" + text)
            self.tray.setIcon(make_icon(st.state))
        if self.window is not None:
            self.window.server_state(st)
        return st

    # -- remote access
    def _remote_ui(self, rst) -> None:
        on = rst.state != supervisor.DISABLED
        if self.tray is not None:
            self.remote_status_act.setVisible(on)
            self.remote_stop_act.setVisible(on)
            if on:
                key = {"running": "tray.remote.running", "error": "tray.remote.error"}.get(rst.state,
                                                                                         "tray.remote.starting")
                self.remote_status_act.setText(tr(key, err=rst.error or "?"))
        if self.window is not None:
            self.window.remote_state(rst)

    def stop_remote(self) -> None:
        """Stop NPC and switch off remote access, keeping any active local HTTP sessions."""
        self.remote.stop()
        st = config.load()
        data, _steps = config.read_file(st.config_path) if st.config_path else (None, [])
        if data is not None and data.get("remote_enabled"):
            config.save(dict(data, remote_enabled=False))
        if self.window is not None:
            if not self.window.dirty():
                self.window.reload()
            elif self.window.saved is not None:
                from p6mcp import settings_logic
                from p6mcp.settings_app.remote_page import RemotePage
                self.window.saved["remote_enabled"] = False
                self.window.data["remote_enabled"] = False
                self.window.disk = settings_logic.file_stamp()
                self.window.page(RemotePage).refresh()
                self.window.page_changed()
        self.tick()

    def restart_server(self) -> None:
        self.supervisor.restart()
        self.tick()

    # -- window
    def keep_running(self) -> bool:
        """Stay in the tray after the window closes: needed to host HTTP, expected at startup."""
        if self.tray is None:
            return False
        st = config.load()
        return (config.local_http_enabled(st.transport)
                or bool(st.raw.get("run_at_startup")) or bool(st.remote_enabled)
                or bool(st.raw.get("auto_update", True))  # automatic updates run from the tray
                or self.updater.can_install)  # updates off: a mandatory release still installs

    def show_window(self) -> None:
        from p6mcp import commercial
        if commercial.required() and not getattr(self, "_auth_approved", False):
            gate = getattr(self, "_auth_gate", None)
            if gate is None:
                from p6mcp.settings_app.auth_gate import AuthorizationWindow
                gate = AuthorizationWindow(config.read_file()[0] or {}, parent=self)
                gate.authorized.connect(self._authorized)
                gate.closed.connect(self._authorization_closed)
                self._auth_gate = gate
            gate.show()
            gate.raise_()
            gate.activateWindow()
            return
        if self.window is None:
            from p6mcp.settings_app.account_page import AccountPage
            from p6mcp.settings_app.window import SettingsWindow
            self.window = SettingsWindow(supervisor=self.supervisor, on_close=self._window_closed,
                                         auto_update_check=True, updater=self.updater, remote=self.remote)
            self.window.page(AccountPage).session_ended.connect(self._session_ended)
            self._auth_approved = False
            self.window.server_state(self.supervisor.state)
            self.window.remote_state(self.remote.state)
        elif getattr(self, "_account_refresh_pending", False):
            from p6mcp.settings_app.account_page import AccountPage
            self._account_refresh_pending = False
            self.window.page(AccountPage).refresh()
        self.window.show()
        self.window.setWindowState(self.window.windowState() & ~Qt.WindowState.WindowMinimized)
        self.window.raise_()
        self.window.activateWindow()

    def _authorized(self) -> None:
        """Open the workspace after the authorization gate accepted this device."""
        self._auth_gate = None
        self._auth_approved = True
        self._account_refresh_pending = True
        if self.supervisor is not None:
            self.supervisor.restart()
            self.tick()
        self.show_window()

    def _authorization_closed(self) -> None:
        """Forget a gate the user closed without authorizing."""
        gate = getattr(self, "_auth_gate", None)
        if gate is not None and not gate._accepted:
            self._auth_gate = None

    def _session_ended(self) -> None:
        """Return to the authorization screen after the user signs out."""
        self._auth_approved = False
        self._auth_gate = None
        if self.window is not None:
            self.window.hide()
        self.show_window()

    def _skills_updated(self, _names: list) -> None:
        """The updater saved newer shop skills: an open window without unsaved changes reads them (one with
        unsaved changes asks on Save, as for any change made by another program)."""
        w = self.window
        if w is not None and not w.load_error and not w.dirty():
            w.reload()

    def _window_closed(self) -> bool:
        """Called when the window accepted its close: True keeps the app (window hidden)."""
        if self.keep_running():
            if not self.notified and self.tray is not None:
                self.tray.showMessage(tr("app.title"), tr("tray.still_running"),
                                      QSystemTrayIcon.MessageIcon.Information, 4000)
                self.notified = True
            return True
        self._shutdown()
        return False

    def _activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_window()

    def _other_instance(self) -> None:
        conn = self.server.nextPendingConnection()
        if conn is not None:
            conn.disconnected.connect(conn.deleteLater)
        self.show_window()

    def quit(self) -> None:
        """Tray menu Quit: asks about unsaved settings first."""
        if self.window is not None and self.window.isVisible() and not self.window.close_for_quit():
            return
        self._shutdown()

    def _quit_for_update(self, version: Optional[str]) -> None:
        """The installer replaces this app's files: quit (releasing the AppMutex); it starts the app again."""
        if self.tray is not None:
            self.tray.showMessage(tr("app.title"), tr("upd.installing", latest=version or "?"),
                                  QSystemTrayIcon.MessageIcon.Information, 4000)
        if self.window is not None:
            self.window.hide()
        if self._mutex:
            import ctypes
            ctypes.windll.kernel32.CloseHandle(self._mutex)
            self._mutex = None
        self._shutdown()

    def _shutdown(self) -> None:
        self.timer.stop()
        self.remote.stop()
        self.supervisor.stop()
        from p6mcp import activity
        activity.shutdown()  # flush the tool counters and wait briefly for reports still in flight
        if self.tray is not None:
            self.tray.hide()
        self.server.close()
        if self._mutex:
            import ctypes
            ctypes.windll.kernel32.CloseHandle(self._mutex)
            self._mutex = None
        runtime.logging.getLogger("p6mcp.tray").info("tray app closed")
        self.app.quit()
