"""
Vettori del grafo in Qdrant (Fase 7.3): embedding di entità e relazioni per la ricerca semantica.

Una collection DEDICATA (`<QDRANT_COLLECTION>_kg__<modello>`, solo vettore denso coseno), separata dai chunk dei
documenti: cancellarla non tocca i documenti e viceversa. Ogni punto ha come id un UUID derivato da
(owner, tipo, riferimento STABILE: chiave normalizzata dell'entità, o le due chiavi degli estremi della relazione —
non l'id di riga, che cambia quando una fonte viene reindicizzata) e come payload `owner`, `kind` («entity» | «relation»), `ref`, `h` (hash del
testo embeddato), `label`.

Il grafo SQLite è la FONTE DI VERITÀ; Qdrant è un indice derivato. `sync_owner` lo riallinea in modo incrementale e
autoriparante: legge gli id+hash già presenti, ricalcola l'embedding SOLO delle voci nuove o cambiate (testo diverso)
e toglie i punti rimasti senza riga nel grafo. L'embedding è locale (nessun costo, nessun invio al cloud). Non serve
nessuna colonna in più nel database: una sincronizzazione completa dopo un'indicizzazione, una cancellazione o un
riavvio converge sempre allo stesso stato.

Tutto è per `owner`: ogni ricerca e ogni cancellazione filtra per utente.
"""
from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging_config import get_logger
from app.models.knowledge_models import KgEntity, KgEntityMention, KgRelation, KgRelationMention
from app.services.qdrant_store import DENSE_VECTOR_NAME, EmbeddingDimensionMismatch, QdrantStoreError

logger = get_logger("kg_vectors")

KIND_ENTITY = "entity"
KIND_RELATION = "relation"

_NAMESPACE = uuid.UUID("0b6d8f0e-3c0a-4c63-9f47-5a6c2d1e7b42")
_UPSERT_BATCH = 64
_SCROLL_PAGE = 512
_DESCRIPTION_CHARS = 600  # parte della descrizione che entra nel testo embeddato (oltre, il modello non la legge)
_KEYWORD_CHARS = 200
_IN_CHUNK = 400


REL_SEP = "\u241f"  # separa le chiavi dei due estremi nel riferimento di una relazione


def relation_ref(key_a: str, key_b: str) -> str:
    low, high = sorted((key_a, key_b))
    return f"{low}{REL_SEP}{high}"


def point_id(owner: str, kind: str, ref: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"{owner}:{kind}:{ref}"))


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True)
class Desired:
    """Una voce che DEVE avere un vettore: testo da embeddare + riferimento alla riga del grafo."""

    kind: str
    ref: str
    text: str
    label: str


@dataclass
class SyncReport:
    embedded: int = 0
    deleted: int = 0
    unchanged: int = 0
    entities: int = 0
    relations: int = 0

    def to_dict(self) -> dict[str, int]:
        return {k: getattr(self, k) for k in ("embedded", "deleted", "unchanged", "entities", "relations")}


@dataclass(frozen=True)
class Hit:
    kind: str
    ref: str
    score: float
    label: str


# ------------------------------------------------------------------------------------- Qdrant

class KgVectorStore:
    """Collection Qdrant dei vettori del grafo. Creazione pigra e idempotente, controllo della dimensione."""

    def __init__(self, client: AsyncQdrantClient, collection: str, dim: int) -> None:
        self.client = client
        self.collection = collection
        self.dim = dim
        self._ready = False
        self._lock = asyncio.Lock()

    async def ensure_ready(self) -> None:
        if self._ready:
            return
        async with self._lock:
            if self._ready:
                return
            if not await self.client.collection_exists(self.collection):
                try:
                    await self.client.create_collection(
                        collection_name=self.collection,
                        vectors_config={DENSE_VECTOR_NAME: models.VectorParams(size=self.dim, distance=models.Distance.COSINE)},
                    )
                except Exception:  # noqa: BLE001 - race con un altro worker: si verifica sotto
                    if not await self.client.collection_exists(self.collection):
                        raise
            info = await self.client.get_collection(self.collection)
            vectors = info.config.params.vectors
            params = vectors.get(DENSE_VECTOR_NAME) if isinstance(vectors, dict) else None
            if params is None:
                raise QdrantStoreError(f"La collection '{self.collection}' non ha il vettore '{DENSE_VECTOR_NAME}'.")
            if params.size != self.dim:
                raise EmbeddingDimensionMismatch(
                    f"La collection '{self.collection}' ha dimensione {params.size}, il modello attivo {self.dim}."
                )
            for field_name in ("owner", "kind"):
                try:
                    await self.client.create_payload_index(
                        self.collection, field_name, models.PayloadSchemaType.KEYWORD
                    )
                except Exception as exc:  # noqa: BLE001 - già presente / modalità locale: non è un errore
                    logger.debug("Indice di payload '%s' non creato: %s", field_name, exc)
            self._ready = True

    @staticmethod
    def _owner_filter(owner: str, kind: str | None = None) -> models.Filter:
        must = [models.FieldCondition(key="owner", match=models.MatchValue(value=owner))]
        if kind is not None:
            must.append(models.FieldCondition(key="kind", match=models.MatchValue(value=kind)))
        return models.Filter(must=must)

    async def existing(self, owner: str) -> dict[str, str]:
        """id punto → hash del testo, per tutti i punti dell'utente."""
        await self.ensure_ready()
        found: dict[str, str] = {}
        offset = None
        while True:
            points, offset = await self.client.scroll(
                collection_name=self.collection, scroll_filter=self._owner_filter(owner), limit=_SCROLL_PAGE,
                offset=offset, with_payload=["h"], with_vectors=False,
            )
            for point in points:
                found[str(point.id)] = str((point.payload or {}).get("h", ""))
            if offset is None:
                return found

    async def upsert(self, owner: str, items: Sequence[tuple[Desired, str, list[float]]]) -> None:
        """items = (voce, hash del testo, vettore)."""
        await self.ensure_ready()
        for start in range(0, len(items), _UPSERT_BATCH):
            batch = items[start:start + _UPSERT_BATCH]
            await self.client.upsert(
                collection_name=self.collection,
                points=[
                    models.PointStruct(
                        id=point_id(owner, d.kind, d.ref), vector={DENSE_VECTOR_NAME: vector},
                        payload={"owner": owner, "kind": d.kind, "ref": d.ref, "h": h, "label": d.label[:200]},
                    )
                    for d, h, vector in batch
                ],
                wait=True,
            )

    async def delete_ids(self, owner: str, ids: Sequence[str]) -> None:
        """Toglie i punti indicati, ma solo se appartengono all'utente (difesa in profondità)."""
        if not ids:
            return
        await self.ensure_ready()
        for start in range(0, len(ids), _IN_CHUNK):
            part = list(ids[start:start + _IN_CHUNK])
            flt = self._owner_filter(owner)
            flt.must.append(models.HasIdCondition(has_id=part))
            await self.client.delete(collection_name=self.collection, points_selector=models.FilterSelector(filter=flt), wait=True)

    async def delete_owner(self, owner: str) -> None:
        if not await self.client.collection_exists(self.collection):
            return
        await self.client.delete(
            collection_name=self.collection, points_selector=models.FilterSelector(filter=self._owner_filter(owner)), wait=True,
        )

    async def count(self, owner: str) -> dict[str, int]:
        await self.ensure_ready()
        out = {}
        for kind in (KIND_ENTITY, KIND_RELATION):
            result = await self.client.count(self.collection, count_filter=self._owner_filter(owner, kind), exact=True)
            out[kind] = int(result.count)
        return out

    async def search(self, owner: str, kind: str, vector: list[float], limit: int, min_score: float = 0.0) -> list[Hit]:
        await self.ensure_ready()
        response = await self.client.query_points(
            collection_name=self.collection, query=vector, using=DENSE_VECTOR_NAME,
            query_filter=self._owner_filter(owner, kind), limit=limit, with_payload=True,
            score_threshold=min_score if min_score > 0 else None,
        )
        return [
            Hit(kind=str(p.payload.get("kind", kind)), ref=str(p.payload.get("ref", "")), score=float(p.score), label=str(p.payload.get("label", "")))
            for p in response.points if p.payload and p.payload.get("ref")
        ]

    async def close(self) -> None:
        await self.client.close()


# ------------------------------------------------------------------------------- voci desiderate

def entity_text(name: str, type_: str, description: str) -> str:
    desc = (description or "").strip()[:_DESCRIPTION_CHARS]
    return f"{name} [{type_}]: {desc}" if desc else f"{name} [{type_}]"


def relation_text(a: str, b: str, keywords: str, description: str) -> str:
    head = f"{a} — {b}"
    parts = [p for p in ((keywords or "").strip()[:_KEYWORD_CHARS], (description or "").strip()[:_DESCRIPTION_CHARS]) if p]
    return f"{head}: {'. '.join(parts)}" if parts else head


async def desired_items(db: AsyncSession, owner: str) -> list[Desired]:
    """Tutte le voci del grafo dell'utente che devono avere un vettore (dal database, mai dalla cache)."""
    entities = list((await db.execute(select(KgEntity).where(KgEntity.owner == owner))).scalars())
    names = {e.id: e.name for e in entities}
    best_desc: dict[str, str] = {}
    ids = list(names)
    for start in range(0, len(ids), _IN_CHUNK):
        rows = await db.execute(
            select(KgEntityMention.entity_id, KgEntityMention.description).where(KgEntityMention.entity_id.in_(ids[start:start + _IN_CHUNK]))
        )
        for entity_id, description in rows.all():
            if len(description or "") > len(best_desc.get(entity_id, "")):
                best_desc[entity_id] = description
    keys = {e.id: e.name_key for e in entities}
    items = [
        Desired(KIND_ENTITY, e.name_key, entity_text(e.name, e.type, best_desc.get(e.id, "")), e.name) for e in entities
    ]

    relations = list((await db.execute(select(KgRelation).where(KgRelation.owner == owner))).scalars())
    rel_ids = [r.id for r in relations]
    keywords: dict[str, list[str]] = {}
    rel_desc: dict[str, str] = {}
    for start in range(0, len(rel_ids), _IN_CHUNK):
        rows = await db.execute(
            select(KgRelationMention.relation_id, KgRelationMention.keywords, KgRelationMention.description)
            .where(KgRelationMention.relation_id.in_(rel_ids[start:start + _IN_CHUNK]))
        )
        for relation_id, kw, description in rows.all():
            for word in (w.strip() for w in (kw or "").split(",")):
                if word and word not in keywords.setdefault(relation_id, []):
                    keywords[relation_id].append(word)
            if len(description or "") > len(rel_desc.get(relation_id, "")):
                rel_desc[relation_id] = description
    for r in relations:
        a, b = names.get(r.a_id), names.get(r.b_id)
        if a is None or b is None:
            continue  # relazione con un estremo mancante: non si indicizza (la pulizia del grafo la toglie)
        if keys[r.a_id] > keys[r.b_id]:
            a, b = b, a  # ordine per chiave (non per id casuale): il testo, e quindi l'hash, restano stabili
        items.append(Desired(KIND_RELATION, relation_ref(keys[r.a_id], keys[r.b_id]), relation_text(a, b, ", ".join(keywords.get(r.id, [])), rel_desc.get(r.id, "")), f"{a} — {b}"))
    return items


# -------------------------------------------------------------------------------- sincronizzazione

@dataclass
class KnowledgeVectors:
    """Qdrant + embedder: le due dipendenze esterne della ricerca. Sostituibile nei test."""

    store: KgVectorStore
    embedder: Any


@lru_cache
def get_knowledge_vectors() -> KnowledgeVectors:
    from app.core.config import get_settings
    from app.services.embeddings import get_embedder

    settings = get_settings()
    client = AsyncQdrantClient(
        host=settings.QDRANT_HOST, port=settings.QDRANT_HTTP_PORT, grpc_port=settings.QDRANT_GRPC_PORT,
        prefer_grpc=False, timeout=int(settings.QDRANT_TIMEOUT_SECONDS),
    )
    return KnowledgeVectors(KgVectorStore(client, settings.kg_vector_collection_name, settings.embedding_dim), get_embedder())


async def shutdown_knowledge_vectors() -> None:
    tasks = [st.task for st in STATE.values() if st.task is not None and not st.task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    STATE.clear()
    if get_knowledge_vectors.cache_info().currsize == 0:
        return
    vectors = get_knowledge_vectors()
    get_knowledge_vectors.cache_clear()
    try:
        await vectors.store.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Chiusura del client Qdrant del grafo non riuscita: %s", exc)


_LOCKS: dict[str, asyncio.Lock] = {}


def _owner_lock(owner: str) -> asyncio.Lock:
    return _LOCKS.setdefault(owner, asyncio.Lock())


async def sync_owner(
    owner: str, *, factory: async_sessionmaker[AsyncSession], vectors: KnowledgeVectors, batch_size: int = 32,
) -> SyncReport:
    """Riallinea Qdrant al grafo dell'utente: embedding solo del nuovo/cambiato, cancellazione dell'orfano.
    Solleva in caso di errore (Qdrant/embedder): i chiamanti automatici usano `sync_best_effort`."""
    async with _owner_lock(owner):
        async with factory() as db:
            desired = await desired_items(db, owner)
        want = {point_id(owner, d.kind, d.ref): (d, text_hash(d.text)) for d in desired}
        have = await vectors.store.existing(owner)
        todo = [(pid, d, h) for pid, (d, h) in want.items() if have.get(pid) != h]
        stale = [pid for pid in have if pid not in want]
        report = SyncReport(
            unchanged=len(want) - len(todo), deleted=len(stale),
            entities=sum(1 for d in desired if d.kind == KIND_ENTITY), relations=sum(1 for d in desired if d.kind == KIND_RELATION),
        )
        for start in range(0, len(todo), batch_size):
            part = todo[start:start + batch_size]
            embedded = await vectors.embedder.embed_texts([d.text for _pid, d, _h in part])
            if len(embedded) != len(part):
                raise QdrantStoreError("L'embedder ha restituito un numero di vettori diverso dai testi.")
            await vectors.store.upsert(owner, [(d, h, vec) for (_pid, d, h), vec in zip(part, embedded)])
            report.embedded += len(part)
        await vectors.store.delete_ids(owner, stale)
        return report


async def sync_best_effort(owner: str, settings, factory: async_sessionmaker[AsyncSession]) -> SyncReport | None:
    """Chiamata automatica a fine indicizzazione/cancellazione: non solleva MAI (il grafo SQLite è già a posto) e non
    fa nulla se i vettori sono disattivati. Un fallimento si ripara con `POST /knowledge/vectors/sync`."""
    if not getattr(settings, "KG_VECTORS_ENABLED", False):
        return None
    try:
        return await sync_owner(owner, factory=factory, vectors=get_knowledge_vectors())
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("Vettori del grafo non aggiornati per «%s»: %s: %s", owner, type(exc).__name__, exc)
        return None


@dataclass
class SyncState:
    """Stato in memoria dell'ultima sincronizzazione manuale (per GET /knowledge/vectors)."""

    running: bool = False
    last_report: dict[str, int] | None = None
    last_error: str | None = None
    task: asyncio.Task | None = field(default=None, repr=False)


STATE: dict[str, SyncState] = {}
