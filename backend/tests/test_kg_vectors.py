"""Vettori del grafo in Qdrant (Fase 7.3): sincronizzazione incrementale, isolamento per utente, pulizia."""
from __future__ import annotations

import pytest

from app.services import kg_store, kg_vectors
from app.services.qdrant_store import EmbeddingDimensionMismatch
from tests.kg_vec_support import CATENA, OWNER, PITAGORA, add_source, kg_vec  # noqa: F401
from tests.knowledge_support import kg_engine, kg_factory  # noqa: F401
from tests.phase2_support import fake_embedder, test_settings  # noqa: F401


async def sync(kg_factory, kg_vec, owner=OWNER):
    return await kg_vectors.sync_owner(owner, factory=kg_factory, vectors=kg_vec)


async def test_first_sync_embeds_every_entity_and_relation(kg_factory, kg_vec):
    await add_source(kg_factory, PITAGORA)
    report = await sync(kg_factory, kg_vec)
    assert (report.embedded, report.deleted, report.unchanged, report.entities, report.relations) == (3, 0, 0, 2, 1)
    assert await kg_vec.store.count(OWNER) == {"entity": 2, "relation": 1}
    texts = kg_vec.embedder.embedded_texts
    assert "Teorema di Pitagora [formula]: Lega i lati." in texts
    assert "Teorema di Pitagora — Triangolo rettangolo: vale in. Si applica ai triangoli rettangoli." in texts


async def test_second_sync_embeds_nothing(kg_factory, kg_vec):
    await add_source(kg_factory, PITAGORA)
    await sync(kg_factory, kg_vec)
    kg_vec.embedder.calls.clear()
    report = await sync(kg_factory, kg_vec)
    assert (report.embedded, report.deleted, report.unchanged) == (0, 0, 3) and kg_vec.embedder.calls == []


async def test_new_source_embeds_only_the_delta(kg_factory, kg_vec):
    await add_source(kg_factory, PITAGORA)
    await sync(kg_factory, kg_vec)
    kg_vec.embedder.calls.clear()
    await add_source(kg_factory, CATENA, ref="d2")
    report = await sync(kg_factory, kg_vec)
    # nuovi: Ipotenusa, Euclide, 2 relazioni; «Triangolo rettangolo» esiste già con la stessa descrizione
    assert (report.embedded, report.unchanged) == (4, 3)
    assert not any(t.startswith("Triangolo rettangolo [") for t in kg_vec.embedder.embedded_texts)


async def test_changed_description_re_embeds_that_entity_only(kg_factory, kg_vec):
    source = await add_source(kg_factory, PITAGORA)
    await sync(kg_factory, kg_vec)
    kg_vec.embedder.calls.clear()
    richer = PITAGORA.__class__(
        [PITAGORA.entities[0].__class__("Teorema di Pitagora", "formula", "Lega i lati: a²+b²=c²."), PITAGORA.entities[1]], PITAGORA.relations,
    )
    async with kg_factory() as db:
        from app.services.kg_extract import Segment
        await kg_store.replace_graph(db, source_id=source.id, owner=OWNER, segments=[Segment(0, "pagina 1", "t")], extractions={0: richer}, content_hash="h2")
    report = await sync(kg_factory, kg_vec)
    assert report.embedded == 1 and kg_vec.embedder.embedded_texts == ["Teorema di Pitagora [formula]: Lega i lati: a²+b²=c²."]
    assert report.deleted == 0


async def test_deleting_a_source_removes_its_orphan_vectors_but_keeps_shared_ones(kg_factory, kg_vec):
    s1 = await add_source(kg_factory, PITAGORA)
    await add_source(kg_factory, CATENA, ref="d2")
    await sync(kg_factory, kg_vec)
    async with kg_factory() as db:
        await kg_store.delete_source(db, s1.id)
    report = await sync(kg_factory, kg_vec)
    assert report.deleted == 2 and report.embedded == 0           # «Teorema di Pitagora» e la sua relazione; il triangolo resta (condiviso)
    assert await kg_vec.store.count(OWNER) == {"entity": 3, "relation": 2}
    hits = await kg_vec.store.search(OWNER, "entity", await kg_vec.embedder.embed_query("Triangolo rettangolo [concetto]: Ha un angolo retto."), 5)
    assert hits[0].label == "Triangolo rettangolo" and hits[0].score == pytest.approx(1.0, abs=1e-5)


async def test_sync_is_isolated_per_owner(kg_factory, kg_vec):
    await add_source(kg_factory, PITAGORA)
    await add_source(kg_factory, CATENA, ref="d2", owner="altro")
    await sync(kg_factory, kg_vec)
    await sync(kg_factory, kg_vec, owner="altro")
    assert await kg_vec.store.count(OWNER) == {"entity": 2, "relation": 1}
    assert await kg_vec.store.count("altro") == {"entity": 3, "relation": 2}
    vec = await kg_vec.embedder.embed_query("Euclide [persona]: Matematico greco.")
    mine = await kg_vec.store.search(OWNER, "entity", vec, 10)
    assert "Euclide" not in {h.label for h in mine}
    await kg_vec.store.delete_owner("altro")
    assert await kg_vec.store.count("altro") == {"entity": 0, "relation": 0} and await kg_vec.store.count(OWNER) == {"entity": 2, "relation": 1}


async def test_delete_ids_never_touches_other_owners(kg_factory, kg_vec):
    await add_source(kg_factory, PITAGORA)
    await add_source(kg_factory, PITAGORA, ref="d9", owner="altro")
    await sync(kg_factory, kg_vec); await sync(kg_factory, kg_vec, owner="altro")
    theirs = list(await kg_vec.store.existing("altro"))
    await kg_vec.store.delete_ids(OWNER, theirs)
    assert await kg_vec.store.count("altro") == {"entity": 2, "relation": 1}


async def test_search_filters_by_kind(kg_factory, kg_vec):
    await add_source(kg_factory, PITAGORA)
    await sync(kg_factory, kg_vec)
    vec = await kg_vec.embedder.embed_query("qualsiasi")
    assert {h.kind for h in await kg_vec.store.search(OWNER, "entity", vec, 10)} == {"entity"}
    assert {h.kind for h in await kg_vec.store.search(OWNER, "relation", vec, 10)} == {"relation"}


async def test_relation_with_missing_endpoint_is_not_indexed(kg_factory, kg_vec):
    await add_source(kg_factory, PITAGORA)
    from sqlalchemy import delete
    from app.models.knowledge_models import KgEntity
    async with kg_factory() as db:
        await db.execute(delete(KgEntity).where(KgEntity.name == "Triangolo rettangolo"))
        await db.commit()
    report = await sync(kg_factory, kg_vec)
    assert (report.entities, report.relations, report.embedded) == (1, 0, 1)


async def test_embedder_failure_propagates_and_leaves_previous_vectors(kg_factory, kg_vec):
    await add_source(kg_factory, PITAGORA)
    await sync(kg_factory, kg_vec)
    await add_source(kg_factory, CATENA, ref="d2")
    kg_vec.embedder.error = RuntimeError("giù")
    with pytest.raises(RuntimeError):
        await sync(kg_factory, kg_vec)
    assert await kg_vec.store.count(OWNER) == {"entity": 2, "relation": 1}
    kg_vec.embedder.error = None
    assert (await sync(kg_factory, kg_vec)).embedded == 4


async def test_dimension_mismatch_is_an_explicit_error(kg_vec):
    await kg_vec.store.ensure_ready()
    store = kg_vectors.KgVectorStore(kg_vec.store.client, kg_vec.store.collection, kg_vec.store.dim + 1)
    with pytest.raises(EmbeddingDimensionMismatch):
        await store.ensure_ready()


async def test_best_effort_is_silent_when_disabled_or_failing(kg_factory, kg_vec, test_settings, monkeypatch):
    await add_source(kg_factory, PITAGORA)
    assert await kg_vectors.sync_best_effort(OWNER, test_settings, kg_factory) is None          # KG_VECTORS_ENABLED=False
    on = test_settings.model_copy(update={"KG_VECTORS_ENABLED": True})
    monkeypatch.setattr(kg_vectors, "get_knowledge_vectors", lambda: kg_vec)
    assert (await kg_vectors.sync_best_effort(OWNER, on, kg_factory)).embedded == 3
    kg_vec.embedder.error = RuntimeError("giù")
    await add_source(kg_factory, CATENA, ref="d2")
    assert await kg_vectors.sync_best_effort(OWNER, on, kg_factory) is None                       # non solleva mai


async def test_reindexing_a_source_with_identical_content_re_embeds_nothing(kg_factory, kg_vec):
    source = await add_source(kg_factory, PITAGORA)
    await sync(kg_factory, kg_vec)
    kg_vec.embedder.calls.clear()
    async with kg_factory() as db:                       # reindicizzazione: le righe SQLite cambiano id, il contenuto no
        from app.services.kg_extract import Segment
        await kg_store.replace_graph(db, source_id=source.id, owner=OWNER, segments=[Segment(0, "pagina 1", "t")], extractions={0: PITAGORA}, content_hash="h")
    report = await sync(kg_factory, kg_vec)
    assert (report.embedded, report.deleted, report.unchanged) == (0, 0, 3) and kg_vec.embedder.calls == []


def test_relation_ref_is_symmetric():
    assert kg_vectors.relation_ref("a", "b") == kg_vectors.relation_ref("b", "a") != kg_vectors.relation_ref("a", "c")


def test_point_ids_are_stable_and_owner_scoped():
    assert kg_vectors.point_id("a", "entity", "1") == kg_vectors.point_id("a", "entity", "1")
    assert len({kg_vectors.point_id(o, k, "1") for o in ("a", "b") for k in ("entity", "relation")}) == 4
