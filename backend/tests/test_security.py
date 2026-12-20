"""
Test delle utility di sicurezza: hashing password e ciclo di vita JWT.
"""
from __future__ import annotations

import time

import jwt
import pytest

from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)


def test_password_hash_and_verify_roundtrip():
    plain = "SuperSegretaJarvis!2026"
    hashed = hash_password(plain)

    assert hashed != plain
    assert verify_password(plain, hashed) is True
    assert verify_password("password_sbagliata", hashed) is False


def test_verify_password_handles_empty_hash_gracefully():
    assert verify_password("qualsiasi", "") is False


def test_create_and_decode_access_token_roundtrip():
    token = create_access_token(subject="admin", extra_claims={"role": "owner"})
    decoded = decode_access_token(token)

    assert decoded["sub"] == "admin"
    assert decoded["role"] == "owner"
    assert "exp" in decoded and "iat" in decoded


def test_decode_expired_token_raises():
    from app.core.config import get_settings

    settings = get_settings()
    now = int(time.time())
    expired_payload = {"sub": "admin", "iat": now - 120, "exp": now - 60}
    expired_token = jwt.encode(expired_payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)

    with pytest.raises(jwt.ExpiredSignatureError):
        decode_access_token(expired_token)