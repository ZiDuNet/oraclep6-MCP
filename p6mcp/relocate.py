"""Moving an installation to the space-free program folder (4.6.2).

Up to 4.6.1 the installer put PrimaPilot in %LOCALAPPDATA%\\Programs\\P6 MCP and client entries written by an
installed copy point at the space-free junction C:\\P6MCP that led to that folder. From 4.6.2 the installer
uses %LOCALAPPDATA%\\Programs\\PrimaPilot: no space, so no link is needed. After setup has copied the files,
``p6mcp-server setup migrate`` makes the old paths lead to the new folder and removes the old one:

1. the junction C:\\P6MCP is pointed at the new folder when it is broken or leads to the legacy folder;
2. client entries that name the legacy folder (or the link) directly are registered again with the new path;
3. the "run at Windows startup" value is rewritten when it starts the app from the legacy folder;
4. the legacy folder itself is removed, and only when it holds a PrimaPilot uninstaller or server.

Every step is best effort: a failure leaves what it could not change in place and is reported, it never stops
an installation.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from typing import Callable, Optional

LEGACY_FOLDER = ("Programs", "P6 MCP")      # default folder of 1.x .. 4.6.1 under %LOCALAPPDATA%
INSTALL_FOLDER = ("Programs", "PrimaPilot")  # default folder from 4.6.2 on (no space in the path)


def local_appdata() -> str:
    value = os.environ.get("LOCALAPPDATA")
    if value:
        return value
    return os.path.join(os.path.expanduser("~"), "AppData", "Local")


def legacy_dir(localappdata: Optional[str] = None) -> str:
    """The default install folder of versions up to 4.6.1."""
    return os.path.join(localappdata or local_appdata(), *LEGACY_FOLDER)


def default_install_dir(localappdata: Optional[str] = None) -> str:
    """The default install folder from 4.6.2 on."""
    return os.path.join(localappdata or local_appdata(), *INSTALL_FOLDER)


def install_dir() -> str:
    """Folder of the running program (the frozen executables live side by side)."""
    return os.path.dirname(os.path.abspath(sys.executable))


def _key(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


# -- 1. the C:\P6MCP junction ----------------------------------------------------------------------------
def _link_target(path: str) -> Optional[str]:
    """Where a directory junction or symlink points, even when that folder is gone; None when it is no link."""
    try:
        raw = os.readlink(path)
    except OSError:
        return None
    if raw.startswith("\\\\?\\"):
        raw = raw[4:]
    if not os.path.isabs(raw):
        raw = os.path.join(os.path.dirname(path), raw)
    return os.path.normpath(raw)


def _make_junction(alias_path: str, target: str) -> bool:
    try:
        res = subprocess.run(["cmd", "/c", "mklink", "/J", alias_path, target], capture_output=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    if res.returncode != 0:
        return False
    try:
        return os.path.isdir(alias_path) and os.path.samefile(alias_path, target)
    except OSError:
        return False


def ensure_install_alias(target: Optional[str] = None, alias_path: Optional[str] = None,
                         legacy: Optional[str] = None) -> str:
    """Installer step: make the junction C:\\P6MCP lead to this installation folder, whose path holds no space.

    The link stays in place for every installation because client entries written by 4.6.1 and earlier name
    C:\\P6MCP\\p6mcp-server.exe. A link that leads to another folder is only replaced when it is broken or leads to
    the legacy "Programs\\P6 MCP" folder; a link to any other existing folder, and a real folder or file of the
    user's named C:\\P6MCP, are never touched.

    Returns: created | kept | replaced | kept-other | kept-real | failed | unsupported."""
    from p6mcp.clients import base as client_base

    if sys.platform != "win32":
        return "unsupported"
    alias_path = os.path.abspath(alias_path or client_base.ALIAS_DIR)
    target = os.path.abspath(target or install_dir())
    legacy = os.path.abspath(legacy or legacy_dir())
    if not os.path.isdir(target):
        return "failed"
    if os.path.lexists(alias_path):
        current = _link_target(alias_path)
        if current is None or not client_base._is_dir_link(alias_path):
            return "kept-real"                       # a real folder or file of the user's: never touched
        if _key(current) == _key(target):
            return "kept"
        broken = not os.path.isdir(current)
        if not broken and _key(current) != _key(legacy):
            return "kept-other"                      # another folder that is still there: not ours to redirect
        try:
            os.rmdir(alias_path)                     # removes the link itself, never what it pointed at
        except OSError:
            return "failed"
        return "replaced" if _make_junction(alias_path, target) else "failed"
    return "created" if _make_junction(alias_path, target) else "failed"


# -- 2. client entries that name the old folder ------------------------------------------------------------
def entry_references(entry, folders) -> bool:
    """True when a client's server entry names a program or folder inside one of ``folders``."""
    texts: list[str] = []

    def walk(node) -> None:
        if isinstance(node, str):
            texts.append(node)
        elif isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value)

    walk(entry)
    prefixes = [_key(folder).rstrip("\\") + "\\" for folder in folders if folder]
    for text in texts:
        low = os.path.normcase(text.replace("/", "\\"))
        if any(prefix in low for prefix in prefixes):
            return True
    return False


def repair_entries(legacy: Optional[str] = None, alias_path: Optional[str] = None,
                   ln=None, scan: Optional[Callable] = None) -> list[dict]:
    """Register again every client whose PrimaPilot entry still names the legacy folder (or the C:\\P6MCP link)
    but no longer starts this installation. Entries that are current, or that were changed by the user to
    something else entirely, are left alone."""
    from p6mcp import clients
    from p6mcp.clients.base import OUTDATED

    legacy = os.path.abspath(legacy or legacy_dir())
    if alias_path is None:
        from p6mcp.clients import base as client_base
        alias_path = client_base.ALIAS_DIR
    ln = ln or clients.launch()
    repaired: list[dict] = []
    for st in (scan or clients.scan)(ln=ln):
        if st.state != OUTDATED or not st.entry:
            continue
        if not entry_references(st.entry, [legacy, alias_path]):
            continue
        try:
            res = clients.get(st.client).register(ln=ln)
        except Exception as exc:  # one client's broken file never stops the others
            repaired.append({"client": st.client, "changed": False, "error": str(exc)})
            continue
        repaired.append({"client": st.client, "changed": bool(res.get("changed")), "backup": res.get("backup")})
    return repaired


# -- 3. the Windows startup value ---------------------------------------------------------------------------
def startup_points_to(cmd: Optional[str], folder: str) -> bool:
    """True when a startup command starts a program inside ``folder``."""
    if not cmd:
        return False
    low = os.path.normcase(cmd.replace("/", "\\"))
    prefix = _key(folder).rstrip("\\") + "\\"
    return prefix in low


def repair_startup(legacy: Optional[str] = None, current: Optional[Callable[[], Optional[str]]] = None,
                   enable: Optional[Callable[..., str]] = None) -> Optional[str]:
    """Rewrite the HKCU Run value when it starts p6mcp-settings.exe from the legacy folder. Returns the command
    now registered, None when nothing had to change."""
    from p6mcp import startup

    legacy = os.path.abspath(legacy or legacy_dir())
    read = current or startup.current
    try:
        cmd = read()
    except OSError:
        return None
    if not startup_points_to(cmd, legacy):
        return None
    write = enable or startup.enable
    minimized = "--minimized" in (cmd or "")
    try:
        return write(minimized=minimized)
    except OSError:
        return None


# -- 4. the legacy folder -----------------------------------------------------------------------------------
def looks_like_install(folder: str) -> bool:
    """A PrimaPilot install folder holds its uninstaller or the server executable."""
    return os.path.isfile(os.path.join(folder, "unins000.exe")) or \
        os.path.isfile(os.path.join(folder, "p6mcp-server.exe"))


def remove_legacy(legacy: str, current: Optional[str] = None, attempts: int = 4, delay: float = 0.4) -> dict:
    """Remove the old default install folder after the files were copied to the new one. Only a real folder
    (never a link) that holds a PrimaPilot uninstaller or server and is not the current folder is removed."""
    from p6mcp.clients import base as client_base

    current = os.path.abspath(current or install_dir())
    legacy = os.path.abspath(legacy)
    if _key(legacy) == _key(current):
        return {"removed": False, "reason": "same"}
    if os.path.isdir(legacy) and os.path.isdir(current):
        try:
            if os.path.samefile(legacy, current):
                return {"removed": False, "reason": "same"}
        except OSError:
            pass
    if not os.path.lexists(legacy):
        return {"removed": False, "reason": "absent"}
    if client_base._is_dir_link(legacy) or os.path.islink(legacy):
        return {"removed": False, "reason": "link"}
    if not os.path.isdir(legacy):
        return {"removed": False, "reason": "not-a-folder"}
    if not looks_like_install(legacy):
        return {"removed": False, "reason": "not-ours"}
    last: Optional[OSError] = None
    for attempt in range(max(1, attempts)):
        try:
            shutil.rmtree(legacy)
            return {"removed": True, "reason": "removed"}
        except OSError as exc:
            last = exc
            if not os.path.lexists(legacy):
                return {"removed": True, "reason": "removed"}
            if attempt < attempts - 1:
                time.sleep(delay)
    return {"removed": False, "reason": "locked", "error": str(last)}


# -- the whole step ----------------------------------------------------------------------------------------
def migrate(target: Optional[str] = None, legacy: Optional[str] = None, alias_path: Optional[str] = None,
            *, repair_clients: bool = True, startup_current=None, startup_enable=None) -> dict:
    """After setup copied the files: point C:\\P6MCP at the new folder, repair client entries and the startup
    value that name the legacy folder, then remove the legacy folder. Returns a report of what was done."""
    from p6mcp.clients import base as client_base

    target = os.path.abspath(target or install_dir())
    legacy = os.path.abspath(legacy or legacy_dir())
    alias_path = os.path.abspath(alias_path or client_base.ALIAS_DIR)
    report: dict = {"target": target, "legacy": legacy, "alias": "same", "repaired": [], "startup": None,
                    "removed": {"removed": False, "reason": "same"}, "errors": []}
    if _key(target) == _key(legacy):
        return report  # still installed in the legacy folder: nothing to move
    report["alias"] = ensure_install_alias(target, alias_path=alias_path, legacy=legacy)
    if report["alias"] == "failed":
        report["errors"].append("alias")
    if repair_clients:
        try:
            report["repaired"] = repair_entries(legacy, alias_path=alias_path)
        except Exception as exc:  # a broken client file must not stop the move
            report["errors"].append(f"entries: {exc}")
    try:
        report["startup"] = repair_startup(legacy, current=startup_current, enable=startup_enable)
    except Exception as exc:
        report["errors"].append(f"startup: {exc}")
    report["removed"] = remove_legacy(legacy, target)
    if report["removed"].get("reason") in ("locked", "not-a-folder"):
        report["errors"].append(f"legacy: {report['removed'].get('reason')}")
    return report
