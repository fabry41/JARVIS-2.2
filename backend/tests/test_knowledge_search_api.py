"""API /knowledge/search e /knowledge/vectors (Fase 7.3): Kill Switch, indice automatico e manuale, pulizia, isolamento."""
from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio

from app.services import kg_vectors
from tests.kg_vec_support import CATENA, OWNER, PITAGORA, add_source, kg_vec  # noqa: F401
from tests.knowledge_support import fake_llm, kg_engine, kg_factory, kg_settings, ok_response  # noqa: F401
from tests.phase2_support import api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings  # noqa: F401
from tests.test_knowledge_api import clean_registry, indexed_doc, kg_api, start  # noqa: F401
from tests.test_knowledge_workspace import index, settle, write, wsapi  # noqa: F401


@pytest_asyncio.fixture
async def vapi(wsapi, kg_vec, monkeypatch):
    from app.api import knowledge as knowledge_api

    enabled = wsapi.settings.model_copy(update={"KG_VECTORS_ENABLED": True})
    monkeypatch.setattr(knowledge_api, "get_settings", lambda: enabled)
    monkeypatch.setattr(kg_vectors, "get_knowledge_vectors", lambda: kg_vec)
    wsapi.vec, wsapi.settings = kg_vec, enabled
    kg_vectors.STATE.clear()
    yield wsapi
    kg_vectors.STATE.clear()


async def search(api, query="Teorema di Pitagora", **extra):
    return await api.client.post("/knowledge/search", json={"query": query, **extra})


async def vectors(api):
    return (await api.client.get("/knowledge/vectors")).json()


async def wait_sync(api, timeout=10.0):
    for _ in range(int(timeout / 0.02)):
        data = await vectors(api)
        if not data["syncing"]:
            return data
        await asyncio.sleep(0.02)
    raise AssertionError(data)


# --------------------------------------------------------------------------- indice automatico + ricerca

async def test_indexing_a_workspace_file_builds_vectors_and_search_finds_it_with_evidence(vapi):
    write(vapi.root / "a.py", "def pitagora():\n    return 3\n")
    assert (await index(vapi, vapi.root)).status_code == 202
    await settle(vapi)
    state = await vectors(vapi)
    assert state["enabled"] is True and state["syncing"] is False and state["up_to_date"] is True
    assert state["indexed"]["entity"] == state["graph"]["entities"] > 0 and state["indexed"]["relation"] == state["graph"]["relations"]
    resp = await search(vapi)
    assert resp.status_code == 200
    data = resp.json()
    assert data["found"] is True and data["tainted"] is False and data["method"] == "vettoriale"
    assert any(e["name"] == "Teorema di Pitagora" for e in data["entities"])
    assert data["evidence"] and data["evidence"][0]["source"] == "progetto/a.py" and data["evidence"][0]["kind"] == "workspace"


async def test_deleting_a_source_removes_its_vectors(vapi):
    write(vapi.root / "a.py")
    await index(vapi, vapi.root)
    rows = await settle(vapi)
    assert (await vectors(vapi))["indexed"]["entity"] > 0
    (source,) = rows.values()
    assert (await vapi.client.delete(f"/knowledge/sources/{source['id']}")).status_code == 204
    after = await vectors(vapi)
    assert after["indexed"] == {"entity": 0, "relation": 0} and after["graph"] == {"entities": 0, "relations": 0}
    assert (await search(vapi)).json()["found"] is False


async def test_remove_missing_removes_the_vectors_of_vanished_files(vapi):
    import os
    gone = write(vapi.root / "sparito.py")
    await index(vapi, vapi.root)
    await settle(vapi)
    os.remove(gone)
    assert (await index(vapi, vapi.root, remove_missing=True)).json()["removed"] == 1
    assert (await vectors(vapi))["indexed"] == {"entity": 0, "relation": 0}


# ----------------------------------------------------------------------------------- Kill Switch / input

async def test_knowledge_kill_switch_blocks_search_with_423_but_not_maintenance(vapi):
    write(vapi.root / "a.py")
    await index(vapi, vapi.root)
    await settle(vapi)
    vapi.policy.set_blocked("knowledge", True)
    resp = await search(vapi)
    assert resp.status_code == 423 and "Kill Switch «Conoscenza»" in resp.json()["message"]
    assert (await vectors(vapi))["up_to_date"] is True
    assert (await vapi.client.get("/knowledge/sources")).status_code == 200
    vapi.policy.set_blocked("knowledge", False)
    assert (await search(vapi)).status_code == 200


@pytest.mark.parametrize("body", [{"query": "a"}, {"query": "ok ok", "mode": "boh"}, {"query": "ok ok", "hops": 9}, {"query": "ok ok", "x": 1}, {}])
async def test_search_validates_the_request(vapi, body):
    assert (await vapi.client.post("/knowledge/search", json=body)).status_code == 422


async def test_search_is_private_per_user(vapi):
    write(vapi.root / "a.py")
    await index(vapi, vapi.root)
    await settle(vapi)
    vapi.state["user"] = "altro"
    data = (await search(vapi)).json()
    assert data["found"] is False and data["entities"] == [] and data["evidence"] == []
    assert (await vectors(vapi))["indexed"] == {"entity": 0, "relation": 0}


# ------------------------------------------------------------------------------------ sync manuale

async def test_manual_sync_builds_the_index_for_a_graph_created_before_7_3(vapi):
    await add_source(vapi.factory, PITAGORA, owner=OWNER)
    await add_source(vapi.factory, CATENA, owner=OWNER, ref="d2")
    before = await vectors(vapi)
    assert before["indexed"] == {"entity": 0, "relation": 0} and before["up_to_date"] is False
    assert (await search(vapi, "pitagora")).json()["method"] == "lessicale"                       # intanto funziona comunque
    resp = await vapi.client.post("/knowledge/vectors/sync")
    assert resp.status_code == 202 and resp.json() == {"started": True}
    after = await wait_sync(vapi)
    assert after["up_to_date"] is True and after["last_error"] is None
    assert after["last_report"]["embedded"] == 7  # 4 entità (il triangolo è condiviso) + 3 relazioni and after["last_report"]["deleted"] == 0
    assert (await search(vapi, "Teorema di Pitagora")).json()["method"] == "vettoriale"
    again = await vapi.client.post("/knowledge/vectors/sync")
    assert again.status_code == 202
    assert (await wait_sync(vapi))["last_report"]["embedded"] == 0                                # idempotente: niente da rifare


async def test_second_sync_is_refused_while_one_runs(vapi):
    await add_source(vapi.factory, PITAGORA, owner=OWNER)
    release = asyncio.Event()

    async def hold():
        await release.wait()

    vapi.vec.embedder.before_embed = hold
    assert (await vapi.client.post("/knowledge/vectors/sync")).status_code == 202
    assert (await vectors(vapi))["syncing"] is True
    assert (await vapi.client.post("/knowledge/vectors/sync")).status_code == 409
    release.set()
    assert (await wait_sync(vapi))["up_to_date"] is True


async def test_failed_sync_is_reported_not_raised(vapi):
    await add_source(vapi.factory, PITAGORA, owner=OWNER)
    vapi.vec.embedder.error = RuntimeError("modello non caricato")
    assert (await vapi.client.post("/knowledge/vectors/sync")).status_code == 202
    state = await wait_sync(vapi)
    assert state["up_to_date"] is False and "RuntimeError" in state["last_error"] and "modello non caricato" in state["last_error"]
    vapi.vec.embedder.error = None
    await vapi.client.post("/knowledge/vectors/sync")
    state = await wait_sync(vapi)
    assert state["up_to_date"] is True and state["last_error"] is None


async def test_vectors_disabled_in_settings(vapi, monkeypatch):
    from app.api import knowledge as knowledge_api

    off = vapi.settings.model_copy(update={"KG_VECTORS_ENABLED": False})
    monkeypatch.setattr(knowledge_api, "get_settings", lambda: off)
    assert (await vapi.client.post("/knowledge/vectors/sync")).status_code == 409
    state = await vectors(vapi)
    assert state["enabled"] is False and state["indexed"] is None
    assert (await vapi.client.get("/knowledge/status")).json()["vectors_enabled"] is False
    await add_source(vapi.factory, PITAGORA, owner=OWNER)
    assert (await search(vapi, "pitagora")).json()["method"] == "lessicale"


async def test_status_reports_vectors_flag(vapi):
    assert (await vapi.client.get("/knowledge/status")).json()["vectors_enabled"] is True


async def test_indexing_a_document_builds_vectors_too(vapi):
    from tests.test_knowledge_api import long_pdf, wait_status

    doc = await indexed_doc(vapi.api, long_pdf())
    resp = await start(vapi, doc["id"])
    assert resp.status_code == 202
    await wait_status(vapi, resp.json()["id"])
    for _ in range(500):                                                   # il job tiene il posto finché i vettori non sono pronti
        if (await vapi.client.get("/knowledge/status")).json()["running_jobs"] == 0:
            break
        await asyncio.sleep(0.02)
    state = await vectors(vapi)
    assert state["up_to_date"] is True and state["indexed"]["entity"] > 0
