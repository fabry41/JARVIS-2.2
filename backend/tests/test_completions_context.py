"""POST /chat/completions con il Context Window Builder: memoria, documenti, fonti, guasti."""
import json

import httpx
import pytest
from sqlalchemy import select

from app.models import database_models as dm
from app.services.embeddings import EmbeddingError
from app.services.session_memory import SessionMemory, dump_memory
from tests.pdf_factory import sample_pdf
from tests.phase2_support import (  # noqa: F401
    api, db_engine, fake_embedder, parse_sse, qdrant_store, session_factory, test_settings, upload,
)

pytestmark = pytest.mark.asyncio

REAL_CLIENT = httpx.AsyncClient


class OmniRoute:
    """OmniRoute finto: registra le richieste e risponde con uno stream o con un errore."""

    def __init__(self):
        self.streams: list[dict] = []
        self.status = 200
        self.tokens = ["Il primo giorno ", "è il 25 [1]."]

    def handler(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        if payload.get("stream") is False:      # auto-naming del titolo
            return httpx.Response(200, json={"choices": [{"message": {"content": "Titolo di prova"}}]})
        self.streams.append(payload)
        if self.status == "unreachable":
            raise httpx.ConnectError("rete assente")
        if self.status != 200:
            return httpx.Response(self.status, text="errore")
        body = "".join(f"data: {json.dumps({'choices': [{'delta': {'content': t}}]})}\n\n" for t in self.tokens)
        return httpx.Response(200, content=(body + "data: [DONE]\n\n").encode(),
                              headers={"content-type": "text/event-stream"})


@pytest.fixture
def omni(monkeypatch, test_settings):
    from app.api import completions

    test_settings.CONTEXT_DOC_TOP_K = 3
    fake = OmniRoute()
    monkeypatch.setattr(completions, "get_settings", lambda: test_settings)
    monkeypatch.setattr(
        completions.httpx, "AsyncClient",
        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(fake.handler), **{k: v for k, v in kw.items() if k != "transport"}),
    )
    return fake


async def make_chat(api, memory=None, history=()):
    async with api.factory() as s:
        user = (await s.execute(select(dm.User).where(dm.User.username == "tester"))).scalars().one()
        chat = dm.ChatSession(user_id=user.id, title="Chat esistente")
        if memory is not None:
            chat.session_memory = memory
        s.add(chat)
        await s.flush()
        for i, (role, content) in enumerate(history):
            s.add(dm.ChatMessage(chat_id=chat.id, role=role, content=content,
                                 created_at=dm._utcnow().replace(microsecond=i)))
        await s.commit()
        await s.refresh(chat)
        return chat


async def ask(api, text="derivata", chat_id=None, **extra):
    body = {"chat_id": chat_id, "model": "auto", "messages": [{"role": "user", "content": text}], **extra}
    resp = await api.client.post("/chat/completions", json=body)
    assert resp.status_code == 200
    return parse_sse_lenient(resp.text)


def parse_sse_lenient(text):
    """Come parse_sse, ma ignora il marcatore finale [DONE] che non è JSON."""
    return [json.loads(b[len("data: "):]) for b in text.split("\n\n") if b.startswith("data: ") and b != "data: [DONE]"]


def events(sse, name):
    return [e for e in sse if e.get("event") == name]


async def stored(api, chat_id):
    async with api.factory() as s:
        rows = (await s.execute(select(dm.ChatMessage).where(dm.ChatMessage.chat_id == chat_id)
                                .order_by(dm.ChatMessage.created_at, dm.ChatMessage.role.desc()))).scalars().all()
        return list(rows)


async def test_payload_contains_memory_documents_last_n_history_and_new_message(api, omni):
    assert (await upload(api, sample_pdf())).status_code in (200, 201, 202)
    api.settings.CONTEXT_LAST_MESSAGES = 2
    memory = dump_memory(SessionMemory(decisioni=["usiamo fastembed"], vincoli=["porta 8000"]))
    chat = await make_chat(api, memory=memory, history=[("user", "vecchio1"), ("assistant", "vecchio2"),
                                                          ("user", "recente1"), ("assistant", "recente2")])
    await ask(api, "Dimmi della derivata", chat_id=chat.id, search_all=True)
    sent = omni.streams[0]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert [m["content"] for m in sent[1:]] == ["recente1", "recente2", "Dimmi della derivata"]     # i vecchi restano solo nella memoria
    system = sent[0]["content"]
    assert "- usiamo fastembed" in system and "- porta 8000" in system
    assert "[1] dispensa.pdf, pagina" in system and "cita la fonte con [N]" in system


async def test_sources_event_is_streamed_before_tokens_and_persisted_with_the_answer(api, omni):
    await upload(api, sample_pdf())
    sse = await ask(api, "Parlami della derivata", search_all=True)
    kinds = [("event", e["event"]) if "event" in e else ("tok", None) for e in sse]
    assert kinds[0] == ("event", "session_ready") and kinds[1] == ("event", "sources")
    sources = events(sse, "sources")[0]["sources"]
    assert 1 <= len(sources) <= 3 and sources[0]["n"] == 1 and sources[0]["filename"] == "dispensa.pdf"
    assert {"doc_id", "pagina", "chunk_index", "text", "similarity"} <= set(sources[0])

    chat_id = events(sse, "session_ready")[0]["chat_id"]
    rows = await stored(api, chat_id)
    assistant = next(r for r in rows if r.role == "assistant")
    assert json.loads(assistant.sources)[0]["n"] == 1 and next(r for r in rows if r.role == "user").sources is None
    detail = (await api.client.get(f"/chats/{chat_id}")).json()
    assert detail["messages"][-1]["sources"][0]["filename"] == "dispensa.pdf" or detail["messages"][0]["sources"]


async def test_no_documents_means_no_embedding_work_and_no_sources(api, omni):
    sse = await ask(api, "ciao, come stai?")
    assert api.embedder.queries == [] and events(sse, "sources") == []
    system = omni.streams[0]["messages"][0]["content"]
    assert system.startswith("Sei JARVIS") and "Passaggi dai documenti" not in system
    assert "NON hai accesso ai suoi documenti" in system                 # nota breve: il modello non deve inventare i file
    rows = await stored(api, events(sse, "session_ready")[0]["chat_id"])
    assert all(r.sources is None for r in rows)


async def test_use_documents_false_skips_the_search(api, omni):
    await upload(api, sample_pdf())
    api.embedder.queries.clear()
    sse = await ask(api, "derivata", use_documents=False)
    assert api.embedder.queries == [] and events(sse, "sources") == []


async def test_threshold_override_that_nothing_passes_tells_the_model_the_answer_is_not_in_the_documents(api, omni):
    await upload(api, sample_pdf())
    sse = await ask(api, "derivata", min_similarity=1.0, search_all=True)
    assert events(sse, "sources") == [] and "Nessun passaggio" in omni.streams[0]["messages"][0]["content"]


async def test_search_failure_is_reported_but_the_chat_still_answers(api, omni):
    await upload(api, sample_pdf())
    api.embedder.error = EmbeddingError("modello non caricato")
    sse = await ask(api, "derivata", search_all=True)
    unavailable = events(sse, "documents_unavailable")
    assert len(unavailable) == 1 and "modello non caricato" in unavailable[0]["detail"]
    assert events(sse, "sources") == [] and any("choices" in e for e in sse)
    rows = await stored(api, events(sse, "session_ready")[0]["chat_id"])
    assert [r.role for r in rows] == ["user", "assistant"] and rows[1].content.startswith("Il primo giorno")


async def test_error_message_is_saved_without_sources(api, omni):
    await upload(api, sample_pdf())
    omni.status = "unreachable"
    sse = await ask(api, "derivata", search_all=True)
    assert events(sse, "sources")                     # le fonti sono state mostrate prima dell'errore…
    rows = await stored(api, events(sse, "session_ready")[0]["chat_id"])
    assert "OmniRoute non raggiungibile" in rows[1].content and rows[1].sources is None     # …ma non si salvano su un messaggio d'errore


async def test_short_follow_up_searches_with_the_previous_question(api, omni):
    await upload(api, sample_pdf())
    chat = await make_chat(api, history=[("user", "Parlami del teorema fondamentale del calcolo"), ("assistant", "Certo.")])
    api.embedder.queries.clear()
    await ask(api, "e un esempio?", chat_id=chat.id, search_all=True)
    assert api.embedder.queries[0] == "Parlami del teorema fondamentale del calcolo e un esempio?"
    assert "Parlami del teorema fondamentale del calcolo" in api.embedder.queries


async def test_doc_filters_restrict_the_documents_consulted(api, omni):
    await upload(api, sample_pdf())
    sse = await ask(api, "derivata", doc_filters={"doc_ids": ["non-esiste"]})
    assert events(sse, "sources") == [] and api.embedder.queries == []


async def test_custom_system_prompt_is_kept_at_the_start_of_the_system_message(api, omni):
    await ask(api, "ciao", system_prompt="Sei un tutor di analisi.")
    assert omni.streams[0]["messages"][0]["content"].startswith("Sei un tutor di analisi.")


async def test_existing_behaviour_is_preserved_messages_are_saved_and_title_generated(api, omni):
    sse = await ask(api, "Spiegami le derivate in breve", search_all=True)
    chat_id = events(sse, "session_ready")[0]["chat_id"]
    rows = await stored(api, chat_id)
    assert [(r.role, r.content[:5]) for r in rows] == [("user", "Spieg"), ("assistant", "Il pr")]
    async with api.factory() as s:
        assert (await s.get(dm.ChatSession, chat_id)).title == "Titolo di prova"


async def test_nothing_above_threshold_emits_no_relevant_documents_with_best_similarity_and_threshold(api, omni):
    await upload(api, sample_pdf())
    sse = await ask(api, "derivata", min_similarity=1.0, search_all=True)
    ev = events(sse, "no_relevant_documents")
    assert len(ev) == 1 and ev[0]["threshold"] == 1.0
    assert ev[0]["best_similarity"] is not None and ev[0]["best_similarity"] < 1.0
    assert "NON inventarle" in omni.streams[0]["messages"][0]["content"]


async def test_no_relevant_documents_event_is_absent_when_sources_are_found(api, omni):
    await upload(api, sample_pdf())
    sse = await ask(api, "derivata", search_all=True)
    assert events(sse, "no_relevant_documents") == []


async def test_compound_question_is_also_searched_by_its_parts(api, omni):
    await upload(api, sample_pdf())
    api.embedder.queries.clear()
    await ask(api, "dimmi il primo giorno del cronoprogramma e su che porta gira il backend", search_all=True)
    assert api.embedder.queries == [
        "dimmi il primo giorno del cronoprogramma e su che porta gira il backend",
        "dimmi il primo giorno del cronoprogramma",
        "su che porta gira il backend",
    ]


async def test_follow_up_about_the_file_name_sees_the_sources_of_the_earlier_answer(api, omni):
    from app.services.context import dump_sources, sources_from_hits
    from tests.test_context import hit
    chat = await make_chat(api, history=[("user", "cosa si fa il 25 settembre?")])
    async with api.factory() as s:
        answer = dm.ChatMessage(
            chat_id=chat.id, role="assistant", content="Analisi, bootcamp basi [1].",
            sources=dump_sources(sources_from_hits([hit(1, "testo")])),
            created_at=dm._utcnow().replace(microsecond=5),
        )
        s.add(answer)
        await s.commit()
    await ask(api, "voglio il nome del file", chat_id=chat.id, use_documents=False)
    sent = omni.streams[0]["messages"]
    assert "f1.pdf, pagina 1" in sent[0]["content"]                                   # nel prompt di sistema
    assert "f1.pdf" not in next(m["content"] for m in sent if m["role"] == "assistant")  # non nella risposta
    assert all(set(m) == {"role", "content"} for m in sent)


async def test_fake_citations_and_copied_notes_are_not_saved_in_history(api, omni):
    omni.tokens = ["Il primo giorno è il 13/02/2024 [1].", "\n\n[Fonti di questa risposta, nota del sistema: [1] a.pdf, pagina 1]"]
    chat = await make_chat(api, history=[])
    await ask(api, "dimmi il primo giorno", chat_id=chat.id, use_documents=False)
    async with api.factory() as s:
        rows = (await s.execute(select(dm.ChatMessage).where(dm.ChatMessage.chat_id == chat.id, dm.ChatMessage.role == "assistant"))).scalars().all()
    assert [r.content for r in rows] == ["Il primo giorno è il 13/02/2024."]


async def test_graph_context_reaches_prompt_and_is_announced_on_the_rag_route(api, omni, monkeypatch):
    """Rotta RAG + grafo (L2): il blocco «Grafo» è nel prompt e l'evento `graph_context` precede i token."""
    from app.api import completions

    graph = {"tainted": False, "method": "vettoriale", "entities": [{"name": "Derivata", "type": "concetto", "description": "pendenza", "score": 0.9}],
             "relations": [], "evidence": []}
    seen = {}

    def provider(settings, username, doc_ids):
        async def fn(query):
            seen["args"] = (username, doc_ids, query)
            return graph
        return fn

    monkeypatch.setattr(completions, "_graph_provider", provider)
    await upload(api, sample_pdf())
    sse = await ask(api, "Parlami della derivata", search_all=True)
    ev = events(sse, "graph_context")
    assert ev and ev[0]["entities"] == 1 and seen["args"][0] == "tester" and seen["args"][1] is None
    kinds = [e.get("event") for e in sse]
    assert kinds.index("graph_context") < kinds.index("sources")
    system = omni.streams[0]["messages"][0]["content"]
    assert "## Grafo della conoscenza" in system and "- Derivata (concetto): pendenza" in system


async def test_no_graph_event_when_documents_are_not_searched(api, omni, monkeypatch):
    from app.api import completions

    monkeypatch.setattr(completions, "_graph_provider", lambda *a: (_ for _ in ()).throw(AssertionError("non va chiamato")))
    sse = await ask(api, "ciao")        # nessun documento scelto → niente ricerca, niente grafo
    assert not events(sse, "graph_context")
