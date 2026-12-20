"""Supervise NPC after the shared HTTP process reports its remote app ready."""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import sys
from dataclasses import dataclass
from typing import Callable, Optional

from p6mcp import config, credentials, runtime
from p6mcp.remote import public_origin, remote_wanted, resource_url
from p6mcp.remote import quickcommand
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


def _bridge(server: str) -> tuple[str, str, str]:
    from urllib.parse import urlsplit
    parsed = urlsplit(server if '://' in server else 'tcp://' + server)
    return parsed.netloc, parsed.scheme, parsed.path or '/ws'


def tunnel_command(key: tuple[str, str]) -> list[str]:
    exe = npc_path()
    if not exe:
        raise OSError("npc.exe was not found: reinstall MCP for Primavera P6")
    server, _digest = key
    path = npc_config_path()
    address, kind, bridge_path = _bridge(server)
    transport = [f"-type={kind}"]
    if kind == "tls":
        transport.append("-tls_enable=true")
    if kind in ('ws', 'wss'):
        transport.append(f"-bridge_path={bridge_path}")
    return [exe, f"-server={address}", *transport, f"-config={path}", "-log=stdout", "-log_level=4",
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
    address, kind, bridge_path = _bridge(server)
    bridge = f"bridge_path={bridge_path}\n" if kind in ('ws', 'wss') else ''
    text = ("[common]\n"
            f"server_addr={address}\n"
            f"conn_type={kind}\n{bridge}"
            f"vkey={vkey}\n"
            "auto_reconnection=true\n"
            "disable_remote_update=true\n")
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)
    return path


def write_npc_quickcommand(encoded: str) -> str:
    """Write the exact non-secret settings from an NPS quick command, with the VKey kept in npc.conf."""
    conn, vkey = quickcommand.decode(encoded)
    path = npc_config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    address, kind, bridge_path = conn.server, conn.transport, conn.bridge_path
    bridge = f"bridge_path={bridge_path}\n" if kind in ("ws", "wss") else ""
    extra = ""
    for key, value in (("tls_enable", "true" if conn.tls else ""),
                       ("tls_fingerprint", conn.tls_fingerprint), ("tls_server_name", conn.tls_server_name),
                       ("tls_ca_file", conn.tls_ca_file),
                       ("tls_insecure_skip_verify", "true" if conn.tls_insecure_skip_verify else ""),
                       ("quic_alpn", conn.quic_alpn)):
        if value:
            extra += f"{key}={value}\n"
    text = (f"[common]\nserver_addr={address}\nconn_type={kind}\n{bridge}{extra}vkey={vkey}\n"
            "auto_reconnection=true\ndisable_remote_update=true\n")
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)
    return path


def write_npc_connection(public_connection: str, vkey: str) -> str:
    conn = quickcommand.load_public(public_connection)
    if conn is None:
        raise OSError("NPS 快捷指令的连接配置无效，请重新粘贴面板生成的快捷指令。")
    path = npc_config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    bridge = f"bridge_path={conn.bridge_path}\n" if conn.transport in ("ws", "wss") else ""
    extra = ""
    for key, value in (("tls_enable", "true" if conn.tls else ""),
                       ("tls_fingerprint", conn.tls_fingerprint), ("tls_server_name", conn.tls_server_name),
                       ("tls_ca_file", conn.tls_ca_file),
                       ("tls_insecure_skip_verify", "true" if conn.tls_insecure_skip_verify else ""),
                       ("quic_alpn", conn.quic_alpn)):
        if value:
            extra += f"{key}={value}\n"
    text = (f"[common]\nserver_addr={conn.server}\nconn_type={conn.transport}\n{bridge}{extra}vkey={vkey}\n"
            "auto_reconnection=true\ndisable_remote_update=true\n")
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
        if st.remote_nps_connection:
            write_npc_connection(st.remote_nps_connection, self._vkey() or "")
        else:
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
    def __init__(self, server: Supervisor, settings: Callable[[], config.Settings] = config.load,
                 vkey: Callable[[], Optional[str]] = _npc_vkey,
                 tunnel_cmd: Callable[[tuple[str, str]], list[str]] = tunnel_command,
                 awake: Optional[Callable[[bool], None]] = None, **kw):
        self.server, self.settings, self.vkey = server, settings, vkey
        self.awake = awake or _keep_awake
        self.awake_on = False
        self.tunnel = _NPCSupervisor(settings=settings, command=tunnel_cmd, want=self._want_tunnel, status=None,
                                     label="NPC tunnel", out_log="npc.out.log", vkey=lambda: self._vkey, **kw)
        self._vkey: Optional[str] = None
        self._server_up = False
        self.state = RemoteState(State(DISABLED), State(DISABLED))

    def _remote_state(self, st: config.Settings) -> State:
        if not remote_wanted(st):
            return State(DISABLED)
        shared = self.server.state
        if shared.state == ERROR:
            return shared
        if shared.state != RUNNING or shared.port != st.http_port:
            return WAITING
        status = runtime.read_status("remote")
        if shared.pid not in (status.get("pid"), status.get("ppid")) or status.get("port") != shared.port:
            return WAITING
        if status.get("state") == ERROR:
            return State(ERROR, shared.port, shared.pid, status.get("error"))
        if status.get("state") == RUNNING and status.get("url") == resource_url(public_origin(st)):
            return shared
        return WAITING

    def _want_tunnel(self, st: config.Settings):
        if not remote_wanted(st) or not self._vkey or not self._server_up:
            return None
        # The digest restarts NPC after a vkey change without retaining the secret in the process supervisor key.
        digest = hashlib.sha256((self._vkey + "|" + (st.remote_nps_connection or "")).encode()).hexdigest()[:12]
        return st.remote_nps_server, digest

    def tick(self) -> RemoteState:
        st = self.settings()
        self._vkey = self.vkey() if remote_wanted(st) else None
        problem = "未填写 NPC VKey。请在“远程访问”中填写并保存。" \
            if remote_wanted(st) and not self._vkey else None
        server = self._remote_state(st)
        self._server_up = server.state == RUNNING
        tunnel = self.tunnel.tick()
        if remote_wanted(st) and self._vkey and not self._server_up:
            tunnel = WAITING
        self.state = RemoteState(server, tunnel, problem)
        want_awake = bool(st.raw.get("remote_keep_awake", True)) and self.state.server.state != DISABLED
        if want_awake != self.awake_on:
            self.awake(want_awake)
            self.awake_on = want_awake
        return self.state

    def stop(self) -> None:
        self.tunnel.stop()
        self._server_up = False
        self._vkey = None
        self.state = RemoteState(State(DISABLED), State(DISABLED))
        if self.awake_on:
            self.awake(False)
            self.awake_on = False

    def restart(self) -> RemoteState:
        self.stop()
        self.tunnel.restart()  # reset backoff without starting until the new settings have been read
        return self.tick()


ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001


def _keep_awake(on: bool) -> None:
    if sys.platform != "win32":
        return
    import ctypes
    flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED if on else ES_CONTINUOUS
    if not ctypes.windll.kernel32.SetThreadExecutionState(flags):
        log.warning("SetThreadExecutionState failed")
