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
    assert p.status.text().startswith("Not configured") and p.setup_btn.text().replace("&", "") == "Save connection"
    assert not p.enabled.isEnabled() and not p.remove_btn.isEnabled() and p.address.text() == ""
    assert p.server.isReadOnly() and p.server.text() == f"https://{HOST}/"
    p.run_setup()
    assert "NPC vkey" in p.progress.text()


def test_setup_saves_at_once_and_keeps_other_edits(qtbot, win, env):
    win.set_data(dict(win.data, p6_user="TYPED"))  # an unsaved edit elsewhere
    p = page(win)
    p.token.setText("  npc-secret  ")
    p.run_setup()
    disk = json.loads(open(config.config_path(), encoding="utf-8").read())
    assert disk["remote_public_host"] == HOST and disk["remote_nps_server"] == SERVER
    assert "p6_user" not in disk or disk["p6_user"] != "TYPED"  # the other edit was not saved with it
    assert win.data["p6_user"] == "TYPED" and win.dirty()
    assert env["vault"] == {"remote:npc_vkey": "npc-secret"}
    assert p.token.text() == "" and p.address.text() == f"https://{HOST}/mcp"
    assert "Connection saved" in p.progress.text() and "reverse proxy" in p.progress.text()
    assert p.setup_btn.text().replace("&", "") == "Save changes" and p.enabled.isEnabled()
    assert "npc-secret" not in json.dumps(disk)
    p.run_setup()
    assert env["vault"] == {"remote:npc_vkey": "npc-secret"}  # a blank field retains the saved key
    p.reveal_token.setChecked(True)
    assert p.token.text() == "npc-secret"


def test_setup_accepts_an_independent_public_domain(qtbot, win):
    p = page(win)
    p.token.setText("npc-secret")
    p.public_url.setText("https://p6.other.example:8443")
    p.run_setup()
    disk = json.loads(open(config.config_path(), encoding="utf-8").read())
    assert disk["remote_public_url"] == "https://p6.other.example:8443"
    assert disk["remote_public_host"] == "p6.other.example:8443"
    assert p.address.text() == "https://p6.other.example:8443/mcp"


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


def test_connected_apps_and_revoke(qtbot, env):
    store = Store()
    for name, url, scopes in (("Claude", "https://claude.ai/api/mcp/auth_callback", ["p6:read"]),
                              ("ChatGPT", "https://chatgpt.com/connector_platform_oauth_redirect",
                               ["p6:read", "p6:write"])):
        req = store.add_pending({"client_id": name, "client_name": name, "via": "cimd"}, url, "s",
                                "c" * 43, ["p6:read"], f"https://{HOST}/mcp")
        store.decide(req["pair"], True, "p6:write" in scopes)
        store.finish_pending(req["id"])
    w = set_up(qtbot, env)
    p = page(w)
    assert p.clients.rowCount() == 2 and p.clients.item(0, 0).text() == "Claude (claude.ai)"
    assert p.clients.item(1, 3).text() == "Read and edit" and not p.revoke_btn.isEnabled()
    p.clients.selectRow(0)
    p.revoke_selected()
    assert p.clients.rowCount() == 1 and [g["client_name"] for g in store.grants()] == ["ChatGPT"]
    p.revoke_all()
    assert p.clients.rowCount() == 0 and store.grants() == []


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


def test_shared_service_tabs_and_bearer_actions(qtbot, env):
    from PySide6.QtGui import QGuiApplication
    w = make(qtbot, {"language": "zh", "tool_profile": "full", "allow_writes": True})
    w.open_page("nav.server")
    s = w.page(ServerPage)
    p = page(w)
    assert s.tabs.buttons["local"].isChecked() and not p.issue_btn.isEnabled()
    s.port.setValue(40773)
    s.tabs.buttons["remote"].click()
    assert "127.0.0.1:40773" in p.proxy.text() and s.address.text() == "http://127.0.0.1:40773/mcp"
    p.token.setText("tunnel-key")
    p.public_url.setText("https://external.example:9443/mcp")
    s.tabs.buttons["local"].click()
    s.http.click()
    s.tabs.buttons["remote"].click()
    assert p.token.text() == "tunnel-key"
    p.setup_btn.click()
    assert p.address.text() == "https://external.example:9443/mcp"
    assert credentials.REMOTE_TOKEN not in env["vault"]
    p.enabled.click()
    p.manage_btn.click()
    assert s.tabs.buttons["access"].isChecked() and not p.bearer_edits.isEnabled()
    p.issue_btn.click()
    token = env["vault"][credentials.REMOTE_TOKEN]
    assert p.bearer["scopes"] == ["p6:read"] and token not in p.bearer_status.text()
    p.copy_auth.click()
    assert QGuiApplication.clipboard().text() == f"Bearer {token}"
    p.copy_token.click()
    assert QGuiApplication.clipboard().text() == token
    assert Store().grants()[0]["last_used"] is None
    p.edits.click()
    assert not p.bearer_edits.isEnabled()
    assert w.save() and p.bearer_edits.isEnabled()
    assert token not in open(config.config_path(), encoding="utf-8").read()
    p.bearer_edits.click()
    env["answers"]["value"] = False
    p.issue_btn.click()
    assert token == env["vault"][credentials.REMOTE_TOKEN]
    env["answers"]["value"] = True
    p.issue_btn.click()
    assert p.bearer["scopes"] == ["p6:read", "p6:write"]
    assert Store().check_access(token) is None and p.clients.rowCount() == 1
    p.clients.selectRow(0)
    p.revoke_btn.click()
    assert credentials.REMOTE_TOKEN not in env["vault"] and not p.copy_auth.isEnabled()
    assert env["vault"]["remote:npc_vkey"] == "tunnel-key" and env["vault"][credentials.HTTP_TOKEN]
    qtbot.waitUntil(lambda: w.page(ClientsPage).job is None, timeout=15000)


def test_bearer_change_public_url_and_save_failure(win, env, monkeypatch):
    p = page(win)
    p.token.setText("initial-key")
    p.setup_btn.click()
    p.issue_btn.click()
    old = env["vault"][credentials.REMOTE_TOKEN]
    p.public_url.setText("https://other.example")
    p.token.setText("replacement-key")
    with monkeypatch.context() as m:
        def fail(data):
            raise OSError("disk error")
        m.setattr(config, "save", fail)
        p.setup_btn.click()
    assert "disk error" in p.progress.text()
    assert env["vault"]["remote:npc_vkey"] == "initial-key" and Store().check_access(old)
    p.setup_btn.click()
    assert env["vault"]["remote:npc_vkey"] == "replacement-key" and not Store().check_access(old)
    assert p.address.text() == "https://other.example/mcp" and not p.copy_auth.isEnabled()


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
