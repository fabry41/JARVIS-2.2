"""
Cache persistente degli embedding (SQLite).

Un'ingestione interrotta (riavvio, crash, RAM esaurita) non perde il lavoro già fatto: al
nuovo tentativo si calcolano solo gli embedding mancanti. Lo stesso testo che compare in più
documenti si calcola una volta sola. La chiave include l'identità del modello (nome e prefisso
documento) e la dimensione, quindi cambiare modello non riusa mai vettori incompatibili.
"""
from __future__ import annotations

import datetime as dt
import hashlib
from array import array

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.database_models import EmbeddingCacheEntry

SessionFactory = async_sessionmaker[AsyncSession]

_LOOKUP_CHUNK = 500  # limite di variabili SQL per query
_INSERT_CHUNK = 100


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

def text_key(model: str, dim: int, text: str) -> str:
    """Chiave di cache: dipende da modello, dimensione e testo esatto."""
    return hashlib.sha256(f"{model}\x00{dim}\x00{text}".encode("utf-8")).hexdigest()


def _encode(vector: list[float]) -> bytes:
    return array("f", vector).tobytes()


def _decode(blob: bytes) -> list[float]:
    values = array("f")
    values.frombytes(blob)
    return values.tolist()


async def get_cached(
    session_factory: SessionFactory, keys: list[str], *, dim: int
) -> dict[str, list[float]]:
    """Vettori già calcolati per le chiavi date. Ignora voci con dimensione diversa o corrotte."""
    found: dict[str, list[float]] = {}
    if not keys:
        return found
    async with session_factory() as session:
        for start in range(0, len(keys), _LOOKUP_CHUNK):
            part = keys[start : start + _LOOKUP_CHUNK]
            rows = await session.execute(
                select(
                    EmbeddingCacheEntry.key, EmbeddingCacheEntry.dim, EmbeddingCacheEntry.vector
                ).where(EmbeddingCacheEntry.key.in_(part))
            )
            for key, entry_dim, blob in rows:
                if entry_dim == dim and len(blob) == dim * 4:
                    found[key] = _decode(blob)
    return found


async def put_cached(
    session_factory: SessionFactory,
    entries: dict[str, list[float]],
    *,
    model: str,
    dim: int,
) -> None:
    """Salva i vettori; se una chiave esiste già non la sovrascrive (idempotente)."""
    if not entries:
        return
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    rows = [
        {"key": key, "model": model, "dim": dim, "vector": _encode(vector), "created_at": now}
        for key, vector in entries.items()
        if len(vector) == dim
    ]
    async with session_factory() as session:
        for start in range(0, len(rows), _INSERT_CHUNK):
            stmt = sqlite_insert(EmbeddingCacheEntry).values(rows[start : start + _INSERT_CHUNK])
            await session.execute(stmt.on_conflict_do_nothing(index_elements=["key"]))
        await session.commit()
