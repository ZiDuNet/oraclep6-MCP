"""Optional commercial service integration.

The P6 data plane remains local. This module exchanges only device identifiers,
account entitlements, skill metadata and software update metadata with the
configured service. Credentials live in the Windows Credential Manager. With no
cloud_url the existing open-source application is unchanged.
"""

from __future__ import annotations

import base64
import json
import os
import platform
import urllib.error
import urllib.request
import uuid
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Optional
from urllib.parse import urlencode

from p6mcp import config, credentials

REFRESH_KEY = "cloud:refresh"
DEVICE_KEY = "cloud:device_id"
ENTITLEMENT_FILE = "entitlement.json"
ENTITLEMENT_TRUST_KEY = "cloud:entitlement-trust"
_STATUS_CACHE: dict[str, tuple[float, dict]] = {}
_STATUS_LOCK = threading.Lock()
_TRUST_LOCK = threading.Lock()
_SESSION_LOCK = threading.Lock()
_ACCESS: dict[str, tuple[float, str, str]] = {}


class ServiceResponseError(PermissionError):
    """An HTTP response from the commercial service, with its status code."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


@contextmanager
def _session_lock():
    """Serialize single-use refresh rotation across the tray and Windows stdio processes."""
    with _SESSION_LOCK:
        if os.name != "nt":
            yield
            return
        import ctypes
        import msvcrt
        from ctypes import wintypes
        folder = os.path.dirname(_entitlement_path())
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "session.lock")
        # Python's default Windows file sharing excludes FILE_SHARE_DELETE and
        # can make a waiter fail before it reaches the byte-range lock. Open
        # with full sharing; msvcrt.locking supplies the mutual exclusion.
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                         wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                         wintypes.HANDLE)
        kernel32.CreateFileW.restype = wintypes.HANDLE
        handle = kernel32.CreateFileW(path, 0xC0000000, 7, None, 4, 0x80, None)
        if handle == wintypes.HANDLE(-1).value:
            raise OSError(ctypes.get_last_error(), "无法打开授权刷新锁文件", path)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDWR | getattr(os, "O_BINARY", 0)
                                       | getattr(os, "O_NOINHERIT", 0))
        except BaseException:
            kernel32.CloseHandle(handle)
            raise
        with os.fdopen(fd, "r+b", buffering=0) as lock:
            # msvcrt locks a byte range. Locking an empty file does not reserve
            # a byte for another process, so make the lock file non-empty first.
            # Two processes starting together can both see the empty file; the
            # write of the loser is refused while the winner holds the byte lock.
            deadline = time.monotonic() + 30
            while os.fstat(lock.fileno()).st_size == 0:
                try:
                    lock.seek(0)
                    lock.write(b"\0")
                    lock.flush()
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("等待本机授权刷新锁超时，请稍后重试") from None
                    time.sleep(0.02)
            while True:
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("等待本机授权刷新锁超时，请稍后重试") from None
                    time.sleep(0.02)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def managed() -> bool:
    """Only the commercial release build pins its service and public key."""
    return bool(url() and os.environ.get("P6MCP_COMMERCIAL_BUILD") == "1")


def url(cfg: Optional[dict] = None) -> str:
    if cfg is None:
        try:
            cfg = config.read_file()[0]
        except config.ConfigError:
            cfg = None
    data = cfg or {}
    return (os.environ.get("P6MCP_CLOUD_URL") or data.get("cloud_url") or "").rstrip("/")


def required(cfg: Optional[dict] = None) -> bool:
    if cfg is None:
        try:
            cfg = config.read_file()[0]
        except config.ConfigError:
            cfg = None
    data = cfg or {}
    return bool(url(data) and (os.environ.get("P6MCP_COMMERCIAL_BUILD") == "1"
                               or data.get("cloud_login_required")
                               or os.environ.get("P6MCP_CLOUD_LOGIN_REQUIRED") == "1"))


def device_id() -> str:
    existing = credentials.get(DEVICE_KEY)
    if existing:
        return existing
    value = "win-" + uuid.uuid4().hex
    credentials.set(DEVICE_KEY, value)
    return value


def request(path: str, payload: Optional[dict] = None, token: Optional[str] = None,
            method: Optional[str] = None, timeout: int = 12) -> dict:
    base = url()
    if not base:
        raise ValueError("尚未配置云服务中心地址")
    headers = {"Accept": "application/json", "User-Agent": "P6MCP-Commercial/1"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8")).get("error")
        except (ValueError, UnicodeDecodeError):
            detail = None
        raise ServiceResponseError(e.code, detail or f"云服务请求失败 ({e.code})") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise ConnectionError(f"无法连接云服务中心: {e}") from e


def public_key() -> Optional[str]:
    if managed():
        return os.environ.get("P6MCP_CLOUD_PUBLIC_KEY")
    cfg = config.read_file()[0] or {}
    return cfg.get("cloud_entitlement_public_key") or os.environ.get("P6MCP_CLOUD_PUBLIC_KEY")


def _entitlement_path() -> str:
    return os.path.join(config.localdata_dir(), "cloud", ENTITLEMENT_FILE)


def _claim_time(claims: dict, name: str) -> datetime:
    value = datetime.fromisoformat(claims[name])
    if value.tzinfo is None:
        raise ValueError(f"授权凭证的 {name} 缺少时区")
    return value.astimezone(UTC)


def verify_envelope(envelope: dict, expected_device: bool = True) -> dict:
    """Verify an Ed25519 envelope. Device binding applies to entitlements, not release manifests."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    pem = public_key()
    if not pem:
        raise PermissionError("尚未配置云服务验签公钥，不能验证授权")
    key = serialization.load_pem_public_key(pem.encode())
    if not isinstance(key, Ed25519PublicKey) or envelope.get("algorithm") != "Ed25519":
        raise PermissionError("授权凭证的签名算法或公钥不受支持")
    try:
        body = base64.urlsafe_b64decode(envelope["payload"] + "=" * (-len(envelope["payload"]) % 4))
    except (KeyError, TypeError, ValueError) as e:
        raise PermissionError("授权凭证格式错误") from e
    try:
        key.verify(base64.b64decode(envelope["signature"]), body)
        claims = json.loads(body)
    except Exception as e:
        raise PermissionError("授权凭证验签失败") from e
    if expected_device and claims.get("device_id") != device_id():
        raise PermissionError("授权凭证不属于这台设备")
    return claims


def save_session(result: dict) -> dict:
    claims = verify_envelope(result["entitlement"])
    _claim_time(claims, "issued_at")
    _claim_time(claims, "subscription_expires_at")
    _claim_time(claims, "offline_until")
    with _TRUST_LOCK:
        raw_trust = credentials.get(ENTITLEMENT_TRUST_KEY)
        try:
            trusted = json.loads(raw_trust) if raw_trust else {}
        except ValueError:
            trusted = {}
        if trusted.get("sub") == claims.get("sub"):
            if not _supersedes_trusted(claims, trusted):
                raise PermissionError("授权凭证早于本机已验证的凭证，已拒绝覆盖")
        try:
            with open(_entitlement_path(), encoding="utf-8") as source:
                previous = verify_envelope(json.load(source))
        except FileNotFoundError:
            previous = None
        except (OSError, ValueError, KeyError, PermissionError):
            # A rejected cache is not a trusted rollback reference. A newly
            # verified login can recover after a private service key rotation.
            previous = None
        if previous and claims.get("sub") == previous.get("sub"):
            if not _supersedes_trusted(claims, previous):
                raise PermissionError("授权凭证早于本机已有凭证，已拒绝覆盖")
        credentials.set(REFRESH_KEY, result["refresh_token"])
        credentials.set(ENTITLEMENT_TRUST_KEY, json.dumps({
            "sub": claims["sub"], "issued_at": claims["issued_at"],
            "subscription_expires_at": claims["subscription_expires_at"],
            "revision": _claim_revision(claims),
        }, ensure_ascii=False))
        path = os.path.dirname(_entitlement_path())
        os.makedirs(path, exist_ok=True)
        temp = _entitlement_path() + ".tmp"
        with open(temp, "w", encoding="utf-8") as out:
            json.dump(result["entitlement"], out, ensure_ascii=False)
        os.replace(temp, _entitlement_path())
    return claims


def _claim_revision(claims: dict) -> int:
    try:
        return int(claims.get("revision") or 0)
    except (TypeError, ValueError):
        return 0


def _supersedes_trusted(claims: dict, previous: dict) -> bool:
    """Whether a verified entitlement may replace the previously trusted state.

    The server increments a per-user ``revision`` on every subscription change, so a
    strictly higher revision wins even when an administrator shortened the expiry
    (for example "重新计时" after a mistaken grant). The same revision must still be
    at least as new by expiry and issue time; legacy records without a revision keep
    the original time-only rollback guard.
    """
    previous_revision = previous.get("revision")
    if previous_revision is not None:
        current_revision = _claim_revision(claims)
        try:
            previous_revision = int(previous_revision)
        except (TypeError, ValueError):
            previous_revision = None
        if previous_revision is not None and current_revision != previous_revision:
            return current_revision > previous_revision
    expiry_ok = _claim_time(claims, "subscription_expires_at") >= _claim_time(previous, "subscription_expires_at")
    issue_ok = _claim_time(claims, "issued_at") >= _claim_time(previous, "issued_at")
    return expiry_ok and issue_ok


def require_tool(tool: str, source: str) -> None:
    """Entitlement gate shared by every MCP, HTTP and CLI tool call."""
    from p6mcp import policy

    state = status()
    if not state.get("enabled"):
        return
    if state.get("mode") == "expired":
        if policy.is_write(tool):
            raise PermissionError("订阅已到期，当前仅允许只读查询，请续费后执行写操作")
        return
    if required() and not state.get("valid"):
        raise PermissionError("请先在 PrimaPilot 的“账号与订阅”页面登录，并确认订阅有效。")
    claims = state.get("claims") or {}
    if not claims:
        if required():
            raise PermissionError("无法验证账号授权，请重新登录")
        return
    features = claims.get("features") or {}
    if policy.is_write(tool) and features.get("writes") is False:
        raise PermissionError("当前套餐未开通写入权限，请升级套餐或联系管理员")
    if tool in policy.SHOP_TOOLS and features.get("shop") is False:
        raise PermissionError("当前套餐未开通技能商店权限")
    sources = features.get("data_sources")
    if sources is None:
        sources = []
    allowed = sources.get(source) is True if isinstance(sources, dict) else source in sources
    source_management = {"p6_use_database", "p6_inspect_xer", "p6_import_xer"}
    # data_sources lists the P6 data sources a plan may read (database / xer / eppm / pmdb). A skill prompt only
    # returns instruction text without touching P6 data, so it is not restricted by them (the tools the skill
    # then calls are each gated on their own data source).
    if sources and not allowed and tool not in source_management and tool not in policy.PROMPT_CALLABLES:
        raise PermissionError(f"当前套餐未开通 {source} 数据源权限")


def require_runtime() -> None:
    """Block a commercial server transport before it accepts requests without entitlement."""
    if not required():
        return
    state = status()
    if not state.get("valid"):
        raise PermissionError(state.get("error") or "请先登录云服务中心并确认订阅有效")


def begin_login() -> dict:
    result = request("/api/v1/auth/device", {"device_id": device_id(), "device_name": platform.node() or "PrimaPilot"})
    # Older service versions redirect unauthenticated /activate requests without preserving the code.
    activate = "/activate?" + urlencode({"code": result["user_code"]})
    login_url = url() + "/login?" + urlencode({"next": activate})
    return {"verification_url": login_url, "user_code": result["user_code"],
            "device_code": result["device_code"], "interval": result.get("interval", 3),
            "expires_in": result.get("expires_in", 600)}


def complete_login(pending: dict) -> dict:
    result = request("/api/v1/auth/token", {"device_code": pending["device_code"], "device_id": device_id()})
    with _session_lock():
        claims = _remember(result)
        _STATUS_CACHE.pop(url(), None)
        return claims


def _remember(result: dict) -> dict:
    claims = save_session(result)
    if result.get("access_token"):
        expires = time.monotonic() + min(300, max(0, int(result.get("expires_in", 3600)) - 30))
        _ACCESS[url()] = (expires, result["refresh_token"], result["access_token"])
    return claims


def _refresh_session(force: bool = False) -> tuple[Optional[str], Optional[dict]]:
    with _session_lock():
        refresh = credentials.get(REFRESH_KEY)
        if not refresh:
            return None, None
        cached = _ACCESS.get(url())
        if not force and cached and cached[0] > time.monotonic() and cached[1] == refresh:
            with open(_entitlement_path(), encoding="utf-8") as source:
                claims = verify_envelope(json.load(source))
            stamp = datetime.now(UTC)
            if (_claim_time(claims, "subscription_expires_at") > stamp
                    and _claim_time(claims, "offline_until") > stamp):
                return cached[2], claims
        result = request("/api/v1/auth/refresh", {"refresh_token": refresh})
        claims = _remember(result)
        return result.get("access_token"), claims


def access_token() -> str:
    token, _ = _refresh_session()
    if not token:
        raise PermissionError("请先登录云服务中心并验证订阅")
    return token


def invalidate_access() -> None:
    """Forget only the short-lived access token after an authoritative HTTP 401."""
    with _session_lock():
        _ACCESS.pop(url(), None)
        _STATUS_CACHE.pop(url(), None)


def request_authorized(path: str, payload: Optional[dict] = None, method: Optional[str] = None,
                       timeout: int = 12) -> dict:
    """Call a protected API, refreshing and retrying once when the access token expired."""
    extra = {"method": method, "timeout": timeout} if method is not None or timeout != 12 else {}
    token = access_token()
    try:
        return request(path, payload, token=token, **extra)
    except ServiceResponseError as error:
        if error.status_code != 401:
            raise
        invalidate_access()
        token = access_token()
        return request(path, payload, token=token, **extra)


def access_token_if_valid() -> Optional[str]:
    """Read an unexpired token without making a request or invalidating a failed update check."""
    try:
        cached = _ACCESS.get(url())
        if cached and cached[0] > time.monotonic() and cached[1] == credentials.get(REFRESH_KEY):
            return cached[2]
    except credentials.SecretStoreError:
        pass
    return None


def status(refresh: bool = False) -> dict:
    """Verify the local signed entitlement without rotating a single-use refresh token.

    Startup and ordinary tool calls must work while the signed offline window is
    valid. ``refresh=True`` is reserved for an explicit account check and always
    asks the service for authoritative state before considering offline fallback.
    """
    if not url():
        return {"enabled": False, "required": False, "valid": True, "mode": "open_source"}
    try:
        has_refresh = bool(credentials.get(REFRESH_KEY))
    except credentials.SecretStoreError as error:
        return {"enabled": True, "required": required(), "valid": False, "mode": "login", "error": str(error)}
    if not has_refresh:
        _STATUS_CACHE.pop(url(), None)
        _ACCESS.pop(url(), None)
        return {"enabled": True, "required": required(), "valid": False, "mode": "login"}
    cached = _STATUS_CACHE.get(url())
    if not refresh and cached and cached[0] > time.monotonic():
        return cached[1]
    with _STATUS_LOCK:
        cached = _STATUS_CACHE.get(url())
        if not refresh and cached and cached[0] > time.monotonic():
            return cached[1]
        if not refresh:
            local = _local_status()
            if local is not None:
                _STATUS_CACHE[url()] = (time.monotonic() + 300, local)
                return local
        state = _status_online(refresh=refresh)
        if state.get("mode") in ("online", "offline"):
            _STATUS_CACHE[url()] = (time.monotonic() + 300, state)
        return state


def _local_status() -> Optional[dict]:
    """Return a currently usable verified entitlement, or None when a refresh is needed."""
    path = _entitlement_path()
    try:
        with open(path, encoding="utf-8") as source:
            claims = verify_envelope(json.load(source))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, PermissionError):
        # A corrupt, forged, or obsolete local cache is not authoritative.
        # An online refresh may replace it with a newly verified entitlement.
        return None
    stamp = datetime.now(UTC)
    if _claim_time(claims, "subscription_expires_at") <= stamp:
        return {"enabled": True, "required": required(), "valid": False, "mode": "expired",
                "claims": claims, "error": "订阅已到期，当前仅允许只读查询，请续费"}
    if _claim_time(claims, "offline_until") <= stamp:
        return None
    return {"enabled": True, "required": required(), "valid": True, "mode": "offline", "claims": claims}


def _status_online(refresh: bool = False) -> dict:
    try:
        _, claims = _refresh_session(force=refresh)
        if claims:
            return {"enabled": True, "required": required(), "valid": True, "mode": "online", "claims": claims}
    except credentials.SecretStoreError as e:
        return {"enabled": True, "required": required(), "valid": False, "mode": "login", "error": str(e)}
    except ServiceResponseError as e:
        if e.status_code in (401, 403):
            return _rejected_status(str(e))
        # Rate limits and server-side failures are transient. They must not
        # revoke a valid offline entitlement or turn a service outage into
        # an account denial.
    except PermissionError as e:
        # An HTTP 401/403 is an authoritative service decision (for example,
        # device revoked or account disabled), not evidence of a network outage.
        # Never turn that rejection into a seven-day offline entitlement.
        return _rejected_status(str(e))
    except (OSError, ValueError, KeyError):
        pass
    path = _entitlement_path()
    try:
        with open(path, encoding="utf-8") as source:
            claims = verify_envelope(json.load(source))
        stamp = datetime.now(UTC)
        if _claim_time(claims, "subscription_expires_at") <= stamp:
            return {"enabled": True, "required": required(), "valid": False, "mode": "expired",
                    "claims": claims, "error": "订阅已到期，当前仅允许只读查询，请续费"}
        if _claim_time(claims, "offline_until") <= stamp:
            raise PermissionError("离线授权已到期，请联网刷新")
        return {"enabled": True, "required": required(), "valid": True, "mode": "offline", "claims": claims}
    except FileNotFoundError:
        return {"enabled": True, "required": required(), "valid": not required(), "mode": "login"}
    except (OSError, ValueError, KeyError, PermissionError) as e:
        return {"enabled": True, "required": required(), "valid": not required(), "mode": "login",
                "error": str(e)}


def _rejected_status(error: str) -> dict:
    """Keep read-only visibility for a genuinely expired signed entitlement,
    while refusing an unexpired cached credential after an explicit denial."""
    try:
        with open(_entitlement_path(), encoding="utf-8") as source:
            claims = verify_envelope(json.load(source))
        if _claim_time(claims, "subscription_expires_at") <= datetime.now(UTC):
            return {"enabled": True, "required": required(), "valid": False, "mode": "expired",
                    "claims": claims, "error": "订阅已到期，当前仅允许只读查询，请续费"}
        # An authoritative service rejection overrides the offline window.
        # Remove the cached entitlement so a later startup or stdio process
        # cannot silently fall back to it after this process has seen the denial.
        try:
            os.remove(_entitlement_path())
        except FileNotFoundError:
            pass
        _STATUS_CACHE.pop(url(), None)
        _ACCESS.pop(url(), None)
    except (FileNotFoundError, OSError, ValueError, KeyError, PermissionError):
        pass
    return {"enabled": True, "required": required(), "valid": False, "mode": "login", "error": error}


def logout() -> None:
    # Best-effort revocation before deleting local credentials. A network
    # failure must still let the user log out of this computer.
    token = None
    if url():
        try:
            token, _ = _refresh_session()
        except (OSError, ValueError, KeyError, PermissionError, ConnectionError):
            pass
    if token:
        try:
            request("/api/v1/auth/logout", {}, token=token, method="POST")
        except (OSError, ValueError, KeyError, PermissionError, ConnectionError):
            pass
    with _STATUS_LOCK, _session_lock():
        _STATUS_CACHE.pop(url(), None)
        _ACCESS.pop(url(), None)
        credentials.delete(REFRESH_KEY)
        credentials.delete(ENTITLEMENT_TRUST_KEY)
        try:
            os.remove(_entitlement_path())
        except FileNotFoundError:
            pass

