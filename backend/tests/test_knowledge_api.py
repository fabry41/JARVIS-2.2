"""API /knowledge (Fase 7.1): stima, consenso, indicizzazione in background, isolamento tra utenti, pulizia."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import pytest_asyncio

from app.services import kg_indexer, kg_store
from tests.knowledge_support import fake_llm, kg_engine, kg_factory, kg_settings, llm_content, ok_response  # noqa: F401
from tests.phase2_support import api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings, upload, uploaded_files  # noqa: F401
from tests.phase2_support import parse_sse
from tests.pdf_factory import make_pdf


@pytest.fixture(autouse=True)
def clean_registry():
    kg_indexer._TASKS.clear()
    kg_indexer._CLAIMED.clear()
    yield
    kg_indexer._TASKS.clear()
    kg_indexer._CLAIMED.clear()


@pytest_asyncio.fixture
async def kg_api(api, kg_factory, kg_settings, fake_llm, monkeypatch):
    from app.api import documents as documents_api
    from app.api import knowledge as knowledge_api
    from app.knowledge_db import get_knowledge_session, get_knowledge_session_factory
    from app.main import app

    async def override_session():
        async with kg_factory() as session:
            yield session

    settings = kg_settings.model_copy(update={"KG_SEGMENT_CHARS": 240})
    app.dependency_overrides[get_knowledge_session] = override_session
    app.dependency_overrides[get_knowledge_session_factory] = lambda: kg_factory
    monkeypatch.setattr(knowledge_api, "get_settings", lambda: settings)
    monkeypatch.setattr(documents_api, "get_settings", lambda: settings)
    import app.knowledge_db as kdb

    monkeypatch.setattr(kdb, "knowledge_session_factory", kg_factory)
    return SimpleNamespace(client=api.client, state=api.state, api=api, factory=kg_factory, llm=fake_llm, settings=settings)


def long_pdf(pages: int = 4) -> bytes:
    """PDF di più pagine con ~200 caratteri a pagina: con KG_SEGMENT_CHARS=240 dà almeno `pages` segmenti."""
    return make_pdf([[f"Pagina {p} riga {r}: il teorema di Pitagora lega i lati del triangolo." for r in range(3)] for p in range(1, pages + 1)])


async def indexed_doc(api, data: bytes | None = None, **form):
    events = parse_sse((await upload(api, data, **form)).text)
    assert events[-1]["event"] == "done"
    return events[-1]["document"]


async def wait_status(kg_api, source_id, wanted=("ready", "failed", "cancelled"), timeout=10.0):
    for _ in range(int(timeout / 0.02)):
        data = (await kg_api.client.get(f"/knowledge/sources/{source_id}")).json()
        if data["status"] in wanted:
            return data
        await asyncio.sleep(0.02)
    raise AssertionError(f"stato non raggiunto: {data}")


async def start(kg_api, doc_id, max_calls=50, consent=True):
    return await kg_api.client.post("/knowledge/index", json={"kind": "document", "ref": doc_id, "consent": consent, "max_calls": max_calls})


async def test_status_reports_configuration_and_empty_graph(kg_api):
    data = (await kg_api.client.get("/knowledge/status")).json()
    assert data["enabled"] is True and data["model"] == "jarvis-worker"
    assert (data["sources"], data["entities"], data["relations"], data["running_jobs"]) == (0, 0, 0, 0)
    assert data["segment_chars"] == 240


async def test_estimate_declares_cost_without_calling_the_model(kg_api):
    doc = await indexed_doc(kg_api.api)
    resp = await kg_api.client.post("/knowledge/estimate", json={"kind": "document", "ref": doc["id"]})
    assert resp.status_code == 200
    data = resp.json()
    assert data["calls_estimate"] == data["segments"] >= 1 and data["cached_segments"] == 0
    assert data["max_calls_suggested"] > data["calls_estimate"]
    assert data["model"] == "jarvis-worker" and data["title"] == "dispensa.pdf"
    assert data["tokens_in_estimate"] > 0 and data["tokens_out_estimate"] > 0
    assert (data["already_indexed"], data["up_to_date"], data["running"]) == (False, False, False)
    assert kg_api.llm.requests == []


async def test_index_requires_explicit_consent(kg_api):
    doc = await indexed_doc(kg_api.api)
    resp = await start(kg_api, doc["id"], consent=False)
    assert resp.status_code == 400 and "consenso" in resp.json()["message"]
    assert kg_api.llm.requests == []
    assert (await kg_api.client.get("/knowledge/sources")).json() == []


async def test_index_rejects_a_cap_below_the_estimate(kg_api):
    doc = await indexed_doc(kg_api.api, long_pdf(4))
    needed = (await kg_api.client.post("/knowledge/estimate", json={"kind": "document", "ref": doc["id"]})).json()["calls_estimate"]
    assert needed >= 4
    resp = await start(kg_api, doc["id"], max_calls=needed - 1)
    assert resp.status_code == 409 and "sotto la stima" in resp.json()["message"]
    assert kg_api.llm.requests == []
    assert (await kg_api.client.get("/knowledge/sources")).json() == []
    ok = await start(kg_api, doc["id"], max_calls=needed)       # esattamente la stima è accettato
    assert ok.status_code == 202
    await wait_status(kg_api, ok.json()["id"])


async def test_index_validates_the_request_body(kg_api):
    for body in ({"kind": "altro", "ref": "/x", "consent": True, "max_calls": 5},
                 {"kind": "document", "ref": "x", "consent": True, "max_calls": 0},
                 {"kind": "document", "ref": "", "consent": True, "max_calls": 5},
                 {"kind": "document", "ref": "x", "consent": True, "max_calls": 5, "extra": 1}):
        assert (await kg_api.client.post("/knowledge/index", json=body)).status_code == 422, body


async def test_full_flow_index_inspect_and_delete(kg_api):
    doc = await indexed_doc(kg_api.api)
    est = (await kg_api.client.post("/knowledge/estimate", json={"kind": "document", "ref": doc["id"]})).json()
    resp = await start(kg_api, doc["id"], max_calls=est["max_calls_suggested"])
    assert resp.status_code == 202
    started = resp.json()
    assert started["status"] == "indexing" and started["consent_max_calls"] == est["max_calls_suggested"]
    final = await wait_status(kg_api, started["id"])
    assert final["status"] == "ready" and final["has_graph"] is True
    assert final["llm_calls"] == est["calls_estimate"] == len(kg_api.llm.requests)
    assert final["entity_count"] >= 2 and final["relation_count"] >= 1
    assert "Teorema di Pitagora" in [e["name"] for e in final["top_entities"]]

    listed = (await kg_api.client.get("/knowledge/sources")).json()
    assert [s["id"] for s in listed] == [started["id"]]
    ents = (await kg_api.client.get("/knowledge/entities", params={"q": "pitagora"})).json()
    assert [e["name"] for e in ents] == ["Teorema di Pitagora"] and ents[0]["mentions"] >= 1
    status = (await kg_api.client.get("/knowledge/status")).json()
    assert status["sources"] == 1 and status["entities"] == final["entity_count"]

    again = (await kg_api.client.post("/knowledge/estimate", json={"kind": "document", "ref": doc["id"]})).json()
    assert (again["up_to_date"], again["already_indexed"], again["calls_estimate"], again["cached_segments"]) == (True, True, 0, again["segments"])

    assert (await kg_api.client.delete(f"/knowledge/sources/{started['id']}")).status_code == 204
    assert (await kg_api.client.get(f"/knowledge/sources/{started['id']}")).status_code == 404
    assert (await kg_api.client.get("/knowledge/entities")).json() == []


async def test_reindexing_unchanged_document_costs_zero_requests(kg_api):
    doc = await indexed_doc(kg_api.api)
    first = await wait_status(kg_api, (await start(kg_api, doc["id"])).json()["id"])
    sent = len(kg_api.llm.requests)
    resp = await start(kg_api, doc["id"], max_calls=1)       # costo 0: basta qualunque tetto
    assert resp.status_code == 202 and resp.json()["id"] == first["id"]
    second = await wait_status(kg_api, first["id"])
    assert second["status"] == "ready" and second["llm_calls"] == 0 and len(kg_api.llm.requests) == sent


async def test_a_second_job_is_refused_while_one_is_running(kg_api):
    doc1 = await indexed_doc(kg_api.api)
    release = asyncio.Event()

    async def gate():
        await release.wait()

    kg_api.llm.gate = gate
    first = (await start(kg_api, doc1["id"])).json()
    again = await start(kg_api, doc1["id"])
    assert again.status_code == 409 and "già in indicizzazione" in again.json()["message"]
    assert (await kg_api.client.delete(f"/knowledge/sources/{first['id']}")).status_code == 409
    release.set()
    await wait_status(kg_api, first["id"])


async def test_cancel_endpoint(kg_api):
    doc = await indexed_doc(kg_api.api)
    started = asyncio.Event()

    async def gate():
        started.set()
        await asyncio.sleep(30)

    kg_api.llm.gate = gate
    source = (await start(kg_api, doc["id"])).json()
    await asyncio.wait_for(started.wait(), 5)
    assert (await kg_api.client.post(f"/knowledge/sources/{source['id']}/cancel")).status_code == 204
    final = await wait_status(kg_api, source["id"])
    assert final["status"] == "cancelled"
    assert (await kg_api.client.post(f"/knowledge/sources/{source['id']}/cancel")).status_code == 409
    assert (await kg_api.client.post("/knowledge/sources/inesistente/cancel")).status_code == 404


async def test_failure_is_reported_on_the_source(kg_api):
    import httpx

    doc = await indexed_doc(kg_api.api)
    kg_api.llm.script = lambda n, p: httpx.Response(404)
    source = (await start(kg_api, doc["id"])).json()
    final = await wait_status(kg_api, source["id"])
    assert final["status"] == "failed" and "non esiste in OmniRoute" in final["detail"] and final["has_graph"] is False


async def test_unknown_foreign_or_unready_documents_are_refused(kg_api, session_factory):
    doc = await indexed_doc(kg_api.api)
    kg_api.state["user"] = "altro"
    assert (await kg_api.client.post("/knowledge/estimate", json={"kind": "document", "ref": doc["id"]})).status_code == 404
    assert (await start(kg_api, doc["id"])).status_code == 404
    assert (await kg_api.client.post("/knowledge/estimate", json={"kind": "document", "ref": "nope"})).status_code == 404
    kg_api.state["user"] = "tester"
    from app.models import database_models as dm

    async with session_factory() as s:
        row = await s.get(dm.Document, doc["id"])
        row.status = "processing"
        s.add(row)
        await s.commit()
    resp = await kg_api.client.post("/knowledge/estimate", json={"kind": "document", "ref": doc["id"]})
    assert resp.status_code == 409 and "non è ancora consultabile" in resp.json()["message"]


async def test_graph_is_private_per_user(kg_api):
    doc = await indexed_doc(kg_api.api)
    source = await wait_status(kg_api, (await start(kg_api, doc["id"])).json()["id"])
    kg_api.state["user"] = "altro"
    assert (await kg_api.client.get("/knowledge/sources")).json() == []
    assert (await kg_api.client.get(f"/knowledge/sources/{source['id']}")).status_code == 404
    assert (await kg_api.client.delete(f"/knowledge/sources/{source['id']}")).status_code == 404
    assert (await kg_api.client.post(f"/knowledge/sources/{source['id']}/cancel")).status_code == 404
    assert (await kg_api.client.get("/knowledge/entities")).json() == []
    assert (await kg_api.client.get("/knowledge/status")).json()["entities"] == 0


async def test_deleting_the_document_removes_it_from_the_graph(kg_api):
    doc = await indexed_doc(kg_api.api)
    await wait_status(kg_api, (await start(kg_api, doc["id"])).json()["id"])
    assert (await kg_api.client.get("/knowledge/entities")).json() != []
    assert (await kg_api.client.delete(f"/documents/{doc['id']}")).status_code == 204
    assert (await kg_api.client.get("/knowledge/sources")).json() == []
    assert (await kg_api.client.get("/knowledge/entities")).json() == []


async def test_requires_authentication():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for method, path in (("GET", "/knowledge/status"), ("GET", "/knowledge/sources"), ("GET", "/knowledge/entities"),
                             ("POST", "/knowledge/estimate"), ("POST", "/knowledge/index"), ("DELETE", "/knowledge/sources/x")):
            assert (await client.request(method, path)).status_code == 401, (method, path)


async def test_disabled_feature_refuses_estimate_and_index(kg_api, monkeypatch):
    from app.api import knowledge as knowledge_api

    off = kg_api.settings.model_copy(update={"KNOWLEDGE_ENABLED": False})
    monkeypatch.setattr(knowledge_api, "get_settings", lambda: off)
    doc = await indexed_doc(kg_api.api)
    assert (await kg_api.client.post("/knowledge/estimate", json={"kind": "document", "ref": doc["id"]})).status_code == 503
    assert (await start(kg_api, doc["id"])).status_code == 503
    assert (await kg_api.client.get("/knowledge/status")).json()["enabled"] is False


async def test_oversized_source_is_refused_with_413(kg_api, monkeypatch):
    from app.api import knowledge as knowledge_api

    tiny = kg_api.settings.model_copy(update={"KG_MAX_SEGMENTS_PER_SOURCE": 2})
    monkeypatch.setattr(knowledge_api, "get_settings", lambda: tiny)
    doc = await indexed_doc(kg_api.api, long_pdf(4))
    for call in (
        kg_api.client.post("/knowledge/estimate", json={"kind": "document", "ref": doc["id"]}),
        start(kg_api, doc["id"]),
    ):
        resp = await call
        assert resp.status_code == 413 and "troppo grande" in resp.json()["message"]
    assert kg_api.llm.requests == []
