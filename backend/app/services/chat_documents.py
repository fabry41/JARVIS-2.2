"""
Documenti scelti per una chat (Fase 2).

Regola severa, pensata per risparmiare risorse: una chat cerca nei documenti SOLO se ha almeno un
documento scelto (o se la richiesta chiede esplicitamente `search_all`). Senza scelta non si calcola
l'embedding della domanda, non si interroga Qdrant e non si aggiungono token di contesto.

La scelta è salvata in `chat_sessions.selected_doc_ids` come JSON:
NULL = mai scelta, "[]" = scelti zero documenti, '["id", ...]' = scelti questi.
"""
from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.database_models import Document


def load_selection(raw: str | None) -> list[str] | None:
    """Lista di id scelti, o None se la chat non ha mai avuto una scelta. Tollerante ai dati rovinati."""
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    return list(dict.fromkeys(i for i in data if isinstance(i, str) and i))


def dump_selection(doc_ids: list[str]) -> str:
    return json.dumps(list(dict.fromkeys(doc_ids)), ensure_ascii=False, separators=(",", ":"))


async def owned_documents(db: AsyncSession, user_id: str, doc_ids: list[str]) -> list[Document]:
    """I documenti di `user_id` tra quelli chiesti, nell'ordine richiesto, senza duplicati."""
    if not doc_ids:
        return []
    rows = (await db.execute(
        select(Document).where(Document.user_id == user_id, Document.id.in_(doc_ids))
    )).scalars().all()
    by_id = {d.id: d for d in rows}
    return [by_id[i] for i in dict.fromkeys(doc_ids) if i in by_id]


def effective_doc_ids(
    *, request_ids: list[str] | None, chat_raw: str | None, search_all: bool
) -> list[str] | None:
    """
    Documenti da consultare in questo turno:
    - lista di id  → cerca solo lì (gli id della richiesta battono la scelta salvata);
    - None         → ricerca globale (solo con `search_all`);
    - lista vuota  → NESSUNA ricerca.
    """
    if request_ids:
        return list(dict.fromkeys(request_ids))
    if search_all:
        return None
    return load_selection(chat_raw) or []
