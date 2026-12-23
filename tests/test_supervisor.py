"""Supervisor of the HTTP server process: real child processes, a fake clock and fake settings."""

import os
import socket
import subprocess
import sys
import time
import uuid

import pytest
from conftest import free_port

from p6mcp import config, runtime, supervisor

SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]
CRASH = [sys.executable, "-c", "raise SystemExit(4)"]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def settings(**kw):
    base = {"source": "config", "transport": "http", "http_port": 40001}
    base.update(kw)
    return config.Settings(**base)


@pytest.fixture(autouse=True)
def localdata(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


def make(cmd, clock=None, **kw):
    box = {"st": settings(**kw)}
    sup = supervisor.Supervisor(settings=lambda: box["st"], command=lambda port: list(cmd), clock=clock or Clock())
    return sup, box


def test_stdio_means_nothing_to_host():
    sup, _ = make(SLEEP, transport="stdio")
    assert sup.tick().state == supervisor.DISABLED and sup.proc is None


def test_new_target_recovers_a_failed_start():
    sup, box = make(["missing-exe-p6mcp-test.exe"])
    assert sup.tick().state == supervisor.ERROR and sup.given_up
    sup.command = lambda port: list(SLEEP)
    box["st"] = settings(http_port=40002)
    try:
        assert sup.tick().state == supervisor.STARTING and not sup.given_up
    finally:
        sup.stop()


@pytest.mark.slow
def test_start_port_change_and_stop():
    sup, box = make(SLEEP)
    try:
        st = sup.tick()
        assert st.state == supervisor.STARTING and st.port == 40001 and sup.proc.poll() is None
        first = sup.proc.pid
        box["st"] = settings(http_port=40002)
        st = sup.tick()
        assert st.port == 40002 and sup.proc.pid != first and not runtime.pid_alive(first)
        box["st"] = settings(transport="stdio")
        assert sup.tick().state == supervisor.DISABLED and sup.proc is None
    finally:
        sup.stop()


@pytest.mark.slow
def test_crash_backoff_and_give_up():
    clock = Clock()
    sup, _ = make(CRASH, clock)
    sup.tick()
    for _ in range(supervisor.MAX_FAILS):
        sup.proc.wait(10)
        st = sup.tick()  # sees the exit, waits for the backoff delay
        assert st.state == supervisor.ERROR
        if sup.given_up:
            break
        assert sup.proc is None
        clock.t += 60
        sup.tick()  # restarted after the delay
    assert sup.given_up and "exit code 4" in sup.state.error and "stopped after" in sup.state.error
    clock.t += 600
    assert sup.tick().state == supervisor.ERROR and sup.proc is None  # stays stopped
    sup.command = lambda port: list(SLEEP)
    try:
        assert sup.restart().state == supervisor.STARTING  # an explicit restart tries again
    finally:
        sup.stop()


@pytest.mark.slow
@pytest.mark.xdist_group("credential_store")  # the real Credential Manager: one worker (see test_credentials)
def test_real_http_server_process(tmp_path, monkeypatch, golden):
    """The real p6mcp-server --http child, supervised until it serves."""
    import shutil
    db = str(tmp_path / "demo.db")
    shutil.copyfile(golden, db)
    cfg = tmp_path / "config.json"
    from p6mcp import credentials
    port = free_port()
    config.save({"databases": [{"name": "d", "path": db, "confirmed": True}], "active_database": "d",
                 "transport": "http", "http_port": port}, str(cfg))
    monkeypatch.setenv("P6MCP_CONFIG", str(cfg))
    monkeypatch.setenv("P6MCP_SECRET_SERVICE", f"P6MCP-test-{uuid.uuid4().hex[:8]}")
    try:
        credentials.get("probe")
    except credentials.SecretStoreError as e:
        pytest.skip(f"no credential store: {e}")
    sup = supervisor.Supervisor()
    try:
        deadline = time.monotonic() + 60
        while sup.tick().state != supervisor.RUNNING:
            assert time.monotonic() < deadline, (sup.state, runtime.read_status())
            time.sleep(0.5)
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass
        st = runtime.read_status()
        assert sup.proc.pid in (st["pid"], st["ppid"])  # a venv launcher may sit between the two
    finally:
        sup.stop()
        try:
            credentials.delete(credentials.HTTP_TOKEN)
        except credentials.SecretStoreError:
            pass
    assert not runtime.port_open(port)


def test_server_command():
    cmd = supervisor.server_command(40000)
    assert cmd[-4:] == ["--http", "--managed", "--port", "40000"]
    assert os.path.basename(cmd[0]).lower().startswith("python")


# ---- a port held by an earlier PrimaPilot server is taken over; another program's port is not ----

HOLD = ("import socket, time\n"
        "s = socket.socket(); s.bind(('127.0.0.1', {port})); s.listen()\n"
        "print('ready', flush=True); time.sleep(120)\n")


def _hold(port):
    proc = subprocess.Popen([sys.executable, "-c", HOLD.format(port=port)], stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "ready"
    return proc


def test_a_start_takes_the_port_over_from_a_leftover_server():
    calls = []
    sup, _ = make(SLEEP)
    sup.reclaim = lambda port: calls.append(port) or "p6mcp-server.exe (PID 42)"
    try:
        st = sup.tick()
        assert calls == [40001] and st.state == supervisor.STARTING and sup.proc.poll() is None
    finally:
        sup.stop()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only: the listener table and taskkill")
@pytest.mark.slow
def test_reclaim_port_stops_only_a_primapilot_server(monkeypatch):
    from p6mcp import portinfo, settings_logic
    port = free_port()
    holder = _hold(port)
    try:
        assert not settings_logic.port_free(port)
        # the program holding the port is not a PrimaPilot server: left alone, the caller explains instead
        assert supervisor.reclaim_port(port) is None
        assert settings_logic.port_free(port) is False
        # a PrimaPilot server of an earlier run (any version, any install folder) holding the port is stopped
        monkeypatch.setattr(portinfo, "OWN_NAMES", ("python.exe", "pythonw.exe"))
        stopped = supervisor.reclaim_port(port)
        assert stopped and "PID" in stopped
        assert settings_logic.port_free(port)
    finally:
        holder.kill()
        holder.wait(10)


@pytest.mark.slow
def test_gives_up_on_another_programs_port_and_resumes_when_it_is_free(monkeypatch):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    write_error = (f"import sys; sys.path.insert(0, {root!r}); from p6mcp import runtime; "
                   "runtime.write_status('error', 40001, 'Port 40001 is already in use. Choose another port in "
                   "MCP service.'); raise SystemExit(3)")
    clock = Clock()
    sup = supervisor.Supervisor(settings=lambda: settings(), clock=clock, reclaim=lambda port: None,
                                command=lambda port: [sys.executable, "-c", write_error])
    free = {"now": False}
    monkeypatch.setattr(supervisor, "port_available", lambda port: free["now"])
    try:
        sup.tick()
        for _ in range(supervisor.MAX_FAILS):
            sup.proc.wait(10)
            if sup.tick().state == supervisor.ERROR and sup.given_up:
                break
            clock.t += 60
            sup.tick()
        assert sup.given_up and sup.port_busy and "already in use" in sup.state.error
        clock.t += 600
        assert sup.tick().state == supervisor.ERROR and sup.proc is None  # stays stopped while the port is held
        free["now"] = True  # the other program was closed
        st = sup.tick()
        assert sup.proc is not None and not sup.given_up and st.state in (supervisor.STARTING, supervisor.ERROR)
    finally:
        sup.stop()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
@pytest.mark.slow
def test_a_child_in_the_job_ends_when_its_parent_is_killed():
    """A tray app ended from Task Manager (or a crash) must not leave its HTTP server behind holding the port."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = ("import subprocess, sys, time\n"
              f"sys.path.insert(0, {root!r})\n"
              "from p6mcp import supervisor\n"
              "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
              "supervisor._adopt(p)\n"
              "print(p.pid, flush=True)\n"
              "time.sleep(120)\n")
    parent = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    child = None
    try:
        line = parent.stdout.readline().strip()
        assert line.isdigit(), line
        child = int(line)
        time.sleep(0.3)
        assert runtime.pid_alive(child)
        parent.kill()
        parent.wait(10)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and runtime.pid_alive(child):
            time.sleep(0.1)
        assert not runtime.pid_alive(child)
    finally:
        if parent.poll() is None:
            parent.kill()
        if child and runtime.pid_alive(child):
            subprocess.run(["taskkill", "/PID", str(child), "/T", "/F"], capture_output=True)
