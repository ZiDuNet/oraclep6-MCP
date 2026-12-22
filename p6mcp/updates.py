"""Updates: with the skill shop (p6mcp.shop) the only network calls PrimaPilot makes. check() reads the
latest published GitHub release;
download() fetches its installer and SHA256SUMS.txt and refuses a file whose hash does not match;
launch_install() runs that installer silently once the tray app has quit. No Qt here: the tray's
updater (settings_app/updater.py) drives these steps; the tests fake the network and the processes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from typing import Optional
from urllib.parse import urlsplit

from p6mcp import __version__

REPO = "nizarhamza/p6-mcp"
REPO_URL = f"https://github.com/{REPO}"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_API = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
# a release whose notes have a line starting with "Mandatory update" installs even with automatic updates off
MANDATORY = re.compile(r"(?im)^[\s>*_#-]*mandatory update\b")
DOWNLOAD_PREFIX = f"{REPO_URL}/releases/download/"  # assets are only fetched from this repository's releases
TIMEOUT = 8
DOWNLOAD_TIMEOUT = 60
SUMS = "SHA256SUMS.txt"
SERVER_EXE = "p6mcp-server.exe"
INSTALL_ARGS = ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/AUTOUPDATE=1")  # see packaging/installer.iss


def installer_name(version: str) -> str:
    return f"PrimaPilot-Setup-{version}.exe"


def installer_names(version: str) -> tuple[str, ...]:
    """Current installer first, then the legacy name for releases published before the rename."""
    return installer_name(version), f"P6MCP-Setup-{version}.exe"


def filename_matches_version(name: str, version: str) -> bool:
    """An update filename may carry a product prefix but must contain the exact release version."""
    wanted = parse(version)
    found = re.findall(r"\d+\.\d+\.\d+(?:[.-]?(?:dev|a|alpha|b|beta|rc)\.?\d+)?", name)
    return any(parse(token) == wanted for token in found)


def parse(v: str) -> tuple:
    """'v1.2.3', '1.2.3', '1.2.3-rc.1', '1.2.3rc1', '1.2.3.dev1' -> sortable tuple (a pre-release sorts first)."""
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)(?:[.-]?(dev|a|alpha|b|beta|rc)\.?(\d+))?", v.strip())
    if not m:
        raise ValueError(f"not a version: {v!r}")
    rank = {"dev": 0, "a": 1, "alpha": 1, "b": 2, "beta": 2, "rc": 3}.get(m[4] or "", 4)
    return int(m[1]), int(m[2]), int(m[3]), rank, int(m[5] or 0)


def _get_json(url: str, current: str, opener):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": f"p6mcp/{current}"})
    with opener(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def is_mandatory(notes) -> bool:
    return isinstance(notes, str) and bool(MANDATORY.search(notes))


def check(current: str = __version__, opener=urllib.request.urlopen) -> dict:
    """{current, latest, newer, mandatory, url, assets {name: download url}, error}. Never raises.
    mandatory: the latest release, or a published release between this version and it, has a line starting
    with "Mandatory update" in its notes (a copy that skipped a mandatory release still takes the latest)."""
    from p6mcp import commercial
    if commercial.url():
        return _cloud_check(current, opener)
    out = {"current": current, "latest": None, "newer": False, "mandatory": False, "url": f"{REPO_URL}/releases",
           "assets": {}, "error": None}
    try:
        data = _get_json(LATEST_API, current, opener)
        tag: Optional[str] = data.get("tag_name")
        out["latest"] = tag.lstrip("v") if tag else None
        out["url"] = data.get("html_url") or out["url"]
        out["newer"] = bool(tag) and parse(tag) > parse(current)
        out["assets"] = {a["name"]: a["browser_download_url"] for a in data.get("assets") or []
                         if isinstance(a, dict) and a.get("name") and a.get("browser_download_url")}
    except Exception as e:  # offline, rate limited, no release yet (404)...
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    if out["newer"]:
        out["mandatory"] = is_mandatory(data.get("body")) or _mandatory_between(current, tag, opener)
    return out


def _cloud_check(current: str, opener) -> dict:
    """Check the configured commercial update service, without touching P6 data."""
    from p6mcp import commercial
    out = {"current": current, "latest": current, "newer": False, "mandatory": False,
           "url": commercial.url() + "/account", "assets": {}, "error": None}
    try:
        payload = {"app_version": current, "channel": "stable", "device_id": commercial.device_id()}
        data = commercial.request_authorized("/api/v1/updates/check", payload)
        if not data.get("newer"):
            return out
        commercial.verify_envelope(data["manifest_signature"], expected_device=False)
        # The signature covers the release identity. Verify its fields separately
        # because the envelope itself contains a base64-encoded JSON payload.
        import base64
        signed = json.loads(base64.urlsafe_b64decode(
            data["manifest_signature"]["payload"] + "=" * (-len(data["manifest_signature"]["payload"]) % 4)))
        for key in ("version", "file_name", "sha256", "size", "url", "mandatory"):
            if signed[key] != data[key]:
                raise ValueError("更新清单与签名内容不一致")
        asset_url = urlsplit(data["url"])
        service_url = urlsplit(commercial.url())
        if (asset_url.scheme, asset_url.netloc) != (service_url.scheme, service_url.netloc):
            raise ValueError("更新包下载地址不属于已配置的云服务中心")
        name = data["file_name"]
        # A cloud record can carry a plausible filename while describing a version that is
        # not newer than the running client (or contains a different installer version).
        # Recheck both values locally before trusting any update prompt.
        if parse(data["version"]) <= parse(current) or not filename_matches_version(name, data["version"]):
            # Treat a stale or mismatched release as unavailable instead of prompting a downgrade.
            return out
        out.update(latest=data["version"], newer=True, mandatory=bool(data["mandatory"]),
                   url=data["url"], assets={name: data["url"]}, cloud=True, sha256=data["sha256"],
                   size=int(data.get("size") or 0))
        # Existing callers use this convenience field for the download. Read
        # the token obtained by the request without forcing another refresh.
        out["access_token"] = commercial.access_token_if_valid()
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def _mandatory_between(current: str, latest: str, opener) -> bool:
    """A published release newer than current and not newer than latest is marked mandatory (False when the
    list cannot be read: the latest's own notes decided)."""
    try:
        rels = _get_json(RELEASES_API, current, opener)
    except Exception:
        return False
    if not isinstance(rels, list):
        return False
    low, high = parse(current), parse(latest)
    for r in rels:
        if not isinstance(r, dict) or r.get("draft") or r.get("prerelease") or not r.get("tag_name"):
            continue
        try:
            v = parse(r["tag_name"])
        except ValueError:
            continue
        if low < v <= high and is_mandatory(r.get("body")):
            return True
    return False


# ----------------------------------------------------------------- download and verify

def can_self_update(executable: Optional[str] = None) -> bool:
    """Only an installed copy updates itself (frozen build next to its uninstaller), not the portable
    zip nor a source checkout."""
    if executable is None:
        if not getattr(sys, "frozen", False):
            return False
        executable = sys.executable
    return sys.platform == "win32" and os.path.isfile(os.path.join(os.path.dirname(executable), "unins000.exe"))


def updates_dir() -> str:
    from p6mcp import config
    return os.path.join(config.localdata_dir(), "updates")


def _content_length(response) -> int:
    """Total response bytes when the server provides a usable Content-Length, else 0."""
    try:
        value = int(response.headers.get("Content-Length") or 0)
    except (AttributeError, TypeError, ValueError):
        return 0
    return value if value > 0 else 0


def _progress(callback, downloaded: int, total: int) -> None:
    """Report bytes without allowing a presentation callback to abort an update."""
    if callback is not None:
        try:
            callback(downloaded, total)
        except Exception:
            pass


def _fetch(url: str, dest: str, opener, progress=None) -> str:
    """Download url to dest (through dest.part) and return the SHA256 of the bytes.

    progress(downloaded_bytes, total_bytes) is called as data arrives; total is 0 when
    the server does not send a Content-Length. It is intentionally best-effort: a UI
    callback must never leave a partially downloaded installer behind.
    """
    if not url.startswith(DOWNLOAD_PREFIX):
        raise ValueError(f"refusing to download from {url!r}: not a release of {REPO}")
    h, tmp = hashlib.sha256(), dest + ".part"
    req = urllib.request.Request(url, headers={"User-Agent": f"p6mcp/{__version__}"})
    try:
        with opener(req, timeout=DOWNLOAD_TIMEOUT) as resp, open(tmp, "wb") as fh:
            total = _content_length(resp)
            downloaded = 0
            _progress(progress, downloaded, total)
            for chunk in iter(lambda: resp.read(1 << 16), b""):
                fh.write(chunk)
                h.update(chunk)
                downloaded += len(chunk)
                _progress(progress, downloaded, total)
        if downloaded:
            # Throttling in the UI may have skipped the final chunk. Make the
            # completed byte count the last callback, with or without a length.
            _progress(progress, downloaded, total)
        os.replace(tmp, dest)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return h.hexdigest()


def parse_sums(text: str) -> dict[str, str]:
    """'<sha256>  <name>' lines (sha256sum format, '*' binary marker allowed) -> {name: sha256}."""
    out = {}
    for line in text.splitlines():
        m = re.match(r"\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if m:
            out[m[2]] = m[1].lower()
    return out


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def installer_version(path: str, expected: Optional[str] = None) -> str:
    """Read ProductVersion from an Inno Setup installer's Windows version resource.

    A signed manifest proves who published the manifest, not that its version label describes the bytes.
    Parse the resource directly so checking does not execute the installer or depend on PowerShell.
    """
    try:
        import pefile

        pe = pefile.PE(path, fast_load=True)
        try:
            pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
            for file_info in getattr(pe, "FileInfo", []):
                for item in file_info:
                    for table in getattr(item, "StringTable", []) or []:
                        raw = table.entries.get(b"ProductVersion")
                        if raw:
                            value = raw.decode("utf-8", errors="ignore").strip()
                            match = re.match(
                                r"(\d+\.\d+\.\d+(?:[.-]?(?:dev|a|alpha|b|beta|rc)\.?\d+)?)", value
                            )
                            if match and (expected is None or parse(match.group(1)) == parse(expected)):
                                return match.group(1)
        finally:
            # pefile keeps the mapped file open. Windows refuses os.replace() on
            # the verified update until that mapping is released.
            pe.close()
    except Exception as exc:
        raise ValueError(f"无法读取安装包版本：{type(exc).__name__}: {exc}") from exc
    raise ValueError("安装包缺少可识别的 ProductVersion")


def _require_installer_version(path: str, expected: str, current: Optional[str] = None) -> None:
    actual = installer_version(path, expected=expected)
    if parse(actual) != parse(expected):
        raise ValueError(f"安装包版本不符：清单为 {expected}，安装包实际为 {actual}")
    if current and parse(actual) <= parse(current):
        raise ValueError(f"拒绝降级或重复安装：当前 {current}，安装包 {actual}")


def download(info: dict, folder: Optional[str] = None, opener=urllib.request.urlopen, progress=None) -> str:
    """Installer of the release in info (a check() result), verified against the release's
    SHA256SUMS.txt; returns its path. A file already there with the right hash is reused; a
    mismatch deletes the file and raises."""
    version = info.get("latest")
    if not version or not info.get("newer"):
        raise ValueError("no newer release to download")
    names = installer_names(version)
    name = names[0]
    if info.get("cloud"):
        assets = info.get("assets") or {}
        if len(assets) != 1:
            raise ValueError("云端更新清单必须包含一个安装包")
        name, source = next(iter(assets.items()))
        if os.path.basename(name) != name or not name.lower().endswith(".exe"):
            raise ValueError("云端更新仅支持 EXE 安装包")
        # The current cloud service may still hold the historical record that labeled
        # PrimaPilot-Setup-4.4.6.exe as 4.6.0. Refuse that manifest before creating a file.
        # Accept only installer filenames whose embedded version matches the signed manifest.
        if not filename_matches_version(name, version):
            raise ValueError(f"云端更新清单版本 {version} 与安装包文件名 {name} 不符，已拒绝下载")
        folder = folder or updates_dir()
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, name)
        temporary = dest + f".{os.getpid()}.download"
        got = _fetch_cloud(source, temporary, opener, info.get("access_token"), progress=progress)
        if got != info.get("sha256"):
            if os.path.exists(temporary):
                os.remove(temporary)
            raise ValueError("云端安装包 SHA-256 不匹配，已删除")
        try:
            _require_installer_version(temporary, version, __version__)
        except Exception:
            os.remove(temporary)
            raise
        try:
            os.replace(temporary, dest)
        except BaseException:
            if os.path.exists(temporary):
                os.remove(temporary)
            raise
        return dest
    assets = info.get("assets") or {}
    name = next((candidate for candidate in names if candidate in assets), None)
    if name is None or SUMS not in assets:
        raise ValueError(f"release {version} has no {names[0]} or {names[1]} with {SUMS}")
    folder = folder or updates_dir()
    os.makedirs(folder, exist_ok=True)
    for old in os.listdir(folder):  # earlier downloads
        if old != name and old.lower().endswith((".exe", ".part")):
            try:
                os.remove(os.path.join(folder, old))
            except OSError:
                pass
    sums_path = os.path.join(folder, SUMS)
    _fetch(assets[SUMS], sums_path, opener)
    with open(sums_path, encoding="utf-8", errors="replace") as fh:
        want = parse_sums(fh.read()).get(name)
    if not want:
        raise ValueError(f"{SUMS} of release {version} has no line for {name}")
    dest = os.path.join(folder, name)
    if os.path.isfile(dest) and sha256_file(dest) == want:
        _require_installer_version(dest, version, __version__)
        return dest
    got = _fetch(assets[name], dest, opener, progress=progress)
    if got != want:
        os.remove(dest)
        raise ValueError(f"{name}: SHA256 {got} does not match {SUMS} ({want}); the file was deleted")
    try:
        _require_installer_version(dest, version, __version__)
    except Exception:
        os.remove(dest)
        raise
    return dest


def _fetch_cloud(url: str, dest: str, opener, access_token: Optional[str] = None, progress=None) -> str:
    """Download a signed-manifest asset to the caller's private temporary path.

    The caller verifies its hash and embedded version before atomically moving it to the final name.
    """
    from p6mcp import commercial
    from urllib.parse import urlsplit

    asset, service = urlsplit(url), urlsplit(commercial.url())
    if (asset.scheme, asset.netloc) != (service.scheme, service.netloc):
        raise ValueError("更新包下载地址不属于已配置的云服务中心")
    h, tmp = hashlib.sha256(), dest
    if not access_token:
        raise ValueError("云端更新需要有效的设备访问令牌")
    req = urllib.request.Request(url, headers={"User-Agent": f"p6mcp/{__version__}",
                                               "Authorization": f"Bearer {access_token}"})
    try:
        with opener(req, timeout=DOWNLOAD_TIMEOUT) as resp, open(tmp, "wb") as fh:
            total = _content_length(resp)
            downloaded = 0
            _progress(progress, downloaded, total)
            for chunk in iter(lambda: resp.read(1 << 16), b""):
                fh.write(chunk)
                h.update(chunk)
                downloaded += len(chunk)
                _progress(progress, downloaded, total)
        if downloaded:
            _progress(progress, downloaded, total)
        os.replace(tmp, dest)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return h.hexdigest()


# ----------------------------------------------------------------- an update waiting for the next sign-in

PENDING = "pending.json"


def session() -> dict:
    """This Windows sign-in: {"logon": id of the logon session, "tick": ms since Windows started}. A later
    sign-in has another logon id; a restart also restarts the tick (with Fast startup, a shutdown keeps the
    tick but a new sign-in gets a new logon id)."""
    out: dict = {"logon": None, "tick": None}
    if sys.platform != "win32":
        return out
    import ctypes
    from ctypes import wintypes

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class TokenStatistics(ctypes.Structure):
        _fields_ = [("TokenId", LUID), ("AuthenticationId", LUID), ("ExpirationTime", ctypes.c_longlong),
                    ("TokenType", ctypes.c_int), ("ImpersonationLevel", ctypes.c_int),
                    ("DynamicCharged", wintypes.DWORD), ("DynamicAvailable", wintypes.DWORD),
                    ("GroupCount", wintypes.DWORD), ("PrivilegeCount", wintypes.DWORD), ("ModifiedId", LUID)]

    k32, adv = ctypes.WinDLL("kernel32"), ctypes.WinDLL("advapi32")
    k32.GetTickCount64.restype = ctypes.c_ulonglong
    out["tick"] = int(k32.GetTickCount64())
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    adv.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    adv.GetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD))
    token = wintypes.HANDLE()
    if adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
        try:
            st, size = TokenStatistics(), wintypes.DWORD()
            if adv.GetTokenInformation(token, 10, ctypes.byref(st), ctypes.sizeof(st), ctypes.byref(size)):
                out["logon"] = f"{st.AuthenticationId.HighPart & 0xFFFFFFFF:08x}{st.AuthenticationId.LowPart:08x}"
        finally:
            k32.CloseHandle(token)
    return out


def new_session(then: dict, now: Optional[dict] = None) -> bool:
    """True when this is a later sign-in than then (a restart, or a sign-out and sign-in)."""
    now = session() if now is None else now
    if isinstance(then.get("tick"), int) and isinstance(now.get("tick"), int) and now["tick"] < then["tick"]:
        return True
    return bool(then.get("logon") and now.get("logon") and then["logon"] != now["logon"])


def save_pending(version: str, installer: str, mandatory: bool, folder: Optional[str] = None) -> str:
    """Record a downloaded, verified installer that waits (clients use the server): the next sign-in installs it."""
    path = os.path.join(folder or os.path.dirname(installer), PENDING)
    data = {"version": version, "installer": installer, "sha256": sha256_file(installer),
            "mandatory": bool(mandatory), "session": session()}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)
    return path


def load_pending(folder: Optional[str] = None, current: str = __version__) -> Optional[dict]:
    """The waiting update, when it is still newer than this version and its installer is intact; anything else
    (installed since, file gone or changed, unreadable record) is cleared and gives None."""
    path = os.path.join(folder or updates_dir(), PENDING)
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        ok = (isinstance(data, dict) and parse(str(data["version"])) > parse(current)
              and os.path.isfile(data["installer"]) and sha256_file(data["installer"]) == data["sha256"])
        if ok:
            _require_installer_version(data["installer"], str(data["version"]), current)
    except FileNotFoundError:
        return None
    except Exception:
        ok = False
    if not ok:
        clear_pending(folder)
        return None
    return data


def clear_pending(folder: Optional[str] = None) -> None:
    try:
        os.remove(os.path.join(folder or updates_dir(), PENDING))
    except OSError:
        pass


def validate_pending_installer(data: dict, current: str = __version__) -> None:
    """Refuse a pending installer that is not newer than this running version."""
    path = data.get("installer")
    if not isinstance(path, str) or not os.path.isfile(path):
        raise ValueError("待安装的更新包不存在")
    if sha256_file(path) != data.get("sha256"):
        raise ValueError("待安装的更新包已发生变化")
    version = str(data.get("version") or "")
    if parse(version) <= parse(current):
        raise ValueError(f"待安装版本 {version} 不高于当前版本 {current}")
    _require_installer_version(path, version, current)


# ----------------------------------------------------------------- servers started by MCP clients

def processes() -> list[tuple[int, int, str]]:
    """(pid, parent pid, exe name) of every process (Windows; empty elsewhere)."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    class PE32(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PE32))
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    out, e = [], PE32()
    e.dwSize = ctypes.sizeof(PE32)
    try:
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out.append((int(e.th32ProcessID), int(e.th32ParentProcessID), e.szExeFile))
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return out


def client_servers(procs: Optional[list] = None, me: Optional[int] = None) -> list[dict]:
    """PrimaPilot servers started by MCP clients: every p6mcp-server.exe that is not a descendant of this
    process (the tray's own HTTP server is), with the program that started it."""
    procs = processes() if procs is None else procs
    me = os.getpid() if me is None else me
    parent = {p: pp for p, pp, _ in procs}
    names = {p: n for p, _, n in procs}

    def mine(pid: int) -> bool:
        seen = set()
        while pid and pid not in seen:
            if pid == me:
                return True
            seen.add(pid)
            pid = parent.get(pid, 0)
        return False

    return [{"pid": p, "client": names.get(pp) or "?"} for p, pp, n in procs
            if n.lower() == SERVER_EXE and not mine(p)]


def stop_servers(pids: list[int]) -> None:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for pid in pids:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=flags,
                       timeout=15)


# ----------------------------------------------------------------- install

def install_command(installer: str, log: str) -> str:
    """cmd line that waits about 3 s (the tray app quits and releases the installer's AppMutex), then
    runs the installer silently; /AUTOUPDATE=1 keeps the client registrations as they are and starts
    the tray app again."""
    return f'cmd.exe /d /s /c "ping -n 4 127.0.0.1 >nul & "{installer}" {" ".join(INSTALL_ARGS)} /LOG="{log}""'


def launch_install(installer: str, popen=subprocess.Popen) -> str:
    """Start the delayed silent install, detached from this process; returns the setup log path.
    The caller quits right after."""
    if not os.path.isfile(installer):
        raise FileNotFoundError(installer)
    log = os.path.join(os.path.dirname(installer), "setup.log")
    flags = 0
    if sys.platform == "win32":
        flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                 | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    popen(install_command(installer, log), creationflags=flags, close_fds=True, stdin=subprocess.DEVNULL,
          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return log
