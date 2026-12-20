"""Digest di Studio: stima, consenso, tetto, esecuzione in background, anteprima, Kill Switch, isolamento e lettura da parte dell'Agente."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.api import studio_digest
from app.services import digest as dg
from tests.knowledge_support import fake_llm, kg_engine, kg_factory, kg_settings  # noqa: F401
from tests.phase2_support import api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings  # noqa: F401
from tests.test_knowledge_api import clean_registry, indexed_doc, kg_api  # noqa: F401
from tests.test_knowledge_workspace import write, wsapi  # noqa: F401


class FakeLlm:
    calls: list = []
    fail = False
    gate: asyncio.Event | None = None

    def __init__(self, settings, transport=None):
        pass

    async def complete(self, messages, model, max_tokens=None):
        FakeLlm.calls.append(model)
        if FakeLlm.gate is not None:
            await FakeLlm.gate.wait()
        if FakeLlm.fail:
            raise RuntimeError("boom")
        return SimpleNamespace(text="Riassunto del file.")

    async def aclose(self):
        pass


@pytest.fixture
def dgapi(wsapi, monkeypatch, tmp_path):
    import app.services.agent as agent_mod

    FakeLlm.calls, FakeLlm.fail, FakeLlm.gate = [], False, None
    monkeypatch.setattr(agent_mod, "OmniRouteLlm", FakeLlm)
    store = dg.DigestStore(str(tmp_path / "digests"))
    from app.main import app
    app.dependency_overrides[studio_digest.get_store] = lambda: store
    wsapi.store = store
    monkeypatch.setattr(studio_digest, "get_settings", lambda: wsapi.settings)
    studio_digest._JOBS.clear()
    yield wsapi
    app.dependency_overrides.pop(studio_digest.get_store, None)


async def est(api, path):
    return await api.client.post("/knowledge/digest/estimate", json={"path": str(path)})


async def run(api, path, max_calls=50, consent=True, **extra):
    return await api.client.post("/knowledge/digest/run", json={"path": str(path), "consent": consent, "max_calls": max_calls, **extra})


async def settle(api, path, timeout=10.0):
    for _ in range(int(timeout / 0.02)):
        data = (await api.client.get("/knowledge/digest", params={"path": str(path)})).json()
        if not data["running"]:
            return data
        await asyncio.sleep(0.02)
    raise AssertionError("Digest ancora in corso")


async def test_estimate_has_no_model_calls_and_reports_cost_and_coverage(dgapi):
    write(dgapi.root / "a.py"); write(dgapi.root / "b.md", "# B\n")
    data = (await est(dgapi, dgapi.root)).json()
    assert (data["to_do"], data["calls_estimate"], data["max_calls_suggested"]) == (2, 2, 3)
    assert data["coverage"]["digested"] == 0 and data["tokens_in_estimate"] > 0 and data["running"] is False
    assert FakeLlm.calls == []


async def test_run_needs_consent_and_a_sufficient_cap(dgapi):
    write(dgapi.root / "a.py"); write(dgapi.root / "b.md", "# B\n")
    assert (await run(dgapi, dgapi.root, consent=False)).status_code == 400
    low = await run(dgapi, dgapi.root, max_calls=1)
    assert low.status_code == 409 and "tetto" in low.text
    assert FakeLlm.calls == []


async def test_run_generates_summaries_then_shows_preview_and_full_coverage(dgapi):
    write(dgapi.root / "a.py"); write(dgapi.root / "b.md", "# B\n")
    resp = await run(dgapi, dgapi.root)
    assert resp.status_code == 202 and resp.json()["started"] is True
    data = await settle(dgapi, dgapi.root)
    assert data["coverage"]["digested"] == 2 and data["coverage"]["percent"] == 100.0 and data["to_do"] == 0
    assert {i["state"] for i in data["items"]} == {"aggiornato"} and data["items"][0]["preview"] == "Riassunto del file."
    assert len(FakeLlm.calls) == 2
    again = await run(dgapi, dgapi.root)          # tutto aggiornato: nessun costo, nessun lavoro
    assert again.status_code == 202 and again.json()["started"] is False and len(FakeLlm.calls) == 2


async def test_changed_file_is_flagged_and_only_it_is_redone(dgapi):
    a = write(dgapi.root / "a.py"); write(dgapi.root / "b.md", "# B\n")
    await run(dgapi, dgapi.root); await settle(dgapi, dgapi.root)
    write(dgapi.root / "a.py", "def f():\n    return 2\n")
    data = (await est(dgapi, dgapi.root)).json()
    assert data["to_do"] == 1 and data["coverage"]["stale_count"] == 1
    await run(dgapi, dgapi.root); await settle(dgapi, dgapi.root)
    assert len(FakeLlm.calls) == 3


async def test_model_errors_are_reported_per_file_and_do_not_lose_the_run(dgapi):
    write(dgapi.root / "a.py")
    FakeLlm.fail = True
    await run(dgapi, dgapi.root)
    data = await settle(dgapi, dgapi.root)
    assert data["coverage"]["failed_count"] == 1 and data["items"][0]["state"] == "errore" and data["items"][0]["error"]


async def test_a_running_digest_can_be_cancelled_and_a_second_one_is_refused(dgapi):
    write(dgapi.root / "a.py")
    FakeLlm.gate = asyncio.Event()
    assert (await run(dgapi, dgapi.root)).status_code == 202
    await asyncio.sleep(0.05)
    assert (await run(dgapi, dgapi.root)).status_code == 409
    assert (await dgapi.client.post("/knowledge/digest/cancel", json={"path": str(dgapi.root)})).status_code == 204
    data = await settle(dgapi, dgapi.root)
    assert data["coverage"]["digested"] == 0
    assert (await dgapi.client.post("/knowledge/digest/cancel", json={"path": str(dgapi.root)})).status_code == 409


async def test_filesystem_kill_switch_and_allowlist_are_enforced(dgapi, tmp_path):
    write(dgapi.root / "a.py")
    outside = tmp_path / "fuori"; outside.mkdir(); write(outside / "x.py")
    assert (await est(dgapi, outside)).status_code in (403, 422)
    dgapi.policy.set_blocked("filesystem", True)
    assert (await est(dgapi, dgapi.root)).status_code == 423
    assert (await run(dgapi, dgapi.root)).status_code == 423
    assert FakeLlm.calls == []


async def test_agent_reads_studio_digests_with_digest_read(dgapi):
    from app.services import local_tools as lt
    write(dgapi.root / "a.py")
    await run(dgapi, dgapi.root); await settle(dgapi, dgapi.root)
    rt = SimpleNamespace(digests=dgapi.store, settings=SimpleNamespace(AGENT_RESULT_MAX_CHARS=20000))
    ctx = SimpleNamespace(actor="tester", chat_id="c1")
    args = lt.DigestReadArgs(path=str(dgapi.real), studio=True)
    out = await lt._handle_digest_read(rt, args, ctx)
    d = out.data
    assert d["total"] == 1 and d["digests"][0]["summary"] == "Riassunto del file." and d["coverage"] is None
    other = SimpleNamespace(actor="altro", chat_id="c1")
    with pytest.raises(lt.ToolRefusal):
        await lt._handle_digest_read(rt, args, other)


async def test_kill_switch_engaged_mid_run_stops_every_model_call(dgapi):
    from app.core.config import get_settings
    s = get_settings()
    path = str(dgapi.root / "a.py")
    studio_digest._JOBS["k"] = None
    await studio_digest._job("k", "tester", {path: "def f(): pass\n"}, dgapi.store, s, False, guard=lambda: True)
    assert FakeLlm.calls == []
    entry = dgapi.store.all(dg.studio_key("tester"))[path]
    assert entry["status"] == "error" and "Kill Switch" in entry["error"]


# ------------------------------------------------------------------------------------------------ documenti caricati

async def _md_doc(api, text="# Titolo\n\nContenuto del documento di prova.\n", name="nota.md"):
    from tests.phase2_support import parse_sse, upload

    events = parse_sse((await upload(api, text.encode("utf-8"), filename=name)).text)
    assert events[-1]["event"] == "done", events[-1]
    return events[-1]["document"]


async def test_digest_of_an_uploaded_md_document(dgapi):
    doc = await _md_doc(dgapi)
    path = f"doc:{doc['id']}"
    e = await est(dgapi, path)
    assert e.status_code == 200 and e.json()["path"] == path and e.json()["to_do"] == 1 and not FakeLlm.calls
    assert (await run(dgapi, path)).json()["started"] is True
    data = await settle(dgapi, path)
    assert data["coverage"]["digested"] == 1 and data["items"][0]["path"] == path
    assert data["items"][0]["preview"] == "Riassunto del file." and len(FakeLlm.calls) == 1


async def test_digest_of_an_uploaded_pdf_uses_the_indexed_pages(dgapi):
    from tests.test_knowledge_api import indexed_doc, long_pdf

    doc = await indexed_doc(dgapi, long_pdf(2))
    path = f"doc:{doc['id']}"
    assert (await run(dgapi, path)).status_code == 202
    data = await settle(dgapi, path)
    assert data["coverage"]["digested"] == 1


async def test_digest_documents_lists_the_uploaded_documents_that_have_a_digest(dgapi):
    doc = await _md_doc(dgapi)
    path = f"doc:{doc['id']}"
    assert (await dgapi.client.get("/knowledge/digest/documents")).json() == {"done": [], "running": []}
    assert (await run(dgapi, path)).status_code == 202
    await settle(dgapi, path)
    assert (await dgapi.client.get("/knowledge/digest/documents")).json() == {"done": [doc["id"]], "running": []}


async def test_digest_of_a_document_needs_no_filesystem_switch_and_checks_the_owner(dgapi):
    doc = await _md_doc(dgapi)
    dgapi.policy.set_blocked("filesystem", True) if hasattr(dgapi, "policy") else None
    assert (await est(dgapi, f"doc:{doc['id']}")).status_code == 200
    assert (await est(dgapi, "doc:non-esiste")).status_code == 404


async def test_digest_of_a_workspace_md_file_works(dgapi):
    write(dgapi.root / "note.md", "# Note\n\nTesto di prova per il riassunto.\n")
    assert (await run(dgapi, dgapi.root / "note.md")).status_code == 202
    data = await settle(dgapi, dgapi.root / "note.md")
    assert data["coverage"]["digested"] == 1
