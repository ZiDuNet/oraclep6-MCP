"""Remote access UI, approval window and tray, with Credential Manager faked."""

import json
import os

import pytest
from conftest import free_port

pytestmark = pytest.mark.qt
pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from p6mcp import config, credentials, i18n  # noqa: E402
from p6mcp.remote.store import Store  # noqa: E402
from p6mcp.settings_app import remote_page  # noqa: E402
from p6mcp.settings_app.approval import ApprovalDialog  # noqa: E402
from p6mcp.settings_app.clients_page import ClientsPage  # noqa: E402
from p6mcp.settings_app.pages import ServerPage  # noqa: E402
from p6mcp.settings_app.remote_page import RemotePage  # noqa: E402
from p6mcp.settings_app.window import SettingsWindow  # noqa: E402

HOST = "nps.bj.pagep.cn"
SERVER = f"wss://{HOST}:443/ws"
QUICK_COMMAND = "bnBzOuWNjuS4uuacrHxucHMuYmoucGFnZXAuY246ODAyNHw5aWxrbnkyMXc1cHUzM3M0fGZhbHNl"
VKEY = "9ilkny21w5pu33s4"


@pytest.fixture(autouse=True)
def english_ui():
    """These assertions target English; do not inherit another xdist test's process-wide language."""
    i18n.set_language("en")
    yield
    i18n.set_language("en")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("P6MCP_CONFIG", str(tmp_path / "config.json"))
    for var, sub in (("APPDATA", "Roaming"), ("LOCALAPPDATA", "Local"), ("USERPROFILE", "User")):
        (tmp_path / sub).mkdir()
        monkeypatch.setenv(var, str(tmp_path / sub))
    monkeypatch.setattr("p6mcp.clients._running_names", lambda: set())
    monkeypatch.setattr("p6mcp.shop.fetch_index", lambda *a, **k: {"skills": [], "error": "offline", "url": ""})
    monkeypatch.setattr("p6mcp.updates.check", lambda *a, **k: {"current": "1.0.0", "latest": "1.0.0",
                                                                  "newer": False, "url": "x", "error": None})
    monkeypatch.setattr("p6mcp.settings_app.window.startup.sync", lambda data: None)
    # the tray's single instance pipe, per process: another xdist worker's tray, or the installed app, never answers
    monkeypatch.setattr("p6mcp.settings_app.tray.instance_name", lambda: f"p6mcp-tray-test-{os.getpid()}")
    monkeypatch.setattr(SettingsWindow, "ask_close", lambda self: "discard")
    monkeypatch.setattr(SettingsWindow, "ask_changed", lambda self: "overwrite")
    answers = {"value": True, "asked": []}

    def ask(parent, title, text, warning=True):
        answers["asked"].append(text)
        return answers["value"]
    monkeypatch.setattr(remote_page, "ask", ask)
    vault = {}
    monkeypatch.setattr("p6mcp.credentials.set", lambda k, v: vault.__setitem__(k, v))
    monkeypatch.setattr("p6mcp.credentials.get", lambda k: vault.get(k))
    monkeypatch.setattr("p6mcp.credentials.delete", lambda k: vault.pop(k, None) is not None)
    cf_calls = []
    return {"answers": answers, "vault": vault, "cf": cf_calls, "tmp": tmp_path}


def make(qtbot, data):
    config.save(data)
    w = SettingsWindow()
    qtbot.addWidget(w)
    qtbot.waitUntil(lambda: w.page(ClientsPage).job is None, timeout=15000)
    return w


@pytest.fixture
def win(qtbot, env):
    w = make(qtbot, {"language": "en"})
    yield w
    i18n.set_language("en")


def page(w) -> RemotePage:
    return w.page(RemotePage)


def test_not_set_up(win):
    p = page(win)
    assert p.status.text().startswith("Paste the quick command")
    assert p.setup_btn.text().replace("&", "") == "Save connection"
    assert not p.enabled.isEnabled() and not p.remove_btn.isEnabled()
    assert p.token.placeholderText().startswith("Paste the NPS quick command")
    p.run_setup()
    assert "Paste the quick command" in p.progress.text()


def test_setup_saves_at_once_and_keeps_other_edits(qtbot, win, env):
    win.set_data(dict(win.data, p6_user="TYPED"))  # an unsaved edit elsewhere
    p = page(win)
    p.token.setText("  " + QUICK_COMMAND + "  ")
    p.run_setup()
    disk = json.loads(open(config.config_path(), encoding="utf-8").read())
    assert disk["remote_public_host"] == HOST and disk["remote_nps_server"] == "tcp://nps.bj.pagep.cn:8024"
    assert "p6_user" not in disk or disk["p6_user"] != "TYPED"  # the other edit was not saved with it
    assert win.data["p6_user"] == "TYPED" and win.dirty()
    assert env["vault"] == {"remote:npc_vkey": VKEY}
    assert p.token.text() == ""
    assert "Quick command parsed" in p.progress.text()
    assert p.setup_btn.text().replace("&", "") == "Save changes" and p.enabled.isEnabled()
    assert VKEY not in json.dumps(disk) and QUICK_COMMAND not in json.dumps(disk)
    p.run_setup()
    assert env["vault"] == {"remote:npc_vkey": VKEY}  # an empty field cannot silently replace the saved key


def set_up(qtbot, env, **extra):
    return make(qtbot, dict({"language": "en", "remote_public_host": HOST, "remote_mode": "domain",
                             "remote_nps_server": SERVER}, **extra))


def test_switches_ask_first(qtbot, env):
    w = set_up(qtbot, env)
    p = page(w)
    env["answers"]["value"] = False
    p.enabled.setChecked(True)
    assert not p.enabled.isChecked() and not w.data.get("remote_enabled")
    env["answers"]["value"] = True
    p.enabled.setChecked(True)
    assert w.data["remote_enabled"] and w.data["remote_privacy_ack"] and w.dirty()
    asked = len(env["answers"]["asked"])
    p.enabled.setChecked(False)
    p.enabled.setChecked(True)
    assert len(env["answers"]["asked"]) == asked  # the notice is asked once
    env["answers"]["value"] = False
    p.edits.setChecked(True)
    assert not p.edits.isChecked() and not w.data.get("remote_allow_writes")
    env["answers"]["value"] = True
    p.edits.setChecked(True)
    p.awake.setChecked(False)
    assert w.data["remote_allow_writes"] is True and w.data["remote_keep_awake"] is False
    # file downloads and uploads: off by default, asked before turning on
    assert not p.files.isChecked() and not w.data.get("remote_allow_files")
    env["answers"]["value"] = False
    p.files.setChecked(True)
    assert not p.files.isChecked() and not w.data.get("remote_allow_files")
    env["answers"]["value"] = True
    p.files.setChecked(True)
    assert w.data["remote_allow_files"] is True
    p.files.setChecked(False)
    assert w.data["remote_allow_files"] is False
    assert "Save" in p.status.text()


def test_remove_clears_local_nps_connection(qtbot, env):
    env["vault"].update({"remote:npc_vkey": "t", "remote:relay_secret": "s"})
    w = set_up(qtbot, env, remote_enabled=True, remote_privacy_ack=True)
    p = page(w)
    p.run_remove()
    assert env["vault"] == {}
    disk = json.loads(open(config.config_path(), encoding="utf-8").read())
    assert disk["remote_public_host"] is None and disk["remote_enabled"] is False and disk["remote_cf"] is None
    assert disk["remote_nps_server"] is None


def test_french_page(qtbot, env):
    w = make(qtbot, {"language": "fr"})
    try:
        w.open_page("nav.remote")
        assert page(w).setup_btn.text().replace("&", "") == "Enregistrer la connexion"
        assert "Service MCP" in [w.nav.item(i).text() for i in range(w.nav.count())]
        tab = w.page(ServerPage).tabs.buttons["remote"]
        assert tab.text().replace("&", "") == "Accès à distance" and tab.isChecked()
    finally:
        i18n.set_language("en")


def test_shared_service_has_only_local_and_remote_tabs_and_one_global_token(qtbot, env):
    w = make(qtbot, {"language": "zh", "tool_profile": "full", "allow_writes": True})
    w.open_page("nav.server")
    s, p = w.page(ServerPage), page(w)
    assert list(s.tabs.buttons) == ["local", "remote"]
    assert not hasattr(p, "issue_btn") and not hasattr(p, "public_url")
    assert p.edits.isEnabled() is False and p.files.isEnabled() is False
    p.token.setText(QUICK_COMMAND)
    p.setup_btn.click()
    assert p.edits.isEnabled() and p.files.isEnabled()
    assert credentials.REMOTE_TOKEN not in env["vault"]
    assert not hasattr(p, "copy_auth") and not hasattr(p, "clients")


def test_quickcommand_save_failure_restores_old_vkey(win, env, monkeypatch):
    p = page(win)
    p.token.setText(QUICK_COMMAND)
    with monkeypatch.context() as m:
        m.setattr(config, "save", lambda data: (_ for _ in ()).throw(OSError("disk error")))
        p.setup_btn.click()
    assert "disk error" in p.progress.text()
    assert "remote:npc_vkey" not in env["vault"]


# ----------------------------------------------------------------- approval window and tray

REQ = {"id": "r1", "pair": "ABC234", "client_name": "Claude", "redirect_uri": "https://claude.ai/api/mcp/auth_callback"}


def test_approval_dialog_needs_the_typed_code(qtbot):
    from PySide6.QtWidgets import QLabel
    calls = []

    def decide(rid, code, ok, edits):
        calls.append((rid, code, ok, edits))
        if ok and code.upper() != REQ["pair"]:
            return {"mismatch": True}
        return {"status": "approved" if ok else "denied"}
    d = ApprovalDialog(REQ, True, decide)
    qtbot.addWidget(d)
    texts = " ".join(lab.text() for lab in d.findChildren(QLabel))
    assert REQ["pair"] not in texts and "claude.ai" in texts  # the PC never shows the code: it is typed
    assert d.deny_btn.isDefault() and d.edits.isEnabled() and not d.approve_btn.isEnabled()
    d.code.setText("WRONG1")
    d.approve_btn.click()
    assert d.error.isVisibleTo(d) and "Tries left: 2" in d.error.text() and d.code.text() == ""
    d.code.setText("abc234")
    d.edits.setChecked(True)
    d.approve_btn.click()
    assert calls[-1] == ("r1", "abc234", True, True) and d.result_text == "approved"
    d2 = ApprovalDialog(dict(REQ, via="dcr"), False, decide)
    qtbot.addWidget(d2)
    assert not d2.edits.isEnabled() and "not verified" in " ".join(lab.text() for lab in d2.findChildren(QLabel))
    d2.deny_btn.click()
    assert calls[-1] == ("r1", "", False, False) and d2.result_text == "denied"
    d3 = ApprovalDialog(REQ, True, decide)
    qtbot.addWidget(d3)
    for _ in range(3):  # three wrong codes deny the request
        d3.code.setText("ZZZZZZ")
        d3.approve_btn.click()
    assert d3.result_text == "denied" and calls[-1] == ("r1", "", False, False)


class FakeRemote:
    def __init__(self):
        from p6mcp.remote.supervise import RemoteState
        from p6mcp.supervisor import DISABLED, State
        self.state = RemoteState(State(DISABLED), State(DISABLED))
        self.stopped = 0

    def tick(self):
        return self.state

    def stop(self):
        self.stopped += 1

    def restart(self):
        return self.state


@pytest.mark.skip(reason="Per-client OAuth approvals were replaced by the single global MCP token.")
def test_tray_approvals_and_stop(qtbot, env, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from p6mcp import supervisor
    from p6mcp.settings_app import tray as tray_mod
    config.save({"language": "en", "remote_enabled": True, "remote_privacy_ack": True, "remote_public_host": HOST,
                 "remote_nps_server": SERVER, "remote_allow_writes": True})

    class Sup:
        state = supervisor.State(supervisor.DISABLED)

        def tick(self):
            return self.state

        def stop(self):
            pass

    remote = FakeRemote()
    app = tray_mod.TrayApp(QApplication.instance(), Sup(), remote=remote)
    try:
        store = Store()
        req = store.add_pending({"client_id": "c", "client_name": "ChatGPT", "via": "cimd"},
                                "https://chatgpt.com/connector_platform_oauth_redirect", "s", "c" * 43, ["p6:read"],
                                f"https://{HOST}/mcp")
        app.poll_approvals()
        dlg = app.approvals[req["id"]]
        qtbot.addWidget(dlg)
        assert dlg.edits.isEnabled() and not dlg.approve_btn.isEnabled()
        dlg.code.setText(req["pair"])  # as read in the user's browser
        dlg.edits.setChecked(True)
        dlg.approve_btn.click()
        assert store.pending(req["id"])["status"] == "approved" and "p6:write" in store.pending(req["id"])["scopes"]
        app.poll_approvals()
        assert req["id"] not in app.approvals  # decided: no longer waiting
        other = store.add_pending({"client_id": "c", "client_name": "Claude", "via": "cimd"},
                                  "https://claude.ai/api/mcp/auth_callback", "s", "c" * 43, ["p6:read"],
                                  f"https://{HOST}/mcp")
        app.poll_approvals()
        assert other["id"] in app.approvals
        store.decide(other["pair"], False)  # decided elsewhere (command line): the window closes
        app.poll_approvals()
        assert other["id"] not in app.approvals
        app.stop_remote()
        assert remote.stopped >= 1 and config.read_file(config.config_path())[0]["remote_enabled"] is False
        assert app.keep_running() in (True, False)
    finally:
        app._shutdown()


@pytest.mark.skip(reason="Browser OAuth pairing was replaced by the single global MCP token.")
def test_tray_window_waits_for_connect(qtbot, env, monkeypatch):
    """3.3: no approval window when a request arrives; the page's Connect button opens it with the code filled in,
    the notification or tray menu opens it to type the code; the Connect listener runs while remote access is on."""
    from PySide6.QtWidgets import QApplication

    from p6mcp import supervisor
    from p6mcp.settings_app import tray as tray_mod
    port = free_port()
    config.save({"language": "en", "remote_enabled": True, "remote_privacy_ack": True, "remote_public_host": HOST,
                 "remote_nps_server": SERVER,
                 "remote_pair_port": port})

    class Sup:
        state = supervisor.State(supervisor.DISABLED)

        def tick(self):
            return self.state

        def stop(self):
            pass

    app = tray_mod.TrayApp(QApplication.instance(), Sup(), remote=FakeRemote())
    monkeypatch.setattr(app, "_show_on_arrival", lambda: False)  # as with a notification area icon
    try:
        store = Store()
        client = {"client_id": "c", "client_name": "Claude", "via": "cimd"}
        req = store.add_pending(client, "https://claude.ai/api/mcp/auth_callback", "s", "c" * 43, ["p6:read"],
                                f"https://{HOST}/mcp", "key-0123456789")
        app.poll_approvals()
        assert app.pair_listener is not None and app.pair_listener.running and app.pair_listener.port == port
        dlg = app.approvals[req["id"]]
        qtbot.addWidget(dlg)
        assert not dlg.isVisible()  # nothing covers the browser page
        app._paired(store.local_hint(req["id"], req["pair"], "key-0123456789"), req["pair"])
        assert dlg.isVisible() and dlg.code.text() == req["pair"] and dlg.approve_btn.isEnabled()
        assert dlg.deny_btn.isDefault() and "Connect" in dlg.error.text()
        dlg.hide()
        other = store.add_pending(client, "https://claude.ai/api/mcp/auth_callback", "s", "c" * 43, ["p6:read"],
                                  f"https://{HOST}/mcp")
        app.poll_approvals()
        assert not app.approvals[other["id"]].isVisible()
        qtbot.addWidget(app.approvals[other["id"]])
        app.show_approvals()  # tray menu Approve a connection / notification click: type the code
        assert app.approvals[other["id"]].isVisible() and app.approvals[other["id"]].code.text() == ""
        app.stop_remote()
        assert app.pair_listener is None
    finally:
        app._shutdown()
