"""Notifiche push (Blocco 11.3): sottoscrizione dei dispositivi, chiave pubblica, prova."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.database import async_session_factory, get_session
from app.models.database_models import PushSubscription
from app.services import notifier, push as push_svc

router = APIRouter(prefix="/push", tags=["push"])

MAX_DEVICES = 10


class SubscribeBody(BaseModel):
    endpoint: str = Field(min_length=10, max_length=2000)
    p256dh: str = Field(min_length=10, max_length=255)
    auth: str = Field(min_length=4, max_length=255)
    label: str = Field(default="", max_length=120)


class UnsubscribeBody(BaseModel):
    endpoint: str = Field(min_length=10, max_length=2000)


def _guard() -> None:
    if not get_settings().PUSH_ENABLED:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Le notifiche sono disattivate (PUSH_ENABLED=false).")


@router.get("/public-key", summary="Chiave pubblica VAPID per sottoscrivere le notifiche")
async def get_public_key(username: str = Depends(require_auth)) -> dict[str, Any]:
    _guard()
    return {"public_key": push_svc.public_key(get_settings())}


@router.get("/status", summary="Dispositivi con le notifiche attive")
async def get_status(username: str = Depends(require_auth), session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    settings = get_settings()
    rows = (await session.execute(select(PushSubscription).where(PushSubscription.username == username))).scalars().all()
    return {
        "enabled": settings.PUSH_ENABLED,
        "background": settings.AGENT_BACKGROUND_ENABLED,
        "devices": [{"endpoint": r.endpoint, "label": r.label, "created_at": r.created_at.isoformat(), "last_ok_at": r.last_ok_at.isoformat() if r.last_ok_at else None} for r in rows],
    }


@router.post("/subscribe", summary="Registra questo dispositivo")
async def subscribe(body: SubscribeBody, username: str = Depends(require_auth), session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    _guard()
    existing = (await session.execute(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))).scalar_one_or_none()
    if existing is not None:
        existing.username, existing.p256dh, existing.auth = username, body.p256dh, body.auth
        existing.label = body.label or existing.label
    else:
        count = (await session.execute(select(func.count()).select_from(PushSubscription).where(PushSubscription.username == username))).scalar_one()
        if count >= MAX_DEVICES:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Troppi dispositivi registrati (massimo {MAX_DEVICES}): disattiva quelli che non usi.")
        session.add(PushSubscription(username=username, endpoint=body.endpoint, p256dh=body.p256dh, auth=body.auth, label=body.label))
    await session.commit()
    return {"subscribed": True}


@router.post("/unsubscribe", summary="Disattiva le notifiche su questo dispositivo")
async def unsubscribe(body: UnsubscribeBody, username: str = Depends(require_auth), session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    result = await session.execute(delete(PushSubscription).where(PushSubscription.endpoint == body.endpoint, PushSubscription.username == username))
    await session.commit()
    return {"removed": result.rowcount or 0}


@router.post("/test", summary="Invia una notifica di prova a tutti i tuoi dispositivi")
async def send_test(username: str = Depends(require_auth)) -> dict[str, Any]:
    _guard()
    note = notifier.Notification(username, "test", "JARVIS", "Le notifiche funzionano.", None, tag="test")
    delivered = await push_svc.deliver(get_settings(), async_session_factory, note)
    out: dict[str, Any] = {"delivered": delivered}
    if not delivered and (hint := push_svc.subject_problem(get_settings())):
        out["hint"] = hint
    return out
