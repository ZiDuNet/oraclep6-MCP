"""易支付（Epay / 彩虹支付兼容，MD5 签名）商户配置。

管理员在后台「支付设置」中填写网关地址、商户 ID 和商户密钥，保存后立即生效，
无需重启服务。规则：

- 管理后台保存过配置（``settings`` 表中的 ``epay.*`` 记录）时以数据库为准；
  从未在后台保存过时，退回使用服务器环境变量 ``EPAY_GATEWAY`` / ``EPAY_PID`` /
  ``EPAY_KEY``，兼容已有部署与自动化测试。
- 商户密钥用数据目录 ``keys/epay-secret.key`` 中的随机密钥做 Fernet 对称加密后
  入库（``epay.key_enc``），数据库、页面和审计日志里都不会出现明文；密钥文件
  不随数据库备份时，管理员需要在后台重新填写一次商户密钥。
- ``enabled`` 只控制能否发起新的收银台跳转；已经发起的支付回调仍按已保存的
  商户密钥验签并开通，避免用户已付款而订单无法入账。
"""

from __future__ import annotations

import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from cryptography.fernet import Fernet, InvalidToken

from .db import iso

SETTING_GATEWAY = "epay.gateway"
SETTING_PID = "epay.pid"
SETTING_KEY = "epay.key_enc"
SETTING_ENABLED = "epay.enabled"
SETTING_UPDATED_AT = "epay.updated_at"
SETTING_UPDATED_BY = "epay.updated_by"
_SETTING_KEYS = (
    SETTING_GATEWAY,
    SETTING_PID,
    SETTING_KEY,
    SETTING_ENABLED,
    SETTING_UPDATED_AT,
    SETTING_UPDATED_BY,
)
_KEY_FILE = "epay-secret.key"
_PID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SOURCE_LABELS = {"database": "管理后台", "environment": "服务器环境变量", "none": "未配置"}
_BEIJING = timezone(timedelta(hours=8))


class PaymentConfigError(ValueError):
    """管理员填写的易支付配置不合法。"""


@dataclass(frozen=True)
class EpayConfig:
    gateway: str
    pid: str
    key: str = field(repr=False)
    enabled: bool = True
    source: str = "none"  # database | environment | none
    key_broken: bool = False

    @property
    def has_credentials(self) -> bool:
        return bool(self.gateway and self.pid and self.key)

    @property
    def configured(self) -> bool:
        """能否向用户发起收银台跳转（启用、三项齐全且网关为 HTTPS）。"""
        return self.enabled and self.has_credentials and self.gateway.startswith("https://")


def _clean_gateway(value: str) -> str:
    """去掉末尾斜杠和面板式地址自带的 /submit.php，统一成网关根地址。"""
    text = (value or "").strip().rstrip("/")
    if text.lower().endswith("/submit.php"):
        text = text[: -len("/submit.php")].rstrip("/")
    return text


def validate_gateway(value: str) -> str:
    original = (value or "").strip()
    if not original:
        raise PaymentConfigError("请填写易支付网关地址，例如 https://pay.example.com")
    if any(ch.isspace() for ch in original):
        raise PaymentConfigError("网关地址不能包含空格或换行")
    if len(original) > 300:
        raise PaymentConfigError("网关地址过长")
    cleaned = _clean_gateway(original)
    try:
        parsed = urlsplit(cleaned)
        parsed.port  # noqa: B018 - 访问一次以校验端口是否为合法数字
    except ValueError as exc:
        raise PaymentConfigError("网关地址格式无效") from exc
    if parsed.scheme.lower() != "https":
        raise PaymentConfigError("网关地址必须以 https:// 开头")
    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise PaymentConfigError("网关地址格式无效，例如 https://pay.example.com")
    if parsed.query or parsed.fragment:
        raise PaymentConfigError("网关地址只填根地址，不要包含 ? 参数或 # 片段")
    return urlunsplit(("https", parsed.netloc, parsed.path.rstrip("/"), "", ""))


def validate_pid(value: str) -> str:
    clean = (value or "").strip()
    if not clean:
        raise PaymentConfigError("请填写易支付商户 ID（PID）")
    if not _PID_PATTERN.fullmatch(clean):
        raise PaymentConfigError("商户 ID 只能包含字母、数字、下划线和短横线，最长 64 位")
    return clean


def validate_key(value: str) -> str:
    if not 8 <= len(value) <= 256:
        raise PaymentConfigError("商户密钥长度应为 8 至 256 个字符")
    if any(ch.isspace() for ch in value):
        raise PaymentConfigError("商户密钥不能包含空格或换行，请重新复制")
    return value


def _key_path(db) -> Path:
    return Path(db.path).parent / "keys" / _KEY_FILE


def _cipher(db) -> Fernet:
    path = _key_path(db)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as handle:
                handle.write(Fernet.generate_key())
    for _ in range(50):  # 另一个进程刚创建文件、尚未写完的极短窗口
        data = path.read_bytes().strip()
        if data:
            return Fernet(data)
        time.sleep(0.01)
    raise PaymentConfigError("支付密钥文件损坏，请检查数据目录 keys/epay-secret.key")


def _decrypt(db, token: str) -> str | None:
    if not token:
        return None
    try:
        return _cipher(db).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, OSError):
        return None


def _raw(db) -> dict[str, str]:
    placeholders = ",".join("?" for _ in _SETTING_KEYS)
    with db.read() as con:
        rows = con.execute(
            f"SELECT key, value FROM settings WHERE key IN ({placeholders})", _SETTING_KEYS
        ).fetchall()
    return {row["key"]: row["value"] for row in rows}


def _env_config() -> tuple[str, str, str]:
    return (
        _clean_gateway(os.getenv("EPAY_GATEWAY", "")),
        os.getenv("EPAY_PID", "").strip(),
        os.getenv("EPAY_KEY", "").strip(),
    )


def load_epay(db) -> EpayConfig:
    """当前生效的易支付配置：后台保存过则用数据库，否则退回环境变量。"""
    raw = _raw(db)
    gateway = _clean_gateway(raw.get(SETTING_GATEWAY, ""))
    pid = raw.get(SETTING_PID, "").strip()
    token = raw.get(SETTING_KEY, "")
    if gateway or pid or token:
        key = ""
        broken = False
        if token:
            decrypted = _decrypt(db, token)
            if decrypted is None:
                broken = True
            else:
                key = decrypted
        return EpayConfig(
            gateway=gateway,
            pid=pid,
            key=key,
            enabled=raw.get(SETTING_ENABLED, "1") != "0",
            source="database",
            key_broken=broken,
        )
    env_gateway, env_pid, env_key = _env_config()
    if env_gateway or env_pid or env_key:
        return EpayConfig(env_gateway, env_pid, env_key, True, "environment")
    return EpayConfig("", "", "", True, "none")


def save_epay(db, *, gateway: str, pid: str, key: str, enabled: bool, actor: str = "") -> EpayConfig:
    """校验并保存后台配置。商户密钥留空表示沿用已保存的密钥。"""
    clean_gateway = validate_gateway(gateway)
    clean_pid = validate_pid(pid)
    entered = (key or "").strip()
    raw = _raw(db)
    existing = raw.get(SETTING_KEY, "")
    if existing and _decrypt(db, existing) is None:
        existing = ""
    if entered:
        validate_key(entered)
        encrypted = _cipher(db).encrypt(entered.encode("utf-8")).decode("ascii")
    elif existing:
        encrypted = existing
    else:
        raise PaymentConfigError("请填写易支付商户密钥")
    values = {
        SETTING_GATEWAY: clean_gateway,
        SETTING_PID: clean_pid,
        SETTING_KEY: encrypted,
        SETTING_ENABLED: "1" if enabled else "0",
        SETTING_UPDATED_AT: iso(),
        SETTING_UPDATED_BY: actor,
    }
    with db.transaction(immediate=True) as con:
        for name, value in values.items():
            con.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (name, value),
            )
    return load_epay(db)


def clear_epay(db) -> EpayConfig:
    """删除后台保存的配置，回退到环境变量（若未设置环境变量则在线支付不可用）。"""
    placeholders = ",".join("?" for _ in _SETTING_KEYS)
    with db.transaction(immediate=True) as con:
        con.execute(f"DELETE FROM settings WHERE key IN ({placeholders})", _SETTING_KEYS)
    return load_epay(db)


def probe_gateway(gateway: str, timeout: float = 6.0) -> tuple[bool, str]:
    """检测网关是否可访问。任何 HTTP 响应都说明网络与 TLS 正常；HTTPError 也算可达。"""
    target = gateway.rstrip("/") + "/"
    request = urllib.request.Request(
        target, method="GET", headers={"User-Agent": "PrimaPilot-Commerce/1.0"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 仅限校验过的 https 地址
            return True, f"网关可访问（HTTP {response.status}）"
    except urllib.error.HTTPError as exc:
        return True, f"网关可访问（HTTP {exc.code}），请确认填写的是易支付网关根地址"
    except urllib.error.URLError as exc:
        return False, f"无法连接网关：{exc.reason}"
    except (TimeoutError, OSError, ValueError) as exc:
        return False, f"无法连接网关：{exc}"


def admin_view(db, public_url: str) -> dict:
    """后台「支付设置」页面所需的展示数据，绝不包含商户密钥明文。"""
    config = load_epay(db)
    raw = _raw(db)
    env_gateway, env_pid, env_key = _env_config()
    stored = config.source == "database"
    if config.key_broken:
        state, tone = "商户密钥需要重新填写", "warn"
    elif not config.has_credentials:
        state, tone = "尚未配置", "warn"
    elif not config.enabled:
        state, tone = "已停用", "off"
    elif not config.gateway.startswith("https://"):
        state, tone = "网关地址不安全", "warn"
    else:
        state, tone = "已就绪", "ok"
    base = public_url.rstrip("/")
    updated_at = raw.get(SETTING_UPDATED_AT, "")
    updated_local = ""
    if updated_at:
        try:
            parsed = datetime.fromisoformat(updated_at)
        except ValueError:
            parsed = None
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            updated_local = parsed.astimezone(_BEIJING).strftime("%Y-%m-%d %H:%M")
    return {
        "state": state,
        "tone": tone,
        "ready": config.configured,
        "source": config.source,
        "source_label": _SOURCE_LABELS.get(config.source, config.source),
        "from_database": stored,
        "gateway": config.gateway,
        "pid": config.pid,
        "enabled": config.enabled,
        "key_saved": bool(stored and config.key),
        "key_broken": config.key_broken,
        "key_from_env": bool(config.source == "environment" and env_key),
        "env_available": bool(env_gateway or env_pid or env_key),
        "env_complete": bool(env_gateway and env_pid and env_key),
        "env_gateway": env_gateway,
        "env_pid": env_pid,
        "env_key_present": bool(env_key),
        "updated_at": updated_at,
        "updated_local": updated_local,
        "updated_by": raw.get(SETTING_UPDATED_BY, ""),
        "notify_url": f"{base}/api/v1/payments/epay/notify",
        "return_url_pattern": f"{base}/account/orders/{{订单 ID}}",
        "channels": [("alipay", "支付宝"), ("wxpay", "微信支付")],
    }
