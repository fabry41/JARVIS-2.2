"""Archivio del grafo (Fase 7.1): fusione tra fonti, cancellazione senza nodi orfani, transazionalità, cache."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.models import knowledge_models as km
from app.services import kg_store
from app.services.kg_extract import Extraction, ExtractedEntity as E, ExtractedRelation as R, Segment
from tests.knowledge_support import kg_engine, kg_factory  # noqa: F401


def seg(idx, label="pagina 1", text="testo"):
    return Segment(idx, label, text)


async def new_source(db, owner="tester", ref="doc-1", title="a.pdf"):
    return await kg_store.begin_indexing(db, owner=owner, kind="document", ref=ref, title=title, model="m", segments_total=1, consent_max_calls=5)


async def put(db, source, extractions, owner="tester", segments=None, content_hash="h1", **kw):
    segments = segments or [seg(i) for i in extractions]
    return await kg_store.replace_graph(db, source_id=source.id, owner=owner, segments=segments, extractions=extractions, content_hash=content_hash, **kw)


async def count(db, model, *where):
    return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


PITAGORA = Extraction(
    [E("Teorema di Pitagora", "formula", "Lega i lati."), E("Triangolo rettangolo", "concetto", "Ha un angolo retto.")],
    [R("Teorema di Pitagora", "Triangolo rettangolo", "vale in", "Si applica ai triangoli rettangoli.")],
)


async def test_replace_graph_creates_entities_relations_segments_and_counts(kg_factory):
    async with kg_factory() as db:
        source = await new_source(db)
        assert await put(db, source, {0: PITAGORA}) == (2, 1)
    async with kg_factory() as db:  # sessione nuova: quella di prima ha l'oggetto in cache
        refreshed = await kg_store.get_source(db, "tester", source.id)
        assert (refreshed.status, refreshed.entity_count, refreshed.relation_count, refreshed.content_hash) == ("ready", 2, 1, "h1")
        assert await count(db, km.KgSegment) == 1
        assert await count(db, km.KgEntityMention) == 2 and await count(db, km.KgRelationMention) == 1


async def test_same_entity_in_two_sources_is_one_node_with_two_mentions(kg_factory):
    async with kg_factory() as db:
        s1, s2 = await new_source(db, ref="d1"), await new_source(db, ref="d2")
        await put(db, s1, {0: PITAGORA})
        other = Extraction([E("teorema di pitagora.", "altro", "Altra descrizione più lunga e ricca."), E("Ipotenusa", "concetto", "Lato opposto.")],
                           [R("Ipotenusa", "Teorema di Pitagora", "parte di", "x")])
        await put(db, s2, {0: other})
        assert await count(db, km.KgEntity) == 3
        views = {v.name: v for v in await kg_store.search_entities(db, "tester", "pitagora")}
        (v,) = views.values()
        assert v.mentions == 2 and v.type == "formula"            # il tipo specifico non viene sovrascritto da «altro»
        assert v.description == "Altra descrizione più lunga e ricca."  # la più ricca vince


async def test_a_specific_type_replaces_altro(kg_factory):
    async with kg_factory() as db:
        s1, s2 = await new_source(db, ref="d1"), await new_source(db, ref="d2")
        await put(db, s1, {0: Extraction([E("Gauss", "altro", "")], [])})
        await put(db, s2, {0: Extraction([E("Gauss", "persona", "Matematico.")], [])})
        (v,) = await kg_store.search_entities(db, "tester", "gauss")
        assert v.type == "persona"


async def test_relations_are_undirected_and_merged(kg_factory):
    async with kg_factory() as db:
        s1, s2 = await new_source(db, ref="d1"), await new_source(db, ref="d2")
        await put(db, s1, {0: PITAGORA})
        await put(db, s2, {0: Extraction([E("Triangolo rettangolo", "concetto", ""), E("Teorema di Pitagora", "formula", "")], [R("Triangolo rettangolo", "Teorema di Pitagora", "k", "inversa")])})
        assert await count(db, km.KgRelation) == 1
        assert await count(db, km.KgRelationMention) == 2
        rel = (await db.execute(select(km.KgRelation))).scalars().one()
        assert rel.a_id < rel.b_id


async def test_deleting_a_source_keeps_what_other_sources_still_mention(kg_factory):
    async with kg_factory() as db:
        s1, s2 = await new_source(db, ref="d1"), await new_source(db, ref="d2")
        await put(db, s1, {0: PITAGORA})
        await put(db, s2, {0: Extraction([E("Teorema di Pitagora", "formula", ""), E("Ipotenusa", "concetto", "")], [R("Teorema di Pitagora", "Ipotenusa", "k", "d")])})
        assert await kg_store.delete_source(db, s1.id) is True
        names = sorted(v.name for v in await kg_store.search_entities(db, "tester", None))
        assert names == ["Ipotenusa", "Teorema di Pitagora"]          # «Triangolo rettangolo» era solo di s1
        assert await count(db, km.KgRelation) == 1                    # resta la relazione di s2
        assert await count(db, km.KgSegment) == 1
        assert await kg_store.delete_source(db, s2.id) is True
        for model in (km.KgEntity, km.KgRelation, km.KgEntityMention, km.KgRelationMention, km.KgSegment, km.KgSource):
            assert await count(db, model) == 0, model.__name__


async def test_delete_unknown_source_is_false(kg_factory):
    async with kg_factory() as db:
        assert await kg_store.delete_source(db, "nope") is False


async def test_reindex_replaces_the_old_contribution(kg_factory):
    async with kg_factory() as db:
        s = await new_source(db)
        await put(db, s, {0: PITAGORA})
        await put(db, s, {0: Extraction([E("Euclide", "persona", "Geometra.")], [])}, content_hash="h2")
        assert [v.name for v in await kg_store.search_entities(db, "tester", None)] == ["Euclide"]
        assert await count(db, km.KgRelation) == 0 and await count(db, km.KgSegment) == 1
    async with kg_factory() as db:
        got = await kg_store.get_source(db, "tester", s.id)
        assert (got.entity_count, got.relation_count, got.content_hash) == (1, 0, "h2")


async def test_a_failure_while_writing_rolls_back_and_keeps_the_old_graph(kg_factory):
    class Broken:
        @property
        def entities(self):
            raise RuntimeError("boom")

        relations = []

    async with kg_factory() as db:
        s = await new_source(db)
        await put(db, s, {0: PITAGORA})
    async with kg_factory() as db:
        with pytest.raises(RuntimeError):
            await put(db, s, {0: Extraction([E("Nuova", "altro", "")], []), 1: Broken()}, segments=[seg(0), seg(1)], content_hash="h2")
    async with kg_factory() as db:
        assert sorted(v.name for v in await kg_store.search_entities(db, "tester", None)) == ["Teorema di Pitagora", "Triangolo rettangolo"]
        got = await kg_store.get_source(db, "tester", s.id)
        assert (got.entity_count, got.content_hash) == (2, "h1")
        assert await count(db, km.KgSegment) == 1


async def test_data_of_other_owners_is_invisible_and_separate(kg_factory):
    async with kg_factory() as db:
        mine, theirs = await new_source(db, owner="tester"), await new_source(db, owner="altro", ref="doc-1")
        await put(db, mine, {0: PITAGORA})
        await put(db, theirs, {0: PITAGORA}, owner="altro")
        assert await count(db, km.KgEntity) == 4                      # nodi distinti per utente
        assert await kg_store.get_source(db, "tester", theirs.id) is None
        assert [s.id for s in await kg_store.list_sources(db, "tester")] == [mine.id]
        await kg_store.delete_source(db, mine.id)
        assert len(await kg_store.search_entities(db, "altro", None)) == 2
        assert await kg_store.search_entities(db, "tester", None) == []


async def test_begin_indexing_resets_costs_but_keeps_the_existing_graph_counts(kg_factory):
    async with kg_factory() as db:
        s = await new_source(db)
        await put(db, s, {0: PITAGORA}, stats={"llm_calls": 9, "tokens_in": 500})
        again = await kg_store.begin_indexing(db, owner="tester", kind="document", ref="doc-1", title="b.pdf", model="m2", segments_total=4, consent_max_calls=7)
        assert again.id == s.id
        assert (again.status, again.llm_calls, again.tokens_in, again.segments_total, again.consent_max_calls, again.title) == ("indexing", 0, 0, 4, 7, "b.pdf")
        assert (again.entity_count, again.content_hash) == (2, "h1")
        assert len(await kg_store.list_sources(db, "tester")) == 1


async def test_update_progress_rejects_unknown_fields(kg_factory):
    async with kg_factory() as db:
        s = await new_source(db)
        await kg_store.update_progress(db, s.id, segments_done=3, detail="x" * 5000)
        got = await kg_store.get_source(db, "tester", s.id)
        assert got.segments_done == 3 and len(got.detail) == 1000
        with pytest.raises(ValueError):
            await kg_store.update_progress(db, s.id, owner="altro")


async def test_cache_roundtrip_is_idempotent_and_pruned_oldest_first(kg_factory):
    async with kg_factory() as db:
        for i in range(5):
            await kg_store.cache_put(db, f"k{i}", f"p{i}")
        await kg_store.cache_put(db, "k0", "SOVRASCRITTO?")           # già presente: non cambia
        got = await kg_store.cache_get_many(db, ["k0", "k4", "assente"])
        assert got == {"k0": "p0", "k4": "p4"}
        assert await kg_store.prune_cache(db, 10) == 0
        assert await kg_store.prune_cache(db, 3) == 2
        assert sorted((await kg_store.cache_get_many(db, [f"k{i}" for i in range(5)])).keys()) == ["k2", "k3", "k4"]


async def test_cache_get_many_handles_more_keys_than_one_chunk(kg_factory):
    async with kg_factory() as db:
        await kg_store.cache_put(db, "k-700", "x")
        got = await kg_store.cache_get_many(db, [f"k-{i}" for i in range(1000)])
        assert got == {"k-700": "x"}


async def test_search_top_entities_and_stats(kg_factory):
    async with kg_factory() as db:
        s = await new_source(db)
        ex = Extraction([E("Alfa", "concetto", "a"), E("Beta", "concetto", "b")], [R("Alfa", "Beta", "k", "d")])
        await put(db, s, {0: ex, 1: Extraction([E("Alfa", "concetto", "più lunga")], [])})
        top = await kg_store.top_entities_for_source(db, "tester", s.id)
        assert [(v.name, v.mentions) for v in top] == [("Alfa", 2), ("Beta", 1)]
        assert [v.name for v in await kg_store.search_entities(db, "tester", "ALF")] == ["Alfa"]
        assert await kg_store.search_entities(db, "tester", "zzz") == []
        assert [v.name for v in await kg_store.search_entities(db, "tester", None, limit=1)] == ["Alfa"]
        assert await kg_store.stats(db, "tester") == {"sources": 1, "sources_by_status": {"ready": 1}, "entities": 2, "relations": 1}


async def test_search_escapes_like_wildcards(kg_factory):
    async with kg_factory() as db:
        s = await new_source(db)
        await put(db, s, {0: Extraction([E("100% sicuro", "altro", ""), E("Altro", "altro", "")], [])})
        assert [v.name for v in await kg_store.search_entities(db, "tester", "%")] == ["100% sicuro"]


async def test_find_sources_by_ref_spans_owners(kg_factory):
    async with kg_factory() as db:
        await new_source(db, owner="tester", ref="x")
        await new_source(db, owner="altro", ref="x")
        await new_source(db, owner="tester", ref="y")
        assert len(await kg_store.find_sources_by_ref(db, "document", "x")) == 2


async def test_failed_write_rolls_back_even_if_the_same_session_is_reused(kg_factory):
    class Broken:
        @property
        def entities(self):
            raise RuntimeError("boom")

        relations = []

    async with kg_factory() as db:
        s = await new_source(db)
        await put(db, s, {0: PITAGORA})
        with pytest.raises(RuntimeError):
            await put(db, s, {0: Extraction([E("Nuova", "altro", "")], []), 1: Broken()}, segments=[seg(0), seg(1)], content_hash="h2")
        # stessa sessione, senza chiuderla: non deve vedere nulla della scrittura fallita
        assert sorted(v.name for v in await kg_store.search_entities(db, "tester", None)) == ["Teorema di Pitagora", "Triangolo rettangolo"]
        assert await count(db, km.KgSegment) == 1
