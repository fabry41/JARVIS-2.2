"""
Web Push (Blocco 11.3): canale di consegna del notificatore (services/notifier.py).

- Chiave VAPID: si crea al primo uso in `VAPID_KEY_FILE` (permessi 600) e non cambia più; la parte pubblica va al browser.
- Il messaggio è cifrato end-to-end con le chiavi del dispositivo: Apple/Google vedono solo dati cifrati.
- Fail-open: un errore di consegna non ferma nulla. 404/410 = sottoscrizione morta → si cancella.
- Contenuto: solo titolo, testo breve e id chat (mai output di comandi, percorsi o segreti).
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging_config import get_logger
from app.models.database_models import PushSubscription
from app.services.notifier import Notification

logger = get_logger("push")


def _vapid(settings: Settings):
    from py_vapid import Vapid

    path = Path(settings.VAPID_KEY_FILE)
    if path.exists():
        return Vapid.from_file(str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    vapid = Vapid()
    vapid.generate_keys()
    vapid.save_key(str(path))
    try:
        os.chmod(path, 0o600)
    except OSError:  # Windows/volume montato: non fatale
        pass
    logger.info("Creata la chiave VAPID per le notifiche push in %s", path)
    return vapid


def public_key(settings: Settings) -> str:
    """Chiave pubblica nel formato che il browser si aspetta (base64url del punto non compresso)."""
    from cryptography.hazmat.primitives import serialization

    raw = _vapid(settings).public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def subject_problem(settings: Settings) -> str | None:
    """Apple rifiuta (HTTP 403) i servizi con un contatto VAPID senza dominio vero, come mailto:x@localhost."""
    subj = (settings.VAPID_SUBJECT or "").strip()
    host = subj.rsplit("@", 1)[-1] if subj.startswith("mailto:") else subj.split("://", 1)[-1].split("/")[0]
    if "." not in host or host.endswith(".local") or host.endswith(".localhost"):
        return "Imposta VAPID_SUBJECT nel .env con una tua email reale (mailto:nome@dominio.it): con «localhost» Apple rifiuta le notifiche (403)."
    return None


def _send_blocking(settings: Settings, sub: dict[str, Any], payload: str) -> int:
    """Invia una notifica. Restituisce 201/200 se ok, altrimenti lo status HTTP dell'errore (0 = errore non HTTP)."""
    from pywebpush import WebPushException, webpush

    try:
        _vapid(settings)  # la chiave deve esistere su disco: senza file pywebpush la scambierebbe per una stringa
        webpush(
            subscription_info={"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
            data=payload,
            vapid_private_key=str(Path(settings.VAPID_KEY_FILE)),
            vapid_claims={"sub": settings.VAPID_SUBJECT},
            ttl=3600,
            timeout=10,
        )
        return 201
    except WebPushException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", 0) or 0
        logger.warning("Push non consegnato (HTTP %s): %s%s", status, str(exc)[:160], f" — {subject_problem(settings)}" if status == 403 and subject_problem(settings) else "")
        return int(status)
    except Exception as exc:  # noqa: BLE001 — rete, chiave, ecc.: mai fermare l'agente
        logger.warning("Push non consegnato: %s", str(exc)[:160])
        return 0


def payload_for(note: Notification) -> str:
    return json.dumps(note.as_dict(), ensure_ascii=False)


async def deliver(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    note: Notification,
    *,
    sender=_send_blocking,
) -> int:
    """Invia `note` a tutti i dispositivi dell'utente. Restituisce quanti l'hanno ricevuta."""
    async with session_factory() as session:
        rows = (await session.execute(select(PushSubscription).where(PushSubscription.username == note.username))).scalars().all()
        subs = [{"id": r.id, "endpoint": r.endpoint, "p256dh": r.p256dh, "auth": r.auth} for r in rows]
    if not subs:
        return 0
    _vapid(settings)  # crea la chiave se manca (una volta)
    payload = payload_for(note)
    results = await asyncio.gather(*(asyncio.to_thread(sender, settings, s, payload) for s in subs))
    dead = [s["id"] for s, code in zip(subs, results) if code in (404, 410)]
    ok = [s["id"] for s, code in zip(subs, results) if code in (200, 201, 202)]
    if dead or ok:
        async with session_factory() as session:
            if dead:
                await session.execute(delete(PushSubscription).where(PushSubscription.id.in_(dead)))
            for sub_id in ok:
                row = await session.get(PushSubscription, sub_id)
                if row is not None:
                    row.last_ok_at = dt.datetime.now(dt.timezone.utc)
            await session.commit()
    return len(ok)


def make_channel(settings: Settings, session_factory: async_sessionmaker[AsyncSession]):
    async def push_channel(note: Notification) -> None:
        await deliver(settings, session_factory, note)

    return push_channel
