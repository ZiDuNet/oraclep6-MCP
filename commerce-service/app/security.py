from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .db import iso, now

passwords = PasswordHasher()


def token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def hash_password(value: str) -> str:
    if len(value) < 10:
        raise ValueError("密码至少需要 10 个字符")
    return passwords.hash(value)


def verify_password(value: str, hashed: str) -> bool:
    try:
        return passwords.verify(hashed, value)
    except (VerifyMismatchError, ValueError):
        return False


def canonical(value: dict) -> bytes:
    """Project canonical JSON, with sorted keys and no insignificant whitespace."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


class Signer:
    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "ed25519-private.pem"
        if path.exists():
            self.private = serialization.load_pem_private_key(path.read_bytes(), password=None)
        else:
            self.private = Ed25519PrivateKey.generate()
            path.write_bytes(
                self.private.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
        self.public = self.private.public_key()

    def public_pem(self) -> str:
        return self.public.public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ).decode()

    def sign(self, payload: dict) -> dict:
        body = canonical(payload)
        return {
            "payload": base64.urlsafe_b64encode(body).decode().rstrip("="),
            "signature": base64.b64encode(self.private.sign(body)).decode(),
            "algorithm": "Ed25519",
            "key_id": "p6c-k1",
        }


def verify_signed_envelope(envelope: dict, public_pem: str) -> dict:
    """Reference verifier for clients and interoperability tests."""
    public = serialization.load_pem_public_key(public_pem.encode())
    if not isinstance(public, Ed25519PublicKey) or envelope.get("algorithm") != "Ed25519":
        raise ValueError("unsupported signing key")
    body = base64.urlsafe_b64decode(envelope["payload"] + "=" * (-len(envelope["payload"]) % 4))
    public.verify(base64.b64decode(envelope["signature"]), body)
    return json.loads(body)


def entitlement_payload(user, device, plan, subscription, groups: list[str], offline_days: int = 7) -> dict:
    issued = now()
    expires = datetime.fromisoformat(subscription["expires_at"])
    plan_name = plan["plan_name"] if "plan_name" in plan.keys() else plan["name"]
    return {
        "schema": 1,
        "sub": str(user["id"]),
        "email": user["email"],
        "display_name": (user["name"] or "").strip() or user["email"],
        "plan": plan["code"],
        "plan_name": (plan_name or "").strip() or plan["code"],
        "device_id": device["device_uid"],
        "features": json.loads(plan["features_json"]),
        "seats": plan["seats"],
        "groups": groups,
        "issued_at": iso(issued),
        "subscription_expires_at": subscription["expires_at"],
        "offline_until": iso(min(issued + timedelta(days=offline_days), expires)),
        "revision": subscription["revision"],
    }


def epay_sign(params: dict, secret: str) -> str:
    """Epay/Rainbow MD5 protocol: decoded nonempty fields, ASCII key order, key appended."""
    filtered = {str(k): str(v) for k, v in params.items() if k not in ("sign", "sign_type") and str(v) != ""}
    raw = "&".join(f"{key}={filtered[key]}" for key in sorted(filtered)) + secret
    return hashlib.md5(raw.encode("utf-8")).hexdigest()  # noqa: S324 - required by the Epay protocol


def epay_verify(params: dict, secret: str) -> bool:
    supplied = str(params.get("sign", "")).lower()
    return bool(supplied) and hmac.compare_digest(epay_sign(params, secret), supplied)
