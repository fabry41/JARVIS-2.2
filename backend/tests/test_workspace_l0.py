"""L0 dei file del workspace: indicizzazione locale, stato rispetto al disco, reindicizzazione dei soli modificati, ricerca, sicurezza."""
from __future__ import annotations

import asyncio

import pytest

from app.api import workspace_l0
from tests.knowledge_support import fake_llm, kg_engine, kg_factory, kg_settings  # noqa: F401
from tests.phase2_support import api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings  # noqa: F401
from tests.test_knowledge_api import clean_registry, kg_api  # noqa: F401
from tests.test_knowledge_workspace import write, wsapi  # noqa: F401

TEXT_A = "# Fisica\n\nIl teorema di Pitagora lega i lati di un triangolo rettangolo.\n\nLa velocità è spazio diviso tempo.\n"
TEXT_B = "# Cucina\n\nPer la carbonara servono guanciale, uova e pecorino romano.\n"


@pytest.fixture
def l0(wsapi, monkeypatch):
    monkeypatch.setattr(workspace_l0, "get_settings", lambda: wsapi.settings)
    workspace_l0._JOBS.clear()
    return wsapi


async def plan(api, path):
    return await api.client.post("/knowledge/workspace/plan", json={"path": str(path)})


async def index(api, path, **extra):
    return await api.client.post("/knowledge/workspace/index", json={"path": str(path), **extra})


async def settle(api, path, timeout=10.0):
    for _ in range(int(timeout / 0.02)):
        data = (await api.client.get("/knowledge/workspace/state", params={"path": str(path)})).json()
        if data["state"] != "running":
            return data
        await asyncio.sleep(0.02)
    raise AssertionError("indicizzazione ancora in corso")


async def files(api):
    return (await api.client.get("/knowledge/workspace/files")).json()


async def test_plan_then_index_makes_files_searchable_without_any_model_call(l0):
    write(l0.root / "fisica.md", TEXT_A); write(l0.root / "cucina.md", TEXT_B)
    p = (await plan(l0, l0.root)).json()
    assert (p["new"], p["changed"], p["to_do"]) == (2, 0, 2)
    assert (await index(l0, l0.root)).status_code == 202
    done = await settle(l0, l0.root)
    assert done["state"] == "done" and done["result"]["indexed"] == 2 and done["result"]["chunks"] >= 2 and not l0.llm.requests
    assert {f["state"] for f in await files(l0)} == {"indexed"}
    hits = (await l0.client.post("/knowledge/workspace/search", json={"query": "teorema di Pitagora triangolo"})).json()["results"]
    assert hits and hits[0]["filename"] == "fisica.md" and "Pitagora" in hits[0]["text"]
    only_b = (await l0.client.post("/knowledge/workspace/search", json={"query": "carbonara", "path": str(l0.root / "cucina.md")})).json()["results"]
    assert {h["filename"] for h in only_b} == {"cucina.md"}


async def test_unchanged_files_are_free_and_a_modified_one_is_flagged_then_replaced(l0):
    a = write(l0.root / "fisica.md", TEXT_A); write(l0.root / "cucina.md", TEXT_B)
    await index(l0, l0.root); await settle(l0, l0.root)
    again = (await plan(l0, l0.root)).json()
    assert (again["to_do"], again["unchanged"]) == (0, 2)
    import os
    write(a, TEXT_A + "\nL'energia cinetica vale mezzo m v al quadrato.\n")
    os.utime(a, ns=(2_000_000_000_000_000_000, 2_000_000_000_000_000_000))
    states = {f["path"].rsplit("/", 1)[-1]: f["state"] for f in await files(l0)}
    assert states == {"fisica.md": "stale", "cucina.md": "indexed"}
    assert (await plan(l0, l0.root)).json()["changed"] == 1
    await index(l0, l0.root)
    res = await settle(l0, l0.root)
    assert res["result"]["indexed"] == 1 and res["result"]["unchanged"] == 1
    assert {f["state"] for f in await files(l0)} == {"indexed"}
    hits = (await l0.client.post("/knowledge/workspace/search", json={"query": "energia cinetica"})).json()["results"]
    assert any("energia cinetica" in h["text"] for h in hits)
    rows = {f["path"].rsplit("/", 1)[-1]: f for f in await files(l0)}
    assert await l0.api.store.count_document_chunks(rows["fisica.md"]["document_id"]) == rows["fisica.md"]["chunks"]  # niente pezzi vecchi rimasti


async def test_touching_a_file_without_changing_its_text_costs_nothing(l0):
    import os
    a = write(l0.root / "fisica.md", TEXT_A)
    await index(l0, l0.root); await settle(l0, l0.root)
    before = len(l0.api.embedder.embedded_texts) if hasattr(l0.api.embedder, "embedded_texts") else None
    os.utime(a, ns=(3_000_000_000_000_000_000, 3_000_000_000_000_000_000))
    await index(l0, l0.root)
    res = await settle(l0, l0.root)
    assert res["result"]["indexed"] == 0 and res["result"]["unchanged"] == 1
    if before is not None:
        assert len(l0.api.embedder.embedded_texts) == before
    assert {f["state"] for f in await files(l0)} == {"indexed"}


async def test_deleted_files_are_reported_and_removed_only_on_request(l0):
    write(l0.root / "fisica.md", TEXT_A); b = write(l0.root / "cucina.md", TEXT_B)
    await index(l0, l0.root); await settle(l0, l0.root)
    b.unlink()
    assert {f["path"].rsplit("/", 1)[-1]: f["state"] for f in await files(l0)}["cucina.md"] == "missing"
    assert (await plan(l0, l0.root)).json()["missing"] == 1
    await index(l0, l0.root); await settle(l0, l0.root)
    assert len(await files(l0)) == 2
    await index(l0, l0.root, remove_missing=True)
    assert (await settle(l0, l0.root))["result"]["removed"] == 1
    assert [f["path"].rsplit("/", 1)[-1] for f in await files(l0)] == ["fisica.md"]
    left = (await l0.client.post("/knowledge/workspace/search", json={"query": "carbonara guanciale"})).json()["results"]
    assert all(h["filename"] != "cucina.md" for h in left)


async def test_single_file_can_be_removed_from_the_index(l0):
    a = write(l0.root / "fisica.md", TEXT_A)
    await index(l0, a); await settle(l0, a)
    assert (await l0.client.delete("/knowledge/workspace/files", params={"path": str(a)})).status_code == 204
    assert await files(l0) == []
    assert (await l0.client.delete("/knowledge/workspace/files", params={"path": str(a)})).status_code == 404
    assert (await l0.client.post("/knowledge/workspace/search", json={"query": "Pitagora"})).json()["results"] == []


async def test_kill_switch_allowlist_and_owner_isolation(l0, tmp_path):
    write(l0.root / "fisica.md", TEXT_A)
    outside = tmp_path / "fuori"; outside.mkdir(); write(outside / "x.md", TEXT_B)
    assert (await plan(l0, outside)).status_code in (403, 422)
    await index(l0, l0.root); await settle(l0, l0.root)
    l0.state["user"] = "altro"
    assert await files(l0) == []
    assert (await l0.client.post("/knowledge/workspace/search", json={"query": "Pitagora"})).json()["results"] == []
    l0.state["user"] = "tester"
    l0.policy.set_blocked("filesystem", True)
    for call in (plan(l0, l0.root), index(l0, l0.root), l0.client.post("/knowledge/workspace/search", json={"query": "Pitagora"})):
        assert (await call).status_code == 423


async def test_workspace_chunks_never_appear_in_document_searches(l0):
    write(l0.root / "fisica.md", TEXT_A)
    await index(l0, l0.root); await settle(l0, l0.root)
    resp = await l0.client.post("/search", json={"query": "teorema di Pitagora"})
    assert resp.status_code == 200 and "fisica.md" not in resp.text


async def test_workspace_files_are_documents_for_studio_but_hidden_from_the_documents_list(l0):
    a = write(l0.root / "fisica.md", TEXT_A)
    await index(l0, l0.root); await settle(l0, l0.root)
    doc_id = (await files(l0))[0]["document_id"]
    assert (await l0.client.get("/documents")).json() == []                       # non è un documento caricato
    layers = {x["document_id"]: x for x in (await l0.client.get("/layers")).json()}
    assert layers[doc_id]["source_kind"] == "workspace" and layers[doc_id]["source_path"] == str(a)
    assert {x["layer"]: x["status"] for x in (await l0.client.get(f"/documents/{doc_id}/layers")).json()["layers"]}["L0"] == "ready"
    # Mappa/Digest/Grafo parlano di questo id come di qualunque documento
    assert (await l0.client.post(f"/documents/{doc_id}/enrich/estimate", json={"layers": ["L2"]})).status_code == 200


async def test_deleting_the_workspace_document_never_deletes_the_real_file(l0):
    a = write(l0.root / "fisica.md", TEXT_A)
    await index(l0, l0.root); await settle(l0, l0.root)
    doc_id = (await files(l0))[0]["document_id"]
    assert (await l0.client.delete(f"/documents/{doc_id}")).status_code == 204
    assert a.exists() and a.read_text() == TEXT_A
    assert await files(l0) == []


async def test_a_modified_file_turns_the_l0_badge_stale_everywhere_and_documents_reindex_refuses_it(l0):
    import os
    a = write(l0.root / "fisica.md", TEXT_A)
    await index(l0, l0.root); await settle(l0, l0.root)
    doc_id = (await files(l0))[0]["document_id"]
    write(a, TEXT_A + "\nAltro testo.\n"); os.utime(a, ns=(4_000_000_000_000_000_000,) * 2)
    assert (await files(l0))[0]["state"] == "stale"
    assert {x["layer"]: x["status"] for x in (await l0.client.get(f"/documents/{doc_id}/layers")).json()["layers"]}["L0"] == "stale"
    assert (await l0.client.post(f"/documents/{doc_id}/reindex")).status_code == 409
    await index(l0, l0.root); await settle(l0, l0.root)
    assert (await files(l0))[0]["state"] == "indexed"


async def test_windows_paths_are_shown_and_accepted_through_the_path_map(l0, monkeypatch):
    monkeypatch.setattr(l0.settings, "WORKSPACE_PATH_MAP", f"{l0.root}=C:\\Users\\te\\Progetti", raising=False)
    write(l0.root / "app" / "fisica.md", TEXT_A)
    p = (await l0.client.post("/knowledge/workspace/plan", json={"path": "C:\\Users\\te\\Progetti\\app"})).json()
    assert p["new"] == 1 and p["root_display"] == "C:\\Users\\te\\Progetti\\app"
    assert (await l0.client.post("/knowledge/workspace/index", json={"path": "c:/users/te/progetti/app"})).status_code == 202
    await settle(l0, l0.root / "app")
    f = (await files(l0))[0]
    assert f["display"] == "C:\\Users\\te\\Progetti\\app\\fisica.md" and f["path"].startswith(str(l0.root))
    browse = (await l0.client.get("/knowledge/browse", params={"path": "C:\\Users\\te\\Progetti"})).json()
    assert browse["display"] == "C:\\Users\\te\\Progetti" and browse["entries"][0]["display"] == "C:\\Users\\te\\Progetti\\app"
    hits = (await l0.client.post("/knowledge/workspace/search", json={"query": "Pitagora", "path": "C:\\Users\\te\\Progetti"})).json()["results"]
    assert hits and hits[0]["filename"] == "fisica.md"


async def test_workspace_files_chosen_by_hand_are_searchable_and_listed_for_the_chat_picker(l0):
    write(l0.root / "fisica.md", TEXT_A)
    await index(l0, l0.root); await settle(l0, l0.root)
    doc_id = (await files(l0))[0]["document_id"]
    listed = (await l0.client.get("/documents", params={"source": "workspace"})).json()
    assert [d["id"] for d in listed] == [doc_id] and listed[0]["source_kind"] == "workspace"
    assert (await l0.client.get("/documents")).json() == []
    chosen = (await l0.client.post("/search", json={"query": "teorema di Pitagora", "filters": {"doc_ids": [doc_id]}})).json()
    assert "fisica.md" in str(chosen)
    everything = await l0.client.post("/search", json={"query": "teorema di Pitagora"})
    assert "fisica.md" not in everything.text   # nelle ricerche «su tutto» restano fuori
