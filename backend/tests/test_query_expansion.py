"""Parole chiave generate dall'IA e testo integrale ("mandami tutto il testo del file")."""
import json
from types import SimpleNamespace

import httpx
import pytest

from app.models import database_models as dm
from app.services import context as ctx
from app.services.context import DOCS_FOUND, build_context
from app.services.positional import (
    FullTextInfo, describe_full_text, fetch_full_text, infer_continue_page, is_continue_request, join_overlap,
    parse_start_page, wants_full_text,
)
from app.services.query_expansion import build_expansion_messages, expand_queries, parse_queries
from app.services.search import SearchFilters, SearchHit
from tests.phase2_support import (  # noqa: F401
    create_document, create_user, db_engine, fake_embedder, qdrant_store, session_factory,
)

pytestmark = pytest.mark.asyncio


def msg(role, content):
    return {"role": role, "content": content}


def settings(**kw):
    base = dict(CONTEXT_LAST_MESSAGES=30, CONTEXT_HISTORY_MAX_CHARS=60_000, CONTEXT_DOC_TOP_K=5,
                SEARCH_MIN_SIMILARITY=0.0, SEARCH_RELATIVE_MARGIN=0.0, RERANK_CANDIDATES=10,
                RERANKER_MIN_SCORE=0.0, OMNIROUTE_BASE_URL="http://omni", OMNIROUTE_API_KEY="k",
                QUERY_EXPANSION_ENABLED=True, QUERY_EXPANDER_MODEL="jarvis-worker",
                QUERY_EXPANSION_TIMEOUT_S=5, QUERY_EXPANSION_MAX_QUERIES=4, FULLTEXT_MAX_CHARS=120_000)
    base.update(kw)
    return SimpleNamespace(**base)


def worker_factory(reply, status=200, seen=None):
    """client_factory che risponde come OmniRoute con `reply` (stringa) e registra le richieste."""
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(json.loads(request.content))
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(status, json={"choices": [{"message": {"content": reply}}]})
    return lambda: httpx.AsyncClient(base_url="http://omni", transport=httpx.MockTransport(handler))


def doc(**kw):
    base = dict(filename="analisi.pdf", corso="Analisi 1", argomento="limiti", doc_type="appunti", analysis=None)
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------------------------------------------ parsing della risposta

async def test_parse_queries_accepts_json_even_fenced_and_cleans_entries():
    reply = '```json\n{"queries": ["  derivata  funzione ", "limiti notevoli", "Derivata funzione", "", 5]}\n```'
    assert parse_queries(reply, 4) == ["derivata funzione", "limiti notevoli"]


async def test_parse_queries_caps_count_and_drops_sentences():
    long_one = " ".join(["parola"] * 12)
    reply = json.dumps({"queries": [long_one, "uno due", "tre quattro", "cinque sei", "sette otto"]})
    assert parse_queries(reply, 3) == ["uno due", "tre quattro", "cinque sei"]


@pytest.mark.parametrize("reply", [None, "", "non json", "[]", '{"queries": "x"}', '{"altro": []}'])
async def test_parse_queries_garbage_gives_nothing(reply):
    assert parse_queries(reply, 4) == []


# ------------------------------------------------------------------ prompt per il modello

async def test_expansion_prompt_carries_conversation_files_analysis_and_last_message():
    history = [msg("user", "di cosa parla il file?"), msg("assistant", "Parla di limiti e derivate.")]
    docs = [doc(analysis="Sintesi: limiti, derivate, integrali. Pagina 3: teorema di Rolle.")]
    messages = build_expansion_messages(history, "mandami tutto il testo", docs, max_queries=3)
    assert messages[0]["role"] == "system" and "da 2 a 3" in messages[0]["content"] and "quante parti" in messages[0]["content"]
    user = messages[1]["content"]
    assert "Utente: di cosa parla il file?" in user and "Assistente: Parla di limiti e derivate." in user
    assert "analisi.pdf" in user and "categoria: Analisi 1" in user and "teorema di Rolle" in user
    assert user.rstrip().endswith("mandami tutto il testo")


async def test_expansion_prompt_limits_how_much_analysis_it_sends():
    docs = [doc(filename=f"f{i}.pdf", analysis="x" * 5000) for i in range(6)]
    user = build_expansion_messages([], "domanda", docs)[1]["content"]
    assert user.count("x") <= 4100


# ------------------------------------------------------------------ chiamata al modello

async def test_expand_queries_returns_the_models_keywords_and_calls_the_worker_model():
    seen = []
    factory = worker_factory('{"queries": ["limiti notevoli", "derivata"]}', seen=seen)
    out = await expand_queries(history=[], last_user="parlami del file", docs=[doc()], settings=settings(),
                               client_factory=factory)
    assert out == ["limiti notevoli", "derivata"]
    assert seen[0]["model"] == "jarvis-worker" and seen[0]["stream"] is False


@pytest.mark.parametrize("factory", [
    worker_factory("x", status=500),
    worker_factory(httpx.ConnectError("giù")),
    worker_factory("niente JSON"),
])
async def test_expand_queries_never_raises(factory):
    assert await expand_queries(history=[], last_user="ciao", docs=[doc()], settings=settings(),
                                client_factory=factory) == []


async def test_expand_queries_is_off_when_disabled_or_message_empty():
    seen = []
    factory = worker_factory('{"queries": ["a b"]}', seen=seen)
    assert await expand_queries(history=[], last_user="ciao", docs=[], settings=settings(QUERY_EXPANSION_ENABLED=False),
                                client_factory=factory) == []
    assert await expand_queries(history=[], last_user="  ", docs=[], settings=settings(), client_factory=factory) == []
    assert seen == []


# ------------------------------------------------------------------ integrazione con la ricerca

@pytest.fixture
def stub_search(monkeypatch):
    calls = []

    async def fake(**kwargs):
        calls.append(kwargs)
        return [SearchHit(point_id="p1", doc_id="d1", filename="f.pdf", pagina=2, chunk_index=1,
                          text="Il teorema di Rolle...", similarity=0.5, score=0.1)]

    monkeypatch.setattr(ctx, "hybrid_search", fake)
    return calls


async def test_ai_keywords_are_searched_in_addition_to_the_users_question(session_factory, tmp_path, stub_search):
    user = await create_user(session_factory, "tester")
    await create_document(session_factory, tmp_path, b"%PDF", user.id, status=dm.DOC_STATUS_INDEXED)
    factory = worker_factory('{"queries": ["teorema di Rolle", "punti stazionari"]}')
    async with session_factory() as db:
        built = await build_context(
            db=db, user_id=user.id, system_prompt=None, memory_raw=None,
            history=[msg("user", "di cosa parla?"), msg("assistant", "Di derivate.")],
            new_messages=[msg("user", "dammi più dettagli")], settings=settings(), store=object(),
            embedder=object(), expander_client_factory=factory,
        )
    searched = [c["query"] for c in stub_search]
    assert "teorema di Rolle" in searched and "punti stazionari" in searched
    assert any("dammi più dettagli" in q for q in searched)                       # la domanda resta
    assert built.search_queries == ["teorema di Rolle", "punti stazionari"]
    assert built.documents_status == DOCS_FOUND


async def test_search_still_works_when_the_keyword_model_is_down(session_factory, tmp_path, stub_search):
    user = await create_user(session_factory, "tester")
    await create_document(session_factory, tmp_path, b"%PDF", user.id, status=dm.DOC_STATUS_INDEXED)
    async with session_factory() as db:
        built = await build_context(
            db=db, user_id=user.id, system_prompt=None, memory_raw=None, history=[],
            new_messages=[msg("user", "Qual è il primo giorno del cronoprogramma?")], settings=settings(),
            store=object(), embedder=object(), expander_client_factory=worker_factory(httpx.ConnectError("x")),
        )
    assert built.documents_status == DOCS_FOUND and built.search_queries == []
    assert len(stub_search) >= 1


async def test_no_keyword_call_without_indexed_documents(session_factory, tmp_path, stub_search):
    user = await create_user(session_factory, "tester")
    await create_document(session_factory, tmp_path, b"%PDF", user.id, status=dm.DOC_STATUS_FAILED)
    seen = []
    async with session_factory() as db:
        await build_context(
            db=db, user_id=user.id, system_prompt=None, memory_raw=None, history=[],
            new_messages=[msg("user", "ciao")], settings=settings(), store=object(), embedder=object(),
            expander_client_factory=worker_factory('{"queries": ["a b"]}', seen=seen),
        )
    assert seen == []


# ------------------------------------------------------------------ riconoscimento delle richieste

@pytest.mark.parametrize("text", [
    "mandami tutto il testo del file", "dalle informazioni che hai ottenuto mandami tutto il testo",
    "voglio il testo completo", "dammi il contenuto integrale", "trascrivi il documento", "scrivilo per intero",
    "riporta tutto il documento", "mostrami l'intero file",
])
async def test_full_text_requests_are_recognised(text):
    assert wants_full_text(text)


@pytest.mark.parametrize("text", [
    "di cosa parla il file?", "qual è il testo della domanda 3", "riassumi il documento", "quanti file ho",
    "tutto bene?", "spiegami il capitolo completo di derivate",
])
async def test_normal_questions_are_not_full_text_requests(text):
    assert not wants_full_text(text)


async def test_start_page_and_continue_helpers():
    assert parse_start_page("continua dalla pagina 12") == 12 and parse_start_page("da pag. 4") == 4
    assert parse_start_page("pagina 7") is None and parse_start_page("") is None
    assert is_continue_request("continua") and is_continue_request("vai avanti") and not is_continue_request(
        "continua a spiegarmi come funziona il teorema")
    history = [msg("assistant", "…testo… Per proseguire scrivi: continua dalla pagina 9"), msg("user", "continua")]
    assert infer_continue_page(history) == 9
    assert infer_continue_page([msg("assistant", "niente")]) is None and infer_continue_page([]) is None


async def test_join_overlap_removes_the_chunkers_overlap():
    a = "La derivata di una funzione misura la variazione istantanea " + "x" * 30
    b = "x" * 30 + " e il limite del rapporto incrementale."
    joined = join_overlap(a, b)
    assert joined == a + " e il limite del rapporto incrementale."
    assert join_overlap("uno", "due") == "uno\ndue"          # nessuna sovrapposizione


# ------------------------------------------------------------------ lettura integrale

class FakeStore:
    def __init__(self, pages: dict, per_page=2, size=100):
        self.records = []
        idx = 0
        for page in pages:
            for part in range(per_page):
                text = f"P{page}-{part} " + "t" * size
                self.records.append(SimpleNamespace(id=f"id{idx}", payload={
                    "doc_id": "d1", "filename": "f.pdf", "pagina": page, "chunk_index": idx, "text": text}))
                idx += 1

    async def scan_document_chunks(self, doc_id, max_chunks=600):
        return [SimpleNamespace(id=r.id, payload={**r.payload, "doc_id": doc_id}) for r in self.records[:max_chunks]]


async def test_fetch_full_text_gives_one_hit_per_page_in_order():
    hits, info = await fetch_full_text(FakeStore({1: 0, 2: 0, 3: 0}), ["d1"], max_chars=10_000)
    assert [h.pagina for h in hits] == [1, 2, 3]
    assert "P1-0" in hits[0].text and "P1-1" in hits[0].text
    assert info == FullTextInfo(start_page=1, last_page=3, total_pages=3, truncated=False, next_page=0)
    assert all(h.sources == ["posizione"] for h in hits)


async def test_fetch_full_text_stops_at_the_budget_and_says_where_to_continue():
    hits, info = await fetch_full_text(FakeStore({p: 0 for p in range(1, 11)}), ["d1"], max_chars=700)
    assert info.truncated and info.start_page == 1 and info.last_page == len(hits) < 10
    assert info.next_page == info.last_page + 1 and info.total_pages == 10
    text = describe_full_text(info)
    assert f"continua dalla pagina {info.next_page}" in text and "NON sono estratti parziali" in text


async def test_fetch_full_text_can_start_from_a_page_and_always_sends_at_least_one_page():
    hits, info = await fetch_full_text(FakeStore({p: 0 for p in range(1, 6)}), ["d1"], max_chars=10, start_page=4)
    assert [h.pagina for h in hits] == [4] and info.start_page == 4 and info.next_page == 5


async def test_fetch_full_text_of_an_empty_file_returns_nothing():
    assert await fetch_full_text(FakeStore({}), ["d1"], 1000) == ([], None)
    assert await fetch_full_text(FakeStore({1: 0}), [], 1000) == ([], None)


async def test_complete_text_message_says_all_pages_were_given():
    info = FullTextInfo(start_page=1, last_page=3, total_pages=3, truncated=False)
    text = describe_full_text(info)
    assert "Hai tutte le pagine" in text and "ATTENZIONE" not in text


# ------------------------------------------------------------------ build_context con "tutto il testo"

async def _full_text_context(session_factory, tmp_path, stub_search, store, user_text, history=None, **cfg):
    user = await create_user(session_factory, "tester")
    d = await create_document(session_factory, tmp_path, b"%PDF", user.id, filename="f.pdf",
                              status=dm.DOC_STATUS_INDEXED, page_count=5, chunk_count=10)
    seen = []
    async with session_factory() as db:
        built = await build_context(
            db=db, user_id=user.id, system_prompt=None, memory_raw=None, history=history or [],
            new_messages=[msg("user", user_text)], settings=settings(**cfg), store=store, embedder=object(),
            filters=SearchFilters(doc_ids=[d.id]),
            expander_client_factory=worker_factory('{"queries": ["a b"]}', seen=seen),
        )
    return built, seen


async def test_send_me_the_whole_text_reads_the_file_in_order_without_similarity_search(
    session_factory, tmp_path, stub_search,
):
    built, seen = await _full_text_context(
        session_factory, tmp_path, stub_search, FakeStore({1: 0, 2: 0, 3: 0}),
        "dalle informazioni che hai ottenuto mandami tutto il testo del file",
    )
    system = built.messages[0]["content"]
    assert built.documents_status == DOCS_FOUND and [s.pagina for s in built.sources] == [1, 2, 3]
    assert all(s.by_position for s in built.sources)
    assert built.full_text is not None and not built.full_text.truncated
    assert "TESTO del file" in system and "Hai tutte le pagine" in system
    assert "## Copertura" not in system                       # il file è tutto lì: niente "è una parte"
    assert stub_search == [] and seen == []                   # né ricerca per somiglianza né chiamata al modello


async def test_whole_text_of_a_big_file_is_cut_at_the_budget_and_declared(session_factory, tmp_path, stub_search):
    built, _ = await _full_text_context(
        session_factory, tmp_path, stub_search, FakeStore({p: 0 for p in range(1, 9)}),
        "mandami tutto il testo", FULLTEXT_MAX_CHARS=800,
    )
    info = built.full_text
    assert info.truncated and info.next_page == info.last_page + 1
    system = built.messages[0]["content"]
    assert f"continua dalla pagina {info.next_page}" in system and "## Copertura" in system


async def test_continue_resumes_from_the_page_the_assistant_announced(session_factory, tmp_path, stub_search):
    history = [
        msg("user", "mandami tutto il testo del file"),
        msg("assistant", "Pagine 1-2 …\nPer proseguire scrivi: continua dalla pagina 3"),
    ]
    built, _ = await _full_text_context(
        session_factory, tmp_path, stub_search, FakeStore({p: 0 for p in range(1, 6)}), "continua", history=history,
    )
    assert built.full_text is not None and built.full_text.start_page == 3
    assert [s.pagina for s in built.sources][0] == 3


async def test_explicit_start_page_in_the_request(session_factory, tmp_path, stub_search):
    built, _ = await _full_text_context(
        session_factory, tmp_path, stub_search, FakeStore({p: 0 for p in range(1, 6)}),
        "mandami tutto il testo a partire dalla pagina 4",
    )
    assert [s.pagina for s in built.sources] == [4, 5]


async def test_whole_text_over_the_whole_library_falls_back_to_normal_search(session_factory, tmp_path, stub_search):
    user = await create_user(session_factory, "tester")
    await create_document(session_factory, tmp_path, b"%PDF", user.id, status=dm.DOC_STATUS_INDEXED)
    async with session_factory() as db:
        built = await build_context(
            db=db, user_id=user.id, system_prompt=None, memory_raw=None, history=[],
            new_messages=[msg("user", "mandami tutto il testo")], settings=settings(),
            store=FakeStore({1: 0}), embedder=object(), filters=None,
            expander_client_factory=worker_factory('{"queries": []}'),
        )
    assert built.full_text is None and len(stub_search) >= 1


# ------------------------------------------------------------------ modello "chat", memoria, numero di chiavi

async def test_expander_can_use_the_chat_model_and_sees_the_session_memory():
    seen = []
    factory = worker_factory('{"queries": ["a b", "c d"]}', seen=seen)
    out = await expand_queries(
        history=[], last_user="parlami del file", docs=[doc()], settings=settings(QUERY_EXPANDER_MODEL="chat"),
        client_factory=factory, chat_model="Ultimate-code", memory="## Memoria della sessione\n- tesi su Rolle",
    )
    assert out == ["a b", "c d"] and seen[0]["model"] == "Ultimate-code"
    assert "tesi su Rolle" in seen[0]["messages"][1]["content"]


async def test_chat_setting_without_a_chat_model_falls_back_to_the_configured_name():
    seen = []
    await expand_queries(history=[], last_user="x y", docs=[], settings=settings(QUERY_EXPANDER_MODEL="chat"),
                         client_factory=worker_factory('{"queries": []}', seen=seen))
    assert seen[0]["model"] == "chat"


async def test_the_model_may_write_many_keywords_up_to_the_safety_cap():
    reply = json.dumps({"queries": [f"argomento numero{i}" for i in range(20)]})
    assert len(parse_queries(reply, 12)) == 12


async def test_more_keywords_mean_more_passages_in_the_context():
    s = settings(EXPANSION_MAX_PASSAGES=16)
    assert ctx._top_k_for(s, 0) == 5 and ctx._top_k_for(s, 3) == 11 and ctx._top_k_for(s, 12) == 16
    assert ctx._top_k_for(settings(), 4) == 5          # senza il tetto configurato non cambia nulla


# ------------------------------------------------------------------ documento intero automatico (domande globali)

from app.services.positional import is_global_question  # noqa: E402
from app.services.query_expansion import expand_search, parse_whole_document  # noqa: E402


@pytest.mark.parametrize("text", [
    "di cosa parla il file?", "riassumi il documento", "quali argomenti tratta", "quanti capitoli ci sono",
    "dammi una panoramica", "elenca tutti gli esercizi", "qual è la struttura del file", "fammi la scaletta",
])
async def test_global_questions_are_recognised(text):
    assert is_global_question(text)


@pytest.mark.parametrize("text", ["cos'è un limite?", "spiegami il teorema di Rolle", "ciao", "calcola 2+2"])
async def test_specific_questions_are_not_global(text):
    assert not is_global_question(text)


async def test_the_model_can_flag_that_the_whole_document_is_needed():
    exp = await expand_search(history=[], last_user="confronta l'inizio con la fine", docs=[doc()], settings=settings(),
                              client_factory=worker_factory('{"queries": ["a b"], "whole_document": true}'))
    assert exp.queries == ["a b"] and exp.whole_document is True
    assert parse_whole_document('{"whole_document": "yes"}') is False and parse_whole_document(None) is False


async def test_a_global_question_reads_the_whole_file_when_it_fits(session_factory, tmp_path, stub_search):
    built, _ = await _full_text_context(
        session_factory, tmp_path, stub_search, FakeStore({1: 0, 2: 0, 3: 0}), "di cosa parla il file?",
    )
    system = built.messages[0]["content"]
    assert built.full_text is not None and built.full_text.purpose == "whole" and not built.full_text.truncated
    assert [s.pagina for s in built.sources] == [1, 2, 3] and stub_search == []
    assert "INTERO testo (3 pagine" in system and "## Copertura" not in system
    assert "## Analisi dei documenti" not in system


async def test_whole_document_replaces_the_saved_analysis_in_the_prompt(session_factory, tmp_path, stub_search):
    user = await create_user(session_factory, "tester")
    d = await create_document(session_factory, tmp_path, b"%PDF", user.id, status=dm.DOC_STATUS_INDEXED,
                              analysis="INDICE-SALVATO")
    async with session_factory() as db:
        built = await build_context(
            db=db, user_id=user.id, system_prompt=None, memory_raw=None, history=[],
            new_messages=[msg("user", "riassumi tutto il file")], settings=settings(), store=FakeStore({1: 0}),
            embedder=object(), filters=SearchFilters(doc_ids=[d.id]),
            expander_client_factory=worker_factory('{"queries": []}'),
        )
    assert built.full_text.purpose == "whole" and "INDICE-SALVATO" not in built.messages[0]["content"]


async def test_a_global_question_on_a_file_too_big_falls_back_to_search_plus_analysis(
    session_factory, tmp_path, stub_search,
):
    built, _ = await _full_text_context(
        session_factory, tmp_path, stub_search, FakeStore({p: 0 for p in range(1, 9)}),
        "di cosa parla il file?", FULLDOC_MAX_CHARS=800,
    )
    assert built.full_text is None and len(stub_search) >= 1       # ricerca normale, nessun testo integrale


async def test_the_switch_turns_the_automatic_whole_document_off(session_factory, tmp_path, stub_search):
    user = await create_user(session_factory, "tester")
    d = await create_document(session_factory, tmp_path, b"%PDF", user.id, status=dm.DOC_STATUS_INDEXED)
    async with session_factory() as db:
        built = await build_context(
            db=db, user_id=user.id, system_prompt=None, memory_raw=None, history=[],
            new_messages=[msg("user", "di cosa parla il file?")], settings=settings(), store=FakeStore({1: 0}),
            embedder=object(), filters=SearchFilters(doc_ids=[d.id]), full_document_auto=False,
            expander_client_factory=worker_factory('{"queries": [], "whole_document": true}'),
        )
    assert built.full_text is None and len(stub_search) >= 1
    off = settings(FULLDOC_AUTO_ENABLED=False)
    async with session_factory() as db:
        built = await build_context(
            db=db, user_id=user.id, system_prompt=None, memory_raw=None, history=[],
            new_messages=[msg("user", "riassumi")], settings=off, store=FakeStore({1: 0}),
            embedder=object(), filters=SearchFilters(doc_ids=[d.id]),
            expander_client_factory=worker_factory('{"queries": []}'),
        )
    assert built.full_text is None


async def test_model_flag_triggers_whole_document_even_if_wording_is_not_global(session_factory, tmp_path, stub_search):
    user = await create_user(session_factory, "tester")
    d = await create_document(session_factory, tmp_path, b"%PDF", user.id, status=dm.DOC_STATUS_INDEXED)
    async with session_factory() as db:
        built = await build_context(
            db=db, user_id=user.id, system_prompt=None, memory_raw=None, history=[],
            new_messages=[msg("user", "confronta il primo e l'ultimo esempio")], settings=settings(),
            store=FakeStore({1: 0, 2: 0}), embedder=object(), filters=SearchFilters(doc_ids=[d.id]),
            expander_client_factory=worker_factory('{"queries": ["esempio"], "whole_document": true}'),
        )
    assert built.full_text is not None and built.full_text.purpose == "whole"


async def test_multi_file_truncation_is_reported_if_any_file_does_not_fit():
    class TwoDocs(FakeStore):
        async def scan_document_chunks(self, doc_id, max_chunks=600):
            n = 1 if doc_id == "a" else 10
            sub = FakeStore({p: 0 for p in range(1, n + 1)})
            return await FakeStore.scan_document_chunks(sub, doc_id, max_chunks)
    hits, info = await fetch_full_text(TwoDocs({}), ["a", "b"], max_chars=1500)
    assert info.truncated is True


async def test_switch_off_also_disables_the_explicit_whole_text_request(session_factory, tmp_path, stub_search):
    user = await create_user(session_factory, "tester")
    d = await create_document(session_factory, tmp_path, b"%PDF", user.id, status=dm.DOC_STATUS_INDEXED)
    async with session_factory() as db:
        built = await build_context(
            db=db, user_id=user.id, system_prompt=None, memory_raw=None, history=[],
            new_messages=[msg("user", "mostrami il testo completo del file")], settings=settings(),
            store=FakeStore({1: 0, 2: 0}), embedder=object(), filters=SearchFilters(doc_ids=[d.id]),
            full_document_auto=False, expander_client_factory=worker_factory('{"queries": ["testo file"]}'),
        )
    assert built.full_text is None and len(stub_search) >= 1       # ricerca normale con parole chiave
    assert built.search_queries == ["testo file"]


def test_documents_block_tells_model_about_keywords():
    from app.services.context import DOCS_FOUND, DOCS_NOTHING_RELEVANT, format_documents_block, sources_from_hits
    from tests.test_context import hit
    found = format_documents_block(DOCS_FOUND, sources_from_hits([hit(1)]), search_queries=["porte docker", "compose"])
    assert "«porte docker»; «compose»" in found and "scrivi nella risposta i termini precisi" in found
    nothing = format_documents_block(DOCS_NOTHING_RELEVANT, [], search_queries=["xyz"])
    assert "«xyz»" in nothing and "termini precisi" in nothing
    assert "Ricerche eseguite" not in format_documents_block(DOCS_FOUND, sources_from_hits([hit(1)]))


def test_top_k_default_and_cap_allow_growth():
    from app.core.config import Settings
    from app.services.context import _top_k_for
    s = Settings(EMBEDDING_DIM=None)
    assert s.CONTEXT_DOC_TOP_K == 15 and _top_k_for(s, 6) == 27 and _top_k_for(s, 0) == 15
