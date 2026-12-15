"""Sicurezza: Argon2id password hashing, JWT Bearer auth, cifratura Fernet per gemini_api_key e sessioni web firmate."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken

from app.config import AppConfig


_password_hasher = PasswordHasher(
    time_cost=2,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
)


def now_ms() -> int:
    """Epoch UTC in millisecondi (come richiesto da Android System.currentTimeMillis())."""
    return int(time.time() * 1000)


def random_avatar_seed() -> int:
    """Genera un int64 con segno deterministico per AvatarWaveDrawable."""
    val = secrets.randbits(64)
    if val >= (1 << 63):
        val -= (1 << 64)
    return val


class SecurityManager:
    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self._fernet = self._build_fernet(cfg.security.encryption_key)

    @staticmethod
    def _build_fernet(raw_key: str) -> Fernet:
        """Usa direttamente una chiave Fernet valida oppure ne deriva una a 32 byte via SHA-256."""
        raw_bytes = raw_key.encode("utf-8")
        try:
            return Fernet(raw_bytes)
        except Exception:
            derived = base64.urlsafe_b64encode(hashlib.sha256(raw_bytes).digest())
            return Fernet(derived)

    # --- Password hashing (Argon2id) ---
    @staticmethod
    def hash_password(password: str) -> str:
        return _password_hasher.hash(password)

    @staticmethod
    def verify_password(password: str, password_hash: str) -> bool:
        try:
            return _password_hasher.verify(password_hash, password)
        except (VerifyMismatchError, InvalidHashError):
            return False

    # --- Cifratura a riposo per gemini_api_key ---
    def encrypt_api_key(self, plaintext: str) -> str | None:
        if not plaintext:
            return None
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt_api_key(self, ciphertext: str | None) -> str:
        if not ciphertext:
            return ""
        try:
            return self._fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
        except InvalidToken:
            return ""

    # --- JWT Bearer Token per l'app Android ---
    def create_access_token(
        self,
        user_id: int,
        email: str,
        token_version: int = 1,
    ) -> tuple[str, int, str]:
        """Restituisce (token_jwt, expires_at_ms, jti)."""
        now_sec = int(time.time())
        expire_sec = now_sec + int(self.cfg.security.jwt_expire_hours) * 3600
        jti = str(uuid.uuid4())
        payload = {
            "sub": str(user_id),
            "email": email,
            "jti": jti,
            "ver": token_version,
            "iat": now_sec,
            "exp": expire_sec,
        }
        token = jwt.encode(payload, self.cfg.security.jwt_secret, algorithm="HS256")
        return token, expire_sec * 1000, jti

    def decode_access_token(self, token: str) -> dict[str, Any]:
        """Decodifica e valida un JWT Bearer; solleva jwt.PyJWTError se invalido/scaduto."""
        return jwt.decode(
            token,
            self.cfg.security.jwt_secret,
            algorithms=["HS256"],
            options={"require": ["sub", "jti", "exp"]},
        )

    # --- Cookie di sessione firmati per Admin Dashboard e User Portal ---
    def create_web_session(self, data: dict[str, Any], ttl_hours: int) -> str:
        payload = dict(data)
        payload["exp"] = int(time.time()) + ttl_hours * 3600
        raw = base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":")).encode("utf-8")
        ).decode("ascii")
        sig = hmac.new(
            self.cfg.security.session_secret.encode("utf-8"),
            raw.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        return f"{raw}.{sig}"

    def verify_web_session(self, cookie_value: str | None) -> dict[str, Any] | None:
        if not cookie_value or "." not in cookie_value:
            return None
        raw, sig = cookie_value.rsplit(".", 1)
        expected = hmac.new(
            self.cfg.security.session_secret.encode("utf-8"),
            raw.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        try:
            padded = raw + "=" * (-len(raw) % 4)
            payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        except Exception:
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
