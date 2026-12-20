from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    public_url: str
    session_secret: str
    cookie_secure: bool
    bootstrap_email: str
    bootstrap_password: str
    environment: str


class ConfigurationError(RuntimeError):
    """The service cannot start safely with its current environment."""


WEAK_SECRETS = {"", "replace-with-a-long-random-value", "replace-this-password", "ChangeMe-2026!"}


def validate_settings(settings: Settings) -> None:
    """Fail closed in production instead of exposing a weak default or plain-HTTP cookie."""
    if settings.environment not in ("development", "testing", "production"):
        raise ConfigurationError("P6C_ENV 只能是 development、testing 或 production")
    if settings.environment != "production":
        return
    problems = []
    if not settings.public_url.startswith("https://"):
        problems.append("P6C_PUBLIC_URL 必须是公网 HTTPS 地址")
    if not settings.cookie_secure:
        problems.append("P6C_COOKIE_SECURE 必须为 true")
    if settings.session_secret in WEAK_SECRETS or len(settings.session_secret) < 32:
        problems.append("P6C_SESSION_SECRET 必须是至少 32 个字符的随机值")
    if settings.bootstrap_password in WEAK_SECRETS or len(settings.bootstrap_password) < 10:
        problems.append("P6C_BOOTSTRAP_PASSWORD 必须设置高强度初始密码")
    if problems:
        raise ConfigurationError("生产配置不安全：" + "；".join(problems))


def get_settings() -> Settings:
    load_dotenv()
    data_dir = Path(os.getenv("P6C_DATA", "./data")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    # A development installation gets a persistent random cookie secret. Production
    # deployments should set it explicitly so that it can be backed up independently.
    secret_file = data_dir / ".session-secret"
    secret = os.getenv("P6C_SESSION_SECRET", "")
    if not secret or secret == "replace-with-a-long-random-value":
        if not secret_file.exists():
            secret_file.write_text(secrets.token_urlsafe(48), encoding="utf-8")
        secret = secret_file.read_text(encoding="utf-8").strip()
    return Settings(
        data_dir=data_dir,
        public_url=os.getenv("P6C_PUBLIC_URL", "http://127.0.0.1:8080").rstrip("/"),
        session_secret=secret,
        cookie_secure=os.getenv("P6C_COOKIE_SECURE", "false").lower() == "true",
        bootstrap_email=os.getenv("P6C_BOOTSTRAP_EMAIL", "admin@example.com").lower(),
        bootstrap_password=os.getenv("P6C_BOOTSTRAP_PASSWORD", "ChangeMe-2026!"),
        environment=os.getenv("P6C_ENV", "development").strip().lower(),
    )
