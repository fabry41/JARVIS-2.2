"""
Endpoint di autenticazione di JARVIS 2.2.

POST /auth/login  — verifica credenziali admin, restituisce JWT Bearer.

Sicurezza:
- La verifica della password usa bcrypt (constant-time) tramite passlib.
- In caso di username inesistente, viene eseguito un hash fittizio per
  evitare timing attacks (un attaccante non può distinguere "utente non
  trovato" da "password sbagliata" misurando il tempo di risposta).
- Il token include solo il subject (username), senza ruoli in chiaro.
"""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.core.security import create_access_token, hash_password, verify_password
from app.database import get_session
from app.models.database_models import User
from app.models.schemas import LoginRequest, TokenResponse

router = APIRouter(prefix="/auth", tags=["Autenticazione"])
logger = get_logger("auth")

_DUMMY_HASH = hash_password("dummy_per_timing_safe_check")


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Login con username e password — restituisce un token JWT Bearer",
)
async def login(
    body: LoginRequest,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    settings = get_settings()

    admin_username = settings.ADMIN_USERNAME
    admin_hash = settings.ADMIN_PASSWORD_HASH

    username_matches = body.username == admin_username
    hash_to_check = admin_hash if username_matches else _DUMMY_HASH
    password_ok = verify_password(body.password, hash_to_check)

    if not (username_matches and password_ok):
        logger.warning("Tentativo di login fallito per username='%s'", body.username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenziali non valide.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    result = await session.execute(select(User).where(User.username == admin_username))
    user = result.scalars().first()

    if user is None:
        user = User(username=admin_username, hashed_password=admin_hash)
        session.add(user)
        logger.info("Primo login: creato record User per '%s'", admin_username)

    user.last_login_at = dt.datetime.now(dt.timezone.utc)
    session.add(user)
    await session.commit()

    token = create_access_token(subject=admin_username)
    logger.info("Login riuscito per '%s'", admin_username)

    return TokenResponse(
        access_token=token,
        token_type="bearer",
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


@router.post(
    "/refresh",
    response_model=TokenResponse,
    summary="Rinnova il token JWT — restituisce un nuovo token con scadenza estesa",
)
async def refresh_token(
    username: str = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    """
    Rinnova il token JWT dell'utente autenticato.
    Chiamato automaticamente dal frontend all'apertura dell'app se il token
    è ancora valido, così la sessione non scade mai durante l'uso attivo.
    """
    settings = get_settings()

    result = await session.execute(select(User).where(User.username == username))
    user = result.scalars().first()
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Utente non trovato.")

    user.last_login_at = dt.datetime.now(dt.timezone.utc)
    session.add(user)
    await session.commit()

    token = create_access_token(subject=username)
    logger.info("Token rinnovato per '%s'", username)

    return TokenResponse(
        access_token=token,
        token_type="bearer",
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )
