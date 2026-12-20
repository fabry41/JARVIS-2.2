"""Livelli dei documenti (Blocco 4): tabella `document_layers`, backfill, stima e consenso unificati, isolamento."""
from __future__ import annotations

import asyncio
import datetime as dt
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import select, text

from app.models import database_models as dm
from app.models.knowledge_models import KgSource
from app.services import doc_analysis, kg_indexer, layers
from tests.knowledge_support import fake_llm, kg_engine, kg_factory, kg_settings  # noqa: F401
from tests.phase2_support import api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings, upload  # noqa: F401
from tests.phase2_support import parse_sse
from tests.test_knowledge_api import clean_registry, indexed_doc, long_pdf, wait_status  # noqa: F401


@pytest_asyncio.fixture
async def lay(api, kg_factory, kg_settings, fake_llm, session_factory, monkeypatch):
    from app.api import documents as documents_api
    from app.api import knowledge as knowledge_api
    from app.api import layers as layers_api
    from app.knowledge_db import get_knowledge_session, get_knowledge_session_factory
    from app.main import app

    async def override_session():
        async with kg_factory() as session:
            yield session

    settings = kg_settings.model_copy(update={"KG_SEGMENT_CHARS": 240})
    app.dependency_overrides[get_knowledge_session] = override_session
    app.dependency_overrides[get_knowledge_session_factory] = lambda: kg_factory
    for mod in (knowledge_api, documents_api, layers_api):
        monkeypatch.setattr(mod, "get_settings", lambda: settings)
    return SimpleNamespace(client=api.client, state=api.state, api=api, factory=kg_factory, llm=fake_llm, settings=settings,
                           sf=session_factory, layers_api=layers_api)


async def rows(lay, doc_id=None):
    async with lay.sf() as s:
        q = select(dm.DocumentLayer)
        if doc_id:
            q = q.where(dm.DocumentLayer.document_id == doc_id)
        return {(r.document_id, r.layer): r for r in (await s.execute(q.order_by(dm.DocumentLayer.layer))).scalars()}


def by_layer(data):
    return {x["layer"]: x for x in data["layers"]}


async def enrich(lay, doc_id, layers_=("L2",), **kw):
    body = {"layers": list(layers_), "consent": True, "max_calls": 50, "model": "chat-model", **kw}
    return await lay.client.post(f"/documents/{doc_id}/enrich", json=body)


async def estimate(lay, doc_id, layers_=("L1", "L2"), **kw):
    return await lay.client.post(f"/documents/{doc_id}/enrich/estimate", json={"layers": list(layers_), **kw})


def fake_analysis(monkeypatch, text="**p. 1** — Indice.", cost=(3, 9000, 700)):
    async def fake(*, doc_id, model, session_factory, store, settings, emit, client_factory=None, stats=None):
        if stats is not None:
            stats.update(calls=cost[0], tokens_in=cost[1], tokens_out=cost[2])
        async with session_factory() as db:
            doc = await db.get(dm.Document, doc_id)
            doc.analysis, doc.analysis_model, doc.analysis_at = text, model, dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
            db.add(doc)
            await db.commit()
        return doc_analysis.DONE

    monkeypatch.setattr(doc_analysis, "analyze_document", fake)


async def wait_for(check, timeout=10.0):
    for _ in range(int(timeout / 0.02)):
        value = await check()
        if value:
            return value
        await asyncio.sleep(0.02)
    raise AssertionError("condizione non raggiunta")


# ------------------------------------------------------------------------------------------------ deduzione

def test_derive_l0_maps_document_status():
    doc = lambda **k: dm.Document(user_id="u", filename="f", stored_path="p", **k)  # noqa: E731
    assert layers.derive_l0(doc(status="indexed", chunk_count=3)).status == layers.READY
    assert layers.derive_l0(doc(status="indexed", chunk_count=0)).status == layers.NONE
    assert layers.derive_l0(doc(status="processing")).status == layers.RUNNING
    assert layers.derive_l0(doc(status="stale")).status == layers.STALE
    for failed in ("failed", "ocr_error", "corrupted"):
        assert layers.derive_l0(doc(status=failed)).status == layers.FAILED


def test_derive_l1_and_l2():
    d = dm.Document(id="x1", user_id="u", filename="f", stored_path="p", analysis="  ")
    assert layers.derive_l1(d).status == layers.NONE
    d.analysis = "indice"
    assert layers.derive_l1(d).status == layers.READY
    src = lambda **k: KgSource(owner="o", kind="document", ref="x", title="t", **k)  # noqa: E731
    assert layers.derive_l2(None).status == layers.NONE and layers.derive_l2(None, running=True).status == layers.RUNNING
    assert layers.derive_l2(src(status="ready")).status == layers.READY
    assert layers.derive_l2(src(status="indexing")).status == layers.RUNNING
    assert layers.derive_l2(src(status="failed")).status == layers.FAILED
    # una nuova indicizzazione fallita lascia intatto il grafo precedente: il livello resta pronto
    assert layers.derive_l2(src(status="failed", content_hash="h", entity_count=3)).status == layers.READY
    assert layers.derive_l2(src(status="cancelled", content_hash="h", entity_count=3)).status == layers.READY
    # la nota (es. segmenti di servizio saltati dal triage) si vede anche a livello pronto
    note = "2 segmenti di servizio non analizzati (indice 2 [pagine 1–3]): nessuna richiesta spesa."
    assert layers.derive_l2(src(status="ready", detail=note)).detail == note
    assert layers.derive_l2(src(status="ready")).detail is None


# ------------------------------------------------------------------------------------------------ stato e tabella

async def test_layers_of_a_fresh_document_and_table_row(lay):
    doc = await indexed_doc(lay.api)
    data = (await lay.client.get(f"/documents/{doc['id']}/layers")).json()
    got = by_layer(data)
    assert (got["L0"]["status"], got["L1"]["status"], got["L2"]["status"]) == ("ready", "none", "none")
    assert got["L0"]["label"] == "Base" and got["L1"]["label"] == "Mappa" and got["L2"]["label"] == "Grafo"
    assert (got["L0"]["enrichable"], got["L1"]["enrichable"], got["L2"]["enrichable"]) == (False, True, True)
    table = await rows(lay, doc["id"])
    assert {k[1]: v.status for k, v in table.items()} == {"L0": "ready", "L1": "none", "L2": "none"}
    assert table[(doc["id"], "L0")].version == 1 and table[(doc["id"], "L1")].version == 0


async def test_upload_never_starts_a_paid_layer(lay):
    await indexed_doc(lay.api)
    assert lay.llm.requests == []                      # nessuna chiamata al modello all'upload


async def test_get_is_idempotent_and_does_not_bump_versions(lay):
    doc = await indexed_doc(lay.api)
    await lay.client.get(f"/documents/{doc['id']}/layers")
    first = {k: (v.version, v.updated_at) for k, v in (await rows(lay, doc["id"])).items()}
    for _ in range(3):
        await lay.client.get(f"/documents/{doc['id']}/layers")
    assert {k: (v.version, v.updated_at) for k, v in (await rows(lay, doc["id"])).items()} == first


async def test_backfill_is_idempotent_and_touches_no_user_data(lay, session_factory):
    doc = await indexed_doc(lay.api)
    async with session_factory() as s:                 # dati «vecchi»: analisi già presente, nessuna riga nella tabella
        row = await s.get(dm.Document, doc["id"])
        row.analysis, row.analysis_model = "**p. 1** — indice", "m1"
        s.add(row)
        await s.commit()
        await s.execute(text("DELETE FROM document_layers"))
        await s.commit()
    assert await rows(lay) == {}
    first = await layers.backfill(session_factory, lay.factory)
    assert first["documents"] == 1 and first["failed"] == 0 and first["l1_mismatches"] == 0
    before = {k: (v.status, v.version, v.updated_at) for k, v in (await rows(lay)).items()}
    assert {k[1]: v[0] for k, v in before.items()} == {"L0": "ready", "L1": "ready", "L2": "none"}
    second = await layers.backfill(session_factory, lay.factory)
    assert first["analyses_copied"] == 1 and second["analyses_copied"] == 0          # la copia si fa una volta sola
    assert {k: v for k, v in second.items() if k != "analyses_copied"} == {k: v for k, v in first.items() if k != "analyses_copied"}
    assert {k: (v.status, v.version, v.updated_at) for k, v in (await rows(lay)).items()} == before     # nulla cambia
    async with session_factory() as s:
        row = await s.get(dm.Document, doc["id"])
        assert row.analysis == "**p. 1** — indice" and row.analysis_model == "m1"                      # dati intatti


async def test_backfill_skips_a_failing_document_and_continues(lay, session_factory, monkeypatch):
    a = await indexed_doc(lay.api)
    b = await indexed_doc(lay.api, long_pdf(2))
    real = layers.reconcile

    async def flaky(db, doc, owner, kfactory):
        if doc.id == a["id"]:
            raise RuntimeError("giù")
        return await real(db, doc, owner, kfactory)

    monkeypatch.setattr(layers, "reconcile", flaky)
    out = await layers.backfill(session_factory, lay.factory)
    assert out["documents"] == 1 and out["failed"] == 1
    assert {k[0] for k in await rows(lay)} == {b["id"]}


async def test_missing_or_corrupt_table_never_breaks_the_api(lay, session_factory):
    doc = await indexed_doc(lay.api)
    async with session_factory() as s:
        await s.execute(text("DROP TABLE document_layers"))
        await s.commit()
    resp = await lay.client.get(f"/documents/{doc['id']}/layers")
    assert resp.status_code == 200 and by_layer(resp.json())["L0"]["status"] == "ready"      # stato dedotto dai dati
    assert (await lay.client.get(f"/documents/{doc['id']}/layers/L1")).status_code == 200
    assert (await estimate(lay, doc["id"])).status_code == 200


async def test_deleting_and_enriching_still_work_without_the_table(lay, session_factory, monkeypatch):
    doc = await indexed_doc(lay.api)
    other = await indexed_doc(lay.api, long_pdf(2))
    async with session_factory() as s:
        await s.execute(text("DROP TABLE document_layers"))
        await s.commit()
    fake_analysis(monkeypatch)
    resp = await enrich(lay, other["id"], ("L1",), max_calls=5)
    assert resp.status_code == 202 and resp.json()["started"] == ["L1"]
    await wait_for(lambda: _analysis_saved(lay, other["id"]))
    assert (await lay.client.delete(f"/documents/{doc['id']}")).status_code == 204
    assert (await lay.client.get("/documents")).status_code == 200


async def _analysis_saved(lay, doc_id):
    async with lay.sf() as s:
        return bool((await s.get(dm.Document, doc_id)).analysis)


async def test_wrong_row_is_corrected_on_read(lay, session_factory):
    doc = await indexed_doc(lay.api)
    await lay.client.get(f"/documents/{doc['id']}/layers")
    async with session_factory() as s:
        await s.execute(text("UPDATE document_layers SET status='ready' WHERE layer='L2'"))
        await s.commit()
    assert by_layer((await lay.client.get(f"/documents/{doc['id']}/layers")).json())["L2"]["status"] == "none"
    assert (await rows(lay, doc["id"]))[(doc["id"], "L2")].status == "none"


async def test_list_layers_is_isolated_between_users(lay):
    doc = await indexed_doc(lay.api)
    await lay.client.get(f"/documents/{doc['id']}/layers")
    mine = (await lay.client.get("/layers")).json()
    assert [m["document_id"] for m in mine] == [doc["id"]]
    assert {x["layer"]: x["status"] for x in mine[0]["layers"]}["L0"] == "ready"
    lay.state["user"] = "altro"
    assert (await lay.client.get("/layers")).json() == []
    assert (await lay.client.get(f"/documents/{doc['id']}/layers")).status_code == 404
    assert (await estimate(lay, doc["id"])).status_code == 404
    assert (await enrich(lay, doc["id"])).status_code == 404
    assert lay.llm.requests == []


async def test_deleting_a_document_removes_its_rows(lay):
    doc = await indexed_doc(lay.api)
    await lay.client.get(f"/documents/{doc['id']}/layers")
    assert await rows(lay, doc["id"])
    assert (await lay.client.delete(f"/documents/{doc['id']}")).status_code == 204
    assert await rows(lay) == {}


# ------------------------------------------------------------------------------------------------ stima

async def test_estimate_matches_the_engines_and_calls_no_model(lay):
    doc = await indexed_doc(lay.api, long_pdf(4))
    data = (await estimate(lay, doc["id"])).json()
    records = await lay.api.store.scan_document_chunks(doc["id"], max_chunks=lay.settings.ANALYSIS_MAX_CHUNKS)
    old_l1 = doc_analysis.estimate_work(doc_analysis.pages_from_records(records), lay.settings.ANALYSIS_SINGLE_MAX_CHARS,
                                        lay.settings.ANALYSIS_BLOCK_CHARS)
    old_l2 = (await lay.client.post("/knowledge/estimate", json={"kind": "document", "ref": doc["id"]})).json()
    l1, l2 = data["layers"]["L1"], data["layers"]["L2"]
    assert (l1["calls"], l1["tokens_in"], l1["pages"], l1["chars"]) == (old_l1["blocks"], old_l1["tokens_estimate"], old_l1["pages"], old_l1["chars"])
    assert (l2["calls"], l2["tokens_in"], l2["tokens_out"], l2["max_calls_suggested"]) == (
        old_l2["calls_estimate"], old_l2["tokens_in_estimate"], old_l2["tokens_out_estimate"], old_l2["max_calls_suggested"])
    assert data["total_calls"] == l1["calls"] + l2["calls"] and data["total_calls"] >= 5
    assert l2["model"] == "jarvis-worker" and l1["model"] is None
    assert lay.llm.requests == [] and (l1["already"], l2["already"]) == (False, False)


async def test_estimate_is_zero_for_a_ready_layer_unless_forced(lay, monkeypatch):
    doc = await indexed_doc(lay.api)
    fake_analysis(monkeypatch)
    assert (await enrich(lay, doc["id"], ("L1",))).status_code == 202
    await wait_for(lambda: _ready(lay, doc["id"], "L1"))
    data = (await estimate(lay, doc["id"], ("L1",))).json()
    assert data["layers"]["L1"]["already"] is True and data["layers"]["L1"]["calls"] == 0 and data["total_calls"] == 0
    forced = (await estimate(lay, doc["id"], ("L1",), force=True)).json()
    assert forced["layers"]["L1"]["already"] is False and forced["layers"]["L1"]["calls"] >= 1


async def _ready(lay, doc_id, layer):
    got = by_layer((await lay.client.get(f"/documents/{doc_id}/layers")).json())
    return got[layer]["status"] == "ready"


async def test_estimate_validates_the_request(lay):
    doc = await indexed_doc(lay.api)
    for body in ({"layers": []}, {"layers": ["L0"]}, {"layers": ["L3"]}, {"layers": ["L1"], "extra": 1}):
        assert (await lay.client.post(f"/documents/{doc['id']}/enrich/estimate", json=body)).status_code == 422, body


# ------------------------------------------------------------------------------------------------ consenso e avvio

async def test_enrich_requires_explicit_consent_and_starts_nothing(lay):
    doc = await indexed_doc(lay.api)
    resp = await enrich(lay, doc["id"], ("L1", "L2"), consent=False)
    assert resp.status_code == 400 and "consenso" in resp.json()["message"]
    assert lay.llm.requests == [] and (await lay.client.get("/knowledge/sources")).json() == []
    assert not doc_analysis.is_running(doc["id"])


async def test_enrich_rejects_a_cap_below_the_estimate(lay):
    doc = await indexed_doc(lay.api, long_pdf(4))
    needed = (await estimate(lay, doc["id"])).json()["total_calls"]
    resp = await enrich(lay, doc["id"], ("L1", "L2"), max_calls=needed - 1)
    assert resp.status_code == 409 and "sotto la stima" in resp.json()["message"]
    assert lay.llm.requests == [] and (await lay.client.get("/knowledge/sources")).json() == []
    assert not doc_analysis.is_running(doc["id"])


async def test_enrich_l1_needs_a_model_and_l0_is_not_enrichable(lay):
    doc = await indexed_doc(lay.api)
    resp = await lay.client.post(f"/documents/{doc['id']}/enrich", json={"layers": ["L1"], "consent": True, "max_calls": 5})
    assert resp.status_code == 422 and "modello" in resp.json()["message"]
    assert (await enrich(lay, doc["id"], ("L0",))).status_code == 422


async def test_enrich_graph_runs_and_updates_the_layer(lay):
    doc = await indexed_doc(lay.api)
    est = (await estimate(lay, doc["id"], ("L2",))).json()
    resp = await enrich(lay, doc["id"], ("L2",), max_calls=est["total_calls"])
    assert resp.status_code == 202 and resp.json()["started"] == ["L2"] and resp.json()["refused"] == {}
    src = (await lay.client.get("/knowledge/sources")).json()[0]
    await wait_status(lay, src["id"])
    await wait_for(lambda: _ready(lay, doc["id"], "L2"))
    got = by_layer((await lay.client.get(f"/documents/{doc['id']}/layers")).json())["L2"]
    assert got["status"] == "ready" and got["version"] >= 1 and got["model"] == "jarvis-worker"
    assert got["llm_calls"] == est["total_calls"] == len(lay.llm.requests)


async def test_enrich_both_layers_then_skip_what_is_already_ready(lay, monkeypatch):
    fake_analysis(monkeypatch)
    doc = await indexed_doc(lay.api)
    resp = await enrich(lay, doc["id"], ("L1", "L2"), max_calls=50)
    assert resp.status_code == 202 and sorted(resp.json()["started"]) == ["L1", "L2"]
    await wait_for(lambda: _ready(lay, doc["id"], "L1"))
    await wait_for(lambda: _ready(lay, doc["id"], "L2"))
    calls = len(lay.llm.requests)
    again = (await enrich(lay, doc["id"], ("L1", "L2"), max_calls=0)).json()         # già pronti: costo 0, nulla riparte
    assert again["started"] == [] and set(again["skipped"]) == {"L1", "L2"} and len(lay.llm.requests) == calls
    v1 = by_layer((await lay.client.get(f"/documents/{doc['id']}/layers")).json())["L1"]["version"]
    redo = await enrich(lay, doc["id"], ("L1",), force=True, max_calls=5)
    assert redo.status_code == 202 and redo.json()["started"] == ["L1"]
    await wait_for(lambda: _bumped(lay, doc["id"], v1))


async def _bumped(lay, doc_id, version):
    return by_layer((await lay.client.get(f"/documents/{doc_id}/layers")).json())["L1"]["version"] > version


async def test_enrich_refuses_a_second_run_while_the_first_is_active(lay):
    doc = await indexed_doc(lay.api)
    assert doc_analysis.claim(doc["id"])
    try:
        resp = await enrich(lay, doc["id"], ("L1",), max_calls=5)
        assert resp.status_code == 202 and resp.json()["refused"] == {"L1": "analisi già in corso"} and resp.json()["started"] == []
    finally:
        doc_analysis.release(doc["id"])


async def test_graph_layer_is_refused_when_the_graph_is_disabled(lay, monkeypatch):
    doc = await indexed_doc(lay.api)
    off = lay.settings.model_copy(update={"KNOWLEDGE_ENABLED": False})
    monkeypatch.setattr(lay.layers_api, "get_settings", lambda: off)
    assert (await estimate(lay, doc["id"], ("L2",))).status_code == 503
    assert (await enrich(lay, doc["id"], ("L2",))).status_code == 503
    assert lay.llm.requests == []
    assert (await estimate(lay, doc["id"], ("L1",))).status_code == 200          # la Mappa non dipende dal grafo


async def test_unready_document_cannot_be_enriched(lay, session_factory):
    doc = await indexed_doc(lay.api)
    async with session_factory() as s:
        row = await s.get(dm.Document, doc["id"])
        row.status = "processing"
        s.add(row)
        await s.commit()
    assert (await estimate(lay, doc["id"])).status_code == 409
    assert (await enrich(lay, doc["id"])).status_code == 409


# ------------------------------------------------------------------------------------------------ endpoint vecchi

async def test_old_endpoints_keep_the_table_in_step(lay, monkeypatch):
    fake_analysis(monkeypatch)
    doc = await indexed_doc(lay.api)
    await lay.client.get(f"/documents/{doc['id']}/layers")
    # cancella l'analisi con l'endpoint VECCHIO: la riga L1 si riallinea da sola
    async with lay.sf() as s:
        row = await s.get(dm.Document, doc["id"])
        row.analysis, row.analysis_model = "indice", "m"
        s.add(row)
        await s.commit()
    await lay.client.get(f"/documents/{doc['id']}/layers")
    assert (await rows(lay, doc["id"]))[(doc["id"], "L1")].status == "ready"
    assert (await lay.client.delete(f"/documents/{doc['id']}/layers/L1")).status_code == 204
    assert (await rows(lay, doc["id"]))[(doc["id"], "L1")].status == "none"
    # l'indicizzazione vecchia del grafo funziona ancora e il livello la riflette alla lettura
    resp = await lay.client.post("/knowledge/index", json={"kind": "document", "ref": doc["id"], "consent": True, "max_calls": 50})
    assert resp.status_code == 202
    await wait_status(lay, resp.json()["id"])
    assert by_layer((await lay.client.get(f"/documents/{doc['id']}/layers")).json())["L2"]["status"] == "ready"


# ------------------------------------------------------------------------------------------------ Blocco 6b: costo reale e cache

async def test_l1_real_cost_is_recorded_survives_reconcile_and_resets_with_the_map(lay, monkeypatch):
    doc = await indexed_doc(lay.api)
    fake_analysis(monkeypatch, cost=(3, 9000, 700))
    assert (await enrich(lay, doc["id"], ("L1",))).status_code == 202
    await wait_for(lambda: _ready(lay, doc["id"], "L1"))

    async def costed():
        return by_layer((await lay.client.get(f"/documents/{doc['id']}/layers")).json())["L1"]["llm_calls"] == 3

    await wait_for(costed)                                  # il costo si registra a fine analisi, un attimo dopo la Mappa
    for _ in range(2):                                      # la lettura riallinea: il costo non si perde
        l1 = by_layer((await lay.client.get(f"/documents/{doc['id']}/layers")).json())["L1"]
        assert (l1["llm_calls"], l1["tokens_in"], l1["tokens_out"]) == (3, 9000, 700)
    assert (await lay.client.delete(f"/documents/{doc['id']}/layers/L1")).status_code == 204
    l1 = by_layer((await lay.client.get(f"/documents/{doc['id']}/layers")).json())["L1"]
    assert l1["status"] == "none" and (l1["llm_calls"], l1["tokens_in"]) == (0, 0)


async def test_l1_map_is_copied_to_the_cache_and_recovered_free_after_delete_and_reupload(lay, monkeypatch):
    data = long_pdf()
    doc = await indexed_doc(lay.api, data)
    fake_analysis(monkeypatch, text="**p. 1** — Indice pagato.")
    assert (await enrich(lay, doc["id"], ("L1",))).status_code == 202
    await wait_for(lambda: _ready(lay, doc["id"], "L1"))
    async with lay.sf() as s:
        cached = (await s.execute(select(dm.AnalysisCache))).scalars().all()
    assert len(cached) == 1 and cached[0].analysis == "**p. 1** — Indice pagato." and cached[0].llm_calls == 3

    assert (await lay.client.delete(f"/documents/{doc['id']}")).status_code in (200, 204)
    again = await indexed_doc(lay.api, data)

    async def boom(**kw):
        raise AssertionError("il modello non va interpellato: la Mappa è in cache")

    monkeypatch.setattr(doc_analysis, "analyze_document", boom)
    est = (await estimate(lay, again["id"], ("L1",))).json()
    l1 = est["layers"]["L1"]
    assert l1["cached"] is True and l1["calls"] == 0 and l1["tokens_in"] == 0 and l1["cached_from"] and est["total_calls"] == 0
    forced = (await estimate(lay, again["id"], ("L1",), force=True)).json()["layers"]["L1"]
    assert forced["cached"] is False and forced["calls"] >= 1                   # «rigenera» ignora la cache e si paga
    resp = await enrich(lay, again["id"], ("L1",), max_calls=0)
    assert resp.status_code == 202 and resp.json()["restored"] == ["L1"] and resp.json()["started"] == []
    got = (await lay.client.get(f"/documents/{again['id']}/layers/L1")).json()
    assert got["analysis"] == "**p. 1** — Indice pagato."
    assert by_layer((await lay.client.get(f"/documents/{again['id']}/layers")).json())["L1"]["status"] == "ready"


async def test_cache_is_per_user_and_never_overwrites_an_existing_map(lay, session_factory):
    doc = await indexed_doc(lay.api)
    async with session_factory() as s:
        row = await s.get(dm.Document, doc["id"])
        row.analysis, row.analysis_model = "Mappa vera", "m1"
        s.add(row)
        await s.commit()
        row = await s.get(dm.Document, doc["id"])
        assert await layers.cache_remember(s, row) is True
        assert await layers.cache_find(s, "altro-utente", row.content_hash) is None
        assert (await layers.cache_find(s, row.user_id, row.content_hash)).analysis == "Mappa vera"
        row = await s.get(dm.Document, doc["id"])
        assert await layers.restore_from_cache(s, row) is None          # ha già la sua Mappa: non si tocca
        assert await layers.cache_find(s, row.user_id, "") is None


async def test_failed_analysis_records_no_cost_in_the_table_and_keeps_the_previous_map(lay, session_factory, monkeypatch):
    doc = await indexed_doc(lay.api)
    fake_analysis(monkeypatch, cost=(2, 100, 10))
    await enrich(lay, doc["id"], ("L1",))
    await wait_for(lambda: _ready(lay, doc["id"], "L1"))

    async def _cost_recorded():
        row = by_layer((await lay.client.get(f"/documents/{doc['id']}/layers")).json())["L1"]
        return row["llm_calls"] == 2
    for _ in range(100):  # il costo si registra DOPO lo stato «ready»: lo si attende prima di rilanciare
        if await _cost_recorded():
            break
        await asyncio.sleep(0.05)

    async def failing(*, doc_id, model, session_factory, store, settings, emit, client_factory=None, stats=None):
        stats.update(calls=5, tokens_in=999, tokens_out=9)
        return doc_analysis.FAILED

    monkeypatch.setattr(doc_analysis, "analyze_document", failing)
    assert (await enrich(lay, doc["id"], ("L1",), force=True)).status_code == 202
    await asyncio.sleep(0.3)
    l1 = by_layer((await lay.client.get(f"/documents/{doc['id']}/layers")).json())["L1"]
    assert l1["status"] == "ready" and (l1["llm_calls"], l1["tokens_in"]) == (2, 100)
