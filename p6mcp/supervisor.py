"""Hosts a child process for the tray app (no Qt here: tick() is driven by a timer).

One loopback HTTP process serves local and remote access. A port change restarts the child; a
child that exits on its own is restarted with a growing delay, and after MAX_FAILS quick failures the
supervisor stops trying and reports the error until the settings change or restart() is called.

Two things keep the port from being lost to a previous run. On Windows every child is placed in a job
object that ends it when this process ends (Task Manager, a crash, a sign-out), so the HTTP server does not
outlive its tray app. And before a start the port is checked: a PrimaPilot server left behind by an earlier
run (an older version included) that still holds it is stopped and the port is taken over; a port held by an
unrelated program is left alone and reported, and the start is retried when that program lets go.

The same class hosts the NPC tunnel connector (p6mcp.remote.supervise): `want` gives
the key (a port, or any value whose change means a restart) or None, `status` names the child's status file
(None: running = alive for READY_AFTER seconds), `env` adds environment variables (the tunnel token: never on a
command line, other processes can read those).
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from p6mcp import config, runtime
from p6mcp.clients.base import launch
from p6mcp.remote import remote_wanted

log = logging.getLogger("p6mcp.supervisor")
MAX_FAILS, FAIL_WINDOW = 5, 300.0
BACKOFF = (1, 2, 5, 10, 30)
STOP_WAIT = 6.0
READY_AFTER = 3.0  # a child without status file counts as running once alive this long

RUNNING, STARTING, STOPPED, ERROR, DISABLED = "running", "starting", "stopped", "error", "disabled"
PORT_BUSY = "already in use"  # the reason an HTTP child reports when the port is taken (p6mcp.http_server)


# -- Windows: children end with this process ─────────────────────────────────────────────────────────────────
_JOB = None
_JOB_FAILED = False


def _job():
    """One job object for every child of this process, set to kill its processes when the job handle closes,
    which the system does when this process ends however it ends. None when no job could be made."""
    global _JOB, _JOB_FAILED
    if sys.platform != "win32" or _JOB_FAILED:
        return None
    if _JOB is not None:
        return _JOB
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        job = k32.CreateJobObjectW(None, None)
        if not job:
            _JOB_FAILED = True
            return None

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class Io(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount",
                                                       "OtherOperationCount", "ReadTransferCount",
                                                       "WriteTransferCount", "OtherTransferCount")]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        k32.SetInformationJobObject.restype = wintypes.BOOL
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):  # ExtendedLimit
            k32.CloseHandle(job)
            _JOB_FAILED = True
            return None
        _JOB = job
    except Exception:  # never a reason not to start the child
        log.debug("could not create the job object", exc_info=True)
        _JOB_FAILED = True
        return None
    return _JOB


def _adopt(proc) -> None:
    """Put a child in the job so it ends with this process."""
    job = _job()
    handle = getattr(proc, "_handle", None)
    if job is None or handle is None:
        return
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        if not k32.AssignProcessToJobObject(job, int(handle)):
            log.debug("child pid %s was not added to the job (error %s)", proc.pid, ctypes.get_last_error())
    except Exception:
        log.debug("could not add child pid %s to the job", getattr(proc, "pid", "?"), exc_info=True)


def _kill_tree(pid: int) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=STOP_WAIT * 2)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def port_available(port: Any) -> bool:
    from p6mcp import settings_logic
    return settings_logic.port_free(int(port))


def reclaim_port(port: Any) -> Optional[str]:
    """Stop a PrimaPilot HTTP server left behind by an earlier run (an older version included) that still holds
    the port, so a new one can bind it. An unrelated program holding the port is never touched. Returns a short
    description of the process it stopped, else None."""
    from p6mcp import portinfo
    try:
        port = int(port)
    except (TypeError, ValueError):
        return None
    if port_available(port):
        return None
    holder = portinfo.listener(port)
    if holder is None or not holder.ours:
        return None
    log.warning("port %s is held by a PrimaPilot server of an earlier run (pid %s, %s): stopping it to take the "
                "port over", port, holder.pid, holder.path)
    try:
        _kill_tree(holder.pid)
    except (OSError, subprocess.SubprocessError):
        log.warning("could not stop pid %s", holder.pid, exc_info=True)
        return None
    deadline = time.monotonic() + STOP_WAIT
    while time.monotonic() < deadline and not port_available(port):
        time.sleep(0.1)
    return f"{holder.name} (PID {holder.pid})"


@dataclass
class State:
    state: str = DISABLED   # disabled = transport stdio (nothing to host)
    port: Any = None
    pid: Optional[int] = None
    error: Optional[str] = None
    restarts: int = 0


def server_command(port: int) -> list[str]:
    ln = launch()
    return [ln.command, *ln.args, "--http", "--managed", "--port", str(port)]


def _want_http(st: config.Settings) -> Optional[int]:
    return int(st.http_port) if config.local_http_enabled(st.transport) or remote_wanted(st) else None


class Supervisor:
    def __init__(self, settings: Callable[[], config.Settings] = config.load,
                 command: Callable[[Any], list[str]] = server_command, clock: Callable[[], float] = time.monotonic,
                 want: Callable[[config.Settings], Any] = _want_http, status: Optional[str] = "http",
                 label: str = "HTTP server", out_log: str = "http-server.out.log",
                 env: Optional[Callable[[config.Settings], Optional[dict]]] = None,
                 reclaim: Optional[Callable[[Any], Any]] = None):
        self.settings, self.command, self.clock = settings, command, clock
        self.want, self.status_name, self.label, self.out_log, self.env = want, status, label, out_log, env
        # before an HTTP start: stop a PrimaPilot server of an earlier run that still holds the port
        self.reclaim = reclaim if reclaim is not None else (reclaim_port if status == "http" else None)
        self.proc: Optional[subprocess.Popen] = None
        self.port: Optional[int] = None
        self.fails: list[float] = []
        self.next_try = 0.0
        self.given_up: Optional[str] = None
        self.port_busy = False  # gave up because another program holds the port
        self.state = State()

    # -- process control
    def _start(self, port: Any, st: config.Settings) -> None:
        os.makedirs(runtime.logs_dir(), exist_ok=True)
        extra = self.env(st) if self.env else None
        env = dict(os.environ, **extra) if extra else None
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        with open(os.path.join(runtime.logs_dir(), self.out_log), "ab") as out:
            self.proc = subprocess.Popen(self.command(port), stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                         creationflags=flags, close_fds=True, env=env)
        _adopt(self.proc)  # ends with this process, also when it is killed
        self.port = port
        self.started_at = self.clock()
        log.info("%s started (pid %s, port %s)", self.label, self.proc.pid, port)

    def _ours(self, status: dict) -> bool:
        """The status file was written by our child (or by the interpreter a venv launcher started)."""
        return self.proc is not None and self.proc.pid in (status.get("pid"), status.get("ppid"))

    def _stop(self) -> None:
        if self.proc is None:
            return
        if self.proc.poll() is None:
            if sys.platform == "win32":  # the whole tree: a launcher may have started the real server
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=STOP_WAIT * 2)
            else:
                self.proc.terminate()
            try:
                self.proc.wait(STOP_WAIT)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(STOP_WAIT)
        log.info("%s stopped (pid %s)", self.label, self.proc.pid)
        self.proc = None

    def stop(self) -> None:
        """Stop the child (tray Quit)."""
        self._stop()
        self.state = State(STOPPED, self.port)

    def restart(self) -> State:
        """Stop, forget past failures and start again on the next tick."""
        self._stop()
        self.fails, self.given_up, self.next_try, self.port_busy = [], None, 0.0, False
        return self.tick()

    # -- one step
    def _status(self) -> dict:
        return runtime.read_status(self.status_name) if self.status_name else {}

    def tick(self) -> State:
        st = self.settings()
        port = self.want(st)
        if port is None:
            self._stop()
            self.fails, self.given_up, self.next_try, self.port_busy = [], None, 0.0, False
            self.state = State(DISABLED)
            return self.state
        if self.port != port:  # changing the port or tunnel key also recovers a failed start
            self._stop()
            self.port = port
            self.fails, self.given_up, self.next_try, self.port_busy = [], None, 0.0, False
        if self.proc is not None and self.proc.poll() is not None:  # ended on its own
            code = self.proc.returncode
            self.proc = None
            now = self.clock()
            self.fails = [t for t in self.fails if now - t < FAIL_WINDOW] + [now]
            reason = self._status().get("error") or f"exit code {code}"
            self.port_busy = PORT_BUSY in str(reason).lower()
            log.warning("%s ended: %s", self.label, reason)
            if len(self.fails) >= MAX_FAILS:
                self.given_up = reason
            self.next_try = now + BACKOFF[min(len(self.fails), len(BACKOFF)) - 1]
            self.state = State(ERROR, port, None, reason, len(self.fails))
        if self.given_up:
            if self.port_busy and self.proc is None and port_available(port):
                # the program that held the port has closed or changed its port in the meantime: try again
                self.fails, self.given_up, self.next_try, self.port_busy = [], None, 0.0, False
            else:
                self.state = State(ERROR, port, None, f"{self.given_up} (stopped after {MAX_FAILS} attempts)",
                                   len(self.fails))
                return self.state
        if self.proc is None:
            if self.clock() < self.next_try:
                return self.state
            try:
                if self.reclaim is not None:
                    try:
                        stopped = self.reclaim(port)
                        if stopped:
                            log.info("%s: took port %s over from %s", self.label, port, stopped)
                    except Exception:  # a failed lookup never keeps the server from starting
                        log.exception("checking port %s before starting the %s failed", port, self.label)
                self._start(port, st)
            except OSError as e:
                self.given_up = f"cannot start the {self.label}: {e}"
                self.state = State(ERROR, port, None, self.given_up)
                return self.state
        if self.status_name:
            status = self._status()
            live = self._ours(status) and status.get("state") == RUNNING
        else:
            live = self.proc.poll() is None and self.clock() - self.started_at >= READY_AFTER
        self.state = State(RUNNING if live else STARTING, port, self.proc.pid,
                           None if live else self.state.error, len(self.fails))
        return self.state
