"""Who is listening on a local TCP port (Windows).

The tray app hosts the local HTTP server as a child process. When a PrimaPilot server left behind by an
earlier run still holds the port (the tray was ended from Task Manager, or the PC was shut down while a
previous version served), the new tray takes the port over instead of reporting "port in use" for good.
A port held by any other program is never touched: the Settings window names that program so the user
knows what to close, or to choose another port.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Optional

# Names of the server executable of every PrimaPilot version that can host the local HTTP service.
OWN_NAMES = ("p6mcp-server.exe",)


@dataclass(frozen=True)
class Listener:
    """The process listening on a port."""
    pid: int
    path: Optional[str] = None  # executable path when it could be read (another user's process: None)

    @property
    def name(self) -> str:
        return os.path.basename(self.path) if self.path else f"PID {self.pid}"

    @property
    def ours(self) -> bool:
        """True for a PrimaPilot server executable, wherever it is installed (an older version included)."""
        return bool(self.path) and os.path.basename(self.path).lower() in OWN_NAMES


def _windows_listeners() -> list[tuple[int, int, int]]:
    """(local address, local port, owning pid) of every IPv4 TCP listener."""
    import ctypes
    from ctypes import wintypes
    af_inet, tcp_table_owner_pid_listener = 2, 3

    class Row(ctypes.Structure):
        _fields_ = [("state", wintypes.DWORD), ("local_addr", wintypes.DWORD), ("local_port", wintypes.DWORD),
                    ("remote_addr", wintypes.DWORD), ("remote_port", wintypes.DWORD), ("pid", wintypes.DWORD)]

    func = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    func.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG,
                     ctypes.c_int, wintypes.ULONG)
    func.restype = wintypes.DWORD
    size = wintypes.DWORD(0)
    func(None, ctypes.byref(size), False, af_inet, tcp_table_owner_pid_listener, 0)  # asks for the size
    if not size.value:
        return []
    buf = ctypes.create_string_buffer(size.value)
    if func(buf, ctypes.byref(size), False, af_inet, tcp_table_owner_pid_listener, 0) != 0:
        return []
    count = ctypes.c_uint32.from_buffer(buf).value
    offset = ctypes.sizeof(wintypes.DWORD)
    rows = (Row * count).from_buffer(buf, offset)
    import socket
    return [(r.local_addr, socket.ntohs(r.local_port & 0xFFFF), r.pid) for r in rows]


def _process_path(pid: int) -> Optional[str]:
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD))
    k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        length = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(length.value)
        if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(length)):
            return None
        return buf.value or None
    finally:
        k32.CloseHandle(handle)


def listener(port: int) -> Optional[Listener]:
    """The process listening on this local port (127.0.0.1 or all interfaces); None when there is none or the
    lookup is not possible on this system."""
    if sys.platform != "win32":
        return None
    try:
        rows = _windows_listeners()
    except (OSError, AttributeError, ValueError):
        return None
    candidates = [(addr, pid) for addr, local_port, pid in rows if local_port == int(port) and pid]
    for addr, pid in candidates:  # our loopback listener or any-address listener first
        if addr in (0, 0x0100007F):  # 0.0.0.0, 127.0.0.1 in network byte order stored little-endian
            return Listener(int(pid), _process_path(int(pid)))
    if candidates:
        pid = candidates[0][1]
        return Listener(int(pid), _process_path(int(pid)))
    return None
