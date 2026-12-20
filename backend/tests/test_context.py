"""Context Window Builder: selezione cronologia, query di ricerca, blocchi del prompt, assemblaggio."""
import json
from types import SimpleNamespace

import pytest

from app.services import context as ctx
from app.services.context import (
    DOCS_FOUND, DOCS_NONE_INDEXED, DOCS_NOTHING_RELEVANT, DOCS_OFF, DOCS_UNAVAILABLE,
    SourceRef, build_context, build_retrieval_query, compose_system_prompt, dump_sources,
    format_documents_block, load_sources, select_history, sources_from_hits,
)
from app.services.embeddings import EmbeddingError
from app.services.search import SearchHit
from app.services.session_memory import SessionMemory, dump_memory
from tests.phase2_support import (  # noqa: F401
    create_document, create_user, db_engine, fake_embedder, qdrant_store, session_factory,
)
from app.models import database_models as dm

pytestmark = pytest.mark.asyncio


def msg(role, content):
    return {"role": role, "content": content}


def hit(i, text="testo", sim=0.5):
    return SearchHit(point_id=f"p{i}", doc_id=f"d{i}", filename=f"f{i}.pdf", pagina=i, chunk_index=i,
                     text=text, similarity=sim, score=0.1)


# ------------------------------------------------------------------ cronologia

async def test_select_history_keeps_only_the_last_n():
    h = [msg("user", f"m{i}") for i in range(10)]
    assert [m["content"] for m in select_history(h, 3, 10_000)] == ["m7", "m8", "m9"]
    assert select_history(h, 100, 10_000) == h
    assert select_history([], 5, 100) == [] and select_history(h, 0, 100) == []


async def test_select_history_drops_oldest_over_the_char_budget_but_keeps_the_last():
    h = [msg("user", "a" * 100), msg("assistant", "b" * 100), msg("user", "c" * 100)]
    assert [m["content"][0] for m in select_history(h, 10, 250)] == ["b", "c"]
    assert [m["content"][0] for m in select_history(h, 10, 100)] == ["c"]
    assert [m["content"][0] for m in select_history(h, 10, 1)] == ["c"]     # l'ultimo resta anche se da solo supera il tetto


# ------------------------------------------------------------------ query di ricerca

async def test_retrieval_query_is_the_last_user_message():
    q = build_retrieval_query([msg("user", "vecchia")], [msg("user", "Spiegami il teorema cinese del resto con un esempio")])
    assert q == "Spiegami il teorema cinese del resto con un esempio"


async def test_short_follow_up_is_prefixed_by_the_previous_user_question():
    h = [msg("user", "Parlami del teorema cinese del resto"), msg("assistant", "Certo…")]
    assert build_retrieval_query(h, [msg("user", "e un esempio?")]) == "Parlami del teorema cinese del resto e un esempio?"


async def test_short_follow_up_without_history_or_user_messages():
    assert build_retrieval_query([], [msg("user", "ok?")]) == "ok?"
    assert build_retrieval_query([msg("user", "x")], [msg("system", "solo sistema")]) == ""
    assert build_retrieval_query([], [msg("user", "   ")]) == ""


async def test_retrieval_query_is_capped_and_previous_question_is_truncated():
    h = [msg("user", "x" * 5000)]
    q = build_retrieval_query(h, [msg("user", "e poi?")])
    assert len(q) <= ctx.MAX_QUERY_CHARS and q.endswith("e poi?") and q.count("x") == ctx.MAX_PREVIOUS_QUERY_CHARS
    assert len(build_retrieval_query([], [msg("user", "z" * 5000)])) == ctx.MAX_QUERY_CHARS


# ------------------------------------------------------------------ blocchi del prompt

async def test_sources_are_numbered_from_one_in_order():
    s = sources_from_hits([hit(1, sim=0.123456789), hit(2)])
    assert [x.n for x in s] == [1, 2] and s[0].similarity == 0.1235 and s[1].filename == "f2.pdf"


async def test_documents_block_found_lists_numbered_passages_with_citation_instructions():
    block = format_documents_block(DOCS_FOUND, sources_from_hits([hit(1, "Il primo giorno è il 25."), hit(2, "Secondo.")]))
    assert "[1] f1.pdf, pagina 1:\nIl primo giorno è il 25." in block and "[2] f2.pdf, pagina 2:\nSecondo." in block
    assert "cita la fonte con [N]" in block and "non inventare" in block


async def test_documents_block_for_nothing_relevant_and_other_statuses():
    assert "Nessun passaggio" in format_documents_block(DOCS_NOTHING_RELEVANT, [])
    # Quando non si cerca (o non si può) il modello riceve una nota breve: senza, inventa il contenuto dei file.
    for status, expected in ((DOCS_OFF, "NON hai accesso ai suoi documenti"),
                             (DOCS_NONE_INDEXED, "nessun documento indicizzato"),
                             (DOCS_UNAVAILABLE, "non è disponibile")):
        block = format_documents_block(status, [])
        assert expected in block and "non inventare mai contenuti" in block
        assert "Passaggi dai documenti" not in block and len(block) < 450
    assert format_documents_block(DOCS_FOUND, []) == ""


async def test_compose_system_prompt_skips_empty_blocks():
    assert compose_system_prompt("Base", "", "  ", "Blocco") == "Base\n\nBlocco"
    assert compose_system_prompt("Base") == "Base"


async def test_sources_serialization_roundtrip_and_tolerance():
    s = sources_from_hits([hit(1), hit(2)])
    loaded = load_sources(dump_sources(s))
    assert [x["n"] for x in loaded] == [1, 2] and loaded[0]["text"] == "testo"
    assert dump_sources([]) is None
    for bad in (None, "", "non json", "{}", "[1]", '[{"n":1}]', "[]"):
        assert load_sources(bad) is None


# ------------------------------------------------------------------ assemblaggio

def settings(**kw):
    base = dict(CONTEXT_LAST_MESSAGES=30, CONTEXT_HISTORY_MAX_CHARS=60_000, CONTEXT_DOC_TOP_K=5,
                SEARCH_MIN_SIMILARITY=0.0, SEARCH_RELATIVE_MARGIN=0.0, RERANK_CANDIDATES=10,
                RERANKER_MIN_SCORE=0.0)
    base.update(kw)
    return SimpleNamespace(**base)


async def _build(db, user_id, **kw):
    args = dict(db=db, user_id=user_id, system_prompt=None, memory_raw=None, history=[],
                new_messages=[msg("user", "Qual è il primo giorno del cronoprogramma?")],
                settings=settings(), store=object(), embedder=object())
    args.update(kw)
    return await build_context(**args)


@pytest.fixture
def stub_search(monkeypatch):
    calls = []
    results = {"hits": [hit(1, "Il 25/09 si fa Analisi.")], "error": None}

    async def fake(**kwargs):
        calls.append(kwargs)
        if results["error"]:
            raise results["error"]
        return results["hits"]

    monkeypatch.setattr(ctx, "hybrid_search", fake)
    return SimpleNamespace(calls=calls, results=results)


async def _user_with_doc(session_factory, tmp_path, status=dm.DOC_STATUS_INDEXED):
    user = await create_user(session_factory, "tester")
    doc = await create_document(session_factory, tmp_path, b"%PDF", user.id, status=status)
    return user, doc


async def test_build_context_composes_system_memory_documents_history_and_new_messages(session_factory, tmp_path, stub_search):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    memory = dump_memory(SessionMemory(decisioni=["fastembed locale"], vincoli=["porta 8000"]))
    history = [msg("user", "ciao"), msg("assistant", "salve")]
    async with session_factory() as db:
        built = await _build(db, user.id, system_prompt="Sei un tutor.", memory_raw=memory, history=history)
    system = built.messages[0]
    assert system["role"] == "system" and system["content"].startswith("Sei un tutor.")
    assert system["content"].index("## Memoria della sessione") < system["content"].index("## Passaggi dai documenti")
    assert "- fastembed locale" in system["content"] and "[1] f1.pdf, pagina 1:" in system["content"]
    assert built.messages[1:] == history + [msg("user", "Qual è il primo giorno del cronoprogramma?")]
    assert built.documents_status == DOCS_FOUND and [s.n for s in built.sources] == [1]
    assert sum(1 for m in built.messages if m["role"] == "system") == 1      # un solo messaggio di sistema


async def test_build_context_passes_top_k_threshold_user_and_filters_to_the_search(session_factory, tmp_path, stub_search):
    user, doc = await _user_with_doc(session_factory, tmp_path)
    from app.services.search import SearchFilters
    async with session_factory() as db:
        await _build(db, user.id, settings=settings(CONTEXT_DOC_TOP_K=3, SEARCH_MIN_SIMILARITY=0.31),
                     filters=SearchFilters(corso="Analisi"))
        await _build(db, user.id, min_similarity=0.9)
    first, second = stub_search.calls[0], stub_search.calls[-1]
    assert first["top_k"] == 3 and first["min_similarity"] == 0.31 and first["user_id"] == user.id
    assert first["allowed_doc_ids"] == [doc.id] and first["filters"].corso == "Analisi"
    assert second["min_similarity"] == 0.9                      # l'override della richiesta vince
    assert second["min_similarity"] != 0.31


async def test_no_indexed_documents_means_no_search_at_all(session_factory, tmp_path, stub_search):
    user, _ = await _user_with_doc(session_factory, tmp_path, status=dm.DOC_STATUS_STALE)
    async with session_factory() as db:
        built = await _build(db, user.id)
    assert stub_search.calls == [] and built.documents_status == DOCS_NONE_INDEXED and built.sources == []
    system = built.messages[0]["content"]
    assert ctx.NONE_INDEXED_NOTE in system
    # Il file esiste (anche se non è consultabile): il catalogo lo dichiara con il suo stato.
    assert "## Catalogo dei documenti" in system and "da reindicizzare" in system and built.catalog_count == 1


async def test_documents_of_other_users_are_never_searched(session_factory, tmp_path, stub_search):
    owner, _ = await _user_with_doc(session_factory, tmp_path)
    other = await create_user(session_factory, "altro")
    async with session_factory() as db:
        built = await _build(db, other.id)
    assert stub_search.calls == [] and built.documents_status == DOCS_NONE_INDEXED


async def test_doc_ids_filter_restricts_the_allowed_documents(session_factory, tmp_path, stub_search):
    user, doc = await _user_with_doc(session_factory, tmp_path)
    from app.services.search import SearchFilters
    async with session_factory() as db:
        built = await _build(db, user.id, filters=SearchFilters(doc_ids=["non-esiste"]))
    assert stub_search.calls == [] and built.documents_status == DOCS_NONE_INDEXED


async def test_use_documents_false_skips_search(session_factory, tmp_path, stub_search):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    async with session_factory() as db:
        built = await _build(db, user.id, use_documents=False)
    assert stub_search.calls == [] and built.documents_status == DOCS_OFF


async def test_nothing_above_threshold_adds_the_not_in_documents_instruction(session_factory, tmp_path, stub_search):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    stub_search.results["hits"] = []
    async with session_factory() as db:
        built = await _build(db, user.id)
    assert built.documents_status == DOCS_NOTHING_RELEVANT and built.sources == []
    assert "Nessun passaggio" in built.messages[0]["content"]


@pytest.mark.parametrize("error", [EmbeddingError("modello non caricato"), ConnectionError("qdrant giù"), RuntimeError("boh")])
async def test_search_failure_never_breaks_the_chat(session_factory, tmp_path, stub_search, error):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    stub_search.results["error"] = error
    async with session_factory() as db:
        built = await _build(db, user.id)
    assert built.documents_status == DOCS_UNAVAILABLE and built.sources == [] and str(error) in built.detail
    assert ctx.UNAVAILABLE_NOTE in built.messages[0]["content"] and built.messages[-1]["role"] == "user"
    assert "## Catalogo dei documenti" in built.messages[0]["content"]   # i metadati restano disponibili


async def test_history_is_truncated_to_the_last_n_messages(session_factory, tmp_path, stub_search):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    history = [msg("user" if i % 2 == 0 else "assistant", f"m{i}") for i in range(10)]
    async with session_factory() as db:
        built = await _build(db, user.id, history=history, settings=settings(CONTEXT_LAST_MESSAGES=4))
    assert [m["content"] for m in built.messages[1:-1]] == ["m6", "m7", "m8", "m9"]


async def test_broken_memory_blob_does_not_break_the_context(session_factory, tmp_path, stub_search):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    async with session_factory() as db:
        built = await _build(db, user.id, memory_raw="{non json")
    assert "Memoria della sessione" not in built.messages[0]["content"]


async def test_request_without_user_message_does_not_search(session_factory, tmp_path, stub_search):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    async with session_factory() as db:
        built = await _build(db, user.id, new_messages=[msg("system", "solo")])
    assert stub_search.calls == [] and built.documents_status == DOCS_OFF


async def test_split_subqueries_and_merge_hits():
    from app.services.context import merge_hits, split_subqueries
    q = "dimmi il primo giorno del cronoprogramma e su che porta gira il backend"
    assert split_subqueries(q) == [q, "dimmi il primo giorno del cronoprogramma", "su che porta gira il backend"]
    assert split_subqueries("derivata prima") == ["derivata prima"]
    assert split_subqueries("e il 25 settembre?") == ["e il 25 settembre?", "il 25 settembre"]
    a, b = hit(1, "x"), hit(2, "y")
    a.similarity, b.similarity = 0.4, 0.5
    a2 = hit(1, "x"); a2.similarity = 0.6
    merged = merge_hits([[a, b], [a2]], 5)
    assert [h.chunk_index for h in merged] == [a2.chunk_index, b.chunk_index] and merged[0].similarity == 0.6
    assert len(merge_hits([[a, b]], 1)) == 1


async def test_relative_margin_drops_passages_far_below_the_best_one():
    from app.services.context import apply_relative_margin
    hits = [hit(1, sim=0.50), hit(2, sim=0.46), hit(3, sim=0.40), hit(4, sim=0.33)]
    assert [h.chunk_index for h in apply_relative_margin(hits, 0.06)] == [1, 2]
    assert apply_relative_margin(hits, 0.0) == hits                 # disattivato
    assert apply_relative_margin([], 0.06) == []
    assert [h.chunk_index for h in apply_relative_margin(hits, 0.10)] == [1, 2, 3]   # bordo incluso


async def test_build_context_applies_the_relative_margin(session_factory, tmp_path, stub_search):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    stub_search.results["hits"] = [hit(1, "giusto", sim=0.52), hit(2, "altro argomento", sim=0.33)]
    async with session_factory() as db:
        off = await _build(db, user.id)
        on = await _build(db, user.id, settings=settings(SEARCH_RELATIVE_MARGIN=0.06))
    assert len(off.sources) == 2 and [s.text for s in on.sources] == ["giusto"]
    assert on.documents_status == "found"


async def test_documents_block_tells_the_model_not_to_invent_provenance():
    from app.services.context import format_documents_block, sources_from_hits
    for block in (format_documents_block("found", sources_from_hits([hit(1)])), format_documents_block("none_found", [])):
        assert "SOLO se il passaggio contiene davvero l'informazione" in block
        assert "NON provenivano dai documenti" in block and "conoscenza generale" in block


# ------------------------------------------------------------------ note sulle fonti nella cronologia

def _src(n, filename="cronoprogramma.pdf", pagina=8):
    return {"n": n, "doc_id": "d", "filename": filename, "pagina": pagina, "chunk_index": n, "text": "t", "similarity": 0.4}


async def test_history_messages_stay_clean_and_provenance_goes_in_a_system_block():
    from app.services.context import annotate_history, history_provenance_block
    history = [
        {"role": "user", "content": "cosa si fa il 25?", "sources": None},
        {"role": "assistant", "content": "Il 25/09 Analisi [2]. Il 30/09 limiti [3].",
         "sources": [_src(1, "a.pdf", 1), _src(2, "cronoprogramma.pdf", 8), _src(3, "altro.pdf", 12)]},
    ]
    out = annotate_history(history)
    assert out[1]["content"] == history[1]["content"]                     # il testo del modello non viene toccato
    assert all(set(m) == {"role", "content"} for m in out)
    block = history_provenance_block(history)
    assert "Il 25/09 Analisi [2]." in block
    assert "[2] cronoprogramma.pdf, pagina 8; [3] altro.pdf, pagina 12" in block
    assert "[1] a.pdf" not in block                                           # la [1] non citata non compare


async def test_no_provenance_without_sources_or_citations_or_for_unknown_numbers():
    from app.services.context import history_provenance_block
    plain = {"role": "assistant", "content": "Risposta generale.", "sources": None}
    uncited = {"role": "assistant", "content": "Risposta senza citazioni.", "sources": [_src(1)]}
    unknown = {"role": "assistant", "content": "Vedi [9].", "sources": [_src(1)]}
    user = {"role": "user", "content": "domanda [1]", "sources": [_src(1)]}
    assert history_provenance_block([plain, uncited, unknown, user]) == ""


async def test_sanitize_answer_removes_copied_notes_and_citations_without_a_passage():
    from app.services.context import annotate_history, sanitize_answer
    text = "Il primo giorno è il 13/02 [1].\n\n[Fonti di questa risposta, nota del sistema: [1] a.pdf, pagina 1]"
    assert sanitize_answer(text, set()) == "Il primo giorno è il 13/02."
    assert sanitize_answer("Vero [1], falso [4].", {1}) == "Vero [1], falso."
    old = [{"role": "assistant", "content": text, "sources": None}]      # cronologia già inquinata
    assert annotate_history(old)[0]["content"] == "Il primo giorno è il 13/02."


async def test_build_context_puts_provenance_in_the_system_message(session_factory, tmp_path, stub_search):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    stub_search.results["hits"] = []
    history = [msg("user", "cosa si fa il 25?"),
               {"role": "assistant", "content": "Analisi [2].", "sources": [_src(2, "cronoprogramma analisi e fisica.pdf", 8)]}]
    async with session_factory() as db:
        built = await _build(db, user.id, history=history, new_messages=[msg("user", "voglio il nome del file")])
    assert "cronoprogramma analisi e fisica.pdf, pagina 8" in built.messages[0]["content"]
    assert "cronoprogramma" not in built.messages[2]["content"]          # la cronologia resta pulita
    assert built.documents_status == "none_found"
    assert "leggendo quel blocco" in built.messages[0]["content"]
    assert all(set(m) == {"role", "content"} for m in built.messages)


async def test_found_block_lists_the_file_names_once_and_asks_for_names_not_numbers():
    from app.services.context import format_documents_block, sources_from_hits
    a, b, c = hit(1, "x"), hit(2, "y"), hit(3, "z")
    b.filename = a.filename                                           # due passaggi dello stesso file
    block = format_documents_block("found", sources_from_hits([a, b, c]))
    assert "File consultati: f1.pdf; f3.pdf\n" in block              # nomi unici, nell'ordine
    assert "scrivi il NOME del file e la pagina" in block and "mai solo il numero [N]" in block
    assert block.index("File consultati") < block.index("[1] f1.pdf")


# ------------------------------------------------------------------ catalogo dei documenti

async def test_catalog_lists_metadata_and_total_even_when_no_passage_is_relevant(session_factory, tmp_path, stub_search):
    stub_search.results["hits"] = []
    user, doc = await _user_with_doc(session_factory, tmp_path)
    async with session_factory() as db:
        built = await _build(db, user.id, new_messages=[msg("user", "quanti file ci sono?")])
    system = built.messages[0]["content"]
    assert built.documents_status == DOCS_NOTHING_RELEVANT and built.catalog_count == 1
    assert "Totale: 1 file (1 consultabili)" in system and f"- {doc.filename}" in system
    assert "rispondi dal catalogo" in system        # la domanda sui file ha una via di risposta


async def test_catalog_scope_is_the_chosen_files_or_the_whole_library(session_factory, tmp_path, stub_search):
    from app.services.search import SearchFilters
    user, first = await _user_with_doc(session_factory, tmp_path)
    async with session_factory() as db:
        second = dm.Document(user_id=user.id, filename="altro.pdf", stored_path=str(tmp_path / "altro.pdf"),
                             content_hash="h2", status=dm.DOC_STATUS_INDEXED, doc_type="slide", corso="Fisica", page_count=7)
        db.add(second)
        await db.commit()
    async with session_factory() as db:
        whole = await _build(db, user.id)
        chosen = await _build(db, user.id, filters=SearchFilters(doc_ids=[second.id]))
    assert whole.catalog_count == 2 and "tutta la libreria" in whole.messages[0]["content"]
    text = chosen.messages[0]["content"]
    assert chosen.catalog_count == 1 and "i file scelti per questa chat" in text
    assert "altro.pdf (slide; categoria: Fisica; 7 pagine)" in text and first.filename not in text


async def test_catalog_is_absent_when_documents_are_off_and_for_other_users(session_factory, tmp_path, stub_search):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    other = await create_user(session_factory, "estraneo")
    async with session_factory() as db:
        off = await _build(db, user.id, use_documents=False)
        stranger = await _build(db, other.id)
    assert off.catalog_count == 0 and "Catalogo" not in off.messages[0]["content"]
    assert stranger.catalog_count == 0 and "Catalogo" not in stranger.messages[0]["content"]


def test_catalog_block_is_capped_but_declares_the_true_total():
    docs = [dm.Document(user_id="u", filename=f"file-{i:03d}-" + "x" * 80 + ".pdf", stored_path="p",
                        content_hash=str(i), status=dm.DOC_STATUS_INDEXED, argomento="y" * 60) for i in range(200)]
    block = ctx.format_catalog_block(docs, whole_library=True, max_chars=6000)
    assert "Totale: 200 file" in block and "Elenco troncato" in block and "su 200" in block
    assert len(block) < 6000 + 600 and ctx.format_catalog_block([], True) == ""


def test_catalog_limits_are_configurable():
    docs = [dm.Document(user_id="u", filename=f"f{i}.pdf", stored_path="p", content_hash=str(i),
                        status=dm.DOC_STATUS_INDEXED) for i in range(10)]
    small = ctx.format_catalog_block(docs, True, max_docs=3)
    assert small.count("\n- ") == 3 and "mostrati 3 file su 10" in small
    assert ctx.format_catalog_block(docs, True, max_docs=50).count("\n- ") == 10
    assert ctx.CATALOG_MAX_DOCS >= 200 and ctx.CATALOG_MAX_CHARS >= 30000


# ------------------------------------------------------------------ analisi e copertura

def _hit_of(doc, text="Un passaggio qualunque.", pagina=3):
    return SearchHit(point_id=f"p{pagina}", doc_id=doc.id, filename=doc.filename, pagina=pagina, chunk_index=1,
                     text=text, similarity=0.5, score=0.1)


async def test_saved_analysis_goes_into_the_prompt_for_documents_in_scope(session_factory, tmp_path, stub_search):
    user = await create_user(session_factory, "tester")
    with_analysis = await create_document(session_factory, tmp_path, b"%PDF", user.id, filename="a.pdf",
                                          status=dm.DOC_STATUS_INDEXED, analysis="## Sintesi\nParla di limiti.")
    await create_document(session_factory, tmp_path, b"%PDF2", user.id, filename="b.pdf", status=dm.DOC_STATUS_INDEXED)
    stub_search.results["hits"] = [_hit_of(with_analysis)]      # Blocco 6a: la Mappa entra per i documenti da cui è uscito qualcosa
    async with session_factory() as db:
        built = await _build(db, user.id)
    system = built.messages[0]["content"]
    assert "## Analisi dei documenti" in system and "### a.pdf\n## Sintesi\nParla di limiti." in system
    assert "### b.pdf" not in system                     # chi non ha l'analisi non compare nel blocco
    assert "Non citare [N]" in system and with_analysis.filename in system


async def test_no_analysis_block_when_no_document_has_one_or_documents_are_off(session_factory, tmp_path, stub_search):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    async with session_factory() as db:
        none_yet = await _build(db, user.id)
        off = await _build(db, user.id, use_documents=False)
    assert "## Analisi dei documenti" not in none_yet.messages[0]["content"]
    assert "## Analisi dei documenti" not in off.messages[0]["content"]


async def test_analysis_block_respects_the_size_budget_and_names_what_it_left_out(session_factory, tmp_path, stub_search):
    user = await create_user(session_factory, "tester")
    made = []
    for i, name in enumerate(("uno.pdf", "due.pdf")):
        made.append(await create_document(session_factory, tmp_path, f"%PDF{i}".encode(), user.id, filename=name,
                                          status=dm.DOC_STATUS_INDEXED, analysis="x" * 300))
    stub_search.results["hits"] = [_hit_of(made[0]), _hit_of(made[1], pagina=4)]
    async with session_factory() as db:
        built = await _build(db, user.id, settings=settings(ANALYSIS_PROMPT_MAX_CHARS=900))
    system = built.messages[0]["content"]
    assert system.count("x" * 300) == 1
    left_out = system.split("non inclusa")[1]
    assert "Analisi disponibile ma non inclusa" in system and ("due.pdf" in left_out) != ("uno.pdf" in left_out)   # una sola esclusa
    async with session_factory() as db:                      # tetto minuscolo: nessuna entra, niente istruzioni a vuoto
        tiny = await _build(db, user.id, settings=settings(ANALYSIS_PROMPT_MAX_CHARS=100))
    block = tiny.messages[0]["content"].split("## Analisi dei documenti")[1]
    assert "x" * 300 not in block and "non inclusa" in block and "Usala per rispondere" not in block


async def test_coverage_tells_the_model_how_little_of_the_file_it_received(session_factory, tmp_path, stub_search):
    user = await create_user(session_factory, "tester")
    doc = await create_document(session_factory, tmp_path, b"%PDF", user.id, filename="analisi.pdf",
                                status=dm.DOC_STATUS_INDEXED, page_count=25, chunk_count=63)
    stub_search.results["hits"] = [_hit_of(doc)]
    async with session_factory() as db:
        built = await _build(db, user.id)
    system = built.messages[0]["content"]
    assert "## Copertura" in system and "Hai ricevuto 1 passaggio in tutto" in system
    assert "analisi.pdf: 1 passaggi su 63 passaggi, 25 pagine" in system
    assert "Non dire mai che il file non è indicizzato" in system
    assert "tasto «Analizza»" in system                      # senza analisi si indica come ottenerla
    assert system.index("## Copertura") < system.index("[1] analisi.pdf, pagina 3")


async def test_coverage_points_to_the_analysis_when_it_already_exists(session_factory, tmp_path, stub_search):
    user = await create_user(session_factory, "tester")
    doc = await create_document(session_factory, tmp_path, b"%PDF", user.id, filename="analisi.pdf",
                                status=dm.DOC_STATUS_INDEXED, page_count=25, chunk_count=63, analysis="Indice")
    stub_search.results["hits"] = [_hit_of(doc), _hit_of(doc, pagina=4)]
    async with session_factory() as db:
        built = await _build(db, user.id)
    system = built.messages[0]["content"]
    assert "Hai ricevuto 2 passaggi in tutto" in system
    assert "rigenerare l'analisi" in system and "tasto «Analizza»" not in system


async def test_no_coverage_note_without_passages(session_factory, tmp_path, stub_search):
    stub_search.results["hits"] = []
    user, _ = await _user_with_doc(session_factory, tmp_path)
    async with session_factory() as db:
        built = await _build(db, user.id)
    assert built.documents_status == DOCS_NOTHING_RELEVANT
    assert "## Copertura" not in built.messages[0]["content"]
    assert ctx.describe_coverage([], []) == ""


async def test_whole_library_map_only_for_documents_the_search_actually_touched(session_factory, tmp_path, stub_search):
    """Blocco 6a: sull'intera raccolta la Mappa di un file da cui non è uscito nulla non riempie il prompt."""
    user = await create_user(session_factory, "tester")
    hit_doc = await create_document(session_factory, tmp_path, b"%PDF1", user.id, filename="toccato.pdf",
                                    status=dm.DOC_STATUS_INDEXED, analysis="## Sintesi\nMappa del toccato.")
    await create_document(session_factory, tmp_path, b"%PDF2", user.id, filename="estraneo.pdf",
                          status=dm.DOC_STATUS_INDEXED, analysis="## Sintesi\nMappa dell'estraneo.")
    stub_search.results["hits"] = [_hit_of(hit_doc)]
    async with session_factory() as db:
        built = await _build(db, user.id)
    system = built.messages[0]["content"]
    assert "Mappa del toccato." in system and "Mappa dell'estraneo." not in system


async def test_map_log_line_names_which_documents_got_their_map_in_the_prompt(session_factory, tmp_path, stub_search):
    """Blocco 6b: riga di log «Mappa: N documenti su M con analisi (nomi)» per verificare il filtro senza leggere il prompt."""
    import logging

    user = await create_user(session_factory, "tester")
    hit_doc = await create_document(session_factory, tmp_path, b"%PDF1", user.id, filename="toccato.pdf",
                                    status=dm.DOC_STATUS_INDEXED, analysis="## Sintesi\nA.")
    await create_document(session_factory, tmp_path, b"%PDF2", user.id, filename="estraneo.pdf",
                          status=dm.DOC_STATUS_INDEXED, analysis="## Sintesi\nB.")
    stub_search.results["hits"] = [_hit_of(hit_doc)]
    records: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = Grab(level=logging.INFO)
    ctx.logger.addHandler(handler)
    old = ctx.logger.level
    ctx.logger.setLevel(logging.INFO)
    try:
        async with session_factory() as db:
            await _build(db, user.id)
    finally:
        ctx.logger.removeHandler(handler)
        ctx.logger.setLevel(old)
    line = next(r for r in records if r.startswith("Mappa:"))
    assert "1 documenti su 2" in line and "toccato.pdf" in line and "estraneo.pdf" not in line
