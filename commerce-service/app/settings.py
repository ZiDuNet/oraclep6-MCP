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
    )
