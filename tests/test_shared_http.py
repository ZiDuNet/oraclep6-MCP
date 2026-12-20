"""Single listener, local and remote access switches and the managed MCP Bearer grant."""

import asyncio
import json
import shutil
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2 as httpx
import pytest
from conftest import free_port
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from p6mcp import config, credentials, http_server, runtime, supervisor
from p6mcp.remote import READ_SCOPE, WRITE_SCOPE, manage
from p6mcp.remote.store import Store
from tests.test_http import _body, post

HOST = "mcp.project.example:8443"
RESOURCE = f"https://{HOST}/mcp"


@pytest.fixture
def vault(tmp_path, monkeypatch):
    values = {}
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(credentials, "get", values.get)
    monkeypatch.setattr(credentials, "set", values.__setitem__)
    monkeypatch.setattr(credentials, "delete", lambda key: values.pop(key, None) is not None)
    return values


def test_upgrade_port_and_saved_settings(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setenv("P6MCP_CONFIG", str(path))
    legacy = dict(config.DEFAULTS, remote_port=39218, remote_enabled=True)
    path.write_text(json.dumps(legacy), encoding="utf-8")
    st = config.load()
    assert st.http_port == 39217 and not st.config_error
    assert "remote_port" not in st.raw
    assert config.validate(dict(legacy, remote_port=40642))["http_port"] == 40642
    assert config.validate(dict(legacy, http_port=43333, remote_port=40642))["http_port"] == 43333
    assert config.validate(dict(legacy, transport="http", remote_port=40642))["http_port"] == 39217
    assert config.validate(dict(legacy, remote_port=39217))["http_port"] == 39217
    config.save(st.raw)
    assert "remote_port" not in json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("local,remote", [(False, False), (True, False), (False, True), (True, True)])
def test_switches_use_one_supervisor(p6, vault, local, remote):
    p6.set(transport="http" if local else "stdio", remote_enabled=remote, remote_privacy_ack=True,
           remote_nps_server=config.NPS_BRIDGE, remote_public_host=HOST, remote_mode="domain")
    assert supervisor._want_http(config.load()) == (39217 if local or remote else None)
    p6.set(remote_privacy_ack=False)
    assert supervisor._want_http(config.load()) == (39217 if local else None)


def test_bearer_rotation_and_failed_vault_write(vault, monkeypatch):
    store = Store()
    token = store.issue_bearer(RESOURCE)
    assert store.check_access(token)["scopes"] == [READ_SCOPE]
    assert vault[credentials.REMOTE_TOKEN] == token
    with monkeypatch.context() as m:
        def fail(*args):
            raise credentials.SecretStoreError("test unavailable")
        m.setattr(credentials, "set", fail)
        with pytest.raises(credentials.SecretStoreError):
            store.issue_bearer(RESOURCE)
    assert store.check_access(token) and len(store.grants()) == 1
    new = store.issue_bearer(RESOURCE, edits=True)
    assert new != token and store.check_access(token) is None
    assert store.check_access(new)["scopes"] == [READ_SCOPE, WRITE_SCOPE]
    assert store.revoke_all() == 1 and not store.check_access(new)
    assert credentials.REMOTE_TOKEN not in vault


def test_remote_only_server_creates_the_global_token(p6, vault, monkeypatch):
    vault.pop(credentials.HTTP_TOKEN, None)
    p6.set(
        transport="stdio",
        remote_enabled=True,
        remote_privacy_ack=True,
        remote_nps_server=config.NPS_BRIDGE,
        remote_public_host=HOST,
    )

    class Server:
        started = True

        def startup(self, *args, **kwargs):
            pass

        def run(self):
            pass

    monkeypatch.setattr(http_server, "make_server", lambda *args, **kwargs: Server())
    from p6mcp import settings_logic

    monkeypatch.setattr(settings_logic, "port_free", lambda port: True)
    assert http_server.serve(managed=True) == 0
    assert credentials.http_token(create=False)
    saved = Path(config.config_path()).read_text(encoding="utf-8")
    assert credentials.HTTP_TOKEN not in json.loads(saved)


def wait_for(state):
    end = time.monotonic() + 20
    while runtime.read_status("remote")["state"] != state:
        assert time.monotonic() < end, runtime.read_status("remote")
        time.sleep(0.05)


@pytest.fixture
def live(p6, vault):
    port = free_port()
    data = manage.apply_setup(p6.cfg, config.NPS_BRIDGE, "test-npc-key", RESOURCE)
    p6.set(**data, http_port=port, transport="http", remote_enabled=True, remote_privacy_ack=True,
           remote_allow_writes=True)
    local = credentials.http_token()
    store = Store()
    bearer = local
    srv = http_server.make_server(port, managed=True)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    try:
        wait_for("running")
        end = time.monotonic() + 10
        while not srv.started and time.monotonic() < end:
            time.sleep(0.01)
        assert srv.started and srv.config.host == "127.0.0.1"
        yield f"http://127.0.0.1:{port}/mcp", local, bearer, store
    finally:
        srv.config.timeout_graceful_shutdown = 0.2
        srv.should_exit = True
        thread.join(15)
        assert not thread.is_alive()


def headers(token, public=True):
    result = {"authorization": f"Bearer {token}"}
    if public:
        result["host"] = HOST
    return result


@asynccontextmanager
async def session(url, token, public=True):
    async with httpx.AsyncClient(headers=headers(token, public), timeout=30, trust_env=False) as client:
        async with streamable_http_client(url, http_client=client) as streams:
            async with ClientSession(streams[0], streams[1]) as s:
                await s.initialize()
                yield s


def test_auth_routes_and_live_rotation(live, p6):
    url, local, bearer, store = live
    assert post(url, {}).status_code == 401
    denied = post(url, {"host": HOST})
    assert denied.status_code == 401 and "resource_metadata" not in denied.headers["www-authenticate"]
    assert post(url, headers("wrong-token")).status_code == 401
    assert post(url, headers(local)).status_code == 200
    assert post(url, {**headers(local, False), "x-forwarded-host": HOST}).status_code == 403
    assert post(url, headers(local, False)).status_code == 200
    assert post(url, headers(bearer)).status_code == 200
    assert post(url, {**headers(bearer), "host": "elsewhere.test"}).status_code == 421
    metadata = httpx.get(url.removesuffix("/mcp") + "/.well-known/oauth-protected-resource/mcp",
                         headers={"host": HOST}, trust_env=False)
    assert metadata.status_code == 404
    new_local = credentials.regenerate_http_token()
    assert post(url, headers(local, False)).status_code == 401
    assert post(url, headers(new_local, False)).status_code == 200
    assert post(url, headers(bearer)).status_code == 401
    assert post(url, headers(new_local)).status_code == 200
    assert post(url, headers(new_local, False)).status_code == 200
    for path in [config.config_path(), store.path, runtime.status_path("remote")]:
        with open(path, "rb") as f:
            contents = f.read()
        assert all(value.encode() not in contents for value in (local, new_local, "test-npc-key"))


def test_toggle_and_reconfigure_without_resetting_local_session(live, p6):
    url, local, bearer, store = live

    async def run():
        async with session(url, local, False) as client:
            p6.set(remote_enabled=False)
            assert post(url, headers(bearer)).status_code == 421
            wait_for("stopped")
            assert (await client.list_tools()).tools
            p6.set(remote_enabled=True)
            wait_for("running")
            assert post(url, headers(bearer)).status_code == 200
            assert _body(await client.call_tool("p6_list_projects", {}))["rows"]
            p6.set(transport="stdio")
            assert post(url, headers(local, False)).status_code == 403
            assert post(url, headers(bearer)).status_code == 200
            p6.set(transport="http", remote_public_host="new.example", remote_public_url="https://new.example")
            end = time.monotonic() + 20
            while runtime.read_status("remote").get("state") == "running":
                assert time.monotonic() < end
                await asyncio.sleep(0.1)
            while runtime.read_status("remote").get("state") != "running":
                assert time.monotonic() < end
                await asyncio.sleep(0.1)
            assert post(url, {**headers(bearer, False), "host": "new.example"}).status_code == 200
            assert (await client.list_tools()).tools
    asyncio.run(run())


def test_simultaneous_permissions_and_confirmation_ownership(live, p6):
    url, local, bearer, _store = live
    args = {"project": "DEMO-A", "items": [{"task_code": "A1020", "remaining_days": 12}]}
    p6.set(remote_allow_writes=True)
    wait_for("running")

    async def run():
        async with session(url, local, False) as pc, session(url, bearer) as remote:
            local_tools, remote_tools = await asyncio.gather(pc.list_tools(), remote.list_tools())
            assert "p6_delete_project" in {t.name for t in local_tools.tools}
            forbidden = {"p6_delete_project", "p6_use_database", "p6_shop_install", "p6_export_xer"}
            assert not forbidden.intersection(t.name for t in remote_tools.tools)
            assert _body(await remote.call_tool("p6_list_projects", {}))["rows"]
            dry = _body(await remote.call_tool("p6_update_activities", args))
            apply = dict(args, dry_run=False, confirmation_token=dry["confirmation_token"])
            assert (await pc.call_tool("p6_update_activities", apply)).is_error
            applied = _body(await remote.call_tool("p6_update_activities", apply))
            assert applied["applied"]
    asyncio.run(run())
    assert p6.sql("SELECT remain_drtn_hr_cnt FROM TASK WHERE task_code='A1020'")[0][0] == 96


def test_local_database_switch_does_not_change_remote_data(live, p6, tmp_path):
    url, local, bearer, _ = live
    second = tmp_path / "second.db"
    shutil.copyfile(p6.db, second)
    with sqlite3.connect(second) as con:
        con.execute("UPDATE PROJECT SET proj_short_name='OTHER' WHERE proj_short_name='DEMO-A'")
    con.close()
    p6.set(databases=[*p6.cfg["databases"], {"name": "other", "path": str(second), "confirmed": True}])

    async def run():
        async with session(url, local, False) as pc, session(url, bearer) as remote:
            p6.apply("p6_use_database", source="database", profile="other")
            for _ in range(3):
                a, b = await asyncio.gather(pc.call_tool("p6_list_projects", {}),
                                            remote.call_tool("p6_list_projects", {}))
                assert "OTHER" in str(_body(a)) and "DEMO-A" in str(_body(b)) and "OTHER" not in str(_body(b))
    asyncio.run(run())
