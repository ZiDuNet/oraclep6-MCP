"""Who listens on a local port, and whether that is a PrimaPilot server (p6mcp.portinfo)."""

import os
import subprocess
import sys
import time

import pytest
from conftest import free_port

from p6mcp import portinfo


def test_listener_flags_primapilot_servers_as_ours():
    assert portinfo.Listener(1, r"C:\P6MCP\p6mcp-server.exe").ours
    assert portinfo.Listener(1, r"C:\Program Files\PrimaPilot\P6MCP-SERVER.EXE").ours  # an older install
    assert not portinfo.Listener(1, r"C:\Python312\python.exe").ours
    assert not portinfo.Listener(1, None).ours
    assert portinfo.Listener(1, None).name == "PID 1"
    assert portinfo.Listener(1, r"C:\Tools\python.exe").name == "python.exe"


@pytest.mark.skipif(sys.platform != "win32", reason="the TCP listener table is read on Windows only")
def test_listener_names_the_process_that_listens():
    port = free_port()
    code = ("import socket, time\n"
            f"s = socket.socket(); s.bind(('127.0.0.1', {port})); s.listen()\n"
            "print('ready', flush=True); time.sleep(60)\n")
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "ready"
        found = portinfo.listener(port)
        assert found is not None and found.pid != os.getpid()
        assert os.path.basename(found.path).lower().startswith("python")  # a venv launcher may sit in between
        assert not found.ours
    finally:
        proc.kill()
        proc.wait(10)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and portinfo.listener(port) is not None:
        time.sleep(0.1)
    assert portinfo.listener(port) is None
