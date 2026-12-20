"""Documenti scelti per chat: persistenza, regola severa 'nessuna scelta = nessuna ricerca', search_all."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.models import database_models as dm
from app.services import chat_documents
from tests.phase2_support import *  # noqa: F401,F403
from tests.test_completions_context import ask, events, make_chat, omni  # noqa: F401


pytestmark = pytest.mark.asyncio


async def _doc_id(api, filename="dispensa.pdf"):
    """Carica un PDF con contenuto proprio (lo stesso contenuto due volte darebbe 409) e ne restituisce l'id."""
    from tests.pdf_factory import make_pdf

    data = make_pdf([[f"La derivata di {filename} misura la variazione istantanea.",
                      f"Il limite del rapporto incrementale in {filename} definisce la derivata."]])
    resp = await upload(api, data, filename=filename)
    assert resp.status_code == 200, resp.text
    created = next(e for e in parse_sse(resp.text) if e.get("event") == "document_created")
    return created["document"]["id"]


# ------------------------------------------------------------------ servizio

def test_load_selection_distinguishes_never_chosen_from_empty_and_survives_garbage():
    assert chat_documents.load_selection(None) is None
    assert chat_documents.load_selection("[]") == []
    assert chat_documents.load_selection('["a","b","a"]') == ["a", "b"]
    for bad in ("non json", '{"a":1}', "7"):
        assert chat_documents.load_selection(bad) == []


def test_effective_doc_ids_rules():
    eff = chat_documents.effective_doc_ids
    assert eff(request_ids=None, chat_raw=None, search_all=False) == []            # mai scelto: niente ricerca
    assert eff(request_ids=None, chat_raw="[]", search_all=False) == []
    assert eff(request_ids=None, chat_raw='["a"]', search_all=False) == ["a"]
    assert eff(request_ids=["b", "b"], chat_raw='["a"]', search_all=False) == ["b"]  # la richiesta batte la scelta
    assert eff(request_ids=None, chat_raw='["a"]', search_all=True) is None          # ricerca globale esplicita
    assert eff(request_ids=None, chat_raw=None, search_all=True) is None


# ------------------------------------------------------------------ completions

class _Spy:
    """Conta le chiamate di embedding e di ricerca per provare che senza scelta non si calcola nulla."""

    def __init__(self, monkeypatch):
        from app.api import completions
        self.calls = 0
        real = completions.build_context

        async def spy(**kw):
            if kw["use_documents"]:
                self.calls += 1
            return await real(**kw)

        monkeypatch.setattr(completions, "build_context", spy)


async def test_no_selection_means_no_search_no_documents_block_and_a_skipped_event(api, omni, monkeypatch):
    await _doc_id(api)
    spy = _Spy(monkeypatch)
    embedder_calls = []
    from app.services import search as search_mod
    real_hybrid = search_mod.hybrid_search

    async def counting(**kw):
        embedder_calls.append(kw["query"])
        return await real_hybrid(**kw)

    monkeypatch.setattr("app.services.context.hybrid_search", counting)
    chat = await make_chat(api)
    sse = await ask(api, "Parlami della derivata", chat_id=chat.id)
    assert spy.calls == 0 and embedder_calls == []
    assert events(sse, "sources") == [] and events(sse, "no_relevant_documents") == []
    assert events(sse, "documents_skipped") == [{"event": "documents_skipped", "reason": "no_documents_selected"}]
    system = omni.streams[0]["messages"][0]["content"]
    assert "Passaggi dai documenti" not in system            # niente passaggi: i token di contesto restano risparmiati
    assert "NON hai accesso ai suoi documenti" in system     # ma il modello sa di non poter inventare i file


async def test_choosing_documents_persists_and_turns_search_on(api, omni):
    doc = await _doc_id(api)
    chat = await make_chat(api)
    put = await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [doc, doc]})
    assert put.status_code == 200
    assert put.json()["doc_ids"] == [doc] and put.json()["searching"] is True
    assert put.json()["documents"][0]["filename"] == "dispensa.pdf"

    sse = await ask(api, "Parlami della derivata", chat_id=chat.id)                 # nessun parametro: vale la scelta salvata
    assert events(sse, "sources") and events(sse, "documents_skipped") == []
    assert (await api.client.get(f"/chats/{chat.id}")).json()["doc_ids"] == [doc]
    assert (await api.client.get(f"/chats/{chat.id}/documents")).json()["doc_ids"] == [doc]


async def test_selection_limits_the_search_to_the_chosen_files(api, omni):
    wanted = await _doc_id(api, "uno.pdf")
    await _doc_id(api, "due.pdf")
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [wanted]})
    sse = await ask(api, "Parlami della derivata", chat_id=chat.id)
    assert {s["filename"] for s in events(sse, "sources")[0]["sources"]} == {"uno.pdf"}


async def test_empty_list_turns_search_off_again(api, omni):
    doc = await _doc_id(api)
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [doc]})
    cleared = await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": []})
    assert cleared.json()["searching"] is False
    sse = await ask(api, "Parlami della derivata", chat_id=chat.id)
    assert events(sse, "sources") == [] and events(sse, "documents_skipped")


async def test_search_all_bypasses_the_selection_for_one_request_without_saving_anything(api, omni):
    await _doc_id(api, "uno.pdf")
    await _doc_id(api, "due.pdf")
    chat = await make_chat(api)
    sse = await ask(api, "Parlami della derivata", chat_id=chat.id, search_all=True)
    assert events(sse, "sources") and events(sse, "documents_skipped") == []
    assert (await api.client.get(f"/chats/{chat.id}/documents")).json()["doc_ids"] == []   # niente di salvato


async def test_use_documents_false_still_wins_over_search_all_and_selection(api, omni):
    doc = await _doc_id(api)
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [doc]})
    sse = await ask(api, "derivata", chat_id=chat.id, use_documents=False, search_all=True)
    assert events(sse, "sources") == [] and events(sse, "documents_skipped") == []


async def test_first_question_with_doc_ids_saves_them_for_the_new_chat(api, omni):
    doc = await _doc_id(api)
    sse = await ask(api, "Parlami della derivata", doc_filters={"doc_ids": [doc]})
    chat_id = events(sse, "session_ready")[0]["chat_id"]
    assert (await api.client.get(f"/chats/{chat_id}/documents")).json()["doc_ids"] == [doc]
    again = await ask(api, "e ancora la derivata", chat_id=chat_id)
    assert events(again, "sources")


async def test_request_doc_ids_override_without_overwriting_the_saved_choice(api, omni):
    one = await _doc_id(api, "uno.pdf")
    two = await _doc_id(api, "due.pdf")
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [one]})
    sse = await ask(api, "Parlami della derivata", chat_id=chat.id, doc_filters={"doc_ids": [two]})
    assert {s["filename"] for s in events(sse, "sources")[0]["sources"]} == {"due.pdf"}
    assert (await api.client.get(f"/chats/{chat.id}/documents")).json()["doc_ids"] == [one]


# ------------------------------------------------------------------ endpoint

async def test_put_rejects_unknown_documents_and_other_users_documents(api, session_factory, tmp_path):
    chat = await make_chat(api)
    resp = await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": ["non-esiste"]})
    assert resp.status_code == 422 and "non-esiste" in resp.json()["message"]
    async with api.factory() as s:
        other = (await s.execute(select(dm.User).where(dm.User.username == "altro"))).scalars().one()
    foreign = await create_document(session_factory, tmp_path, b"%PDF-altrui", other.id, filename="altrui.pdf")
    assert (await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [foreign.id]})).status_code == 422
    assert (await api.client.get("/chats/inesistente/documents")).status_code == 404


async def test_deleted_documents_are_pruned_from_the_selection_on_read(api, omni):
    keep = await _doc_id(api, "uno.pdf")
    gone = await _doc_id(api, "due.pdf")
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [keep, gone]})
    assert (await api.client.delete(f"/documents/{gone}")).status_code in (200, 204)
    got = (await api.client.get(f"/chats/{chat.id}/documents")).json()
    assert got["doc_ids"] == [keep] and got["removed_ids"] == [gone]
    async with api.factory() as s:
        raw = (await s.execute(select(dm.ChatSession.selected_doc_ids).where(dm.ChatSession.id == chat.id))).scalar_one()
    assert json.loads(raw) == [keep]
    assert (await api.client.get(f"/chats/{chat.id}/documents")).json()["removed_ids"] == []


async def test_deleting_the_only_chosen_document_leaves_the_chat_without_search(api, omni):
    doc = await _doc_id(api)
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [doc]})
    await api.client.delete(f"/documents/{doc}")
    sse = await ask(api, "Parlami della derivata", chat_id=chat.id)
    assert events(sse, "sources") == []
