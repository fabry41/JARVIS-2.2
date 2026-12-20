"""Motore della Mappa (L1): ricostruzione del testo, blocchi, errori, costo reale; lettura/eliminazione/annullamento via `/layers/L1`."""
import json
from types import SimpleNamespace

import httpx
import pytest

from app.models import database_models as dm
from app.services import doc_analysis
from tests.phase2_support import (  # noqa: F401
    api, create_document, db_engine, fake_embedder, parse_sse, qdrant_store, session_factory, test_settings, upload,
)

pytestmark = pytest.mark.asyncio

# I test dei pezzi puri sono sincroni: il marker asyncio vale solo per quelli async.

REAL_CLIENT = httpx.AsyncClient


def rec(pagina, chunk_index, text):
    return SimpleNamespace(payload={"pagina": pagina, "chunk_index": chunk_index, "text": text})


# ------------------------------------------------------------------ pezzi puri

def test_pages_are_rebuilt_in_order_without_the_overlap_between_chunks():
    a = "La derivata misura la variazione istantanea di una funzione. Il limite del rapporto"
    b = "Il limite del rapporto incrementale definisce la derivata."          # inizia con la coda di `a`
    records = [rec(2, 0, "Pagina due."), rec(1, 1, b), rec(1, 0, a)]            # volutamente fuori ordine
    pages = doc_analysis.pages_from_records(records)
    assert [p for p, _ in pages] == [1, 2]
    assert pages[0][1] == ("La derivata misura la variazione istantanea di una funzione. "
                           "Il limite del rapporto incrementale definisce la derivata.")
    assert pages[1][1] == "Pagina due."


def test_chunks_without_overlap_are_joined_and_empty_ones_skipped():
    pages = doc_analysis.pages_from_records([rec(1, 0, "Primo."), rec(1, 1, "Secondo."), rec(1, 2, "   ")])
    assert pages == [(1, "Primo.\nSecondo.")]
    assert doc_analysis.pages_from_records([]) == []


def test_blocks_group_consecutive_pages_and_split_oversized_ones():
    rendered = doc_analysis.render_pages([(1, "a" * 120), (2, "b" * 120), (3, "c" * 120)])
    blocks = doc_analysis.plan_blocks(rendered, 200)
    assert len(blocks) == 3 and all(len(b) == 1 for b in blocks)           # due pagine insieme (~260) superano 200
    two = doc_analysis.plan_blocks(doc_analysis.render_pages([(1, "a" * 60), (2, "b" * 60), (3, "c" * 120)]), 200)
    assert [len(b) for b in two] == [2, 1]                                 # le pagine piccole viaggiano insieme
    assert len(doc_analysis.plan_blocks(rendered, 10_000)) == 1
    huge = doc_analysis.plan_blocks(["[pagina 1]\n" + "x" * 1000], 300)
    assert len(huge) >= 4 and all(len(piece) <= 300 for block in huge for piece in block)


def test_estimate_says_whether_one_prompt_is_enough():
    pages = [(1, "x" * 400), (2, "y" * 400)]
    small = doc_analysis.estimate_work(pages, single_max=10_000, block_chars=5000)
    assert small["single_prompt"] is True and small["blocks"] == 1 and small["pages"] == 2
    assert small["tokens_estimate"] == small["chars"] // 4
    big = doc_analysis.estimate_work(pages, single_max=100, block_chars=450)
    assert big["single_prompt"] is False and big["blocks"] == 2


# ------------------------------------------------------------------ modello finto

class Model:
    """OmniRoute finto: risponde in base al tipo di prompt (documento intero, parte, unione)."""

    def __init__(self):
        self.calls: list[dict] = []
        self.status = 200
        self.empty = False
        self.length_only = False
        self.fail_on_call: int | None = None
        self.part_len = 20

    def handler(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        self.calls.append(payload)
        n = len(self.calls)
        if self.status != 200 or n == self.fail_on_call:
            return httpx.Response(500 if n == self.fail_on_call else self.status, text="boom")
        user = payload["messages"][-1]["content"]
        if self.length_only:
            return httpx.Response(200, json={"choices": [{"message": {"content": "", "reasoning_content": "penso…"},
                                                          "finish_reason": "length"}]})
        if self.empty:
            return httpx.Response(200, json={"choices": [{"message": {"content": ""}, "finish_reason": "stop"}]})
        if "ANALISI PARZIALE" in user:
            text = f"## Indice unito {n}"
        elif "PARTE del documento" in user:
            text = f"## Parte {n} " + "x" * self.part_len
        else:
            text = "## Sintesi\nParla di derivate.\n## Indice per pagina\np. 1 — Derivata"
        return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}]})


@pytest.fixture
def model(monkeypatch):
    fake = Model()
    monkeypatch.setattr(
        doc_analysis.httpx, "AsyncClient",
        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(fake.handler), **{k: v for k, v in kw.items() if k != "transport"}),
    )
    return fake


async def indexed_doc(api, **form):
    events = parse_sse((await upload(api, **form)).text)
    assert events[-1]["event"] == "done"
    return events[-1]["document"]


async def analyze(api, doc_id, chat_model="Ultimate-code"):
    """Esegue il motore direttamente (come fa «Approfondisci» in background) e ne raccoglie gli eventi."""
    events: list[dict] = []
    assert doc_analysis.claim(doc_id)
    try:
        await doc_analysis.analyze_document(
            doc_id=doc_id, model=chat_model, session_factory=api.factory, store=api.store, settings=api.settings, emit=events.append,
        )
    finally:
        doc_analysis.release(doc_id)
    return SimpleNamespace(status_code=200), events


# ------------------------------------------------------------------ analisi con un solo prompt

async def test_single_prompt_analysis_uses_the_chat_model_and_is_saved_on_the_document(api, model):
    doc = await indexed_doc(api, corso="Analisi 1", doc_type="appunti")
    resp, events = await analyze(api, doc["id"], "Ultimate-code")
    assert resp.status_code == 200
    assert events[-1]["event"] == "analysis_done" and events[-1]["model"] == "Ultimate-code"
    assert any(e["event"] == "progress" and e["stage"] == "analyzing" for e in events)

    assert len(model.calls) == 1
    call = model.calls[0]
    assert call["model"] == "Ultimate-code" and call["stream"] is False
    prompt = call["messages"][-1]["content"]
    assert "[pagina 1]" in prompt and "[pagina 3]" in prompt and "derivata" in prompt and "Analisi 1" in prompt
    assert "dispensa.pdf" in prompt

    saved = (await api.client.get(f"/documents/{doc['id']}/layers/L1")).json()
    assert saved["analysis"].startswith("## Sintesi") and saved["model"] == "Ultimate-code" and saved["analyzed_at"]
    listed = (await api.client.get(f"/documents/{doc['id']}")).json()
    assert listed["has_analysis"] is True and listed["analysis_model"] == "Ultimate-code"
    assert "analysis" not in listed                  # il testo lungo non viaggia con la lista dei documenti


async def test_max_tokens_is_sent_only_when_set(api, model):
    doc = await indexed_doc(api)
    api.settings.ANALYSIS_MAX_OUTPUT_TOKENS = 1234
    await analyze(api, doc["id"])
    api.settings.ANALYSIS_MAX_OUTPUT_TOKENS = 0
    await analyze(api, doc["id"])
    assert model.calls[0]["max_tokens"] == 1234 and "max_tokens" not in model.calls[1]


# ------------------------------------------------------------------ file grandi: blocchi e unione

async def test_large_documents_are_read_in_blocks_and_merged(api, model):
    doc = await indexed_doc(api)
    api.settings.ANALYSIS_SINGLE_MAX_CHARS = 100
    api.settings.ANALYSIS_BLOCK_CHARS = 5000                      # un blocco per pagina non serve: forzo blocchi piccoli sotto
    api.settings.ANALYSIS_BLOCK_CHARS = 200
    resp, events = await analyze(api, doc["id"])
    assert events[-1]["event"] == "analysis_done"
    parts = [c for c in model.calls if "PARTE del documento" in c["messages"][-1]["content"]]
    merges = [c for c in model.calls if "ANALISI PARZIALE" in c["messages"][-1]["content"]]
    assert len(parts) == 3 and len(merges) == 1
    assert "pagine 1 e 1" in parts[0]["messages"][-1]["content"]
    merge_prompt = merges[0]["messages"][-1]["content"]
    assert all(f"ANALISI PARZIALE {i}" in merge_prompt for i in (1, 2, 3))
    assert events[-1]["analysis"].startswith("## Indice unito")
    messages = [e["message"] for e in events if e["event"] == "progress"]
    assert any("parte 1 di 3" in m for m in messages) and any("Unisco" in m for m in messages)
    percents = [e["percent"] for e in events if e["event"] == "progress"]
    assert percents == sorted(percents) and max(percents) <= 100


async def test_many_partial_analyses_are_merged_in_several_rounds(api, model):
    doc = await indexed_doc(api)
    model.part_len = 150                                          # le analisi parziali non stanno tutte in un gruppo
    api.settings.ANALYSIS_SINGLE_MAX_CHARS = 100
    api.settings.ANALYSIS_BLOCK_CHARS = 200
    _, events = await analyze(api, doc["id"])
    merges = [c for c in model.calls if "ANALISI PARZIALE" in c["messages"][-1]["content"]]
    assert len(model.calls) == 5 and len(merges) == 2
    assert events[-1]["event"] == "analysis_done"


async def test_saved_analysis_is_capped(api, model):
    doc = await indexed_doc(api)
    api.settings.ANALYSIS_STORE_MAX_CHARS = 30
    _, events = await analyze(api, doc["id"])
    assert len(events[-1]["analysis"]) == 30 and events[-1]["analysis"].endswith("…")


# ------------------------------------------------------------------ errori: l'analisi precedente non si perde

async def _seed_analysis(api, doc_id):
    async with api.factory() as db:
        d = await db.get(dm.Document, doc_id)
        d.analysis, d.analysis_model = "VECCHIA ANALISI", "vecchio"
        db.add(d)
        await db.commit()


async def _analysis_of(api, doc_id):
    return (await api.client.get(f"/documents/{doc_id}/layers/L1")).json()["analysis"]


@pytest.mark.parametrize("case", ["http_error", "empty", "length"])
async def test_a_failing_model_reports_the_reason_and_keeps_the_old_analysis(api, model, case):
    doc = await indexed_doc(api)
    await _seed_analysis(api, doc["id"])
    if case == "http_error":
        model.status = 503
    elif case == "empty":
        model.empty = True
    else:
        model.length_only = True
    _, events = await analyze(api, doc["id"])
    assert events[-1]["event"] == "error" and events[-1]["message"]
    assert not any(e["event"] == "analysis_done" for e in events)
    assert await _analysis_of(api, doc["id"]) == "VECCHIA ANALISI"
    assert not doc_analysis.is_running(doc["id"])                  # il documento si può riprovare subito
    if case == "length":
        assert "token" in events[-1]["message"]


async def test_empty_answer_is_retried_once_before_giving_up(api, model):
    doc = await indexed_doc(api)
    model.empty = True
    await analyze(api, doc["id"])
    assert len(model.calls) == doc_analysis.ATTEMPTS


async def test_a_block_failing_midway_stops_without_saving_anything(api, model):
    doc = await indexed_doc(api)
    api.settings.ANALYSIS_SINGLE_MAX_CHARS = 100
    api.settings.ANALYSIS_BLOCK_CHARS = 200
    model.fail_on_call = 2
    _, events = await analyze(api, doc["id"])
    assert events[-1]["event"] == "error" and "Parte 2 di 3" in events[-1]["message"]
    assert await _analysis_of(api, doc["id"]) is None


async def test_think_tags_never_end_up_in_the_analysis(api, monkeypatch):
    doc = await indexed_doc(api)

    def handler(request):
        text = "<think>ragiono sul file</think>## Sintesi\nSolo questo."
        return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}]})

    monkeypatch.setattr(
        doc_analysis.httpx, "AsyncClient",
        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **{k: v for k, v in kw.items() if k != "transport"}),
    )
    _, events = await analyze(api, doc["id"])
    assert events[-1]["analysis"] == "## Sintesi\nSolo questo."


# ------------------------------------------------------------------ regole della Mappa (L1)

async def test_only_one_map_at_a_time_and_delete_is_refused_while_running(api, model):
    doc = await indexed_doc(api)
    assert doc_analysis.claim(doc["id"]) is True
    assert doc_analysis.claim(doc["id"]) is False                  # già in corso
    assert (await api.client.delete(f"/documents/{doc['id']}/layers/L1")).status_code == 409
    doc_analysis.release(doc["id"])
    assert model.calls == []


async def test_other_users_documents_and_unknown_ids_are_404(api, model):
    doc = await indexed_doc(api)
    api.state["user"] = "altro"
    for call in (api.client.get, api.client.delete):
        assert (await call(f"/documents/{doc['id']}/layers/L1")).status_code == 404
    assert (await api.client.post(f"/documents/{doc['id']}/layers/L1/cancel")).status_code == 404
    api.state["user"] = "tester"
    assert (await api.client.get("/documents/nope/layers/L1")).status_code == 404


async def test_the_removed_analysis_endpoints_are_gone(api):
    doc = await indexed_doc(api)
    for method, url in (("post", "analyze"), ("post", "analyze/cancel"), ("get", "analysis"), ("get", "analysis/estimate"), ("delete", "analysis")):
        resp = await getattr(api.client, method)(f"/documents/{doc['id']}/{url}")
        assert resp.status_code in (404, 405), url


async def test_map_can_be_read_before_it_exists_and_deleted_after(api, model):
    doc = await indexed_doc(api)
    empty = (await api.client.get(f"/documents/{doc['id']}/layers/L1")).json()
    assert empty["analysis"] is None and empty["model"] is None and empty["analyzed_at"] is None
    assert (await api.client.get(f"/documents/{doc['id']}")).json()["has_analysis"] is False
    await analyze(api, doc["id"])
    assert (await api.client.get(f"/documents/{doc['id']}")).json()["has_analysis"] is True
    assert (await api.client.delete(f"/documents/{doc['id']}/layers/L1")).status_code == 204
    assert (await _analysis_of(api, doc["id"])) is None
    assert (await api.client.get(f"/documents/{doc['id']}")).json()["has_analysis"] is False


async def test_a_document_deleted_during_the_analysis_is_reported(api, monkeypatch):
    doc = await indexed_doc(api)

    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": "## Sintesi"}, "finish_reason": "stop"}]})

    monkeypatch.setattr(
        doc_analysis.httpx, "AsyncClient",
        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **{k: v for k, v in kw.items() if k != "transport"}),
    )
    events: list[dict] = []
    async with api.factory() as db:
        d = await db.get(dm.Document, doc["id"])
        await db.delete(d)
        await db.commit()
    result = await doc_analysis.analyze_document(
        doc_id=doc["id"], model="m", session_factory=api.factory, store=api.store,
        settings=api.settings, emit=events.append,
    )
    assert result == doc_analysis.FAILED and events[-1]["event"] == "error"


# ------------------------------------------------------------------ annullamento

async def test_a_running_map_can_be_cancelled_and_leaves_the_document_untouched(api, monkeypatch):
    import asyncio

    doc = await indexed_doc(api)

    async def slow(request):
        await asyncio.sleep(30)
        return httpx.Response(200, json={"choices": [{"message": {"content": "## Mai"}, "finish_reason": "stop"}]})

    monkeypatch.setattr(
        doc_analysis.httpx, "AsyncClient",
        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(slow), **{k: v for k, v in kw.items() if k != "transport"}),
    )
    events: list[dict] = []
    assert doc_analysis.claim(doc["id"])
    task = asyncio.create_task(doc_analysis.analyze_document(
        doc_id=doc["id"], model="m", session_factory=api.factory, store=api.store, settings=api.settings, emit=events.append))
    doc_analysis.register_task(doc["id"], task)
    await asyncio.sleep(0.2)                                   # il modello è già stato chiamato
    assert doc_analysis.is_running(doc["id"])

    assert (await api.client.post(f"/documents/{doc['id']}/layers/L1/cancel")).status_code == 204
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5)
    doc_analysis.release(doc["id"])
    assert events[-1]["event"] == "cancelled" and events[-1]["document_id"] == doc["id"]
    assert not any(e["event"] == "analysis_done" for e in events)
    assert (await _analysis_of(api, doc["id"])) is None
    assert doc_analysis.claim(doc["id"]) is True               # dopo l'annullamento il documento è di nuovo libero
    doc_analysis.release(doc["id"])


async def test_cancel_without_a_running_map_is_a_409(api):
    doc = await indexed_doc(api)
    nothing = await api.client.post(f"/documents/{doc['id']}/layers/L1/cancel")
    assert nothing.status_code == 409 and "Nessuna Mappa in corso" in nothing.json()["message"]


# ------------------------------------------------------------------ Blocco 6b: costo reale delle chiamate

def _client(handler):
    return httpx.AsyncClient(base_url="http://omni", transport=httpx.MockTransport(handler))


def _ok(content, usage=None):
    body = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body)


async def test_call_model_counts_real_usage():
    async with _client(lambda r: _ok("ciao", {"prompt_tokens": 120, "completion_tokens": 7})) as c:
        a = await doc_analysis.call_model(c, "m", [{"role": "user", "content": "x" * 400}], 100)
    assert (a.calls, a.tokens_in, a.tokens_out) == (1, 120, 7)


async def test_call_model_estimates_when_usage_is_missing():
    async with _client(lambda r: _ok("y" * 80)) as c:
        a = await doc_analysis.call_model(c, "m", [{"role": "user", "content": "x" * 400}], 100)
    assert (a.calls, a.tokens_in, a.tokens_out) == (1, 100, 20)


async def test_call_model_counts_the_retry_after_an_empty_answer():
    answers = iter([_ok(""), _ok("finalmente", {"prompt_tokens": 50, "completion_tokens": 3})])
    async with _client(lambda r: next(answers)) as c:
        a = await doc_analysis.call_model(c, "m", [{"role": "user", "content": "z" * 40}], 100)
    assert a.text == "finalmente" and a.calls == 2 and a.tokens_in == 10 + 50


async def test_call_model_http_error_costs_nothing():
    async with _client(lambda r: httpx.Response(500, text="boom")) as c:
        a = await doc_analysis.call_model(c, "m", [{"role": "user", "content": "x"}], 100)
    assert a.error and a.calls == 0 and a.tokens_in == 0


async def test_engine_stats_are_the_real_cost_and_feed_the_layers_table(api, model, session_factory):
    doc = await indexed_doc(api)
    stats: dict = {}
    assert doc_analysis.claim(doc["id"])
    outcome = await doc_analysis.analyze_document(
        doc_id=doc["id"], model="m", session_factory=api.factory, store=api.store, settings=api.settings, emit=lambda e: None, stats=stats)
    doc_analysis.release(doc["id"])
    assert outcome == doc_analysis.DONE and stats["calls"] == len(model.calls) == 1 and stats["tokens_in"] > 0 and stats["tokens_out"] > 0
    from app.services import layers as layers_service
    await layers_service.finish_l1(session_factory, None, doc["id"], "tester", stats, outcome)
    async with session_factory() as db:
        row = (await layers_service.stored_rows(db, doc["id"]))["L1"]
    assert (row.llm_calls, row.tokens_in, row.tokens_out) == (stats["calls"], stats["tokens_in"], stats["tokens_out"])


# ------------------------------------------------------------------ copertura della Mappa

def test_coverage_report_lists_skipped_pages_as_ranges():
    pages = [(1, "a"), (2, "b"), (3, "c"), (7, "d"), (9, "e")]
    cov = doc_analysis.coverage_report(10, pages, chunks_read=5, chunks_total=5)
    assert (cov["pages_total"], cov["pages_read"], cov["pages_skipped"]) == (10, 5, 5)
    assert cov["skipped_ranges"] == "4–6, 8, 10" and cov["truncated"] is False


def test_coverage_report_flags_truncation_and_unknown_totals():
    cov = doc_analysis.coverage_report(0, [(1, "a"), (2, "b")], chunks_read=3000, chunks_total=3500)
    assert cov["pages_total"] == 2 and cov["pages_skipped"] == 0 and cov["truncated"] is True
    assert doc_analysis.coverage_report(0, [(1, "a")], 1, None)["truncated"] is False


async def test_coverage_is_recorded_with_the_map_and_survives_cache_recovery(api, model, session_factory):
    from app.services import layers as layers_service
    doc = await indexed_doc(api)
    stats: dict = {}
    assert doc_analysis.claim(doc["id"])
    outcome = await doc_analysis.analyze_document(
        doc_id=doc["id"], model="m", session_factory=api.factory, store=api.store, settings=api.settings, emit=lambda e: None, stats=stats)
    doc_analysis.release(doc["id"])
    assert stats["coverage"]["pages_read"] >= 1 and stats["coverage"]["truncated"] is False
    await layers_service.finish_l1(session_factory, None, doc["id"], "tester", stats, outcome)
    got = (await api.client.get(f"/documents/{doc['id']}/layers/L1")).json()
    assert got["coverage"] == stats["coverage"]
    # eliminata la Mappa, la copertura non si mostra più; la copia in cache la riporta con la Mappa recuperata
    assert (await api.client.delete(f"/documents/{doc['id']}/layers/L1")).status_code == 204
    assert (await api.client.get(f"/documents/{doc['id']}/layers/L1")).json()["coverage"] is None
    async with session_factory() as db:
        d = await db.get(dm.Document, doc["id"])
        assert await layers_service.restore_from_cache(db, d) is not None
    assert (await api.client.get(f"/documents/{doc['id']}/layers/L1")).json()["coverage"] == stats["coverage"]
