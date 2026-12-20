"""API /generate (Fase 7.4): consenso, stima, Kill Switch, isolamento, concorrenza, tetti."""
from __future__ import annotations

import asyncio
import json

import pytest
import pytest_asyncio

from tests.kg_vec_support import OWNER, PITAGORA, add_source, kg_vec  # noqa: F401
from tests.knowledge_support import fake_llm, kg_engine, kg_factory, kg_settings, ok_response  # noqa: F401
from tests.phase2_support import api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings  # noqa: F401
from tests.test_knowledge_api import clean_registry, indexed_doc, kg_api, start  # noqa: F401
from tests.test_knowledge_workspace import wsapi  # noqa: F401


@pytest_asyncio.fixture
async def gapi(wsapi, monkeypatch):
    from app.api import generate as generate_api
    from app.services import kg_vectors

    settings = wsapi.settings.model_copy(update={"KG_VECTORS_ENABLED": False})
    monkeypatch.setattr(generate_api, "get_settings", lambda: settings)
    monkeypatch.setattr(generate_api, "_running", 0)
    wsapi.gsettings = settings
    wsapi.llm.script = lambda n, p: reply()
    return wsapi


def reply(n=3):
    return ok_response(json.dumps({"questions": [
        {"prompt": f"Domanda {i} sul teorema?", "options": ["a", "b", "c", "d"], "correct_index": 0, "explanation": "Dal materiale.", "source": 1}
        for i in range(n)]}))


async def owned_source(api, text="Il teorema di Pitagora vale nei triangoli rettangoli."):
    return await add_source(api.factory, PITAGORA, owner=OWNER, text=text)


async def post(api, path, **body):
    return await api.client.post(path, json=body)


async def test_estimate_declares_cost_without_calling_the_model(gapi):
    src = await owned_source(gapi)
    resp = await post(gapi, "/generate/estimate?kind=flashcards", source_id=src.id, count=5, consent=True, max_calls=2)
    assert resp.status_code == 200
    data = resp.json()
    assert data["kind"] == "flashcards" and data["count"] == 5 and data["calls_typical"] == 1 and data["max_calls"] == gapi.gsettings.GEN_MAX_CALLS
    assert data["tokens_in_estimate"] > 0 and data["tokens_out_estimate"] == 400 and data["material"]["id"] == src.id
    assert gapi.llm.requests == []


async def test_generate_requires_explicit_consent(gapi):
    src = await owned_source(gapi)
    for body in ({}, {"consent": False}):
        resp = await post(gapi, "/generate/quiz", source_id=src.id, **body)
        assert resp.status_code == 422 and "consenso" in resp.json()["message"].lower()
    assert gapi.llm.requests == []


async def test_quiz_and_flashcard_end_to_end(gapi):
    src = await owned_source(gapi)
    resp = await post(gapi, "/generate/quiz", source_id=src.id, consent=True, count=3)
    assert resp.status_code == 200 and len(resp.json()["questions"]) == 3 and resp.json()["meta"]["calls"] == 1
    gapi.llm.script = lambda n, p: ok_response(json.dumps({"cards": [{"front": "Ipotenusa", "back": "Il lato più lungo."}]}))
    resp = await post(gapi, "/generate/flashcard", source_id=src.id, consent=True, count=1)
    assert resp.status_code == 200 and resp.json()["cards"][0]["front"] == "Ipotenusa" and resp.json()["type"] == "flashcards"


async def test_input_validation(gapi):
    src = await owned_source(gapi)
    cases = [
        dict(consent=True),                                          # né fonte né argomento
        dict(consent=True, source_id=src.id, topic="x y"),           # entrambi
        dict(consent=True, source_id=src.id, count=gapi.gsettings.GEN_MAX_ITEMS + 1),
        dict(consent=True, source_id=src.id, options=9),
        dict(consent=True, source_id=src.id, difficulty="impossibile"),
        dict(consent=True, source_id=src.id, extra=1),
    ]
    for body in cases:
        assert (await post(gapi, "/generate/quiz", **body)).status_code == 422, body
    assert gapi.llm.requests == []


async def test_other_users_source_is_404_and_unknown_is_404(gapi):
    foreign = await add_source(gapi.factory, PITAGORA, owner="altro")
    for sid in (foreign.id, "inesistente"):
        assert (await post(gapi, "/generate/quiz", source_id=sid, consent=True)).status_code == 404
    assert gapi.llm.requests == []


async def test_source_not_ready_is_409(gapi):
    from app.services import kg_store
    async with gapi.factory() as db:
        src = await kg_store.begin_indexing(db, owner=OWNER, kind="document", ref="d9", title="x.pdf", model="m", segments_total=1, consent_max_calls=1)
    resp = await post(gapi, "/generate/quiz", source_id=src.id, consent=True)
    assert resp.status_code == 409 and "non è pronta" in resp.json()["message"]


async def test_knowledge_kill_switch_blocks_with_423_and_disabled_graph_with_503(gapi, monkeypatch):
    src = await owned_source(gapi)
    gapi.policy.set_blocked("knowledge", True)
    for path in ("/generate/quiz", "/generate/flashcard", "/generate/estimate"):
        assert (await post(gapi, path, source_id=src.id, consent=True)).status_code == 423
    gapi.policy.set_blocked("knowledge", False)
    from app.api import generate as generate_api, knowledge as knowledge_api
    off = gapi.gsettings.model_copy(update={"KNOWLEDGE_ENABLED": False})
    monkeypatch.setattr(knowledge_api, "get_settings", lambda: off)
    assert (await post(gapi, "/generate/quiz", source_id=src.id, consent=True)).status_code == 503
    assert gapi.llm.requests == []


async def test_max_calls_caps_the_budget_even_with_repair_attempts(gapi):
    src = await owned_source(gapi)
    gapi.llm.script = lambda n, p: ok_response("non json")
    resp = await post(gapi, "/generate/quiz", source_id=src.id, consent=True, max_calls=1)
    assert resp.status_code == 502 and len(gapi.llm.requests) == 1


async def test_concurrency_limit_gives_429_and_releases_the_slot(gapi, monkeypatch):
    src = await owned_source(gapi)
    release = asyncio.Event()

    async def gate():
        await release.wait()

    gapi.llm.gate = gate
    limit = gapi.gsettings.GEN_MAX_CONCURRENT
    tasks = [asyncio.create_task(post(gapi, "/generate/quiz", source_id=src.id, consent=True)) for _ in range(limit)]
    for _ in range(200):
        if len(gapi.llm.requests) >= limit:
            break
        await asyncio.sleep(0.02)
    assert (await post(gapi, "/generate/quiz", source_id=src.id, consent=True)).status_code == 429
    release.set()
    assert [r.status_code for r in await asyncio.gather(*tasks)] == [200] * limit
    assert (await post(gapi, "/generate/quiz", source_id=src.id, consent=True)).status_code == 200


async def test_slot_is_released_after_an_error(gapi):
    src = await owned_source(gapi)
    gapi.llm.script = lambda n, p: ok_response("no")
    for _ in range(gapi.gsettings.GEN_MAX_CONCURRENT + 2):
        assert (await post(gapi, "/generate/quiz", source_id=src.id, consent=True)).status_code == 502


async def test_topic_mode_uses_graph_evidence(gapi):
    write_text = "def pitagora():\n    return 3\n"
    from tests.test_knowledge_workspace import index, settle, write
    gapi.llm.script = None   # l'indicizzazione usa le estrazioni di default del finto OmniRoute
    write(gapi.root / "a.py", write_text)
    assert (await index(gapi, gapi.root)).status_code == 202
    await settle(gapi)
    gapi.llm.requests.clear()
    gapi.llm.script = lambda n, p: reply()
    resp = await post(gapi, "/generate/quiz", topic="Teorema di Pitagora", consent=True, count=2)
    assert resp.status_code == 200 and resp.json()["meta"]["source"]["kind"] == "topic"
    assert "def pitagora" in gapi.llm.requests[0]["messages"][1]["content"]
    missing = await post(gapi, "/generate/quiz", topic="argomento che non esiste affatto", consent=True)
    assert missing.status_code == 404 and "nulla su questo argomento" in missing.json()["message"]


async def test_requires_authentication(gapi):
    from app.core.dependencies import require_auth
    from app.main import app
    saved = app.dependency_overrides.pop(require_auth, None)
    try:
        resp = await gapi.client.post("/generate/quiz", json={"source_id": "x", "consent": True}, headers={"Authorization": ""})
        assert resp.status_code in (401, 403)
    finally:
        if saved:
            app.dependency_overrides[require_auth] = saved


async def test_request_cannot_raise_the_server_side_call_cap(gapi, monkeypatch):
    from app.api import generate as generate_api
    src = await owned_source(gapi)
    monkeypatch.setattr(generate_api, "get_settings", lambda: gapi.gsettings.model_copy(update={"GEN_MAX_CALLS": 1}))
    gapi.llm.script = lambda n, p: ok_response("non json")
    resp = await post(gapi, "/generate/quiz", source_id=src.id, consent=True, max_calls=10)
    assert resp.status_code == 502 and len(gapi.llm.requests) == 1
