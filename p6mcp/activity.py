"""Client activity statistics for the PrimaPilot service.

Only installation-level information is reported: the installation id (the same random id the device login
already uses), a hashed machine fingerprint, application version, operating system, licence state and how
often each MCP tool was called. No project, activity, resource, file name, path or any other customer content
is ever read or sent: the report is built from a fixed whitelist of fields.

Reports never block or break the application. They leave from a short-lived background thread with a short
timeout; a report that cannot be delivered waits in a small local queue and goes out with the next one.
Setting the environment variable P6MCP_ACTIVITY=0 turns reporting off on that machine (tests do this
implicitly).
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import platform
import sys
import threading
import time
import urllib.request
from typing import Any, Optional

from p6mcp import __version__

REPORT_PATH = "/api/v1/presence/report"
# Where reports go when the build has no service URL of its own (a copy of the source tree run directly).
DEFAULT_SERVICE = "https://p6c.pagep.cn"
TIMEOUT = 4.0
FLUSH_SECONDS = 300.0       # tool counters are sent at least this often while a server process runs
FLUSH_CALLS = 20            # ... or as soon as this many tool calls accumulated
HEARTBEAT_SECONDS = 1800.0  # tray heartbeat interval
EXIT_WAIT = 2.5             # how long an exiting process waits for its reports
MAX_QUEUE = 40
MAX_TOOL_ENTRIES = 200

_lock = threading.Lock()
_totals: dict[str, int] = {}
_denied: dict[str, int] = {}
_timer: Optional[threading.Timer] = None
_threads: list[threading.Thread] = []


def disabled() -> bool:
    """Off when P6MCP_ACTIVITY says so, and always off inside the test suite."""
    explicit = os.environ.get("P6MCP_ACTIVITY")
    if explicit is not None and explicit.strip():
        return explicit.strip().lower() in ("0", "off", "false", "no")
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) or "pytest" in sys.modules


def endpoint() -> str:
    """Report URL: the configured service, else this product's service (a copy run from source)."""
    base = ""
    try:
        from p6mcp import commercial
        base = commercial.url()
    except Exception:
        base = ""
    return (base or DEFAULT_SERVICE).rstrip("/") + REPORT_PATH


# -- what is reported ------------------------------------------------------------------------------
def _machine_guid() -> str:
    if sys.platform != "win32":
        return ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
            value, _kind = winreg.QueryValueEx(key, "MachineGuid")
        return str(value)
    except OSError:
        return ""


def _volume_serial(root: str) -> str:
    if sys.platform != "win32" or not root:
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetVolumeInformationW.argtypes = (
            wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD)
        kernel32.GetVolumeInformationW.restype = wintypes.BOOL
        serial, longest, flags = wintypes.DWORD(0), wintypes.DWORD(0), wintypes.DWORD(0)
        ok = kernel32.GetVolumeInformationW(root, None, 0, ctypes.byref(serial), ctypes.byref(longest),
                                            ctypes.byref(flags), None, 0)
        return f"{serial.value:08x}" if ok else ""
    except Exception:
        return ""


def hwid() -> str:
    """Hashed fingerprint of this Windows installation (the raw values never leave the machine)."""
    guid = _machine_guid()
    serial = _volume_serial((os.environ.get("SystemDrive") or "C:") + "\\")
    if not guid and not serial:
        return ""
    return hashlib.sha256(f"primapilot|{guid}|{serial}".encode()).hexdigest()[:32]


def install_id() -> str:
    """The persistent random id of this installation (created at first use, kept across sign-outs)."""
    try:
        from p6mcp import commercial
        return commercial.device_id() or ""
    except Exception:
        return ""


def license_state() -> dict:
    """What the client itself knows about its licence right now (sent as context, never trusted alone)."""
    try:
        from p6mcp import commercial
        state = commercial.status()
    except Exception:
        return {"mode": "unknown", "valid": False}
    claims = state.get("claims") or {}
    out: dict[str, Any] = {"mode": str(state.get("mode") or "unknown"), "valid": bool(state.get("valid"))}
    if claims and claims.get("plan"):
        out["plan"] = str(claims.get("plan"))
    return out


def payload(kind: str, *, tools: Optional[dict[str, int]] = None, denied: Optional[dict[str, int]] = None,
            transport: Optional[str] = None, blocked: bool = False) -> Optional[dict]:
    """Build one report from the whitelist. None when this installation has no id to report under."""
    install = install_id()
    if not install:
        return None
    data: dict[str, Any] = {
        "v": 1,
        "kind": kind,
        "install_id": install,
        "hwid": hwid(),
        "app_version": __version__,
        "channel": "stable",
        "packaging": "frozen" if getattr(sys, "frozen", False) else "source",
        "os": {"name": platform.system(), "version": platform.version(), "arch": platform.machine()},
        "device_name": (platform.node() or "")[:64],
        "license": license_state(),
    }
    if transport:
        data["transport"] = transport
    if blocked:
        data["blocked"] = True
    if tools:
        data["tools"] = {str(name): int(count) for name, count in tools.items()}
        data["tool_calls"] = sum(data["tools"].values())
    if denied:
        data["denied"] = {str(name): int(count) for name, count in denied.items()}
        data["denied_calls"] = sum(data["denied"].values())
    return data


# -- delivery ----------------------------------------------------------------------------------------
def _post(target: str, body: dict, token: Optional[str]) -> bool:
    headers = {"Content-Type": "application/json", "Accept": "application/json",
               "User-Agent": f"PrimaPilot/{__version__}"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(target, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return 200 <= getattr(response, "status", 200) < 300
    except Exception:
        return False


def _queue_path() -> Optional[str]:
    try:
        from p6mcp import config
        folder = os.path.join(config.localdata_dir(), "activity")
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, "queue.jsonl")
    except Exception:
        return None


def _read_queue() -> list[dict]:
    path = _queue_path()
    if not path:
        return []
    items: list[dict] = []
    try:
        with open(path, encoding="utf-8") as source:
            for line in source:
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except ValueError:  # one corrupt line never blocks the rest of the queue
                    continue
                if isinstance(item, dict):
                    items.append(item)
    except OSError:
        return []
    return items[-MAX_QUEUE:]


def _write_queue(items: list[dict]) -> None:
    path = _queue_path()
    if not path:
        return
    try:
        temp = path + ".tmp"
        with open(temp, "w", encoding="utf-8") as out:
            for item in items[-MAX_QUEUE:]:
                out.write(json.dumps(item, ensure_ascii=False) + "\n")
        os.replace(temp, path)
    except OSError:
        pass


def _deliver(new_payload: Optional[dict], token: Optional[str] = None) -> None:
    """Send what waited in the queue, then the new report; keep whatever could not be delivered."""
    target = endpoint()
    pending = _read_queue()
    if new_payload is not None:
        pending.append(new_payload)
    remaining: list[dict] = []
    for index, item in enumerate(pending):
        if not _post(target, item, token if index == len(pending) - 1 else None):
            remaining = pending[index:]
            break
    _write_queue(remaining)


def emit(kind: str, *, tools: Optional[dict[str, int]] = None, denied: Optional[dict[str, int]] = None,
         transport: Optional[str] = None, blocked: bool = False, wait: float = 0.0) -> None:
    """Send one report from a background thread (wait>0 joins it: used when the process is about to exit)."""
    if disabled():
        return
    try:
        body = payload(kind, tools=tools, denied=denied, transport=transport, blocked=blocked)
        if body is None:
            return
        token = None
        try:
            from p6mcp import commercial
            token = commercial.access_token_if_valid()
        except Exception:
            token = None
        runner = threading.Thread(target=_deliver, args=(body, token), name="p6mcp-activity", daemon=True)
        with _lock:
            _threads[:] = [item for item in _threads if item.is_alive()][-8:]
            _threads.append(runner)
        runner.start()
        if wait > 0:
            runner.join(wait)
    except Exception:
        pass  # statistics must never disturb the application


# -- tool counters -----------------------------------------------------------------------------------
def _bump(bucket: dict[str, int], tool: str) -> None:
    if disabled():
        return
    try:
        name = str(tool or "")[:64]
        if not name:
            return
        with _lock:
            bucket[name] = min(bucket.get(name, 0) + 1, 10_000_000)
            total = sum(bucket.values())
        _ensure_timer()
        if total >= FLUSH_CALLS:
            flush()
    except Exception:
        pass


def tool_called(tool: str) -> None:
    """Count one MCP tool invocation. Only the tool name is counted, never its arguments or results."""
    _bump(_totals, tool)


def tool_denied(tool: str) -> None:
    """Count one call that the licence gate refused."""
    _bump(_denied, tool)


def _ensure_timer() -> None:
    global _timer
    with _lock:
        if _timer is not None:
            return
        timer = threading.Timer(FLUSH_SECONDS, _tick)
        timer.daemon = True
        _timer = timer
    timer.start()


def _tick() -> None:
    global _timer
    with _lock:
        _timer = None
    try:
        flush()
    finally:
        with _lock:
            pending = bool(_totals or _denied)
        if pending:
            _ensure_timer()


def _snapshot(bucket: dict[str, int]) -> dict[str, int]:
    return dict(sorted(bucket.items(), key=lambda item: (-item[1], item[0]))[:MAX_TOOL_ENTRIES])


def flush() -> None:
    """Send the tool counters accumulated since the last flush (if any)."""
    if disabled():
        return
    with _lock:
        tools, denied = dict(_totals), dict(_denied)
        _totals.clear()
        _denied.clear()
    if tools or denied:
        emit("tools", tools=_snapshot(tools) or None, denied=_snapshot(denied) or None)


def server_start(transport: str, blocked: bool = False) -> None:
    """Report that an MCP server process (stdio, http or remote) has started. A start the licence gate
    refused is reported before exiting, waiting briefly so it is not lost."""
    if blocked:
        emit("server_start", transport=transport, blocked=True, wait=EXIT_WAIT)
    else:
        emit("server_start", transport=transport)


def app_start() -> None:
    emit("app_start", transport="tray")


def heartbeat() -> None:
    emit("heartbeat", transport="tray")


def shutdown() -> None:
    """Flush counters and wait briefly for reports still in flight (the tray calls this when exiting)."""
    try:
        flush()
        with _lock:
            pending = list(_threads)
        deadline = time.monotonic() + EXIT_WAIT
        for thread in pending:
            thread.join(max(0.0, deadline - time.monotonic()))
    except Exception:
        pass


atexit.register(shutdown)
