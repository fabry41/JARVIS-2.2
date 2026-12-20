"""Indicizzatore del grafo (Fase 7.1): costi, cache, tetto di richieste, errori, annullamento, pulizia."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app.models import knowledge_models as km
from app.services import kg_extract, kg_indexer, kg_store
from app.services.kg_indexer import SourcePlan
from tests.knowledge_support import (  # noqa: F401
    fake_llm, kg_engine, kg_factory, kg_settings, llm_content, ok_response, pages, segments_of,
)
from tests.phase2_support import test_settings  # noqa: F401

OWNER = "tester"


@pytest.fixture(autouse=True)
def clean_registry():
    kg_indexer._TASKS.clear()
    kg_indexer._CLAIMED.clear()
    yield
    kg_indexer._TASKS.clear()
    kg_indexer._CLAIMED.clear()


def make_plan(kg_settings, n=4, ref="doc-1", cached=None, content_hash="h1"):
    return SourcePlan(
        kind="document", ref=ref, title="manuale.pdf", content_hash=content_hash,
        segments=segments_of(n, kg_settings), cached=cached or {}, pages=n, chars=n * 250,
    )


async def run(kg_factory, kg_settings, plan, max_calls=50):
    key = kg_indexer.job_key(OWNER, plan.kind, plan.ref)
    assert kg_indexer.claim(key, kg_settings) is None
    async with kg_factory() as db:
        source = await kg_store.begin_indexing(
            db, owner=OWNER, kind=plan.kind, ref=plan.ref, title=plan.title, model="m",
            segments_total=len(plan.segments), consent_max_calls=max_calls,
        )
    await kg_indexer.run_job(source_id=source.id, key=key, plan=plan, settings=kg_settings, factory=kg_factory, max_calls=max_calls)
    async with kg_factory() as db:
        return await kg_store.get_source(db, OWNER, source.id)


async def names(kg_factory):
    async with kg_factory() as db:
        return sorted(v.name for v in await kg_store.search_entities(db, OWNER, None, limit=200))


def bad_for(markers, reply):
    """Risposta inutilizzabile per i segmenti il cui testo contiene uno dei marcatori (a ogni tentativo); gli altri vanno bene."""
    markers = (markers,) if isinstance(markers, str) else tuple(markers)

    def script(_n, payload):
        first_user = payload["messages"][1]["content"]
        return ok_response(reply) if any(m in first_user for m in markers) else None

    return script


async def test_successful_run_builds_the_graph_and_records_real_costs(kg_factory, kg_settings, fake_llm):
    source = await run(kg_factory, kg_settings, make_plan(kg_settings, 4))
    assert source.status == "ready" and source.detail is None
    assert (source.segments_total, source.segments_done, source.segments_failed) == (4, 4, 0)
    assert (source.llm_calls, source.cached_segments) == (4, 0)
    assert (source.tokens_in, source.tokens_out) == (400, 200)          # riportati dal provider
    assert (source.entity_count, source.relation_count) == (5, 4)       # Pitagora condiviso + 4 concetti
    assert len(fake_llm.requests) == 4
    assert not kg_indexer.is_running(kg_indexer.job_key(OWNER, "document", "doc-1"))  # posto rilasciato
    async with kg_factory() as db:
        assert await kg_store.cache_get_many(db, [kg_extract.cache_key(s, kg_settings) for s in segments_of(4, kg_settings)])


async def test_second_run_of_unchanged_text_costs_nothing_thanks_to_the_cache(kg_factory, kg_settings, fake_llm):
    await run(kg_factory, kg_settings, make_plan(kg_settings, 3))
    assert len(fake_llm.requests) == 3
    cached = await kg_indexer._cached_extractions(kg_factory, segments_of(3, kg_settings), kg_settings)
    assert sorted(cached) == [0, 1, 2]
    again = await run(kg_factory, kg_settings, make_plan(kg_settings, 3, cached=cached))
    assert len(fake_llm.requests) == 3                                   # nessuna richiesta nuova
    assert (again.status, again.llm_calls, again.cached_segments, again.entity_count) == ("ready", 0, 3, 4)


async def test_cache_is_not_reused_when_the_model_changes(kg_factory, kg_settings, fake_llm):
    await run(kg_factory, kg_settings, make_plan(kg_settings, 2))
    other = kg_settings.model_copy(update={"KG_EXTRACT_MODEL": "altro-modello"})
    assert await kg_indexer._cached_extractions(kg_factory, segments_of(2, other), other) == {}


async def test_progress_is_visible_while_running(kg_factory, kg_settings, fake_llm):
    seen: list[int] = []
    release = asyncio.Event()

    async def gate():
        async with kg_factory() as db:
            rows = await kg_store.list_sources(db, OWNER)
            seen.append(rows[0].segments_done)
        if len(fake_llm.requests) == 3:
            await release.wait()

    fake_llm.gate = gate
    plan = make_plan(kg_settings, 3)
    kg_settings = kg_settings.model_copy(update={"KG_EXTRACT_CONCURRENCY": 1})
    task = asyncio.ensure_future(run(kg_factory, kg_settings, plan))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if len(fake_llm.requests) == 3:
            break
    async with kg_factory() as db:
        mid = (await kg_store.list_sources(db, OWNER))[0]
    assert (mid.status, mid.segments_done) == ("indexing", 2)
    release.set()
    final = await task
    assert (final.status, final.segments_done) == ("ready", 3)
    assert seen[:3] == [0, 1, 2]


async def test_fatal_error_stops_at_once_and_keeps_the_previous_graph(kg_factory, kg_settings, fake_llm):
    await run(kg_factory, kg_settings, make_plan(kg_settings, 2, content_hash="vecchio"))
    before = await names(kg_factory)
    fake_llm.requests.clear()
    fake_llm.script = lambda n, p: httpx.Response(401)
    plan = make_plan(kg_settings, 6, content_hash="nuovo")
    source = await run(kg_factory, kg_settings, plan)
    assert source.status == "failed" and "chiave API" in source.detail and "non è stato modificato" in source.detail
    assert len(fake_llm.requests) <= kg_settings.KG_EXTRACT_CONCURRENCY    # niente raffica su credenziali sbagliate
    assert await names(kg_factory) == before
    assert source.content_hash == "vecchio"


async def test_budget_is_a_hard_cap_on_requests(kg_factory, kg_settings, fake_llm):
    source = await run(kg_factory, kg_settings, make_plan(kg_settings, 6), max_calls=2)
    assert len(fake_llm.requests) == 2
    assert source.status == "failed" and "Tetto di 2 richieste" in source.detail
    assert source.llm_calls == 2 and source.segments_done == 2 and source.segments_failed == 4
    assert await names(kg_factory) == []                                  # niente grafo a metà
    async with kg_factory() as db:                                        # ma le 2 estrazioni pagate non si perdono
        assert len(await kg_store.cache_get_many(db, [kg_extract.cache_key(s, kg_settings) for s in segments_of(6, kg_settings)])) == 2


async def test_retry_after_failure_pays_only_the_missing_segments(kg_factory, kg_settings, fake_llm):
    await run(kg_factory, kg_settings, make_plan(kg_settings, 6), max_calls=2)
    fake_llm.requests.clear()
    cached = await kg_indexer._cached_extractions(kg_factory, segments_of(6, kg_settings), kg_settings)
    source = await run(kg_factory, kg_settings, make_plan(kg_settings, 6, cached=cached))
    assert len(fake_llm.requests) == 4 and source.status == "ready"
    assert (source.cached_segments, source.llm_calls, source.segments_done) == (2, 4, 6)


async def test_few_failed_segments_still_publish_a_partial_graph_with_a_note(kg_factory, kg_settings, fake_llm):
    settings = kg_settings.model_copy(update={"KG_EXTRACT_CONCURRENCY": 1, "KG_MAX_FAILED_RATIO": 0.3})
    fake_llm.script = bad_for("Pagina 2 sul", "non è json")          # anche al nuovo tentativo
    source = await run(kg_factory, settings, make_plan(settings, 5))
    assert source.status == "ready" and source.segments_failed == 1 and source.segments_done == 4
    assert source.llm_calls == 6                                          # 5 segmenti + 1 nuovo tentativo
    assert "1 segmenti su 5 saltati" in source.detail and "parziale" in source.detail
    assert "non utilizzabile" in source.detail
    assert len(await names(kg_factory)) == 5                              # Pitagora + 4 concetti


async def test_too_many_failed_segments_do_not_publish(kg_factory, kg_settings, fake_llm):
    settings = kg_settings.model_copy(update={"KG_EXTRACT_CONCURRENCY": 1, "KG_MAX_FAILED_RATIO": 0.3})
    fake_llm.script = bad_for(("Pagina 2 sul", "Pagina 4 sul"), "niente")
    source = await run(kg_factory, settings, make_plan(settings, 4))
    assert source.status == "failed" and "2 segmenti su 4 non elaborati" in source.detail
    assert await names(kg_factory) == []


async def test_all_segments_failing_is_a_failure_even_with_a_lax_ratio(kg_factory, kg_settings, fake_llm):
    settings = kg_settings.model_copy(update={"KG_MAX_FAILED_RATIO": 1.0})
    fake_llm.script = lambda n, p: httpx.Response(400)
    source = await run(kg_factory, settings, make_plan(settings, 2))
    assert source.status == "failed"


async def test_a_segment_blocked_by_the_shield_does_not_stop_the_others(kg_factory, kg_settings, fake_llm):
    settings = kg_settings.model_copy(update={"KG_EXTRACT_CONCURRENCY": 1, "KG_MAX_FAILED_RATIO": 0.5})
    fake_llm.script = lambda n, p: httpx.Response(200, text='data: {"error": {"message": "prompt injection blocked"}}\n\n') if n == 2 else None
    source = await run(kg_factory, settings, make_plan(settings, 4))
    assert (source.status, source.segments_failed, len(fake_llm.requests)) == ("ready", 1, 4)


async def test_cancel_marks_cancelled_and_keeps_the_previous_graph(kg_factory, kg_settings, fake_llm):
    await run(kg_factory, kg_settings, make_plan(kg_settings, 2, content_hash="vecchio"))
    before = await names(kg_factory)
    fake_llm.requests.clear()
    started = asyncio.Event()

    async def gate():
        started.set()
        await asyncio.sleep(30)

    fake_llm.gate = gate
    plan = make_plan(kg_settings, 5, content_hash="nuovo")
    key = kg_indexer.job_key(OWNER, plan.kind, plan.ref)
    task = asyncio.ensure_future(run(kg_factory, kg_settings, plan))
    kg_indexer.register_task(key, task)
    await asyncio.wait_for(started.wait(), 5)
    assert kg_indexer.cancel(key) is True
    with pytest.raises(asyncio.CancelledError):
        await task
    async with kg_factory() as db:
        (source,) = await kg_store.list_sources(db, OWNER)
    assert source.status == "cancelled" and "Annullata" in source.detail
    assert source.content_hash == "vecchio" and await names(kg_factory) == before
    assert not kg_indexer.is_running(key)


def test_cancel_without_a_running_job_is_false():
    assert kg_indexer.cancel(("tester", "document", "nessuno")) is False


def test_claim_enforces_job_limit_and_duplicates(kg_settings):
    a, b = kg_indexer.job_key(OWNER, "document", "a"), kg_indexer.job_key(OWNER, "document", "b")
    assert kg_indexer.claim(a, kg_settings) is None
    assert "già in indicizzazione" in kg_indexer.claim(a, kg_settings)
    assert "Un'altra indicizzazione" in kg_indexer.claim(b, kg_settings)   # KG_MAX_CONCURRENT_JOBS=1
    kg_indexer.release(a)
    assert kg_indexer.claim(b, kg_settings) is None
    two = kg_settings.model_copy(update={"KG_MAX_CONCURRENT_JOBS": 2})
    kg_indexer.release(b)
    assert kg_indexer.claim(a, two) is None and kg_indexer.claim(b, two) is None
    assert kg_indexer.running_count() == 2


async def test_unexpected_error_becomes_a_readable_failed_state(kg_factory, kg_settings, fake_llm, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("disco pieno")

    monkeypatch.setattr(kg_store, "replace_graph", boom)
    source = await run(kg_factory, kg_settings, make_plan(kg_settings, 2))
    assert source.status == "failed" and "RuntimeError" in source.detail and "disco pieno" in source.detail
    assert not kg_indexer.is_running(kg_indexer.job_key(OWNER, "document", "doc-1"))


async def test_recover_interrupted_marks_only_indexing_sources(kg_factory):
    async with kg_factory() as db:
        a = await kg_store.begin_indexing(db, owner=OWNER, kind="document", ref="a", title="a", model="m", segments_total=1, consent_max_calls=1)
        b = await kg_store.begin_indexing(db, owner=OWNER, kind="document", ref="b", title="b", model="m", segments_total=1, consent_max_calls=1)
        await kg_store.update_progress(db, b.id, status="ready")
    assert await kg_indexer.recover_interrupted(kg_factory) == 1
    assert await kg_indexer.recover_interrupted(kg_factory) == 0
    async with kg_factory() as db:
        got = {s.ref: s for s in await kg_store.list_sources(db, OWNER)}
    assert got["a"].status == "failed" and "riavvio" in got["a"].detail and got["a"].finished_at is not None
    assert got["b"].status == "ready"


async def test_forget_document_removes_its_graph_and_stops_its_job(kg_factory, kg_settings, fake_llm):
    await run(kg_factory, kg_settings, make_plan(kg_settings, 2, ref="doc-1"))
    await run(kg_factory, kg_settings, make_plan(kg_settings, 2, ref="doc-2"))
    assert await kg_indexer.forget_document("doc-1", kg_settings, kg_factory) == 1
    async with kg_factory() as db:
        assert [s.ref for s in await kg_store.list_sources(db, OWNER)] == ["doc-2"]
    assert await kg_indexer.forget_document("sconosciuto", kg_settings, kg_factory) == 0


async def test_forget_document_cancels_a_running_job_first(kg_factory, kg_settings, fake_llm):
    started = asyncio.Event()

    async def gate():
        started.set()
        await asyncio.sleep(30)

    fake_llm.gate = gate
    plan = make_plan(kg_settings, 3, ref="doc-9")
    key = kg_indexer.job_key(OWNER, plan.kind, plan.ref)
    task = asyncio.ensure_future(run(kg_factory, kg_settings, plan))
    kg_indexer.register_task(key, task)
    await asyncio.wait_for(started.wait(), 5)
    assert await kg_indexer.forget_document("doc-9", kg_settings, kg_factory) == 1
    assert task.done()
    async with kg_factory() as db:
        assert await kg_store.list_sources(db, OWNER) == []
    assert not kg_indexer.is_running(key)


async def test_forget_document_never_raises_and_respects_the_switch(kg_settings):
    class Broken:
        def __call__(self):
            raise RuntimeError("db giù")

    assert await kg_indexer.forget_document("x", kg_settings, Broken()) == 0
    off = kg_settings.model_copy(update={"KNOWLEDGE_ENABLED": False})
    assert await kg_indexer.forget_document("x", off, Broken()) == 0


async def test_shutdown_cancels_running_jobs(kg_factory, kg_settings, fake_llm):
    started = asyncio.Event()

    async def gate():
        started.set()
        await asyncio.sleep(30)

    fake_llm.gate = gate
    plan = make_plan(kg_settings, 2, ref="doc-s")
    key = kg_indexer.job_key(OWNER, plan.kind, plan.ref)
    task = asyncio.ensure_future(run(kg_factory, kg_settings, plan))
    kg_indexer.register_task(key, task)
    await asyncio.wait_for(started.wait(), 5)
    await kg_indexer.shutdown_jobs()
    assert task.done() and kg_indexer.running_count() == 0


def test_text_hash_changes_with_text_and_page_numbers():
    base = kg_indexer.text_hash([(1, "a"), (2, "b")])
    assert kg_indexer.text_hash([(1, "a"), (2, "b")]) == base
    assert kg_indexer.text_hash([(1, "a"), (2, "c")]) != base
    assert kg_indexer.text_hash([(1, "a"), (3, "b")]) != base
    assert kg_indexer.text_hash([(1, "ab")]) != kg_indexer.text_hash([(1, "a"), (2, "b")])


async def test_cache_is_pruned_to_the_configured_size_after_a_successful_run(kg_factory, kg_settings, fake_llm):
    settings = kg_settings.model_copy(update={"KG_CACHE_MAX_ENTRIES": 2})
    source = await run(kg_factory, settings, make_plan(settings, 5))
    assert source.status == "ready"
    async with kg_factory() as db:
        keys = [kg_extract.cache_key(s, settings) for s in segments_of(5, settings)]
        assert len(await kg_store.cache_get_many(db, keys)) == 2


# ------------------------------------------------------------------- JSON non valido: nuovo tentativo e recupero (7.5c)

async def test_invalid_json_gets_one_repair_attempt_and_the_segment_is_saved(kg_factory, kg_settings, fake_llm):
    settings = kg_settings.model_copy(update={"KG_EXTRACT_CONCURRENCY": 1})
    fake_llm.script = lambda n, p: ok_response("{\"entities\": [{\"name\": \"Troncato") if n == 2 else None
    source = await run(kg_factory, settings, make_plan(settings, 3))
    assert source.status == "ready" and source.segments_failed == 0 and source.segments_done == 3 and source.detail is None
    assert source.llm_calls == 4 and len(fake_llm.requests) == 4
    repair = fake_llm.requests[2]["messages"]
    assert [m["role"] for m in repair] == ["system", "user", "assistant", "user"] and "più breve" in repair[-1]["content"]
    assert fake_llm.requests[2]["max_tokens"] == int(settings.KG_EXTRACT_MAX_OUTPUT_TOKENS * 1.5)


async def test_repair_attempt_counts_against_the_approved_budget(kg_factory, kg_settings, fake_llm):
    settings = kg_settings.model_copy(update={"KG_EXTRACT_CONCURRENCY": 1, "KG_MAX_FAILED_RATIO": 1.0})
    fake_llm.script = lambda n, p: ok_response("niente")
    source = await run(kg_factory, settings, make_plan(settings, 4), max_calls=3)
    assert len(fake_llm.requests) == 3 and source.llm_calls == 3 and source.status == "failed"


async def test_truncated_json_is_salvaged_as_a_last_resort_and_declared(kg_factory, kg_settings, fake_llm):
    settings = kg_settings.model_copy(update={"KG_EXTRACT_CONCURRENCY": 1})
    cut = (
        '{"entities": [{"name": "Teorema di Pitagora", "type": "formula", "description": "Lega i lati."}, '
        '{"name": "Ipotenusa", "type": "concetto", "description": "Lato opposto."}, {"name": "Cate'
    )
    fake_llm.script = bad_for("Pagina 2 sul", cut)
    source = await run(kg_factory, settings, make_plan(settings, 3))
    assert source.status == "ready" and source.segments_failed == 0 and source.segments_done == 3
    assert "1 segmenti recuperati solo in parte" in source.detail
    assert "Ipotenusa" in await names(kg_factory)


async def test_no_repair_attempt_when_the_budget_is_already_spent(kg_factory, kg_settings, fake_llm):
    settings = kg_settings.model_copy(update={"KG_EXTRACT_CONCURRENCY": 1, "KG_MAX_FAILED_RATIO": 1.0})
    fake_llm.script = lambda n, p: ok_response("niente")
    await run(kg_factory, settings, make_plan(settings, 1), max_calls=1)
    assert len(fake_llm.requests) == 1


async def test_fatal_error_during_repair_stops_the_job(kg_factory, kg_settings, fake_llm):
    settings = kg_settings.model_copy(update={"KG_EXTRACT_CONCURRENCY": 1})
    fake_llm.script = lambda n, p: ok_response("niente") if n == 1 else httpx.Response(401, json={})
    source = await run(kg_factory, settings, make_plan(settings, 3))
    assert source.status == "failed" and "chiave API" in source.detail
