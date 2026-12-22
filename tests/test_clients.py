"""Client adapters on copies of sample config files in a fake user profile (never the real ones)."""

import json
import os
import shutil
import subprocess
import sys

import pytest

from p6mcp import clients, jsonc, tomledit
from p6mcp.clients import base as client_base
from p6mcp.clients import files
from p6mcp.clients.__main__ import main as cli
from p6mcp.clients.base import Launch
from p6mcp.clients.catalog import CATALOG, ENV_VARS as CATALOG_ENV

# CATALOG_ENV: the environment variables that move a client's folder (p6mcp.clients.catalog): cleared in the fake
# profile

LN = Launch(r"C:\Program Files\PrimaPilot\p6mcp-server.exe", [])
V2 = {"command": "python", "args": [r"C:\p6-mcp\p6_mcp_server.py"], "env": {"P6_DB_PATH": r"C:\x\demo.db"}}

CLAUDE = ('{\n  "globalShortcut": "Ctrl+Space",\n  "mcpServers": {\n    "primavera-p6": %s,\n'
          '    "filesystem": {\n      "command": "npx",\n      "args": ["-y", "server-filesystem"]\n    }\n'
          '  },\n  "preferences": {"menuBarEnabled": false}\n}\n') % json.dumps(V2)
VSCODE = ('{\r\n\t// my MCP servers\r\n\t"servers": {\r\n\t\t"github": {"type": "http", "url": "https://x/mcp"},'
          ' // remote\r\n\t},\r\n\t"inputs": [\r\n\t\t{"type": "promptString", "id": "tok", "password": true}\r\n'
          '\t]\r\n}\r\n')


@pytest.fixture
def home(tmp_path, monkeypatch):
    roaming, local, profile = tmp_path / "Roaming", tmp_path / "Local", tmp_path / "User"
    for d in (roaming, local, profile):
        d.mkdir()
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.delenv("CLINE_MCP_SETTINGS_PATH", raising=False)
    for name in CATALOG_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(clients, "launch", lambda: LN)
    monkeypatch.setattr("p6mcp.clients.base.launch", lambda: LN)
    monkeypatch.setattr("p6mcp.clients._running_names", lambda: set())
    return {"roaming": roaming, "local": local, "profile": profile}


def put(path, text, bom=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write((("\ufeff" if bom else "") + text).encode("utf-8"))


def raw(path):
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8")


def backups(cid):
    d = files.backup_dir(cid)
    return sorted(os.listdir(d)) if os.path.isdir(d) else []


def test_nothing_installed(home):
    assert {s.client: s.state for s in clients.scan()} == {a.id: clients.NOT_INSTALLED for a in clients.ADAPTERS}


def test_running_processes_read_in_any_code_page(monkeypatch):
    """tasklist prints window titles in the system code page: image names still read, never raise."""
    from types import SimpleNamespace

    from p6mcp.clients import base
    output = ('"chrome.exe","1234","Console","1","50,000 K"\r\n'
              '"CURSOR.EXE","4321","Console","1","40,000 K","系统标题"\r\n').encode("gb18030")
    monkeypatch.setattr(base.sys, "platform", "win32")
    monkeypatch.setattr(base.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=output))
    assert base._running_names() == {"chrome.exe", "cursor.exe"}


def test_workbuddy_install_keeps_user_servers(home):
    ad = clients.get('workbuddy')
    put(ad.config_path(), CLAUDE)
    assert ad.installed() and ad.skills_dir() == str(home['profile'] / '.workbuddy' / 'skills')
    result = ad.register(LN)
    assert result['backup'] and not ad.register(LN)['changed']
    assert ad.status(LN).entry == {'command': LN.command, 'args': [], 'type': 'stdio'}
    assert ad.unregister()['changed'] and raw(ad.config_path()) == CLAUDE


def test_doubao_existing_stdio_config(home, monkeypatch):
    monkeypatch.setenv('P6MCP_CONFIG', str(home['roaming'] / 'config.json'))
    path = str(home['profile'] / '.doubao-work' / 'mcp.json')
    put(path, CLAUDE)
    ad = clients.get('doubao')
    assert ad.status().transport == 'stdio' and ad.config_path() == path
    assert ad.register(LN)['backup'] and not ad.register(LN)['changed']
    assert ad.status(LN).entry['command'] == LN.command
    assert ad.unregister()['changed'] and raw(path) == CLAUDE


def test_doubao_prepares_http_beside_stdio(home, monkeypatch):
    from p6mcp import config, credentials, supervisor
    monkeypatch.setenv('P6MCP_CONFIG', str(home['roaming'] / 'config.json'))
    monkeypatch.setattr(credentials, 'http_token', lambda create: 'temporary')
    ad = clients.get('doubao')
    os.makedirs(ad.skills_dir())
    assert ad.status().state == clients.NOT_REGISTERED
    assert ad.register()['changed'] and not ad.register()['changed']
    assert ad.status().transport == 'http' and ad.status().state == clients.REGISTERED
    st = config.load()
    assert st.transport == 'stdio' and supervisor._want_http(st) == st.http_port
    assert ad.unregister()['changed'] and supervisor._want_http(st) is None


def test_claude_desktop_register_keeps_everything_else(home):
    ad = clients.get("claude_desktop")
    path = os.path.join(home["roaming"], "Claude", "claude_desktop_config.json")
    put(path, CLAUDE)
    st = ad.status(LN)
    assert st.state == clients.NOT_REGISTERED and st.others == ["primavera-p6"] and st.path == path
    res = ad.register(LN)
    assert res["changed"] and res["backup"] and raw(res["backup"]) == CLAUDE
    data = json.loads(raw(path))
    assert data["mcpServers"]["p6mcp"] == {"command": LN.command, "args": []}
    assert data["mcpServers"]["primavera-p6"] == V2 and data["preferences"] == {"menuBarEnabled": False}
    assert raw(path).startswith(CLAUDE[:CLAUDE.index('"filesystem"')])  # text before our entry untouched
    assert ad.status(LN).state == clients.REGISTERED
    assert ad.register(LN) == {"changed": False, "path": path, "backup": None}  # idempotent, no new backup
    assert ad.unregister()["changed"] and raw(path) == CLAUDE  # back to the original bytes


def test_outdated_entry_is_repaired(home):
    ad = clients.get("cursor")
    path = os.path.join(home["profile"], ".cursor", "mcp.json")
    put(path, json.dumps({"mcpServers": {"p6mcp": {"command": r"D:\old\p6mcp-server.exe", "args": []}}}, indent=2))
    assert ad.status(LN).state == clients.OUTDATED
    ad.register(LN)
    assert ad.status(LN).state == clients.REGISTERED and len(backups("cursor")) == 1


def test_path_comparison_ignores_case_and_separators(home):
    ad = clients.get("cursor")
    path = os.path.join(home["profile"], ".cursor", "mcp.json")
    put(path, json.dumps({"mcpServers": {"p6mcp": {"command": LN.command.upper().replace("\\", "/"), "args": []}}}))
    assert ad.status(LN).state == clients.REGISTERED


def test_vscode_jsonc_comments_crlf_and_bom_kept(home):
    ad = clients.get("vscode")
    path = os.path.join(home["roaming"], "Code", "User", "mcp.json")
    put(path, VSCODE, bom=True)
    ad.register(LN)
    text = raw(path)
    assert text.startswith("\ufeff") and "// my MCP servers" in text and "// remote" in text
    assert "\n" not in text.replace("\r\n", "")
    data = jsonc.loads(text[1:])
    assert data["servers"]["p6mcp"] == {"type": "stdio", "command": LN.command, "args": []}
    assert data["inputs"][0]["id"] == "tok"
    ad.unregister()
    assert jsonc.loads(raw(path)[1:]) == jsonc.loads(VSCODE)


def test_new_file_is_created_for_an_installed_client(home):
    os.makedirs(os.path.join(home["profile"], ".lmstudio"))
    ad = clients.get("lmstudio")
    assert ad.status(LN).state == clients.NOT_REGISTERED
    res = ad.register(LN)
    assert res["backup"] is None and json.loads(raw(res["path"])) == {"mcpServers": {"p6mcp": ad.expected(LN)}}


def test_malformed_file_is_never_touched(home):
    path = os.path.join(home["profile"], ".cursor", "mcp.json")
    bad = '{"mcpServers": {"a": {"command": "x",}}'  # unterminated
    put(path, bad)
    ad = clients.get("cursor")
    st = ad.status(LN)
    assert st.state == clients.ERROR and "unterminated" in st.message
    with pytest.raises(jsonc.JsoncError):
        ad.register(LN)
    assert raw(path) == bad and backups("cursor") == []


def test_not_utf8_is_refused(home):
    path = os.path.join(home["profile"], ".cursor", "mcp.json")
    os.makedirs(os.path.dirname(path))
    with open(path, "wb") as fh:
        fh.write(b'{"mcpServers": {"caf\xe9": {}}}')
    assert clients.get("cursor").status(LN).state == clients.ERROR


def test_failed_write_leaves_the_file_and_no_temp(home, monkeypatch):
    path = os.path.join(home["profile"], ".cursor", "mcp.json")
    original = '{"mcpServers": {}}'
    put(path, original)

    def deny(*_a):
        raise PermissionError("locked")
    monkeypatch.setattr(files.os, "replace", deny)
    monkeypatch.setattr(files.time, "sleep", lambda _s: None)
    with pytest.raises(files.ClientFileError):
        clients.get("cursor").register(LN)
    assert raw(path) == original
    assert [n for n in os.listdir(os.path.dirname(path)) if n.endswith(".tmp")] == []


def test_legacy_entry_removal(home):
    ad = clients.get("claude_desktop")
    path = os.path.join(home["roaming"], "Claude", "claude_desktop_config.json")
    put(path, CLAUDE)
    with pytest.raises(ValueError, match="not a PrimaPilot entry"):
        ad.unregister("filesystem")
    ad.unregister("primavera-p6")
    data = json.loads(raw(path))
    assert "primavera-p6" not in data["mcpServers"] and "filesystem" in data["mcpServers"]


def test_store_install_uses_the_virtualised_file(home):
    pkg = os.path.join(home["local"], "Packages", "Claude_abc123", "LocalCache", "Roaming", "Claude")
    put(os.path.join(pkg, "claude_desktop_config.json"), "{}")
    ad = clients.get("claude_desktop")
    assert ad.installed() and ad.config_path().startswith(pkg)


def test_cline_paths(home, monkeypatch, tmp_path):
    ad = clients.get("cline")
    legacy = os.path.join(home["roaming"], "Code", "User", "globalStorage", "saoudrizwan.claude-dev", "settings",
                          "cline_mcp_settings.json")
    assert not ad.installed()
    put(legacy, '{"mcpServers": {}}')
    assert ad.installed() and ad.config_path() == legacy
    os.makedirs(os.path.join(home["profile"], ".cline"))
    assert ad.config_path() == os.path.join(home["profile"], ".cline", "data", "settings", "cline_mcp_settings.json")
    custom = str(tmp_path / "cline.json")
    monkeypatch.setenv("CLINE_MCP_SETTINGS_PATH", custom)
    assert ad.config_path() == custom
    res = ad.register(LN)
    assert json.loads(raw(res["path"]))["mcpServers"]["p6mcp"] == {"command": LN.command, "args": [],
                                                                    "disabled": False, "autoApprove": []}


def test_backup_retention(home, monkeypatch):
    monkeypatch.setattr(files, "KEEP_BACKUPS", 2)
    path = os.path.join(home["profile"], ".cursor", "mcp.json")
    put(path, "{}")
    ad = clients.get("cursor")
    for i in range(4):
        ad.register(Launch(f"C:\\v{i}\\p6mcp-server.exe"))
    assert len(backups("cursor")) == 2


def test_cli(home, capsys):
    os.makedirs(os.path.join(home["profile"], ".cursor"))
    os.makedirs(os.path.join(home["profile"], ".lmstudio"))
    assert cli(["register", "--detected"]) == 0
    out = capsys.readouterr().out
    assert "cursor: updated" in out and "lmstudio: updated" in out and "Restart" in out
    assert cli(["list", "--json"]) == 0
    states = {s["client"]: s["state"] for s in json.loads(capsys.readouterr().out)}
    assert states["cursor"] == states["lmstudio"] == "registered" and states["vscode"] == "not_installed"
    assert cli(["unregister", "cursor"]) == 0
    assert cli(["register", "nosuch"]) == 1
    assert cli(["snippet", "vscode"]) == 0 and '"servers"' in capsys.readouterr().out


def test_snippets(home):
    s = json.loads(clients.snippet("stdio", ln=LN))
    assert s == {"mcpServers": {"p6mcp": {"command": LN.command, "args": []}}}
    h = json.loads(clients.snippet("http", port=40000, token="abc"))["mcpServers"]["p6mcp"]
    assert h == {"url": "http://127.0.0.1:40000/mcp", "headers": {"Authorization": "Bearer abc"}}
    assert "<access token>" in clients.snippet("http")
    with pytest.raises(ValueError):
        clients.snippet("ftp")


def test_launch_uses_console_python(monkeypatch):
    from p6mcp.clients import base
    monkeypatch.setattr(base.sys, "executable", r"C:\py\pythonw.exe")
    assert base.launch().command == r"C:\py\python.exe" and base.launch().args == ["-m", "p6mcp"]
    monkeypatch.setattr(base.sys, "frozen", True, raising=False)
    monkeypatch.setattr(base.sys, "executable", r"C:\Program Files\PrimaPilot\p6mcp-settings.exe")
    assert base.launch().command == r"C:\Program Files\PrimaPilot\p6mcp-server.exe"


HTTP = clients.HttpTarget("http://127.0.0.1:40000/mcp", "tok-123")


def test_http_entries(home):
    os.makedirs(os.path.join(home["profile"], ".cursor"))
    put(os.path.join(home["roaming"], "Claude", "claude_desktop_config.json"), "{}")
    cursor, claude = clients.get("cursor"), clients.get("claude_desktop")
    cursor.register(LN, HTTP)
    claude.register(LN, HTTP)
    c = json.loads(raw(cursor.config_path()))["mcpServers"]["p6mcp"]
    assert c == {"url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}
    assert json.loads(raw(claude.config_path()))["mcpServers"]["p6mcp"] == {"command": LN.command, "args": []}
    assert cursor.status(LN, http=HTTP).state == clients.REGISTERED
    assert claude.status(LN, http=HTTP).transport == "stdio"
    new_token = clients.HttpTarget(HTTP.url, "tok-456")
    assert cursor.status(LN, http=new_token).state == clients.OUTDATED  # regenerated token: repair
    assert cursor.status(LN).state == clients.OUTDATED  # back to stdio: repair


def test_vscode_http_uses_a_password_prompt(home):
    path = os.path.join(home["roaming"], "Code", "User", "mcp.json")
    put(path, VSCODE)
    ad = clients.get("vscode")
    ad.register(LN, HTTP)
    data = jsonc.loads(raw(path))
    assert data["servers"]["p6mcp"] == {"type": "http", "url": HTTP.url,
                                        "headers": {"Authorization": "Bearer ${input:p6mcp-token}"}}
    assert [i["id"] for i in data["inputs"]] == ["tok", "p6mcp-token"] and "tok-123" not in raw(path)
    ad.register(LN, HTTP)  # idempotent: one prompt only
    assert len(jsonc.loads(raw(path))["inputs"]) == 2
    ad.register(LN)  # back to stdio: the prompt goes
    assert [i["id"] for i in jsonc.loads(raw(path))["inputs"]] == ["tok"]
    ad.register(LN, HTTP)
    ad.unregister()
    assert jsonc.loads(raw(path)) == jsonc.loads(VSCODE) and "// my MCP servers" in raw(path)


def test_cline_http_entry(home, monkeypatch, tmp_path):
    monkeypatch.setenv("CLINE_MCP_SETTINGS_PATH", str(tmp_path / "cline.json"))
    ad = clients.get("cline")
    ad.register(LN, HTTP)
    e = json.loads(raw(ad.config_path()))["mcpServers"]["p6mcp"]
    assert e["type"] == "streamableHttp" and e["url"] == HTTP.url and e["disabled"] is False


# -- Devin (Windsurf), Zed, Gemini CLI: JSON files; Continue: a block file of its own; Codex: TOML

JSON_CLIENTS = {  # id: (folder that marks the install, config file, servers key)
    "devin": (("roaming", "devin"), ("roaming", "devin", "mcp_config.json"), "mcpServers"),
    "zed": (("roaming", "Zed"), ("roaming", "Zed", "settings.json"), "context_servers"),
    "gemini": (("profile", ".gemini"), ("profile", ".gemini", "settings.json"), "mcpServers"),
}
OTHERS = ('{\n  // my settings\n  "theme": "One Dark",\n  "%s": {\n'
          '    "github": {"command": "npx", "args": ["-y", "gh"]} // remote\n  },\n  "telemetry": false\n}\n')


def at(home, parts):
    return os.path.join(home[parts[0]], *parts[1:])


@pytest.mark.parametrize("cid", JSON_CLIENTS)
def test_json_clients_register_update_unregister(home, cid):
    marker, cfg, key = JSON_CLIENTS[cid]
    ad, path = clients.get(cid), at(home, cfg)
    assert ad.status(LN).state == clients.NOT_INSTALLED and ad.config_path() == path
    os.makedirs(at(home, marker))
    assert ad.installed() and ad.status(LN).state == clients.NOT_REGISTERED
    res = ad.register(LN)  # missing file: created
    assert res["changed"] and res["backup"] is None
    assert json.loads(raw(path)) == {key: {"p6mcp": {"command": LN.command, "args": []}}}
    assert ad.status(LN).state == clients.REGISTERED
    assert ad.unregister()["changed"] and json.loads(raw(path)) == {key: {}}

    original = OTHERS % key  # other servers and comments: kept byte for byte outside our entry
    put(path, original)
    res = ad.register(LN)
    assert raw(res["backup"]) == original
    text = raw(path)
    assert text.startswith(original[:original.index("} // remote") + 1])
    assert text.endswith('\n  },\n  "telemetry": false\n}\n') and "// my settings" in text and "// remote" in text
    data = jsonc.loads(text)
    assert data[key]["github"] == {"command": "npx", "args": ["-y", "gh"]} and data["theme"] == "One Dark"
    assert ad.status(LN).state == clients.REGISTERED
    assert ad.register(LN)["changed"] is False

    new = Launch(r"D:\PrimaPilot 2\p6mcp-server.exe", [])  # moved installation: outdated, then repaired
    assert ad.status(new).state == clients.OUTDATED
    ad.register(new)
    assert ad.status(new).state == clients.REGISTERED and jsonc.loads(raw(path))[key]["p6mcp"]["command"] == new.command
    assert ad.unregister()["changed"] and raw(path) == original
    assert len(backups(cid)) >= 3

    bad = '{"%s": {"a": {"command": "x"' % key
    put(path, bad)
    before = backups(cid)
    assert ad.status(LN).state == clients.ERROR
    with pytest.raises(jsonc.JsoncError):
        ad.register(LN)
    assert raw(path) == bad and backups(cid) == before


def test_new_clients_http_entries(home):
    for parts in (("roaming", "devin"), ("roaming", "Zed"), ("profile", ".gemini")):
        os.makedirs(at(home, parts))
    bearer = {"Authorization": "Bearer tok-123"}
    expected = {"devin": {"url": HTTP.url, "headers": bearer}, "zed": {"url": HTTP.url, "headers": bearer},
                "gemini": {"httpUrl": HTTP.url, "headers": bearer}}  # Gemini CLI: url alone would mean SSE
    for cid, entry in expected.items():
        ad = clients.get(cid)
        ad.register(LN, HTTP)
        assert jsonc.loads(raw(ad.config_path()))[ad.container[0]]["p6mcp"] == entry
        assert ad.status(LN, http=HTTP).state == clients.REGISTERED and ad.token_in_file


def test_devin_detection(home):
    ad = clients.get("devin")
    assert not ad.installed()
    put(os.path.join(home["local"], "devin", "bin", "devin.exe"), "")  # the Devin CLI alone
    assert ad.installed() and ad.config_path() == os.path.join(home["roaming"], "devin", "mcp_config.json")


def test_zed_settings_keep_comments_and_crlf(home):
    path = os.path.join(home["roaming"], "Zed", "settings.json")
    original = ('// Zed settings\r\n//\r\n// For information on how to configure Zed, see the docs\r\n{\r\n'
                '  "ui_font_size": 16, // bigger\r\n  "buffer_font_size": 15,\r\n}\r\n')
    put(path, original)
    ad = clients.get("zed")
    ad.register(LN)
    text = raw(path)
    assert text.startswith('// Zed settings\r\n//\r\n') and "// bigger" in text and "\n" not in text.replace("\r\n", "")
    assert jsonc.loads(text)["context_servers"] == {"p6mcp": {"command": LN.command, "args": []}}
    ad.unregister()
    assert jsonc.loads(raw(path)) == {"ui_font_size": 16, "buffer_font_size": 15, "context_servers": {}}


CONTINUE_YAML = "name: Mine\nversion: 1.0.0\nschema: v1\nmcpServers:\n  - name: p6mcp\n    command: x.exe\n"


def test_continue_block_file(home, monkeypatch, tmp_path):
    ad = clients.get("continue")
    folder = os.path.join(home["profile"], ".continue")
    path = os.path.join(folder, "mcpServers", "p6mcp.yaml")
    assert not ad.installed() and ad.config_path() == path
    put(os.path.join(folder, "config.yaml"), "name: Local Config\nversion: 1.0.0\nschema: v1\n")
    assert ad.status(LN).state == clients.NOT_REGISTERED
    res = ad.register(LN)
    assert res["backup"] is None
    data = json.loads(raw(path))  # JSON is valid YAML: Continue reads it as a block
    assert data == {"name": "PrimaPilot", "version": "1.0.0", "schema": "v1",
                    "mcpServers": [{"name": "p6mcp", "command": LN.command, "args": []}]}
    assert ad.status(LN).state == clients.REGISTERED and ad.register(LN)["changed"] is False
    assert raw(os.path.join(folder, "config.yaml")).startswith("name: Local Config")  # the user's config untouched

    new = Launch(r"D:\PrimaPilot 2\p6mcp-server.exe", [])
    assert ad.status(new).state == clients.OUTDATED
    res = ad.register(new)
    assert res["backup"] and json.loads(raw(path))["mcpServers"] == [{"name": "p6mcp", "command": new.command,
                                                                      "args": []}]
    ad.register(LN, HTTP)
    assert json.loads(raw(path))["mcpServers"][0] == {
        "name": "p6mcp", "type": "streamable-http", "url": HTTP.url,
        "requestOptions": {"headers": {"Authorization": "Bearer tok-123"}}}
    assert ad.status(LN, http=HTTP).state == clients.REGISTERED

    res = ad.unregister()  # the file only held our server: deleted, after a backup
    assert res["changed"] and res["backup"] and not os.path.exists(path)
    assert ad.unregister()["changed"] is False

    ad.register(LN)  # a server the user added to our file is kept
    text = raw(path)
    mine = {"name": "other", "command": "npx", "args": ["other"]}
    put(path, jsonc.append_item(text, ["mcpServers"], mine))
    ad.unregister()
    assert json.loads(raw(path))["mcpServers"] == [mine]
    ad.register(LN)
    assert [s["name"] for s in json.loads(raw(path))["mcpServers"]] == ["other", "p6mcp"]

    put(path, CONTINUE_YAML)  # rewritten as YAML: refused, never touched
    before = backups("continue")
    st = ad.status(LN)
    assert st.state == clients.ERROR and "not written by PrimaPilot" in st.message
    with pytest.raises(jsonc.JsoncError):
        ad.register(LN)
    with pytest.raises(jsonc.JsoncError):
        ad.unregister()
    assert raw(path) == CONTINUE_YAML and backups("continue") == before

    monkeypatch.setenv("CONTINUE_GLOBAL_DIR", str(tmp_path / "cont"))
    assert ad.config_path() == str(tmp_path / "cont" / "mcpServers" / "p6mcp.yaml") and not ad.installed()


def test_continue_detected_from_the_extension(home):
    os.makedirs(os.path.join(home["profile"], ".vscode", "extensions", "continue.continue-1.2.3-win32-x64"))
    assert clients.get("continue").installed()


CODEX = '''# Codex settings
model = "gpt-5" # my model
approval_policy = "on-request"

[mcp_servers.github]
command = "npx"   # GitHub
args = ["-y", "@modelcontextprotocol/server-github"]

[mcp_servers.github.env]
GITHUB_TOKEN = "abc"

# my profiles
[profiles.fast]
model = "o4-mini"
'''


def codex_entry(ln=LN):
    return {"command": ln.command, "args": list(ln.args), "startup_timeout_sec": 30, "tool_timeout_sec": 600}


def test_codex_toml(home, monkeypatch, tmp_path):
    import tomllib
    ad = clients.get("codex")
    folder = os.path.join(home["profile"], ".codex")
    path = os.path.join(folder, "config.toml")
    assert not ad.installed() and ad.config_path() == path
    os.makedirs(folder)
    assert ad.status(LN).state == clients.NOT_REGISTERED
    res = ad.register(LN)  # missing file
    assert res["backup"] is None
    assert raw(path) == ("[mcp_servers.p6mcp]\ncommand = 'C:\\Program Files\\PrimaPilot\\p6mcp-server.exe'\nargs = []\n"
                         "startup_timeout_sec = 30\ntool_timeout_sec = 600\n")
    assert ad.status(LN).state == clients.REGISTERED
    assert ad.unregister()["changed"] and raw(path) == ""

    put(path, CODEX)  # comments and other tables kept byte for byte
    res = ad.register(LN)
    assert raw(res["backup"]) == CODEX
    text = raw(path)
    assert text.startswith(CODEX + "\n[mcp_servers.p6mcp]\n")
    data = tomllib.loads(text)
    assert data["mcp_servers"]["p6mcp"] == codex_entry() and data["mcp_servers"]["github"]["env"] == {
        "GITHUB_TOKEN": "abc"} and data["profiles"] == {"fast": {"model": "o4-mini"}}
    assert ad.status(LN).state == clients.REGISTERED and ad.register(LN)["changed"] is False
    assert ad.unregister()["changed"] and raw(path) == CODEX

    # an existing entry (written by hand, with an env subtable elsewhere) is replaced where it stands
    by_hand = CODEX.replace("# my profiles\n", "[mcp_servers.p6mcp]\ncommand = 'D:\\old\\p6mcp-server.exe' # old\n"
                            "args = []\n\n# my profiles\n") + "\n[mcp_servers.p6mcp.env]\nP6_USER = \"me\"\n"
    put(path, by_hand)
    assert ad.status(LN).state == clients.OUTDATED
    ad.register(LN)
    text = raw(path)
    head = by_hand[:by_hand.index("[mcp_servers.p6mcp]")]
    assert text.startswith(head + "[mcp_servers.p6mcp]\ncommand = 'C:\\Program Files")
    assert text.endswith("tool_timeout_sec = 600\n\n# my profiles\n[profiles.fast]\nmodel = \"o4-mini\"\n")
    assert tomllib.loads(text)["mcp_servers"]["p6mcp"] == codex_entry() and ad.status(LN).state == clients.REGISTERED

    ad.register(LN, HTTP)
    assert tomllib.loads(raw(path))["mcp_servers"]["p6mcp"] == {
        "url": HTTP.url, "http_headers": {"Authorization": "Bearer tok-123"}, "startup_timeout_sec": 30,
        "tool_timeout_sec": 600}
    assert ad.status(LN, http=HTTP).state == clients.REGISTERED

    # a broken file, then an entry written as an inline table: refused, never touched
    for bad, state in (('model = "gpt-5\n', clients.ERROR), ('[mcp_servers]\np6mcp = { command = "x" }\n',
                                                            clients.OUTDATED)):
        put(path, bad)
        before = backups("codex")
        assert ad.status(LN).state == state
        with pytest.raises(jsonc.JsoncError):
            ad.register(LN)
        with pytest.raises(jsonc.JsoncError):
            ad.unregister()
        assert raw(path) == bad and backups("codex") == before

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    assert ad.config_path() == str(tmp_path / "codex-home" / "config.toml") and not ad.installed()


def test_codex_cli_and_v2_entry(home, capsys):
    folder = os.path.join(home["profile"], ".codex")
    put(os.path.join(folder, "config.toml"), '[mcp_servers.primavera-p6]\ncommand = "python"\n'
                                             'args = ["C:\\\\p6-mcp\\\\p6_mcp_server.py"]\n')
    ad = clients.get("codex")
    assert ad.status(LN).others == ["primavera-p6"]
    assert cli(["register", "codex"]) == 0 and "codex: updated" in capsys.readouterr().out
    ad.unregister("primavera-p6")
    assert raw(ad.config_path()).startswith("[mcp_servers.p6mcp]\n")
    assert cli(["unregister", "codex"]) == 0 and raw(ad.config_path()) == ""


# ---- the second tier: clients wired from yetone/magpie's per-agent library tables (p6mcp.clients.catalog) ----

HTTP = clients.HttpTarget("http://127.0.0.1:39217/mcp", "tok-123")
CATALOG_IDS = [a.id for a in CATALOG]


def _make_installed(ad):
    """Create the folder that makes a catalog client count as installed (its config folder in the fake profile)."""
    os.makedirs(ad.agent_dir(), exist_ok=True)


@pytest.mark.parametrize("cid", CATALOG_IDS)
def test_catalog_client_round_trip(home, cid):
    """Every catalog client: detected by its folder, stdio and HTTP entries written and read back as current,
    the entry removed again, and the P6 skills installed in its own skills folder and taken out again."""
    ad = clients.get(cid)
    assert ad.status(LN).state == clients.NOT_INSTALLED
    _make_installed(ad)
    assert ad.installed() and ad.status(LN).state == clients.NOT_REGISTERED
    assert ad.register(LN)["changed"]
    st = ad.status(LN)
    assert st.state == clients.REGISTERED and st.entry == ad.stdio_entry(LN)
    assert not ad.register(LN)["changed"]
    if ad.supports_http:
        assert ad.register(LN, http=HTTP)["changed"]
        assert ad.status(LN, http=HTTP).state == clients.REGISTERED
        assert ad.status(LN, http=HTTP).entry == ad.http_entry(HTTP)
        assert ad.status(LN).state == clients.OUTDATED
    assert ad.unregister()["changed"] and ad.status(LN).state == clients.NOT_REGISTERED
    if ad.skills_dir():
        res = ad.install_skills("full", False)
        assert res["changed"] and res["written"] and os.path.isdir(ad.skills_dir())
        assert ad.skills_state("full", False) == clients.SKILLS_INSTALLED
        assert ad.remove_skills()["removed"] and ad.skills_state("full", False) == clients.SKILLS_NONE


def test_catalog_entry_shapes(home):
    """The entry each client's own `mcp add` writes (magpie internal/library/mcp.go encode)."""
    shapes = {
        # id: (stdio entry, http entry)
        "qwen": ({"command": LN.command, "args": []},
                 {"httpUrl": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "kimi": ({"command": LN.command, "args": []},
                 {"url": HTTP.url, "transport": "http", "headers": {"Authorization": "Bearer tok-123"}}),
        "droid": ({"type": "stdio", "command": LN.command, "args": []},
                  {"type": "http", "url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "qoder": ({"command": LN.command, "args": []},
                  {"type": "http", "url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "copilot": ({"type": "local", "command": LN.command, "args": [], "tools": ["*"]},
                    {"type": "http", "url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"},
                     "tools": ["*"]}),
        "antigravity": ({"command": LN.command, "args": []},
                        {"serverUrl": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "kiro": ({"command": LN.command, "args": []},
                 {"url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "pi": ({"command": LN.command, "args": []},
               {"url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "opencode": ({"type": "local", "command": [LN.command], "enabled": True},
                     {"type": "remote", "url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"},
                      "enabled": True}),
        "crush": ({"type": "stdio", "command": LN.command, "args": []},
                  {"type": "http", "url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "zcode": ({"type": "stdio", "command": LN.command, "args": []},
                  {"type": "http", "url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "minimax": ({"type": "stdio", "command": LN.command, "args": []},
                    {"type": "http", "url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "commandcode": ({"transport": "stdio", "enabled": True, "command": LN.command, "args": []},
                        {"transport": "http", "enabled": True, "url": HTTP.url,
                         "headers": {"Authorization": "Bearer tok-123"}}),
        "grok": ({"command": LN.command, "args": []},
                 {"url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "trae_cn": ({"command": LN.command, "args": []},
                    {"url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "openclaw": ({"command": LN.command, "args": []},
                     {"url": HTTP.url, "transport": "streamable-http",
                      "headers": {"Authorization": "Bearer tok-123"}}),
        "juggler": ({"command": LN.command, "args": []},
                    {"url": HTTP.url, "transport": "http", "headers": {"Authorization": "Bearer tok-123"}}),
        "omp": ({"command": LN.command, "args": []},
                {"type": "http", "url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "omo": ({"command": LN.command, "args": []},
                {"url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "mu": ({"command": LN.command, "args": []},
               {"url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "feynman": ({"command": LN.command, "args": []},
                    {"url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "oi": ({"command": LN.command, "args": []},
               {"url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "ante": ({"command": LN.command, "args": []},
                 {"url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "deeptutor": ({"type": "stdio", "command": LN.command, "args": []},
                      {"type": "streamableHttp", "url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
        "liveagent": ({"enabled": True, "transport": "stdio", "command": LN.command, "args": []},
                      {"enabled": True, "transport": "http", "url": HTTP.url,
                       "headers": {"Authorization": "Bearer tok-123"}}),
        "bub": ({"command": LN.command, "args": []},
                {"url": HTTP.url, "transport": "http", "headers": {"Authorization": "Bearer tok-123"}}),
        "fx": ({"command": LN.command, "args": []},
               {"type": "http", "url": HTTP.url, "headers": {"Authorization": "Bearer tok-123"}}),
    }
    for cid, (stdio, http) in shapes.items():
        ad = clients.get(cid)
        _make_installed(ad)
        assert ad.stdio_entry(LN) == stdio and ad.http_entry(HTTP) == http, cid


def test_catalog_keeps_user_entries_and_detects_by_folder(home):
    """A user's own servers in the same file stay untouched; without its folder a client is not installed."""
    ad = clients.get("qwen")
    assert not ad.installed() and ad.status(LN).state == clients.NOT_INSTALLED
    folder = os.path.join(home["profile"], ".qwen")
    path = os.path.join(folder, "settings.json")
    put(path, '{\n  // my settings\n  "theme": "dark",\n  "mcpServers": {"mine": {"command": "x", "args": []}}\n}\n')
    assert ad.installed()
    assert ad.register(LN)["changed"]
    data = jsonc.loads(raw(path))
    assert data["theme"] == "dark" and data["mcpServers"]["mine"] == {"command": "x", "args": []}
    assert data["mcpServers"]["p6mcp"] == {"command": LN.command, "args": []}
    assert ad.unregister()["changed"] and "// my settings" in raw(path)
    assert jsonc.loads(raw(path))["mcpServers"] == {"mine": {"command": "x", "args": []}}


def test_catalog_folder_overrides(home, monkeypatch):
    """The environment variables each client's own docs name move its folder."""
    monkeypatch.setenv("QWEN_HOME", str(home["profile"] / "custom-qwen"))
    assert clients.get("qwen").config_path() == str(home["profile"] / "custom-qwen" / "settings.json")
    monkeypatch.setenv("COPILOT_HOME", str(home["profile"] / "custom-copilot"))
    assert clients.get("copilot").installed() is False
    os.makedirs(home["profile"] / "custom-copilot")
    assert clients.get("copilot").config_path() == str(home["profile"] / "custom-copilot" / "mcp-config.json")
    monkeypatch.setenv("QODER_CONFIG_DIR", str(home["profile"] / "custom-qoder"))
    assert clients.get("qoder").skills_dir() == str(home["profile"] / "custom-qoder" / "skills")
    # Kimi Code: ~/.kimi-code when present, else ~/.kimi when present, else ~/.kimi-code
    assert clients.get("kimi").agent_dir() == str(home["profile"] / ".kimi-code")
    os.makedirs(home["profile"] / ".kimi")
    assert clients.get("kimi").agent_dir() == str(home["profile"] / ".kimi")
    os.makedirs(home["profile"] / ".kimi-code")
    assert clients.get("kimi").agent_dir() == str(home["profile"] / ".kimi-code")
    # OpenCode: OPENCODE_CONFIG_DIR wins, else XDG_CONFIG_HOME/opencode
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(home["profile"] / "oc"))
    assert clients.get("opencode").config_path() == str(home["profile"] / "oc" / "opencode.json")
    # a relative value names nothing to write: the default folder is used
    monkeypatch.setenv("QWEN_HOME", "relative-path")
    assert clients.get("qwen").config_path() == str(home["profile"] / ".qwen" / "settings.json")


def test_codebuddy_picks_the_existing_config_file(home):
    ad = clients.get("codebuddy")
    folder = home["profile"] / ".codebuddy"
    folder.mkdir()
    assert ad.config_path() == str(folder / ".mcp.json")
    put(str(folder / "mcp.json"), '{"mcpServers": {}}')
    assert ad.config_path() == str(folder / "mcp.json")
    put(str(home["profile"] / ".codebuddy.json"), '{"mcpServers": {}}')
    assert ad.config_path() == str(folder / "mcp.json")  # the folder's own file first


# ---- second pass of the catalog (2026-12-22): containers, env overrides and the one-click install ----


def test_catalog_containers_and_paths(home):
    """Where every second-pass client keeps its servers and the key they live under (magpie targets.go)."""
    p, local, roaming = home["profile"], home["local"], home["roaming"]
    expected = {
        "crush": (local / "crush" / "crush.json", ("mcp", "p6mcp")),
        "zcode": (p / ".zcode" / "cli" / "config.json", ("mcp", "servers", "p6mcp")),
        "minimax": (p / ".minimax" / "mcp.json", ("mcpServers",)),
        "commandcode": (p / ".commandcode" / "mcp.json", ("mcpServers",)),
        "grok": (p / ".grok" / "config.toml", ("mcp_servers", "p6mcp")),
        "trae_cn": (roaming / "Trae CN" / "User" / "mcp.json", ("mcpServers",)),
        "openclaw": (p / ".openclaw" / "openclaw.json", ("mcp", "servers", "p6mcp")),
        "juggler": (p / ".juggler" / "mcp.json", ("mcpServers",)),
        "omp": (p / ".omp" / "agent" / "mcp.json", ("mcpServers",)),
        "omo": (p / ".omo" / "agent" / "mcp.json", ("mcpServers",)),
        "mu": (p / ".mu" / "agent" / "mcp.json", ("mcpServers",)),
        "feynman": (p / ".feynman" / "agent" / "mcp.json", ("mcpServers",)),
        "oi": (p / ".config" / "oi" / "mcp.json", ("servers",)),
        "ante": (p / ".ante" / "mcp.json", ("mcpServers",)),
        "deeptutor": (local / "Open DeepTutor" / "workspace" / "data" / "user" / "settings" / "mcp.json",
                      ("servers",)),
        "liveagent": (p / ".liveagent" / "config.json.live-mcp.json", ("mcpServers",)),
        "bub": (p / ".bub" / "mcp.json", ("mcpServers",)),
        "fx": (p / ".fx" / "mcp.json", ("mcpServers",)),
    }
    for cid, (path, keys) in expected.items():
        ad = clients.get(cid)
        assert os.path.normcase(ad.config_path()) == os.path.normcase(str(path)), cid
        _make_installed(ad)
        assert ad.register(LN)["changed"], cid
        text = raw(str(path))
        data = tomledit.loads(text) if path.suffix == ".toml" else jsonc.loads(text)
        node = data
        keys = (*keys, "p6mcp") if keys[-1] != "p6mcp" else keys
        for key in keys:
            node = node[key]
        assert node == ad.stdio_entry(LN), cid


def test_second_pass_folder_overrides(home, monkeypatch):
    """The environment variables each client's own code reads to move its folder (magpie internal/agent)."""
    p = home["profile"]
    monkeypatch.setenv("MINIMAX_DATA_DIR", str(p / "mm"))
    assert clients.get("minimax").agent_dir() == str(p / "mm")
    monkeypatch.setenv("GROK_HOME", str(p / "gk"))
    assert clients.get("grok").config_path() == str(p / "gk" / "config.toml")
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(p / "oc-state"))
    assert clients.get("openclaw").config_path() == str(p / "oc-state" / "openclaw.json")
    monkeypatch.setenv("OPENCLAW_CONFIG_PATH", str(p / "oc.json"))
    assert clients.get("openclaw").config_path() == str(p / "oc.json")
    monkeypatch.delenv("OPENCLAW_CONFIG_PATH")
    monkeypatch.delenv("OPENCLAW_STATE_DIR")
    monkeypatch.setenv("OPENCLAW_PROFILE", "work")
    assert clients.get("openclaw").agent_dir() == str(p / ".openclaw-work")
    monkeypatch.setenv("JUGGLER_CONFIG_DIR", str(p / "jug"))
    assert clients.get("juggler").config_path() == str(p / "jug" / "mcp.json")
    monkeypatch.setenv("OMP_PROFILE", "dev")
    assert clients.get("omp").config_path() == str(p / ".omp" / "profiles" / "dev" / "agent" / "mcp.json")
    monkeypatch.delenv("OMP_PROFILE")
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(p / "pi-agent"))
    assert clients.get("omp").config_path() == str(p / "pi-agent" / "mcp.json")
    monkeypatch.delenv("PI_CODING_AGENT_DIR")
    monkeypatch.setenv("OMO_CODING_AGENT_DIR", str(p / "omo"))
    assert clients.get("omo").config_path() == str(p / "omo" / "mcp.json")
    monkeypatch.setenv("FEYNMAN_HOME", str(p / "fh"))
    assert clients.get("feynman").agent_dir() == str(p / "fh" / ".feynman" / "agent")
    monkeypatch.setenv("ANTE_HOME", str(p / "ante"))
    assert clients.get("ante").config_path() == str(p / "ante" / "mcp.json")
    monkeypatch.setenv("LIVEAGENT_HOME", str(p / "la"))
    assert clients.get("liveagent").config_path() == str(p / "la" / "config.json.live-mcp.json")
    monkeypatch.setenv("BUB_HOME", str(p / "bub"))
    assert clients.get("bub").config_path() == str(p / "bub" / "mcp.json")
    # a movable LiveAgent data folder written by LiveAgent itself (~/.liveagent/data-dir.json)
    default = p / ".liveagent"
    moved = p / "LA-moved"
    default.mkdir()
    moved.mkdir()
    (default / "data-dir.json").write_text(json.dumps({"path": str(moved)}), encoding="utf-8")
    monkeypatch.delenv("LIVEAGENT_HOME")
    assert clients.get("liveagent").config_path() == str(moved / "config.json.live-mcp.json")


def test_catalog_skills_shared_folder(home):
    """Bub reads ~/.agents/skills (the shared Agent Skills folder), not a folder of its own (magpie targets.go)."""
    assert clients.get("bub").skills_dir() == str(home["profile"] / ".agents" / "skills")
    for cid in ("openclaw", "ante", "deeptutor"):
        assert clients.get(cid).skills_dir() is None


def test_install_all_registers_and_installs_skills_in_detected_clients(home):
    for cid in ("qwen", "grok", "openclaw", "juggler"):
        _make_installed(clients.get(cid))
    recs = clients.install_all("full", False)
    by = {r["client"]: r for r in recs}
    assert set(by) == {"qwen", "grok", "openclaw", "juggler"}  # installed clients only
    for cid in ("qwen", "grok", "openclaw", "juggler"):
        assert by[cid]["mcp"] == "installed" and by[cid]["error"] is None, cid
        assert clients.get(cid).status(LN).state == clients.REGISTERED
    assert by["openclaw"]["skills"] == "unsupported"
    for cid in ("qwen", "grok", "juggler"):
        assert by[cid]["skills"] == "installed" and by[cid]["written"], cid
        assert clients.get(cid).skills_state("full", False) == clients.SKILLS_INSTALLED
    # a second run changes nothing
    again = {r["client"]: r for r in clients.install_all("full", False)}
    assert all(r["mcp"] == "current" and r["error"] is None for r in again.values()), {
        k: (v["mcp"], v["skills"], v["error"]) for k, v in again.items()}
    assert all(r["skills"] in ("current", "unsupported") for r in again.values())
    # HTTP mode writes the HTTP entry for clients that speak it
    recs = clients.install_all("full", False, http=HTTP, ids=["qwen", "openclaw"])
    by = {r["client"]: r for r in recs}
    assert by["qwen"]["mcp"] == "updated" and by["openclaw"]["mcp"] == "updated"
    assert clients.get("qwen").status(LN, http=HTTP).state == clients.REGISTERED
    assert clients.get("openclaw").status(LN, http=HTTP).state == clients.REGISTERED


def test_install_all_keeps_going_when_one_client_is_broken(home):
    for cid in ("qwen", "grok"):
        _make_installed(clients.get(cid))
    put(clients.get("qwen").config_path(), "{ not valid json")
    recs = {r["client"]: r for r in clients.install_all("full", False)}
    assert recs["qwen"]["mcp"] == "error" and recs["qwen"]["error"]
    assert recs["grok"]["mcp"] == "installed" and recs["grok"]["error"] is None
    assert raw(clients.get("qwen").config_path()) == "{ not valid json"  # never overwritten


def test_install_all_cli(home, capsys):
    _make_installed(clients.get("qwen"))
    assert cli(["install-all"]) == 0
    out = capsys.readouterr().out
    assert "qwen" in out and "mcp: installed" in out
    assert cli(["install-all"]) == 0
    assert "mcp: current" in capsys.readouterr().out


def test_install_all_registers_all_45_clients(home):
    """Every supported client can be registered by the one-click install once its folder exists."""
    assert len(clients.ADAPTERS) >= 45

    def make_installed(ad):
        if hasattr(ad, "agent_dir"):
            os.makedirs(ad.agent_dir(), exist_ok=True)
        elif ad.id == "claude_code":  # Claude Code is known by its ~/.claude.json
            open(os.path.join(os.environ["USERPROFILE"], ".claude.json"), "a", encoding="utf-8").close()
        else:
            os.makedirs(os.path.dirname(ad.config_path()), exist_ok=True)

    for ad in clients.ADAPTERS:
        if ad.id in ("doubao",):  # its register path is the app's own connector file, covered by its own tests
            continue
        make_installed(ad)
        assert ad.installed(), ad.id
    recs = clients.install_all("basic", False)
    assert {r["client"] for r in recs} == {a.id for a in clients.ADAPTERS if a.id != "doubao"}
    assert all(r["error"] is None for r in recs), [(r["client"], r["error"]) for r in recs if r["error"]]
    assert all(r["mcp"] == "installed" for r in recs)


# ---- space-free install alias (C:\\P6MCP -> ...\\Programs\\P6 MCP) ----


def test_norm_follows_the_alias_junction(tmp_path, monkeypatch):
    """An entry written with C:\\P6MCP\\p6mcp-server.exe matches one written with the real install path."""
    if sys.platform != "win32":
        pytest.skip("directory junctions are Windows only")
    target = tmp_path / "Programs" / "P6 MCP"
    target.mkdir(parents=True)
    (target / "p6mcp-server.exe").write_bytes(b"MZ")
    alias = tmp_path / "P6MCP"
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(target)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("this account cannot create a directory junction")
    a = str(alias / "p6mcp-server.exe")
    b = str(target / "p6mcp-server.exe")
    assert client_base._norm(a) == client_base._norm(b)
    assert client_base._norm({"command": a, "args": []}) == client_base._norm({"command": b, "args": []})


def test_ensure_alias_creates_a_junction_for_an_install_path_with_a_space(tmp_path, monkeypatch):
    if sys.platform != "win32":
        pytest.skip("directory junctions are Windows only")
    target = tmp_path / "Programs" / "P6 MCP"
    target.mkdir(parents=True)
    (target / "p6mcp-server.exe").write_bytes(b"MZ")
    alias = tmp_path / "P6MCP"
    monkeypatch.setattr(client_base, "ALIAS_DIR", str(alias))
    monkeypatch.setattr(client_base.sys, "frozen", True, raising=False)
    monkeypatch.setattr(client_base.sys, "executable", str(target / "p6mcp-settings.exe"))
    assert client_base.ensure_alias() == str(alias)
    assert client_base.alias_dir() == str(alias)
    assert client_base.launch() == Launch(str(alias / "p6mcp-server.exe"))
    assert os.path.isfile(os.path.join(str(alias), "p6mcp-server.exe"))  # through the junction
    # an existing alias that points at another folder is never redirected
    other = tmp_path / "Other"
    other.mkdir()
    (other / "p6mcp-server.exe").write_bytes(b"MZ")
    monkeypatch.setattr(client_base, "ALIAS_DIR", str(tmp_path / "P6MCP-other"))
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "P6MCP-other"), str(other)],
                          capture_output=True)
    if made.returncode == 0:
        assert client_base.ensure_alias(str(target)) is None
    # no space in the path: no alias needed
    plain = tmp_path / "PrimaPilot"
    plain.mkdir()
    (plain / "p6mcp-server.exe").write_bytes(b"MZ")
    assert client_base.ensure_alias(str(plain)) is None


def test_launch_without_frozen_never_touches_the_alias(monkeypatch):
    assert client_base.ensure_alias() is None


def _junction(alias, target) -> bool:
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(target)], capture_output=True)
    return made.returncode == 0


@pytest.mark.skipif(sys.platform != "win32", reason="directory junctions are Windows only")
def test_ensure_alias_replaces_a_broken_junction_left_by_an_earlier_install(tmp_path, monkeypatch):
    """A machine-wide install removed earlier leaves C:\\P6MCP dangling; the new install takes the name over."""
    old = tmp_path / "Old Programs" / "PrimaPilot"
    old.mkdir(parents=True)
    target = tmp_path / "New Programs" / "P6 MCP"
    target.mkdir(parents=True)
    (target / "p6mcp-server.exe").write_bytes(b"MZ")
    alias = tmp_path / "P6MCP"
    if not _junction(alias, old):
        pytest.skip("this account cannot create a directory junction")
    shutil.rmtree(old)  # the earlier installation is gone: the junction now dangles
    assert os.path.lexists(str(alias)) and not os.path.exists(str(alias))
    monkeypatch.setattr(client_base, "ALIAS_DIR", str(alias))
    monkeypatch.setattr(client_base.sys, "frozen", True, raising=False)
    monkeypatch.setattr(client_base.sys, "executable", str(target / "p6mcp-settings.exe"))
    assert client_base.ensure_alias() == str(alias)
    assert os.path.samefile(str(alias), str(target))
    assert os.path.isfile(os.path.join(str(alias), "p6mcp-server.exe"))
    assert client_base.launch() == Launch(str(alias / "p6mcp-server.exe"))


@pytest.mark.skipif(sys.platform != "win32", reason="directory junctions are Windows only")
def test_ensure_alias_leaves_a_real_folder_alone(tmp_path, monkeypatch):
    target = tmp_path / "Programs" / "P6 MCP"
    target.mkdir(parents=True)
    (target / "p6mcp-server.exe").write_bytes(b"MZ")
    alias = tmp_path / "P6MCP"
    alias.mkdir()
    (alias / "notes.txt").write_text("mine", encoding="utf-8")
    monkeypatch.setattr(client_base, "ALIAS_DIR", str(alias))
    monkeypatch.setattr(client_base.sys, "frozen", True, raising=False)
    monkeypatch.setattr(client_base.sys, "executable", str(target / "p6mcp-settings.exe"))
    assert client_base.ensure_alias() is None
    assert (alias / "notes.txt").read_text(encoding="utf-8") == "mine" and not client_base._is_dir_link(str(alias))
    assert client_base.remove_alias() is False and (alias / "notes.txt").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="directory junctions are Windows only")
def test_remove_alias_only_removes_a_link_to_this_installation(tmp_path, monkeypatch):
    target = tmp_path / "Programs" / "P6 MCP"
    target.mkdir(parents=True)
    (target / "p6mcp-server.exe").write_bytes(b"MZ")
    other = tmp_path / "Other"
    other.mkdir()
    (other / "keep.txt").write_text("keep", encoding="utf-8")
    alias = tmp_path / "P6MCP"
    monkeypatch.setattr(client_base, "ALIAS_DIR", str(alias))
    if not _junction(alias, other):
        pytest.skip("this account cannot create a directory junction")
    # a link to another folder that is still there is not ours: left alone, and its folder untouched
    assert client_base.remove_alias(str(target)) is False
    assert os.path.samefile(str(alias), str(other))
    os.rmdir(str(alias))  # removes the junction only
    assert (other / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert _junction(alias, target)
    assert client_base.remove_alias(str(target)) is True
    assert not os.path.lexists(str(alias)) and (target / "p6mcp-server.exe").exists()
    # a broken link left behind by another installation is cleaned up on uninstall too
    gone = tmp_path / "Gone"
    gone.mkdir()
    assert _junction(alias, gone)
    os.rmdir(str(gone))
    assert client_base.remove_alias(str(target)) is True and not os.path.lexists(str(alias))


def test_claude_code_is_not_detected_by_another_clients_skills_folder(home):
    """Cursor, VS Code and Gemini CLI write the P6 skills into ~/.claude/skills: that alone is not Claude Code."""
    skill = home["profile"] / ".claude" / "skills" / "p6-float-check"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("x", encoding="utf-8")
    assert not clients.get("claude_code").installed()
    (home["profile"] / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
    assert clients.get("claude_code").installed()
