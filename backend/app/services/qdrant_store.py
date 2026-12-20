"""
Accesso a Qdrant per la memoria documentale di JARVIS 2.2 (Fase 2).

Responsabilità di questo modulo (Blocco 2.1):
- costruzione del client async (singleton lazy);
- creazione idempotente della collection `jarvis_documents` con vettori
  dense ("dense", coseno) + sparse ("sparse", BM25 con modificatore IDF);
- creazione degli indici di payload usati per filtrare (doc_id, corso, ...);
- guardia sulla dimensione dei vettori dense: se la collection esiste già con
  una dimensione diversa da quella del modello si solleva un errore esplicito invece
  di far fallire in modo oscuro ogni upsert successivo;
- bootstrap non bloccante all'avvio, con retry (Qdrant può partire dopo il backend).

Upsert dei chunk e ricerca ibrida arrivano nei blocchi 2.2 e 2.3.
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from functools import lru_cache

from qdrant_client import AsyncQdrantClient, models

from app.core.config import get_settings
from app.core.logging_config import get_logger

logger = get_logger("qdrant_store")

DENSE_VECTOR_NAME = "dense"
SPARSE_VECTOR_NAME = "sparse"

# Campi di payload su cui si filtra (Blocchi 2.2/2.3): indicizzati per ricerche rapide.
_KEYWORD_PAYLOAD_FIELDS = ("doc_id", "user_id", "corso", "professore", "anno", "argomento", "doc_type")
_INTEGER_PAYLOAD_FIELDS = ("pagina",)


# Namespace fisso per derivare ID punto deterministici (uuid5) da (doc_id, chunk_index):
# ri-indicizzare lo stesso documento sovrascrive i punti invece di duplicarli.
_POINT_ID_NAMESPACE = uuid.UUID("6f1c2a52-7d0e-4b7e-9a57-1f3c0d6a9b11")

_UPSERT_BATCH_SIZE = 64


@dataclass(frozen=True)
class IndexedChunk:
    """Un chunk pronto per l'indicizzazione: testo, vettori e metadati di payload."""

    doc_id: str
    chunk_index: int
    pagina: int
    text: str
    dense: list[float]
    sparse: models.SparseVector
    metadata: dict  # corso, professore, anno, argomento, doc_type, filename


def point_id(doc_id: str, chunk_index: int) -> str:
    """ID punto deterministico (UUID) per un chunk di un documento."""
    return str(uuid.uuid5(_POINT_ID_NAMESPACE, f"{doc_id}:{chunk_index}"))


class QdrantStoreError(RuntimeError):
    """Errore permanente di configurazione/schema: ritentare non serve."""


class EmbeddingDimensionMismatch(QdrantStoreError):
    """La collection esistente ha una dimensione dense diversa da quella del modello attivo."""


class QdrantStore:
    """Wrapper sottile attorno a AsyncQdrantClient, legato a una collection."""

    def __init__(self, client: AsyncQdrantClient, collection: str, dense_dim: int) -> None:
        self.client = client
        self.collection = collection
        self.dense_dim = dense_dim
        self._ready = False
        self._ready_lock = asyncio.Lock()

    async def ensure_collection(self) -> bool:
        """
        Garantisce che la collection esista con lo schema atteso (idempotente).

        Restituisce True se la collection è stata creata ora, False se esisteva già.
        Solleva EmbeddingDimensionMismatch / QdrantStoreError se lo schema esistente
        è incompatibile. Gli errori di rete vengono propagati così come sono.
        """
        created = False
        if not await self.client.collection_exists(self.collection):
            try:
                await self.client.create_collection(
                    collection_name=self.collection,
                    vectors_config={
                        DENSE_VECTOR_NAME: models.VectorParams(
                            size=self.dense_dim,
                            distance=models.Distance.COSINE,
                        )
                    },
                    sparse_vectors_config={
                        SPARSE_VECTOR_NAME: models.SparseVectorParams(
                            modifier=models.Modifier.IDF,
                        )
                    },
                )
                created = True
                logger.info(
                    "Collection Qdrant '%s' creata (dense dim=%d, sparse IDF).",
                    self.collection,
                    self.dense_dim,
                )
            except Exception as exc:  # noqa: BLE001
                # Race con un altro worker che l'ha creata nel frattempo: si verifica sotto.
                if not await self.client.collection_exists(self.collection):
                    raise
                logger.info("Collection '%s' creata concorrentemente: %s", self.collection, exc)

        await self._verify_schema()
        await self._ensure_payload_indexes()
        self._ready = True
        return created

    async def ensure_ready(self) -> None:
        """
        Garantisce la collection prima di un uso reale (upload/ricerca), senza dipendere
        dal bootstrap all'avvio che può essersi arreso se Qdrant era in ritardo.
        Dopo il primo successo non fa più alcuna chiamata di rete.
        """
        if self._ready:
            return
        async with self._ready_lock:
            if not self._ready:
                await self.ensure_collection()

    async def _verify_schema(self) -> None:
        info = await self.client.get_collection(self.collection)
        params = info.config.params

        vectors = params.vectors
        if not isinstance(vectors, dict) or DENSE_VECTOR_NAME not in vectors:
            raise QdrantStoreError(
                f"La collection '{self.collection}' non ha il vettore dense nominato "
                f"'{DENSE_VECTOR_NAME}'. Eliminala e riavvia."
            )
        actual_dim = vectors[DENSE_VECTOR_NAME].size
        if actual_dim != self.dense_dim:
            raise EmbeddingDimensionMismatch(
                f"La collection '{self.collection}' usa vettori dense da {actual_dim} "
                f"dimensioni, ma il modello attivo ne produce {self.dense_dim}. Elimina la collection "
                "per ricrearla (dovrai reindicizzare i documenti)."
            )

        sparse = params.sparse_vectors
        if not sparse or SPARSE_VECTOR_NAME not in sparse:
            raise QdrantStoreError(
                f"La collection '{self.collection}' non ha il vettore sparse nominato "
                f"'{SPARSE_VECTOR_NAME}'. Eliminala e riavvia."
            )

    async def _ensure_payload_indexes(self) -> None:
        """Crea gli indici di payload (idempotente: ricrearli non ha effetti collaterali)."""
        for field in _KEYWORD_PAYLOAD_FIELDS:
            await self.client.create_payload_index(
                collection_name=self.collection,
                field_name=field,
                field_schema=models.PayloadSchemaType.KEYWORD,
            )
        for field in _INTEGER_PAYLOAD_FIELDS:
            await self.client.create_payload_index(
                collection_name=self.collection,
                field_name=field,
                field_schema=models.PayloadSchemaType.INTEGER,
            )

    async def upsert_chunks(self, chunks: list[IndexedChunk]) -> None:
        """Inserisce/aggiorna i chunk (a lotti). Idempotente grazie agli ID deterministici."""
        await self.ensure_ready()
        for start in range(0, len(chunks), _UPSERT_BATCH_SIZE):
            batch = chunks[start : start + _UPSERT_BATCH_SIZE]
            points = [
                models.PointStruct(
                    id=point_id(c.doc_id, c.chunk_index),
                    vector={DENSE_VECTOR_NAME: c.dense, SPARSE_VECTOR_NAME: c.sparse},
                    payload={
                        **c.metadata,
                        "doc_id": c.doc_id,
                        "chunk_index": c.chunk_index,
                        "pagina": c.pagina,
                        "text": c.text,
                    },
                )
                for c in batch
            ]
            await self.client.upsert(
                collection_name=self.collection, points=points, wait=True
            )

    async def delete_document(self, doc_id: str) -> None:
        """Elimina tutti i chunk di un documento. Se la collection non esiste non fa nulla."""
        if not await self.client.collection_exists(self.collection):
            return
        await self.client.delete(
            collection_name=self.collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="doc_id", match=models.MatchValue(value=doc_id)
                        )
                    ]
                )
            ),
            wait=True,
        )

    async def search_leg(
        self,
        *,
        using: str,
        query,
        query_filter: models.Filter | None,
        limit: int,
    ) -> list[models.ScoredPoint]:
        """
        Una gamba della ricerca ibrida ('dense' o 'sparse'). Restituisce payload e il vettore
        denso di ogni punto, così la similarità coseno si calcola esatta anche per i risultati
        trovati solo dalla gamba BM25.
        """
        await self.ensure_ready()
        response = await self.client.query_points(
            collection_name=self.collection,
            query=query,
            using=using,
            query_filter=query_filter,
            limit=limit,
            with_payload=True,
            with_vectors=[DENSE_VECTOR_NAME],
        )
        return list(response.points)

    async def count_document_chunks(self, doc_id: str) -> int:
        """Numero di chunk indicizzati per un documento."""
        await self.ensure_ready()
        result = await self.client.count(
            collection_name=self.collection,
            count_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="doc_id", match=models.MatchValue(value=doc_id)
                    )
                ]
            ),
            exact=True,
        )
        return result.count

    async def get_chunks(self, doc_id: str, chunk_indexes: list[int]) -> list[models.Record]:
        """
        Chunk di un documento letti per POSIZIONE (id deterministico), senza ricerca né embedding.
        Gli indici che non esistono vengono semplicemente omessi. Ordinati per chunk_index.
        """
        if not chunk_indexes:
            return []
        await self.ensure_ready()
        records = await self.client.retrieve(
            collection_name=self.collection,
            ids=[point_id(doc_id, i) for i in dict.fromkeys(chunk_indexes)],
            with_payload=True,
            with_vectors=False,
        )
        return sorted(records, key=lambda r: int((r.payload or {}).get("chunk_index", 0)))

    async def scan_document_chunks(self, doc_id: str, max_chunks: int = 600) -> list[models.Record]:
        """
        Tutti i chunk di un documento (testo e payload, senza vettori), ordinati per posizione.
        Serve alle ricerche ESATTE (una data nel testo) che la somiglianza non sa fare. Tetto di sicurezza:
        un file con più di `max_chunks` chunk viene letto solo fino al tetto.
        """
        await self.ensure_ready()
        flt = models.Filter(must=[models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc_id))])
        records: list[models.Record] = []
        offset = None
        while len(records) < max_chunks:
            batch, offset = await self.client.scroll(
                collection_name=self.collection, scroll_filter=flt, limit=128,
                offset=offset, with_payload=True, with_vectors=False,
            )
            records.extend(batch)
            if offset is None:
                break
        records = records[:max_chunks]
        return sorted(records, key=lambda r: int((r.payload or {}).get("chunk_index", 0)))

    async def count_points(self) -> int:
        """Numero di chunk indicizzati nella collection."""
        result = await self.client.count(collection_name=self.collection, exact=True)
        return result.count

    async def close(self) -> None:
        await self.client.close()


@lru_cache
def get_qdrant_store() -> QdrantStore:
    """Singleton lazy dello store, configurato da Settings. Usabile come dependency FastAPI."""
    settings = get_settings()
    client = AsyncQdrantClient(
        host=settings.QDRANT_HOST,
        port=settings.QDRANT_HTTP_PORT,
        grpc_port=settings.QDRANT_GRPC_PORT,
        prefer_grpc=False,
        timeout=int(settings.QDRANT_TIMEOUT_SECONDS),
    )
    return QdrantStore(
        client=client,
        collection=settings.qdrant_collection_name,  # una collection per modello di embedding
        dense_dim=settings.embedding_dim,
    )


async def shutdown_qdrant_store() -> None:
    """Chiude il client se è stato creato e azzera la cache (chiamata allo shutdown)."""
    if get_qdrant_store.cache_info().currsize == 0:
        return
    store = get_qdrant_store()
    get_qdrant_store.cache_clear()
    try:
        await store.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Chiusura client Qdrant fallita: %s", exc)


async def bootstrap_qdrant(
    store: QdrantStore,
    attempts: int = 10,
    delay_seconds: float = 3.0,
) -> bool:
    """
    Crea/verifica la collection riprovando se Qdrant non è ancora raggiungibile.

    Pensata per girare come task in background all'avvio: non blocca mai il backend.
    Restituisce True se la collection è pronta, False altrimenti. Gli errori di
    schema (QdrantStoreError) sono permanenti e non vengono ritentati.
    """
    for attempt in range(1, attempts + 1):
        try:
            created = await store.ensure_collection()
            logger.info(
                "Qdrant pronto: collection '%s' %s.",
                store.collection,
                "creata" if created else "già presente e verificata",
            )
            return True
        except QdrantStoreError as exc:
            logger.error("Configurazione Qdrant non valida: %s", exc)
            return False
        except Exception as exc:  # noqa: BLE001 — rete/timeout: transitorio
            logger.warning(
                "Qdrant non pronto (tentativo %d/%d): %s", attempt, attempts, exc
            )
            if attempt < attempts:
                await asyncio.sleep(delay_seconds)

    logger.error(
        "Qdrant non raggiungibile dopo %d tentativi: la ricerca documentale resta "
        "disattivata finché il servizio non risponde.",
        attempts,
    )
    return False
