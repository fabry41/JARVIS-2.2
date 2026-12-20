"""Lotti del grafo (Fase 7.2): registro alias, run_batch con tetto condiviso, fail_pending, recupero dei pending."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app.models import knowledge_models as km
from app.services import kg_indexer, kg_store
from app.services.kg_indexer import BatchItem, SourceError, SourcePlan
from tests.knowledge_support import fake_llm, kg_engine, kg_factory, kg_settings, ok_response, segments_of  # noqa: F401
from tests.phase2_support import test_settings  # noqa: F401

OWNER = "tester"
BATCH = (OWNER, "batch", "b1")


@pytest.fixture(autouse=True)
def clean_registry():
    for reg in (kg_indexer._TASKS, kg_indexer._CLAIMED, kg_indexer._ALIAS):
        reg.clear()
    yield
    for reg in (kg_indexer._TASKS, kg_indexer._CLAIMED, kg_indexer._ALIAS):
        reg.clear()


def plan_for(ref, kg_settings, n=1):
    return SourcePlan(kind="workspace", ref=ref, title=ref, content_hash=f"h-{ref}", segments=segments_of(n, kg_settings),
                      cached={}, pages=n, chars=n * 250)


async def make_items(kg_factory, kg_settings, refs, loaders=None):
    items = []
    for ref in refs:
        async with kg_factory() as db:
            source = await kg_store.begin_indexing(
                db, owner=OWNER, kind="workspace", ref=ref, title=ref, model="m", segments_total=1,
                consent_max_calls=10, status="pending",
            )
        load = (loaders or {}).get(ref) or (lambda r=ref: _plan(r, kg_settings))
        items.append(BatchItem(source.id, kg_indexer.job_key(OWNER, "workspace", ref), ref, load))
    return items


async def _plan(ref, kg_settings):
    return plan_for(ref, kg_settings)


async def states(kg_factory):
    async with kg_factory() as db:
        rows = await kg_store.list_sources(db, OWNER)
    return {r.ref: (r.status, r.detail) for r in rows}


async def run(kg_factory, kg_settings, items, max_calls=10, guard=None):
    assert kg_indexer.claim(BATCH, kg_settings, [i.key for i in items]) is None
    await kg_indexer.run_batch(batch_key=BATCH, items=items, settings=kg_settings, factory=kg_factory, max_calls=max_calls, guard=guard)


# ------------------------------------------------------------------------------- registro e alias

def test_claim_with_members_blocks_members_and_releases_them(kg_settings):
    a, b = (OWNER, "workspace", "a"), (OWNER, "workspace", "b")
    assert kg_indexer.claim(BATCH, kg_settings, [a, b]) is None
    assert kg_indexer.is_running(a) and kg_indexer.is_running(b) and kg_indexer.running_count() == 1
    assert "già in indicizzazione" in kg_indexer.claim((OWNER, "workspace", "c"), kg_settings, [a])
    kg_indexer.release(BATCH)
    assert not kg_indexer.is_running(a) and not kg_indexer.is_running(b) and kg_indexer.running_count() == 0
    assert kg_indexer._ALIAS == {}


def test_claim_refuses_when_concurrency_is_full(kg_settings):
    assert kg_indexer.claim(BATCH, kg_settings, []) is None
    assert "Un'altra indicizzazione" in kg_indexer.claim((OWNER, "batch", "b2"), kg_settings, [])


async def test_cancel_resolves_member_alias_to_the_batch_task(kg_settings):
    member = (OWNER, "workspace", "a")
    kg_indexer.claim(BATCH, kg_settings, [member])
    task = asyncio.create_task(asyncio.sleep(30))
    kg_indexer.register_task(BATCH, task)
    assert kg_indexer.cancel(member) is True
    with pytest.raises(asyncio.CancelledError):
        await task
    assert kg_indexer.cancel((OWNER, "workspace", "sconosciuta")) is False


async def test_shutdown_clears_aliases(kg_settings):
    kg_indexer.claim(BATCH, kg_settings, [(OWNER, "workspace", "a")])
    await kg_indexer.shutdown_jobs()
    assert kg_indexer._ALIAS == {} and kg_indexer.running_count() == 0


# --------------------------------------------------------------------------------------- run_batch

async def test_batch_runs_all_items_with_one_shared_budget(kg_factory, kg_settings, fake_llm):
    items = await make_items(kg_factory, kg_settings, ["a", "b", "c"])
    await run(kg_factory, kg_settings, items)
    assert {s for s, _ in (await states(kg_factory)).values()} == {"ready"} and len(fake_llm.requests) == 3
    assert not kg_indexer.is_running(BATCH) and kg_indexer._ALIAS == {}
    async with kg_factory() as db:
        rows = await kg_store.list_sources(db, OWNER)
    assert all(r.started_at is not None and r.llm_calls == 1 for r in rows)      # costi per fonte, non cumulativi


async def test_batch_stops_when_the_shared_cap_is_reached(kg_factory, kg_settings, fake_llm):
    items = await make_items(kg_factory, kg_settings, ["a", "b", "c"])
    await run(kg_factory, kg_settings, items, max_calls=2)
    st = await states(kg_factory)
    assert [st[r][0] for r in "abc"] == ["ready", "ready", "failed"] and "Non avviata: Tetto di 2" in st["c"][1]
    assert len(fake_llm.requests) == 2


async def test_batch_guard_stops_before_the_next_request(kg_factory, kg_settings, fake_llm):
    items = await make_items(kg_factory, kg_settings, ["a", "b"])
    calls = {"n": 0}

    def guard():
        calls["n"] += 1
        return "Kill Switch FileSystem attivo." if calls["n"] > 2 else None   # 1 = turno di a, 2 = sua richiesta, 3 = turno di b

    await run(kg_factory, kg_settings, items, guard=guard)
    st = await states(kg_factory)
    assert len(fake_llm.requests) == 1
    assert st["a"][0] == "ready" and st["b"][0] == "failed" and "Non avviata: Kill Switch FileSystem" in st["b"][1]


async def test_batch_load_errors_fail_only_that_item(kg_factory, kg_settings, fake_llm):
    async def missing():
        raise SourceError(404, "File non trovato.")

    async def boom():
        raise RuntimeError("x")

    items = await make_items(kg_factory, kg_settings, ["a", "b", "c"], {"a": missing, "b": boom})
    await run(kg_factory, kg_settings, items)
    st = await states(kg_factory)
    assert st["a"] == ("failed", "File non trovato.") and st["b"][0] == "failed" and "RuntimeError" in st["b"][1]
    assert st["c"][0] == "ready"


async def test_batch_fatal_error_marks_the_rest_not_started(kg_factory, kg_settings, fake_llm):
    fake_llm.script = lambda n, p: httpx.Response(401)
    items = await make_items(kg_factory, kg_settings, ["a", "b", "c"])
    await run(kg_factory, kg_settings, items)
    st = await states(kg_factory)
    assert len(fake_llm.requests) == 1
    assert [st[r][0] for r in "abc"] == ["failed"] * 3 and "Non avviata" not in st["a"][1]
    assert all("Non avviata" in st[r][1] for r in "bc")


async def test_cancelling_a_batch_marks_pending_items_cancelled_and_keeps_the_running_one_cancelled(kg_factory, kg_settings, fake_llm):
    started = asyncio.Event()

    async def gate():
        started.set()
        await asyncio.sleep(30)

    fake_llm.gate = gate
    items = await make_items(kg_factory, kg_settings, ["a", "b", "c"])
    assert kg_indexer.claim(BATCH, kg_settings, [i.key for i in items]) is None
    task = asyncio.create_task(kg_indexer.run_batch(batch_key=BATCH, items=items, settings=kg_settings, factory=kg_factory, max_calls=10))
    kg_indexer.register_task(BATCH, task)
    await asyncio.wait_for(started.wait(), 5)
    assert kg_indexer.cancel(items[2].key) is True
    with pytest.raises(asyncio.CancelledError):
        await task
    st = await states(kg_factory)
    assert {s for s, _ in st.values()} == {"cancelled"} and "prima di iniziare" in st["c"][1]
    assert not kg_indexer.is_running(BATCH)


# ------------------------------------------------------------------------- fail_pending e recupero

async def test_fail_pending_touches_only_pending_rows(kg_factory):
    async with kg_factory() as db:
        a = await kg_store.begin_indexing(db, owner=OWNER, kind="workspace", ref="a", title="a", model="m", segments_total=1, consent_max_calls=1, status="pending")
        b = await kg_store.begin_indexing(db, owner=OWNER, kind="workspace", ref="b", title="b", model="m", segments_total=1, consent_max_calls=1)
        assert a.started_at is None and b.started_at is not None
        assert await kg_store.fail_pending(db, [a.id, b.id], "failed", "motivo") == 1
    st = await states(kg_factory)
    assert st["a"] == ("failed", "motivo") and st["b"][0] == "indexing"


async def test_recover_interrupted_covers_pending_and_indexing(kg_factory):
    async with kg_factory() as db:
        await kg_store.begin_indexing(db, owner=OWNER, kind="workspace", ref="a", title="a", model="m", segments_total=1, consent_max_calls=1, status="pending")
        await kg_store.begin_indexing(db, owner=OWNER, kind="workspace", ref="b", title="b", model="m", segments_total=1, consent_max_calls=1)
    assert await kg_indexer.recover_interrupted(kg_factory) == 2
    assert {s for s, _ in (await states(kg_factory)).values()} == {"failed"}
