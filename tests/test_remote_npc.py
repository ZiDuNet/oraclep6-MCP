"""NPS/NPC remote-access setup, persistent configuration and supervised processes."""

import io
import json
import os
import sys
import time

import pytest

from p6mcp import config, credentials, supervisor
from p6mcp.remote import manage, supervise
from p6mcp.supervisor import DISABLED, RUNNING

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = "nps.example.com:8024"


@pytest.fixture
def child_env(tmp_path, monkeypatch):
    monkeypatch.setenv("P6MCP_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    return tmp_path


def settings(tmp_path, **extra):
    values = {"remote_enabled": True, "remote_privacy_ack": True, "remote_public_host": "nps.example.com",
              "remote_nps_server": SERVER, "remote_mode": "domain", "remote_port": 41990, **extra}
    config.save(values, str(tmp_path / "config.json"))
    return config.load


def test_nps_config_validation():
    assert config.nps_server_ok(SERVER)
    assert config.nps_server_ok("127.0.0.1:8024")
    for value in ("nps.example.com", "https://nps.example.com:8024", "a:0", "a:65536"):
        assert not config.nps_server_ok(value)
    with pytest.raises(config.ConfigError, match="remote_nps_server"):
        config.validate({"remote_nps_server": "nps.example.com"})


def test_quickcommand_connection_writes_exact_tcp_parameters(child_env, monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(supervise, 'npc_path', lambda: 'npc.exe')
    from p6mcp.remote import quickcommand
    conn, vkey = quickcommand.decode("bnBzOuWNjuS4uuacrHxucHMuYmoucGFnZXAuY246ODAyNHw5aWxrbnkyMXc1cHUzM3M0fGZhbHNl")
    path = supervise.write_npc_connection(quickcommand.dump_public(conn), vkey)
    text = Path(path).read_text(encoding='utf-8')
    assert 'server_addr=nps.bj.pagep.cn:8024\nconn_type=tcp\n' in text
    assert vkey in text


def test_quickcommand_uses_the_operator_public_host_not_the_tunnel_host(tmp_path, monkeypatch):
    from p6mcp import config, credentials
    monkeypatch.setenv("P6MCP_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("P6MCP_SECRET_SERVICE", "PrimaPilot-test-quickcommand")
    vault = {}
    monkeypatch.setattr(credentials, "get", lambda name: vault.get(name))
    monkeypatch.setattr(credentials, "set", lambda name, value: vault.__setitem__(name, value))
    monkeypatch.setattr(credentials, "delete", lambda name: vault.pop(name, None) is not None)
    encoded = "bnBzOuWNjuS4uuacrHxucHMuYmoucGFnZXAuY246ODAyNHx0ZXN0LWtleS1mb3ItdGVzdHxmYWxzZQ=="
    data = manage.apply_quickcommand({"schema_version": 4}, encoded, save=lambda value: config.save(value))
    assert data["remote_public_host"] == config.NPS_PUBLIC_HOST
    assert data["remote_nps_server"] == "tcp://nps.bj.pagep.cn:8024"
    assert data["remote_nps_connection"] and "test-key-for-test" not in str(data["remote_nps_connection"])
    assert vault["remote:npc_vkey"] == "test-key-for-test"


def test_reverse_proxy_host_and_forwarded_ip():
    from p6mcp.remote.server import RemoteGuard

    seen = {}

    async def app(scope, receive, send):
        from p6mcp.remote.audit import CLIENT_IP
        seen.update(host=dict(scope["headers"])[b"host"], ip=CLIENT_IP.get())
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    sent = []

    async def send(message):
        sent.append(message)

    guard = RemoteGuard(app, "domain", "nps.example.com", None)
    headers = [(b"host", b"nps.example.com"), (b"content-length", b"0"),
               (b"x-forwarded-for", b"203.0.113.8, 10.0.0.1")]
    import asyncio
    asyncio.run(guard({"type": "http", "method": "GET", "path": "/mcp", "headers": headers},
                      lambda: None, send))
    assert seen == {"host": b"nps.example.com", "ip": "203.0.113.8"}
    assert sent[0]["status"] == 204


def test_independent_public_origin_drives_oauth_and_host_checks(p6):
    import httpx2 as httpx
    from p6mcp.remote import server as remote

    origin = "https://p6.other.example:8443"
    verifier = remote_auth_verifier()
    p6.set(remote_public_host="p6.other.example:8443", remote_public_url=origin, remote_mode="domain")
    st = p6.config.load()
    assert st.remote_public_url == origin
    srv = remote.build_mcp(st, verifier)
    assert str(srv.settings.auth.issuer_url) == origin
    assert srv.settings.auth.resource_server_url is None

    app = remote.build_app(st, verifier)
    port = __import__("conftest").free_port()
    import threading
    import time
    uvicorn_server = remote.make_server(app, port)
    thread = threading.Thread(target=uvicorn_server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not uvicorn_server.started:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        response = httpx.get(f"http://127.0.0.1:{port}/.well-known/oauth-protected-resource/mcp",
                             headers={"Host": "p6.other.example:8443"}, timeout=5)
        assert response.status_code == 404
        denied = httpx.get(f"http://127.0.0.1:{port}/mcp", headers={"Host": "nps.example.com"}, timeout=5)
        assert denied.status_code == 421
    finally:
        uvicorn_server.config.timeout_graceful_shutdown = 0.2
        uvicorn_server.should_exit = True
        thread.join(10)


def remote_auth_verifier():
    from mcp.server.auth.provider import AccessToken

    class Verifier:
        async def verify_token(self, token):
            if token != "read-token":
                return None
            return AccessToken(token=token, client_id="test-client", scopes=["p6:read"],
                               expires_at=int(time.time()) + 3600,
                               resource="https://p6.other.example:8443/mcp", claims={"grant": "grant-a"})

    return Verifier()


def test_manage_saves_vkey_outside_config_and_clears(child_env, monkeypatch):
    vault = {}
    monkeypatch.setattr(credentials, "set", lambda k, v: vault.__setitem__(k, v))
    monkeypatch.setattr(credentials, "delete", lambda k: vault.pop(k, None) is not None)
    out = manage.apply_setup({"p6_user": "TYPED"}, SERVER, "npc-secret")
    assert out["remote_nps_server"] == SERVER and out["remote_public_host"] == "nps.example.com"
    assert out["remote_mode"] == "domain" and out["p6_user"] == "TYPED"
    assert vault == {"remote:npc_vkey": "npc-secret"}
    assert "npc-secret" not in json.dumps(out)
    for bad in ("", "two\nlines"):
        with pytest.raises(ValueError):
            manage.apply_setup({}, SERVER, bad)
    path = supervise.write_npc_config(SERVER, "npc-secret")
    cleared = manage.clear(out)
    assert not os.path.exists(path)
    assert cleared["remote_nps_server"] is None and cleared["remote_public_host"] is None
    assert not cleared["remote_enabled"] and vault == {}


def test_manage_allows_independent_public_proxy(monkeypatch):
    monkeypatch.setattr(credentials, "set", lambda k, v: None)
    monkeypatch.setattr(credentials, "delete", lambda k: None)
    out = manage.apply_setup({}, SERVER, "npc-secret", "https://p6.other.example:8443")
    assert out["remote_public_host"] == "p6.other.example:8443"
    assert out["remote_public_url"] == "https://p6.other.example:8443"
    assert manage.public_address(out) == "https://p6.other.example:8443"
    config.validate(out)
    ip = manage.apply_setup({}, "192.0.2.10:8024", "npc-secret")
    assert ip["remote_public_host"] == "192.0.2.10"
    config.validate(ip)
    ipv6 = manage.apply_setup({}, "[2001:db8::10]:8024", "npc-secret")
    assert ipv6["remote_public_host"] == "[2001:db8::10]"
    assert manage.public_address(ipv6) == "https://[2001:db8::10]"
    config.validate(ipv6)


def test_persistent_npc_config_and_command(child_env, monkeypatch):
    path = supervise.write_npc_config(SERVER, "npc-secret")
    text = open(path, encoding="utf-8").read()
    assert path.endswith("npc.conf") and "vkey=npc-secret" in text
    assert "server_addr=nps.example.com:8024" in text
    assert "target_addr" not in text and "server_port" not in text and "[common]" in text
    assert "disable_remote_update=true" in text
    exe = child_env / "npc.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setenv(supervise.NPC_ENV, str(exe))
    command = supervise.tunnel_command((SERVER, "digest"))
    assert command[0] == str(exe) and f"-config={path}" in command
    assert "npc-secret" not in " ".join(command)
    assert "-log=stdout" in command


def test_npc_path_installed(monkeypatch, tmp_path):
    app = tmp_path / "P6MCP"
    (app / "_internal" / "npc").mkdir(parents=True)
    exe = app / "_internal" / "npc" / "npc.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(app / "p6mcp-settings.exe"))
    monkeypatch.setattr(sys, "_MEIPASS", str(app / "_internal"), raising=False)
    assert supervise.npc_path() == str(exe)
    exe.unlink()
    assert supervise.npc_path() is None


def running_server():
    import p6mcp
    root = os.path.dirname(os.path.dirname(p6mcp.__file__))
    code = (f"import sys,time; sys.path.insert(0, r'{root}'); from p6mcp import runtime; "
            "runtime.write_status('running', 41990); "
            "runtime.write_status('running', 41990, name='remote', url='https://nps.example.com/mcp'); time.sleep(60)")
    return lambda port: [sys.executable, "-c", code]


def test_remote_host_runs_npc_and_keeps_awake(child_env, monkeypatch):
    awake = []
    shared = supervisor.Supervisor(settings=settings(child_env), command=running_server())
    host = supervise.RemoteHost(shared, vkey=lambda: "npc-secret", tunnel_cmd=lambda key: [sys.executable, "-c",
                                "import time; time.sleep(60)"], awake=awake.append)
    try:
        shared.tick()
        deadline = time.monotonic() + 20
        while host.tick().server.state != RUNNING:
            shared.tick()
            assert time.monotonic() < deadline
            time.sleep(0.2)
        host.tick()
        assert host.tunnel.proc is not None
        text = open(supervise.npc_config_path(), encoding="utf-8").read()
        assert "vkey=npc-secret" in text and "server_addr=" + SERVER in text
        monkeypatch.setattr(supervisor, "READY_AFTER", 0.2)
        time.sleep(0.25)
        assert host.tick().tunnel.state == RUNNING
        key = host._want_tunnel(config.load())
        assert key[0] == SERVER and "npc-secret" not in repr(key)
        host.stop()
        assert shared.proc.poll() is None
    finally:
        host.stop()
        shared.stop()
    assert awake == [True, False] and os.path.isfile(supervise.npc_config_path())


def test_remote_host_off_or_missing_vkey(child_env):
    shared = supervisor.Supervisor(settings=settings(child_env, remote_enabled=False))
    host = supervise.RemoteHost(shared, vkey=lambda: "key", tunnel_cmd=lambda k: ["x"], awake=lambda on: None)
    assert host.tick().state == DISABLED
    host = supervise.RemoteHost(shared, settings=settings(child_env), vkey=lambda: None,
                                tunnel_cmd=lambda k: ["x"], awake=lambda on: None)
    try:
        assert host.tick().state == "error" and "NPC VKey" in host.tick().error
    finally:
        host.stop()


def test_cli_forget_removes_npc_vkey(child_env, monkeypatch):
    from p6mcp.remote import cli
    from p6mcp.remote.store import Store, default_path
    Store()
    monkeypatch.setattr(credentials, "delete", lambda key: True)
    out = io.StringIO()
    assert cli.main(["forget"], out=out) == 0 and not os.path.exists(default_path())


def test_npc_pin_and_build_wiring():
    sys.path.insert(0, os.path.join(ROOT, "packaging"))
    try:
        import npc as pin
    finally:
        sys.path.pop(0)
    assert pin.VERSION == "v1.1.61" and len(pin.ARCHIVE_SHA256) == len(pin.EXE_SHA256) == 64
    assert pin.URL == "https://github.com/ZiDuNet/nps/releases/download/v1.1.61/windows_amd64_client.tar.gz"
    spec = open(os.path.join(ROOT, "packaging", "p6mcp.spec"), encoding="utf-8").read()
    assert "npc.exe" in spec and "NPC-LICENSE.txt" in spec
    assert "packaging\\npc.py" in open(os.path.join(ROOT, "packaging", "build.ps1"), encoding="utf-8").read()
    assert "python packaging/npc.py" in open(os.path.join(ROOT, ".github", "workflows", "release.yml"),
                                               encoding="utf-8").read()
    assert "ZiDuNet/nps" in open(os.path.join(ROOT, "NOTICE"), encoding="utf-8").read()
