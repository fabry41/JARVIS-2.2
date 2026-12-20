"""Domande posizionali: riconoscimento, piano di lettura, lettura per posizione, integrazione nella chat."""
from __future__ import annotations

import pytest

from app.services.positional import (
    HEAD, OVERVIEW, TAIL, MAX_HEAD_CHUNKS, PositionalIntent, parse_dates, parse_positional, plan_indexes,
    text_has_date,
)
from tests.phase2_support import *  # noqa: F401,F403
from tests.test_chat_documents import _doc_id  # noqa: F401
from tests.test_completions_context import ask, events, make_chat, omni  # noqa: F401

pytestmark = pytest.mark.asyncio


# ------------------------------------------------------------------ riconoscimento (puro)

@pytest.mark.parametrize("query,kind,ordinal", [
    ("dimmi il primo giorno del cronoprogramma", HEAD, 1),
    ("ora dimmi il secondo giorno del cronoprogramma", HEAD, 2),
    ("cosa si fa nella terza lezione?", HEAD, 3),
    ("il 3° giorno cosa c'è?", HEAD, 3),
    ("e il terzo?", HEAD, 3),
    ("qual è l'ultimo giorno?", TAIL, 1),
    ("le ultime lezioni", TAIL, 1),
    ("cosa c'è alla fine del programma", TAIL, 1),
    ("dimmi altri giorni del cronoprogramma", OVERVIEW, 1),
    ("e quali giorni ci sono in questo cronoprogramma?", OVERVIEW, 1),
    ("quante lezioni ci sono", OVERVIEW, 1),
    # forme viste nei log reali
    ("dimmi anche i task e obiettivi mi sai dire i primi 5 giorni?", HEAD, 5),
    ("mi sai dire i primi 5 giorni? il 4 giorno lo sai?", HEAD, 5),
    ("le prime 3 lezioni", HEAD, 3),
    ("i primi giorni", HEAD, 3),
    ("il 4 giorno lo sai?", HEAD, 4),
    ("cosa c'è il giorno numero 6?", HEAD, 6),
    ("dimmi i giorni completi anche di obiettivi", OVERVIEW, 1),
])
def test_positional_questions_are_recognised(query, kind, ordinal):
    intent = parse_positional(query)
    assert intent is not None and intent.kind == kind and intent.ordinal == ordinal


@pytest.mark.parametrize("query", [
    "", "parlami della derivata", "secondo te quanto è difficile?", "secondo il documento cosa si fa?",
    "prima di tutto spiegami le derivate", "che file possiedi in questa chat?", "ciao, come stai?",
    "secondo me va bene", "dimmi il giorno 2 ottobre", "dimmi il programma del 28 settembre",
    "cosa dice il giorno 30/09?",
])
def test_ordinary_questions_are_not_positional(query):
    assert parse_positional(query) is None


def test_plan_indexes_head_tail_overview():
    assert plan_indexes(PositionalIntent(HEAD, 1), 20) == [0, 1]
    assert plan_indexes(PositionalIntent(HEAD, 2), 20) == [0, 1, 2]
    assert plan_indexes(PositionalIntent(HEAD, 99), 20) == list(range(MAX_HEAD_CHUNKS))
    assert plan_indexes(PositionalIntent(HEAD, 3), 2) == [0, 1]                      # file corto
    assert plan_indexes(PositionalIntent(TAIL), 20) == [17, 18, 19]
    assert plan_indexes(PositionalIntent(TAIL), 2) == [0, 1]
    spread = plan_indexes(PositionalIntent(OVERVIEW), 21)
    assert len(spread) == 6 and spread[0] == 0 and spread[-1] == 20 and spread == sorted(set(spread))
    assert plan_indexes(PositionalIntent(OVERVIEW), 4) == [0, 1, 2, 3]
    assert plan_indexes(PositionalIntent(HEAD, 1), 0) == []


# ------------------------------------------------------------------ store e integrazione

async def _long_doc(api, name="lungo.pdf", pages=12):
    """PDF di molte pagine, ognuna con una riga riconoscibile: ogni pagina diventa almeno un chunk."""
    from tests.pdf_factory import make_pdf

    data = make_pdf([[f"Giorno {i}: argomento numero {i} del file {name}, compito del giorno {i}."]
                     for i in range(1, pages + 1)])
    resp = await upload(api, data, filename=name)
    assert resp.status_code == 200, resp.text
    return next(e for e in parse_sse(resp.text) if e.get("event") == "document_created")["document"]["id"]


async def test_store_reads_chunks_by_position_and_ignores_missing_ones(api):
    doc = await _long_doc(api)
    total = await api.store.count_document_chunks(doc)
    assert total >= 6
    got = await api.store.get_chunks(doc, [2, 0, 999, 0])
    assert [r.payload["chunk_index"] for r in got] == [0, 2]
    assert await api.store.get_chunks(doc, []) == []


async def _sources(sse):
    found = events(sse, "sources")
    return found[0]["sources"] if found else []


async def test_first_question_gets_the_first_chunks_of_the_selected_file_even_without_similarity(api, omni):
    doc = await _long_doc(api)
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [doc]})
    api.settings.CONTEXT_DOC_TOP_K = 1                      # la somiglianza ne darebbe uno solo
    sse = await ask(api, "dimmi il secondo giorno del cronoprogramma", chat_id=chat.id)
    indexes = [s["chunk_index"] for s in await _sources(sse)]
    assert {0, 1, 2} <= set(indexes)                         # l'inizio del file è sempre presente
    assert indexes[:3] == [0, 1, 2]                          # in ordine di documento, prima del resto
    system = omni.streams[0]["messages"][0]["content"]
    assert "passaggi INIZIALI" in system and "eccezione al divieto su 'primo'" in system


async def test_last_question_gets_the_tail_and_overview_gets_a_spread_sample(api, omni):
    doc = await _long_doc(api)
    total = await api.store.count_document_chunks(doc)
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [doc]})
    tail = [s["chunk_index"] for s in await _sources(await ask(api, "qual è l'ultimo giorno?", chat_id=chat.id))]
    assert {total - 3, total - 2, total - 1} <= set(tail)
    assert "passaggi FINALI" in omni.streams[-1]["messages"][0]["content"]
    over = [s["chunk_index"] for s in await _sources(await ask(api, "quali giorni ci sono?", chat_id=chat.id))]
    assert 0 in over and total - 1 in over
    assert "CAMPIONE distribuito" in omni.streams[-1]["messages"][0]["content"]


async def test_positional_passages_are_not_used_when_searching_the_whole_database(api, omni):
    await _long_doc(api, "uno.pdf")
    await _long_doc(api, "due.pdf")
    chat = await make_chat(api)
    sse = await ask(api, "dimmi il primo giorno del cronoprogramma", chat_id=chat.id, search_all=True)
    assert "passaggi INIZIALI" not in omni.streams[0]["messages"][0]["content"]      # nessuna scelta di file


async def test_positional_passages_are_not_used_for_ordinary_questions(api, omni):
    doc = await _long_doc(api)
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [doc]})
    await ask(api, "parlami della variazione istantanea nel file", chat_id=chat.id)
    system = omni.streams[0]["messages"][0]["content"]
    assert "passaggi INIZIALI" not in system and "passaggi FINALI" not in system


async def test_positional_works_even_when_the_embedder_is_down(api, omni, monkeypatch):
    doc = await _long_doc(api)
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [doc]})

    async def broken(*a, **kw):
        raise RuntimeError("embedder giù")

    monkeypatch.setattr("app.services.context.hybrid_search", broken)
    sse = await ask(api, "dimmi il primo giorno", chat_id=chat.id)
    assert [s["chunk_index"] for s in await _sources(sse)][:2] == [0, 1]
    assert events(sse, "documents_unavailable") == []


# ------------------------------------------------------------------ date

@pytest.mark.parametrize("query,expected", [
    ("cosa dice il giorno 2 ottobre del cronoprogramma?", [(2, 10)]),
    ("dimmi il giorno completo del 28 settembre", [(28, 9)]),
    ("dimmi il 1° ottobre", [(1, 10)]),
    ("oggi è il 02/10 dimmi riguardo il giorno 30 settembre", [(2, 10), (30, 9)]),
    ("dimmi il programma del giorno 25 settembre e del 29?", [(25, 9), (29, 9)]),   # il 29 eredita settembre
    ("il 25/09/2026 cosa c'è?", [(25, 9)]),
    ("e il 5 nov?", [(5, 11)]),
    ("dimmi il 28 settembre e il 28 settembre", [(28, 9)]),                          # senza duplicati
    ("il giorno 31/02 e il 45 ottobre", [(31, 2)]),                                  # (31,2) è solo sintatticamente valido
    ("i primi 5 giorni e il 4 giorno", []),                                         # numeri di posizione, non date
    ("parlami della derivata", []),
])
def test_dates_in_the_question_are_extracted(query, expected):
    assert parse_dates(query) == expected


def test_text_has_date_matches_numeric_and_written_forms_without_false_hits():
    assert text_has_date("Data: 02/10/2026 | Materia: Analisi", 2, 10)
    assert text_has_date("Data: 2/10 | x", 2, 10)
    assert text_has_date("Il 2 ottobre si studia", 2, 10) and text_has_date("2 ott. esame", 2, 10)
    assert text_has_date("1° ottobre", 1, 10)
    assert not text_has_date("Data: 12/10/2026", 2, 10)          # 12 non è 2
    assert not text_has_date("Data: 02/11/2026", 2, 10)          # altro mese
    assert not text_has_date("Data: 02/10", 20, 10)
    assert not text_has_date("voto 22/100", 2, 10)


async def _dated_doc(api, name="cronoprogramma.pdf"):
    """Un PDF dove ogni pagina ha una riga 'Data: GG/MM/2026' (come il cronoprogramma reale)."""
    from tests.pdf_factory import make_pdf

    days = [(25, 9), (26, 9), (27, 9), (28, 9), (29, 9), (30, 9), (1, 10), (2, 10), (3, 10), (4, 10), (5, 10), (6, 10)]
    data = make_pdf([[f"Data: {d:02d}/{m:02d}/2026 | Materia: Analisi | Task del giorno {i}: studio capitolo {i}."]
                     for i, (d, m) in enumerate(days, start=1)])
    resp = await upload(api, data, filename=name)
    assert resp.status_code == 200, resp.text
    return next(e for e in parse_sse(resp.text) if e.get("event") == "document_created")["document"]["id"]


async def test_store_scan_returns_every_chunk_of_a_document_in_order(api):
    doc = await _dated_doc(api)
    total = await api.store.count_document_chunks(doc)
    scanned = await api.store.scan_document_chunks(doc)
    assert [r.payload["chunk_index"] for r in scanned] == list(range(total))
    assert len(await api.store.scan_document_chunks(doc, max_chunks=3)) == 3


async def test_date_question_gets_the_chunk_with_that_date_even_if_similarity_misses_it(api, omni):
    doc = await _dated_doc(api)
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [doc]})
    api.settings.CONTEXT_DOC_TOP_K = 1
    sse = await ask(api, "cosa dice il giorno 2 ottobre del cronoprogramma?", chat_id=chat.id)
    texts = " ".join(s["text"] for s in await _sources(sse))
    assert "02/10/2026" in texts
    system = omni.streams[0]["messages"][0]["content"]
    assert "contengono la data cercata (02/10)" in system


async def test_two_dates_in_one_question_bring_both_chunks(api, omni):
    doc = await _dated_doc(api)
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [doc]})
    api.settings.CONTEXT_DOC_TOP_K = 1
    sse = await ask(api, "dimmi il programma del giorno 25 settembre e del 29?", chat_id=chat.id)
    texts = " ".join(s["text"] for s in await _sources(sse))
    assert "25/09/2026" in texts and "29/09/2026" in texts


async def test_a_date_that_is_not_in_the_file_adds_nothing_and_the_model_is_told_to_say_so(api, omni):
    doc = await _dated_doc(api)
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [doc]})
    sse = await ask(api, "cosa c'è il 14 dicembre?", chat_id=chat.id)
    assert "contengono la data cercata" not in omni.streams[0]["messages"][0]["content"]
    assert all("14/12" not in s["text"] for s in await _sources(sse))


async def test_complete_day_question_with_a_date_is_a_date_lookup_not_an_overview(api, omni):
    doc = await _dated_doc(api)
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/documents", json={"doc_ids": [doc]})
    await ask(api, "dimmi il giorno completo del 28 settembre", chat_id=chat.id)
    system = omni.streams[0]["messages"][0]["content"]
    assert "CAMPIONE distribuito" not in system and "(28/09)" in system


async def test_dates_are_not_scanned_when_searching_the_whole_database(api, omni):
    await _dated_doc(api, "uno.pdf")
    chat = await make_chat(api)
    await ask(api, "cosa dice il giorno 2 ottobre?", chat_id=chat.id, search_all=True)
    assert "contengono la data cercata" not in omni.streams[0]["messages"][0]["content"]
