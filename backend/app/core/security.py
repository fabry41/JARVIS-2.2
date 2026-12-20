"""
Utility di sicurezza condivise: hashing password (bcrypt) e gestione JWT.

Questo modulo è la base su cui, nel blocco successivo, verrà costruito
l'endpoint POST /auth/login. È già completo e testabile perché setup.sh
lo usa per generare l'hash della password admin durante l'installazione.
"""
from __future__ import annotations

import datetime as dt
from typing import Any

import jwt
from passlib.context import CryptContext

from app.core.config import get_settings

_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(plain_password: str) -> str:
    """Genera l'hash bcrypt di una password in chiaro."""
    return _pwd_context.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verifica una password in chiaro contro il suo hash bcrypt. False se l'hash è vuoto/non valido."""
    if not hashed_password:
        return False
    try:
        return _pwd_context.verify(plain_password, hashed_password)
    except ValueError:
        return False


def create_access_token(subject: str, extra_claims: dict[str, Any] | None = None) -> str:
    """Crea un JWT firmato (HS256 di default) con scadenza configurabile via .env."""
    settings = get_settings()
    now = dt.datetime.now(dt.timezone.utc)
    expire = now + dt.timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    payload: dict[str, Any] = {"sub": subject, "iat": now, "exp": expire}
    if extra_claims:
        payload.update(extra_claims)

    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any]:
    """
    Decodifica e valida un JWT.
    Solleva jwt.ExpiredSignatureError o jwt.InvalidTokenError se il token
    è scaduto o non valido: il chiamante (blocco Auth) dovrà gestirle
    restituendo un 401.
    """
    settings = get_settings()
    return jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])