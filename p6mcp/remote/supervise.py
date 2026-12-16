"""Supervise the loopback remote MCP server and its bundled NPS client (NPC)."""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import sys
from dataclasses import dataclass
from typing import Callable, Optional

from p6mcp import config, credentials, runtime
from p6mcp.clients.base import launch
from p6mcp.supervisor import DISABLED, ERROR, RUNNING, State, Supervisor

WAITING = State("starting", error=None)
NPC_VKEY_KEY = "remote:npc_vkey"
NPC_ENV = "P6MCP_NPC"
log = logging.getLogger("p6mcp.remote.supervise")


def npc_path() -> Optional[str]:
    """Only the installed copy is trusted in a frozen build; development may select an executable."""
    if getattr(sys, "frozen", False):
        bases = [getattr(sys, "_MEIPASS", None), os.path.dirname(sys.executable)]
        for base in bases:
            path = os.path.join(base, "npc", "npc.exe") if base else None
            if path and os.path.isfile(path):
                return path
        return None
    path = os.environ.get(NPC_ENV)
    if path and os.path.isfile(path):
        return path
    bundled = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                           "packaging", "build", "npc", "npc.exe")
    return bundled if os.path.isfile(bundled) else shutil.which("npc")


def remote_wanted(st: config.Settings) -> bool:
    return bool(st.remote_enabled and st.raw.get("remote_privacy_ack") and st.remote_nps_server)


def server_command(port: int) -> list[str]:
    ln = launch()
    return [ln.command, *ln.args, "--remote", "--port", str(port)]


def tunnel_command(key: tuple[str, str]) -> list[str]:
    exe = npc_path()
    if not exe:
        raise OSError("npc.exe was not found: reinstall MCP for Primavera P6")
    server, _digest = key
    path = npc_config_path()
    return [exe, f"-server={server}", f"-config={path}", "-log=stdout", "-log_level=4",
            "-disable_remote_update"]


def _npc_vkey() -> Optional[str]:
    try:
        return credentials.get(NPC_VKEY_KEY)
    except credentials.SecretStoreError:
        return None


def npc_config_path() -> str:
    return os.path.join(runtime.logs_dir(), "npc.conf")


def write_npc_config(server: str, vkey: str) -> str:
    """Keep a normal NPC config for restart and inspection; the UI masks its vkey by default."""
    path = npc_config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = ("[common]\n"
            f"server_addr={server}\n"
            "conn_type=tcp\n"
            f"vkey={vkey}\n"
            "auto_reconnection=true\n"
            "disable_remote_update=true\n")
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)
    return path


class _NPCSupervisor(Supervisor):
    def __init__(self, *args, vkey: Callable[[], Optional[str]], **kwargs):
        self._vkey = vkey
        super().__init__(*args, **kwargs)

    def _start(self, key, st: config.Settings) -> None:
        server, _digest = key
        write_npc_config(server, self._vkey() or "")
        super()._start(key, st)


@dataclass
class RemoteState:
    server: State
    tunnel: State
    problem: Optional[str] = None

    @property
    def state(self) -> str:
        if self.problem:
            return ERROR
        if self.server.state == DISABLED:
            return DISABLED
        if ERROR in (self.server.state, self.tunnel.state):
            return ERROR
        return RUNNING if self.server.state == RUNNING and self.tunnel.state == RUNNING else "starting"

    @property
    def error(self) -> Optional[str]:
        return self.problem or self.server.error or self.tunnel.error


class RemoteHost:
    def __init__(self, settings: Callable[[], config.Settings] = config.load,
                 token: Callable[[], Optional[str]] = _npc_vkey,
                 server_cmd: Callable[[int], list[str]] = server_command,
                 tunnel_cmd: Callable[[tuple[str, str]], list[str]] = tunnel_command,
                 awake: Optional[Callable[[bool], None]] = None, **kw):
        self.settings, self.token = settings, token
        self.awake = awake or _keep_awake
        self.awake_on = False
        self.server = Supervisor(settings=settings, command=server_cmd, want=self._want_server, status="remote",
                                 label="remote access server", out_log="remote-server.out.log", **kw)
        self.tunnel = _NPCSupervisor(settings=settings, command=tunnel_cmd, want=self._want_tunnel, status=None,
                                     label="NPC tunnel", out_log="npc.out.log", vkey=lambda: self._token or "", **kw)
        self._token: Optional[str] = None
        self._server_up = False
        self.state = RemoteState(State(DISABLED), State(DISABLED))

    def _want_server(self, st: config.Settings):
        return int(st.remote_port) if remote_wanted(st) else None

    def _want_tunnel(self, st: config.Settings):
        if not remote_wanted(st) or not self._token or not self._server_up:
            return None
        # The digest restarts NPC after a vkey change without retaining the secret in the process supervisor key.
        digest = hashlib.sha256(self._token.encode()).hexdigest()[:12]
        return st.remote_nps_server, digest

    def tick(self) -> RemoteState:
        st = self.settings()
        self._token = self.token() if remote_wanted(st) else None
        problem = "The NPC vkey is missing. Save the NPS server address and vkey in Remote access." \
            if remote_wanted(st) and not self._token else None
        server = self.server.tick()
        self._server_up = server.state == RUNNING
        tunnel = self.tunnel.tick()
        if remote_wanted(st) and self._token and not self._server_up:
            tunnel = WAITING
        self.state = RemoteState(server, tunnel, problem)
        want_awake = bool(st.raw.get("remote_keep_awake", True)) and self.state.server.state != DISABLED
        if want_awake != self.awake_on:
            self.awake(want_awake)
            self.awake_on = want_awake
        return self.state

    def stop(self) -> None:
        self.tunnel.stop()
        self.server.stop()
        if self.awake_on:
            self.awake(False)
            self.awake_on = False

    def restart(self) -> RemoteState:
        self.tunnel.restart()
        self.server.restart()
        return self.tick()


ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001


def _keep_awake(on: bool) -> None:
    if sys.platform != "win32":
        return
    import ctypes
    flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED if on else ES_CONTINUOUS
    if not ctypes.windll.kernel32.SetThreadExecutionState(flags):
        log.warning("SetThreadExecutionState failed")
