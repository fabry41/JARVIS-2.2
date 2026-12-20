"""Supporto ai test dei vettori del grafo (Fase 7.3): Qdrant in memoria + embedder finto + grafo di esempio."""
from __future__ import annotations

import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient

from app.services import kg_store, kg_vectors
from app.services.kg_extract import Extraction, ExtractedEntity as E, ExtractedRelation as R, Segment
from tests.phase2_support import TEST_DIM, FakeEmbedder

OWNER = "tester"

PITAGORA = Extraction(
    [E("Teorema di Pitagora", "formula", "Lega i lati."), E("Triangolo rettangolo", "concetto", "Ha un angolo retto.")],
    [R("Teorema di Pitagora", "Triangolo rettangolo", "vale in", "Si applica ai triangoli rettangoli.")],
)
CATENA = Extraction(
    [E("Triangolo rettangolo", "concetto", "Ha un angolo retto."), E("Ipotenusa", "concetto", "Lato opposto all'angolo retto."),
     E("Euclide", "persona", "Matematico greco.")],
    [R("Ipotenusa", "Triangolo rettangolo", "parte di", "L'ipotenusa appartiene al triangolo rettangolo."),
     R("Euclide", "Ipotenusa", "studiò", "Euclide studiò l'ipotenusa.")],
)


@pytest_asyncio.fixture
async def kg_vec():
    client = AsyncQdrantClient(":memory:")
    vectors = kg_vectors.KnowledgeVectors(kg_vectors.KgVectorStore(client, "test_kg", TEST_DIM), FakeEmbedder())
    yield vectors
    await client.close()


async def add_source(factory, extraction, *, ref="d1", title="manuale.pdf", kind="document", owner=OWNER, label="pagina 1", text="testo", idx=0, extra=None):
    async with factory() as db:
        source = await kg_store.begin_indexing(db, owner=owner, kind=kind, ref=ref, title=title, model="m", segments_total=1, consent_max_calls=5)
        segments = [Segment(idx, label, text)]
        await kg_store.replace_graph(db, source_id=source.id, owner=owner, segments=segments, extractions={idx: extraction}, content_hash="h")
    return source
