"""API /knowledge per le fonti workspace (Fase 7.2): allowlist, Kill Switch, hash, lotti con tetto condiviso."""
from __future__ import annotations

import asyncio
import os

import httpx
import pytest
import pytest_asyncio

from app.services import kg_indexer
from app.services.tool_policy import ToolPolicy
from tests.knowledge_support import fake_llm, kg_engine, kg_factory, kg_settings, ok_response  # noqa: F401
from tests.phase2_support import api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings  # noqa: F401
from tests.test_knowledge_api import clean_registry, indexed_doc, kg_api, start  # noqa: F401


@pytest_asyncio.fixture
async def wsapi(kg_api, tmp_path):
    from app.api.knowledge import get_policy
    from app.main import app

    root = tmp_path / "progetto"
    root.mkdir()
    policy = ToolPolicy(tmp_path / "policy.json", protected_paths=[])
    policy.add_root(str(root))
    app.dependency_overrides[get_policy] = lambda: policy
    kg_api.root, kg_api.policy = root, policy
    kg_api.real = os.path.realpath(root)
    return kg_api


def write(path, text="def f():\n    return 1\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


async def estimate(api, ref):
    return await api.client.post("/knowledge/estimate", json={"kind": "workspace", "ref": str(ref)})


async def index(api, ref, max_calls=50, consent=True, **extra):
    return await api.client.post("/knowledge/index", json={"kind": "workspace", "ref": str(ref), "consent": consent, "max_calls": max_calls, **extra})


async def settle(api, timeout=10.0):
    for _ in range(int(timeout / 0.02)):
        rows = (await api.client.get("/knowledge/sources")).json()
        idle = (await api.client.get("/knowledge/status")).json()["running_jobs"] == 0
        if rows and idle and all(r["status"] not in ("indexing", "pending") for r in rows):
            return {r["title"]: r for r in rows}
        await asyncio.sleep(0.02)
    raise AssertionError(rows)


# ------------------------------------------------------------------------------------- stima

async def test_estimate_a_folder_lists_files_states_and_costs_without_calling_the_model(wsapi):
    write(wsapi.root / "a.py"); write(wsapi.root / "docs" / "b.md", "# B\ntesto\n"); write(wsapi.root / "img.png", "x")
    resp = await estimate(wsapi, wsapi.root)
    assert resp.status_code == 200
    data = resp.json()
    assert data["kind"] == "workspace" and data["is_dir"] is True and data["path"] == wsapi.real
    assert [(f["title"], f["state"], f["calls"]) for f in data["files"]] == [("progetto/a.py", "new", 1), ("progetto/docs/b.md", "new", 1)]
    assert (data["to_index"], data["unchanged"], data["calls_estimate"], data["max_calls_suggested"]) == (2, 0, 2, 3)
    assert data["skipped"] == {"estensione non supportata": 1} and data["truncated"] is False and data["missing"] == []
    assert data["model"] == "jarvis-worker" and data["tokens_in_estimate"] > 0
    assert wsapi.llm.requests == []


async def test_estimate_a_single_file(wsapi):
    path = write(wsapi.root / "a.py")
    data = (await estimate(wsapi, path)).json()
    assert data["is_dir"] is False and [f["title"] for f in data["files"]] == ["progetto/a.py"]


# ------------------------------------------------------------------------ allowlist e Kill Switch

@pytest.mark.parametrize("make_ref", [
    lambda api: "/etc", lambda api: "/", lambda api: str(api.root / ".." / ".."),
    lambda api: str(api.root.parent / "altra"),
])
async def test_paths_outside_the_allowlist_are_refused_for_estimate_and_index(wsapi, make_ref):
    (wsapi.root.parent / "altra").mkdir(exist_ok=True)
    write(wsapi.root.parent / "altra" / "x.py")
    ref = make_ref(wsapi)
    assert (await estimate(wsapi, ref)).status_code == 403
    assert (await index(wsapi, ref)).status_code == 403
    assert wsapi.llm.requests == [] and (await wsapi.client.get("/knowledge/sources")).json() == []


async def test_sensitive_files_inside_the_root_are_refused_and_never_listed(wsapi):
    write(wsapi.root / ".env", "KEY=segreto"); write(wsapi.root / "ok.py")
    assert (await estimate(wsapi, wsapi.root / ".env")).status_code == 403
    listed = (await estimate(wsapi, wsapi.root)).json()
    assert [f["title"] for f in listed["files"]] == ["progetto/ok.py"] and listed["skipped"]["nome sensibile"] == 1


async def test_relative_and_windows_paths_are_rejected(wsapi):
    for ref in ("progetto/a.py", "C:\\Users\\Giovanni\\a.py"):
        assert (await estimate(wsapi, ref)).status_code == 422


async def test_kill_switch_blocks_estimate_and_index_with_423(wsapi):
    write(wsapi.root / "a.py")
    wsapi.policy.set_blocked("filesystem", True)
    for call in (estimate(wsapi, wsapi.root), index(wsapi, wsapi.root)):
        resp = await call
        assert resp.status_code == 423 and "Kill Switch FileSystem" in resp.json()["message"]
    assert wsapi.llm.requests == [] and (await wsapi.client.get("/knowledge/sources")).json() == []
    wsapi.policy.set_blocked("filesystem", False)
    assert (await estimate(wsapi, wsapi.root)).status_code == 200


async def test_kill_switch_does_not_block_cleanup_of_existing_data(wsapi):
    write(wsapi.root / "a.py")
    assert (await index(wsapi, wsapi.root)).status_code == 202
    rows = await settle(wsapi)
    (source,) = rows.values()
    wsapi.policy.set_blocked("filesystem", True)
    assert (await wsapi.client.get("/knowledge/sources")).status_code == 200
    assert (await wsapi.client.get(f"/knowledge/sources/{source['id']}")).status_code == 200
    assert (await wsapi.client.get("/knowledge/entities")).status_code == 200
    assert (await wsapi.client.delete(f"/knowledge/sources/{source['id']}")).status_code == 204


async def test_blocking_the_filesystem_mid_run_stops_the_batch_at_once(wsapi):
    for name in ("a.py", "b.py", "c.py"):
        write(wsapi.root / name, f"def {name[0]}():\n    return 1\n")

    async def gate():
        wsapi.policy.set_blocked("filesystem", True)   # l'utente preme il Kill Switch durante la prima richiesta

    wsapi.llm.gate = gate
    assert (await index(wsapi, wsapi.root)).status_code == 202
    rows = await settle(wsapi)
    assert len(wsapi.llm.requests) == 1
    states = {t: r["status"] for t, r in rows.items()}
    assert set(states.values()) == {"ready", "failed"} or set(states.values()) == {"failed"}
    detail = " ".join(r["detail"] or "" for r in rows.values())
    assert "Kill Switch FileSystem" in detail
    not_started = [r for r in rows.values() if "Non avviata" in (r["detail"] or "")]
    assert len(not_started) == 2


# ----------------------------------------------------------------------------- consenso e tetto

async def test_index_needs_consent_and_a_sufficient_cap(wsapi):
    write(wsapi.root / "a.py"); write(wsapi.root / "b.py", "x = 1\n")
    assert (await index(wsapi, wsapi.root, consent=False)).status_code == 400
    low = await index(wsapi, wsapi.root, max_calls=1)
    assert low.status_code == 409 and "sotto la stima" in low.json()["message"]
    assert wsapi.llm.requests == [] and (await wsapi.client.get("/knowledge/sources")).json() == []
    assert (await index(wsapi, wsapi.root, max_calls=2)).status_code == 202
    await settle(wsapi)


async def test_one_cap_is_shared_by_the_whole_folder(wsapi):
    for i in range(5):
        write(wsapi.root / f"f{i}.py", f"def f{i}():\n    return {i}\n")
    resp = await index(wsapi, wsapi.root, max_calls=5)
    assert resp.status_code == 202
    await settle(wsapi)
    assert len(wsapi.llm.requests) == 5
    # tetto ridotto sotto il bisogno reale (la stima scende grazie alla cache, ma qui le richieste falliscono)
    wsapi.llm.requests.clear()


async def test_budget_exhausted_midway_stops_the_remaining_files(wsapi):
    for i in range(4):
        write(wsapi.root / f"f{i}.py", f"def f{i}():\n    return {i}\n")
    wsapi.llm.script = lambda n, p: httpx.Response(500) if n <= 4 else None   # 500 consuma 2 tentativi a segmento: f0 e f1 esauriscono il tetto
    resp = await index(wsapi, wsapi.root, max_calls=4)
    assert resp.status_code == 202
    rows = await settle(wsapi)
    assert len(wsapi.llm.requests) == 4                      # mai oltre il tetto condiviso
    assert all(r["status"] == "failed" for r in rows.values())
    details = [r["detail"] for r in rows.values()]
    assert any("Tetto di 4 richieste" in d for d in details)
    assert sum("Non avviata" in d for d in details) == 2


# -------------------------------------------------------------------------- flusso e hash

async def test_folder_flow_then_second_run_does_nothing_and_changed_file_only_reindexes(wsapi):
    for name in ("a.py", "b.py", "c.md"):
        write(wsapi.root / name, f"contenuto di {name}\n")
    first = await index(wsapi, wsapi.root, max_calls=10)
    assert first.status_code == 202
    body = first.json()
    assert body["started"] is True and body["to_index"] == 3 and body["unchanged"] == 0 and body["removed"] == 0
    assert {s["status"] for s in body["sources"]} == {"pending"} and all(s["kind"] == "workspace" for s in body["sources"])
    rows = await settle(wsapi)
    assert {r["status"] for r in rows.values()} == {"ready"} and sum(r["llm_calls"] for r in rows.values()) == len(wsapi.llm.requests) == 3
    assert all(r["entity_count"] >= 2 for r in rows.values())
    assert any(e["name"] == "Teorema di Pitagora" for e in (await wsapi.client.get("/knowledge/entities")).json())

    sent = len(wsapi.llm.requests)
    again = await index(wsapi, wsapi.root, max_calls=1)
    assert again.status_code == 200 and again.json() == {"started": False, "to_index": 0, "unchanged": 3, "removed": 0, "sources": []}
    assert len(wsapi.llm.requests) == sent

    write(wsapi.root / "b.py", "contenuto NUOVO di b\n")
    est = (await estimate(wsapi, wsapi.root)).json()
    assert [(f["title"], f["state"]) for f in est["files"] if f["state"] != "unchanged"] == [("progetto/b.py", "changed")]
    assert (est["to_index"], est["unchanged"], est["calls_estimate"]) == (1, 2, 1)
    assert (await index(wsapi, wsapi.root, max_calls=1)).status_code == 202
    after = await settle(wsapi)
    assert len(wsapi.llm.requests) == sent + 1
    assert after["progetto/b.py"]["llm_calls"] == 1 and after["progetto/a.py"]["llm_calls"] == 1  # a.py: costo della prima volta, intatto


async def test_remove_missing_deletes_vanished_files_from_the_graph(wsapi):
    keep, gone = write(wsapi.root / "resta.py", "uno\n"), write(wsapi.root / "sparito.py", "due\n")
    assert (await index(wsapi, wsapi.root)).status_code == 202
    await settle(wsapi)
    os.remove(gone)
    report = (await estimate(wsapi, wsapi.root)).json()
    assert report["missing"] == [os.path.join(wsapi.real, "sparito.py")]
    plain = await index(wsapi, wsapi.root)                       # senza remove_missing non si tocca nulla
    assert plain.status_code == 200 and plain.json()["removed"] == 0
    assert len((await wsapi.client.get("/knowledge/sources")).json()) == 2
    cleaned = await index(wsapi, wsapi.root, remove_missing=True)
    assert cleaned.status_code == 200 and cleaned.json()["removed"] == 1 and cleaned.json()["started"] is False
    assert [s["title"] for s in (await wsapi.client.get("/knowledge/sources")).json()] == ["progetto/resta.py"]


async def test_remove_missing_is_refused_for_documents(wsapi):
    doc = await indexed_doc(wsapi.api)
    resp = await wsapi.client.post("/knowledge/index", json={"kind": "document", "ref": doc["id"], "consent": True, "max_calls": 50, "remove_missing": True})
    assert resp.status_code == 422


async def test_a_file_that_disappears_before_its_turn_fails_alone(wsapi):
    a, b, c = (write(wsapi.root / n, f"def {n[0]}():\n    pass\n") for n in ("a.py", "b.py", "c.py"))

    async def gate():
        if len(wsapi.llm.requests) == 1 and b.exists():
            os.remove(b)                                        # sparisce dopo la stima, prima del suo turno

    wsapi.llm.gate = gate
    assert (await index(wsapi, wsapi.root)).status_code == 202
    rows = await settle(wsapi)
    assert rows["progetto/a.py"]["status"] == "ready" and rows["progetto/c.py"]["status"] == "ready"
    assert rows["progetto/b.py"]["status"] == "failed" and "non trovato" in rows["progetto/b.py"]["detail"]


async def test_a_fatal_error_stops_the_whole_batch(wsapi):
    for n in ("a.py", "b.py", "c.py"):
        write(wsapi.root / n, f"def {n[0]}():\n    pass\n")
    wsapi.llm.script = lambda n, p: httpx.Response(401)
    assert (await index(wsapi, wsapi.root)).status_code == 202
    rows = await settle(wsapi)
    assert len(wsapi.llm.requests) == 1
    assert all(r["status"] == "failed" for r in rows.values())
    assert sum("chiave API" in r["detail"] for r in rows.values()) == 3   # 1 vera + 2 «Non avviata: …chiave API…»
    assert sum("Non avviata" in r["detail"] for r in rows.values()) == 2


# ------------------------------------------------------------------ concorrenza e annullamento

async def test_second_batch_is_refused_while_one_runs_and_members_cannot_be_deleted(wsapi):
    for n in ("a.py", "b.py"):
        write(wsapi.root / n, f"def {n[0]}():\n    pass\n")
    release = asyncio.Event()

    async def gate():
        await release.wait()

    wsapi.llm.gate = gate
    assert (await index(wsapi, wsapi.root)).status_code == 202
    other = await index(wsapi, wsapi.root / "a.py")
    assert other.status_code == 409 and "già in indicizzazione" in other.json()["message"]
    (a,) = [s for s in (await wsapi.client.get("/knowledge/sources")).json() if s["title"].endswith("a.py")]
    assert (await wsapi.client.delete(f"/knowledge/sources/{a['id']}")).status_code == 409
    assert (await wsapi.client.get("/knowledge/status")).json()["running_jobs"] == 1
    release.set()
    await settle(wsapi)
    assert (await wsapi.client.get("/knowledge/status")).json()["running_jobs"] == 0


async def test_cancelling_any_member_cancels_the_whole_batch(wsapi):
    for n in ("a.py", "b.py", "c.py"):
        write(wsapi.root / n, f"def {n[0]}():\n    pass\n")
    started = asyncio.Event()

    async def gate():
        started.set()
        await asyncio.sleep(30)

    wsapi.llm.gate = gate
    assert (await index(wsapi, wsapi.root)).status_code == 202
    await asyncio.wait_for(started.wait(), 5)
    pending = [s for s in (await wsapi.client.get("/knowledge/sources")).json() if s["status"] == "pending"]
    assert len(pending) == 2
    assert (await wsapi.client.post(f"/knowledge/sources/{pending[0]['id']}/cancel")).status_code == 204
    rows = await settle(wsapi)
    assert {r["status"] for r in rows.values()} == {"cancelled"}
    assert sum("prima di iniziare" in r["detail"] for r in rows.values()) == 2
    assert (await wsapi.client.get("/knowledge/status")).json()["running_jobs"] == 0


async def test_workspace_data_is_private_per_user(wsapi):
    write(wsapi.root / "a.py")
    assert (await index(wsapi, wsapi.root)).status_code == 202
    await settle(wsapi)
    wsapi.state["user"] = "altro"
    assert (await wsapi.client.get("/knowledge/sources")).json() == []
    assert (await estimate(wsapi, wsapi.root)).json()["files"][0]["state"] == "new"   # per «altro» il file non è indicizzato


async def test_empty_folder_and_unsupported_only_folder_start_nothing(wsapi):
    write(wsapi.root / "foto.png", "x")
    resp = await index(wsapi, wsapi.root)
    assert resp.status_code == 200 and resp.json() == {"started": False, "to_index": 0, "unchanged": 0, "removed": 0, "sources": []}
    assert (await wsapi.client.get("/knowledge/status")).json()["running_jobs"] == 0


# ------------------------------------------------------------------------------------- esplora file

async def browse(api, path=""):
    return await api.client.get("/knowledge/browse", params={"path": str(path)})


async def test_browse_without_path_lists_the_authorized_roots(wsapi):
    data = (await browse(wsapi)).json()
    assert data["is_root"] is True and data["parent"] is None
    assert [e["path"] for e in data["entries"]] == [wsapi.real] and data["entries"][0]["kind"] == "dir"


async def test_browse_lists_folders_first_and_hides_links_sensitive_and_ignored(wsapi):
    write(wsapi.root / "src" / "a.py"); write(wsapi.root / "z.md", "# z\n"); write(wsapi.root / "img.png", "x")
    write(wsapi.root / ".env", "S=1"); write(wsapi.root / "node_modules" / "m.js", "1"); write(wsapi.root / ".git" / "config", "x")
    os.symlink(wsapi.root / "z.md", wsapi.root / "link.md")
    data = (await browse(wsapi, wsapi.real)).json()
    assert [(e["name"], e["kind"], e["indexable"]) for e in data["entries"]] == [("src", "dir", True), ("img.png", "file", False), ("z.md", "file", True)]
    assert data["parent"] == "" and data["is_root"] is False
    sub = (await browse(wsapi, wsapi.real + "/src")).json()
    assert sub["parent"] == wsapi.real and [e["name"] for e in sub["entries"]] == ["a.py"]


async def test_browse_refuses_outside_the_allowlist_traversal_and_kill_switch(wsapi, tmp_path):
    outside = tmp_path / "fuori"; outside.mkdir()
    assert (await browse(wsapi, outside)).status_code == 403
    assert (await browse(wsapi, wsapi.real + "/../fuori")).status_code == 403
    assert (await browse(wsapi, wsapi.real + "/nonesiste")).status_code == 404
    wsapi.policy.set_blocked("filesystem", True)
    assert (await browse(wsapi)).status_code == 423


async def test_browse_of_a_file_opens_its_folder(wsapi):
    f = write(wsapi.root / "src" / "a.py"); write(wsapi.root / "src" / "b.py")
    data = (await browse(wsapi, f)).json()
    assert data["path"] == wsapi.real + "/src" and [e["name"] for e in data["entries"]] == ["a.py", "b.py"]
    assert data["parent"] == wsapi.real
    top = write(wsapi.root / "t.py")
    assert (await browse(wsapi, top)).json()["path"] == wsapi.real
