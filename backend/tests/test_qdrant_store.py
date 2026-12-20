"""Test di QdrantStore e bootstrap (client Qdrant in modalità locale :memory:)."""
import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient, models

from app.services import sparse
from app.services.qdrant_store import (
    DENSE_VECTOR_NAME,
    SPARSE_VECTOR_NAME,
    EmbeddingDimensionMismatch,
    QdrantStore,
    QdrantStoreError,
    bootstrap_qdrant,
)

pytestmark = pytest.mark.asyncio


DIM = 4
COLLECTION = "test_documents"


@pytest_asyncio.fixture
async def memory_client():
    client = AsyncQdrantClient(":memory:")
    yield client
    await client.close()


@pytest.fixture
def store(memory_client):
    return QdrantStore(memory_client, COLLECTION, DIM)


async def test_ensure_collection_creates_then_is_idempotent(store):
    assert await store.ensure_collection() is True
    assert await store.ensure_collection() is False
    assert await store.count_points() == 0


async def test_collection_schema_dense_cosine_and_sparse_idf(store, memory_client):
    await store.ensure_collection()
    info = await memory_client.get_collection(COLLECTION)
    dense = info.config.params.vectors[DENSE_VECTOR_NAME]
    assert dense.size == DIM
    assert dense.distance == models.Distance.COSINE
    sparse_cfg = info.config.params.sparse_vectors[SPARSE_VECTOR_NAME]
    assert sparse_cfg.modifier == models.Modifier.IDF


async def test_dimension_mismatch_raises_explicit_error(memory_client):
    await QdrantStore(memory_client, COLLECTION, DIM).ensure_collection()
    with pytest.raises(EmbeddingDimensionMismatch) as exc_info:
        await QdrantStore(memory_client, COLLECTION, DIM * 2).ensure_collection()
    message = str(exc_info.value)
    assert str(DIM) in message and str(DIM * 2) in message   # dimensione trovata e attesa
    assert "reindicizzare" in message                         # e cosa fare


async def test_missing_dense_vector_name_raises(memory_client):
    await memory_client.create_collection(
        COLLECTION,
        vectors_config=models.VectorParams(size=DIM, distance=models.Distance.COSINE),
    )
    with pytest.raises(QdrantStoreError):
        await QdrantStore(memory_client, COLLECTION, DIM).ensure_collection()


async def test_missing_sparse_vector_name_raises(memory_client):
    await memory_client.create_collection(
        COLLECTION,
        vectors_config={DENSE_VECTOR_NAME: models.VectorParams(size=DIM, distance=models.Distance.COSINE)},
    )
    with pytest.raises(QdrantStoreError):
        await QdrantStore(memory_client, COLLECTION, DIM).ensure_collection()


async def test_schema_accepts_encoder_vectors_and_hybrid_query(store, memory_client):
    """
    Verifica di compatibilità schema ↔ encoder: upsert di vettori prodotti da
    sparse.encode_document e query ibrida RRF (dense + sparse) senza errori.
    Il chunk che contiene il termine esatto della query deve vincere.
    """
    await store.ensure_collection()
    chunks = {
        1: ("la derivata misura la variazione istantanea", [1.0, 0.0, 0.0, 0.0]),
        2: ("il teorema di pitagora lega i lati del triangolo", [0.0, 1.0, 0.0, 0.0]),
    }
    await memory_client.upsert(
        COLLECTION,
        points=[
            models.PointStruct(
                id=pid,
                vector={
                    DENSE_VECTOR_NAME: dense,
                    SPARSE_VECTOR_NAME: sparse.encode_document(text),
                },
                payload={"doc_id": "d1", "pagina": pid, "text": text},
            )
            for pid, (text, dense) in chunks.items()
        ],
    )
    assert await store.count_points() == 2

    result = await memory_client.query_points(
        COLLECTION,
        prefetch=[
            models.Prefetch(query=[0.0, 0.0, 0.0, 1.0], using=DENSE_VECTOR_NAME, limit=5),
            models.Prefetch(
                query=sparse.encode_query("pitagora"), using=SPARSE_VECTOR_NAME, limit=5
            ),
        ],
        query=models.FusionQuery(fusion=models.Fusion.RRF),
        limit=5,
        with_payload=True,
    )
    assert result.points[0].id == 2
    assert result.points[0].payload["pagina"] == 2


class _FlakyStore:
    """Finto store: fallisce con errori di rete per N volte, poi ha successo."""

    collection = "fake"

    def __init__(self, failures: int, exc: Exception | None = None):
        self.calls = 0
        self._failures = failures
        self._exc = exc

    async def ensure_collection(self) -> bool:
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        if self.calls <= self._failures:
            raise ConnectionError("qdrant non ancora pronto")
        return True


async def test_bootstrap_retries_transient_errors_then_succeeds():
    fake = _FlakyStore(failures=2)
    assert await bootstrap_qdrant(fake, attempts=5, delay_seconds=0) is True
    assert fake.calls == 3


async def test_bootstrap_gives_up_after_max_attempts():
    fake = _FlakyStore(failures=99)
    assert await bootstrap_qdrant(fake, attempts=3, delay_seconds=0) is False
    assert fake.calls == 3


async def test_bootstrap_does_not_retry_permanent_schema_errors():
    fake = _FlakyStore(failures=0, exc=EmbeddingDimensionMismatch("dim errata"))
    assert await bootstrap_qdrant(fake, attempts=5, delay_seconds=0) is False
    assert fake.calls == 1
