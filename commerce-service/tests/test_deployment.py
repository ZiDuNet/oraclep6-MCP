from __future__ import annotations

import pytest

from app.settings import ConfigurationError, Settings, validate_settings


def production_settings(**changes):
    values = dict(
        data_dir=__import__("pathlib").Path("."),
        public_url="https://service.example.test",
        session_secret="s" * 48,
        cookie_secure=True,
        bootstrap_email="admin@example.test",
        bootstrap_password="a-long-admin-password",
        environment="production",
    )
    values.update(changes)
    return Settings(**values)


def test_production_settings_are_accepted():
    validate_settings(production_settings())


@pytest.mark.parametrize(
    "changes",
    [
        {"public_url": "http://service.example.test"},
        {"cookie_secure": False},
        {"session_secret": "short"},
        {"bootstrap_password": "ChangeMe-2026!"},
    ],
)
def test_production_rejects_unsafe_settings(changes):
    with pytest.raises(ConfigurationError):
        validate_settings(production_settings(**changes))


def test_unknown_environment_is_rejected():
    with pytest.raises(ConfigurationError):
        validate_settings(production_settings(environment="staging?"))


def test_runtime_dependency_files_are_pinned():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    requirements = (root / "requirements.txt").read_text(encoding="utf-8")
    for package in ("fastapi", "uvicorn", "jinja2", "argon2-cffi", "cryptography", "httpx"):
        assert package in requirements.lower()
    assert "\nfastapi==" in requirements.lower()
    assert "\nuvicorn==" in requirements.lower()
    assert "--index-url" not in requirements
