"""Test dei metodi di scrittura di QdrantStore (ensure_ready, upsert, delete)."""
import pytest
from qdrant_client import models

from app.services import sparse
from app.services.qdrant_store import IndexedChunk, point_id
from tests.phase2_support import TEST_DIM, qdrant_store  # noqa: F401

pytestmark = pytest.mark.asyncio


def make_chunks(doc_id: str, n: int, *, pagina: int = 1) -> list[IndexedChunk]:
    chunks = []
    for i in range(n):
        text = f"testo del chunk {i} su pitagora" if i == 0 else f"testo del chunk {i}"
        chunks.append(
            IndexedChunk(
                doc_id=doc_id,
                chunk_index=i,
                pagina=pagina,
                text=text,
                dense=[float(i + 1)] + [0.5] * (TEST_DIM - 1),
                sparse=sparse.encode_document(text),  # stesso testo del payload
                metadata={"filename": "a.pdf", "corso": "Analisi", "doc_type": "altro"},
            )
        )
    return chunks


async def test_point_id_is_deterministic_and_unique_per_chunk():
    assert point_id("doc-1", 0) == point_id("doc-1", 0)
    assert point_id("doc-1", 0) != point_id("doc-1", 1)
    assert point_id("doc-1", 0) != point_id("doc-2", 0)


async def test_ensure_ready_creates_collection_lazily_and_only_once(qdrant_store, monkeypatch):
    assert not await qdrant_store.client.collection_exists(qdrant_store.collection)
    calls = {"n": 0}
    original = qdrant_store.ensure_collection

    async def counting():
        calls["n"] += 1
        return await original()

    monkeypatch.setattr(qdrant_store, "ensure_collection", counting)
    await qdrant_store.ensure_ready()
    await qdrant_store.ensure_ready()
    await qdrant_store.ensure_ready()
    assert await qdrant_store.client.collection_exists(qdrant_store.collection)
    assert calls["n"] == 1


async def test_upsert_chunks_stores_payload_for_citations(qdrant_store):
    await qdrant_store.upsert_chunks(make_chunks("d1", 3, pagina=7))
    assert await qdrant_store.count_document_chunks("d1") == 3
    points, _ = await qdrant_store.client.scroll(qdrant_store.collection, with_payload=True, limit=10)
    payload = next(p.payload for p in points if p.payload["chunk_index"] == 0)
    assert payload["doc_id"] == "d1"
    assert payload["pagina"] == 7
    assert payload["corso"] == "Analisi"
    assert payload["filename"] == "a.pdf"
    assert "pitagora" in payload["text"]


async def test_upsert_is_idempotent_for_same_document(qdrant_store):
    await qdrant_store.upsert_chunks(make_chunks("d1", 4))
    await qdrant_store.upsert_chunks(make_chunks("d1", 4))
    assert await qdrant_store.count_points() == 4


async def test_upsert_handles_more_than_one_batch(qdrant_store):
    await qdrant_store.upsert_chunks(make_chunks("d1", 150))
    assert await qdrant_store.count_document_chunks("d1") == 150


async def test_upsert_empty_list_is_noop(qdrant_store):
    await qdrant_store.upsert_chunks([])
    assert await qdrant_store.count_points() == 0


async def test_delete_document_removes_only_that_document(qdrant_store):
    await qdrant_store.upsert_chunks(make_chunks("d1", 3) + make_chunks("d2", 2))
    await qdrant_store.delete_document("d1")
    assert await qdrant_store.count_document_chunks("d1") == 0
    assert await qdrant_store.count_document_chunks("d2") == 2


async def test_delete_document_without_collection_is_noop(qdrant_store):
    await qdrant_store.delete_document("qualsiasi")  # non solleva
    assert not await qdrant_store.client.collection_exists(qdrant_store.collection)


async def test_sparse_leg_finds_exact_term_in_upserted_chunks(qdrant_store):
    await qdrant_store.upsert_chunks(make_chunks("d1", 5))
    result = await qdrant_store.client.query_points(
        qdrant_store.collection,
        query=sparse.encode_query("pitagora"),
        using="sparse",
        limit=3,
        with_payload=True,
    )
    assert result.points[0].payload["chunk_index"] == 0
