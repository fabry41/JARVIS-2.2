"""Reranker locale (cross-encoder): servizio, configurazione, integrazione nella ricerca della chat."""
import asyncio
import json

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.services import context as ctx
from app.services import reranker as rr
from app.services.reranker import LocalReranker, RerankerError, sigmoid
from app.services.search import SearchHit
from tests.phase2_support import (  # noqa: F401
    api, db_engine, fake_embedder, parse_sse, qdrant_store, session_factory, test_settings, upload,
)
from tests.test_context import _build, _user_with_doc, hit, settings

pytestmark = pytest.mark.asyncio


# ------------------------------------------------------------------ servizio

class FakeCrossEncoder:
    """Imita fastembed: restituisce punteggi GREZZI (logit) nello stesso ordine dei testi."""

    def __init__(self, logits=None):
        self.logits = logits
        self.calls: list[tuple[str, list[str], int]] = []

    def rerank(self, query, documents, batch_size=64, **kw):
        documents = list(documents)
        self.calls.append((query, documents, batch_size))
        if self.logits is not None:
            return iter(self.logits)
        return iter([float(len(d)) - 5 for d in documents])


async def test_sigmoid_maps_logits_to_0_1_without_overflow():
    assert sigmoid(0) == 0.5
    assert sigmoid(10) > 0.9999 and sigmoid(-10) < 0.0001
    assert sigmoid(1000) == 1.0 and 0.0 <= sigmoid(-1000) < 1e-300
    assert sigmoid(2) > sigmoid(1) > sigmoid(-1)


async def test_score_normalizes_raw_logits_and_keeps_the_order():
    model = FakeCrossEncoder([3.0, -4.0, 0.0])
    scores = await LocalReranker("m", model_factory=lambda: model, batch_size=4).score("domanda", ["a", "b", "c"])
    assert scores == pytest.approx([sigmoid(3.0), sigmoid(-4.0), 0.5])
    assert model.calls == [("domanda", ["a", "b", "c"], 4)]


async def test_score_of_nothing_is_empty_and_an_empty_query_is_an_error():
    r = LocalReranker("m", model_factory=lambda: FakeCrossEncoder())
    assert await r.score("domanda", []) == []
    for bad in ("", "   "):
        with pytest.raises(ValueError):
            await r.score(bad, ["testo"])
    assert not r.is_loaded                                       # nessun caricamento inutile


async def test_very_long_passages_are_truncated_before_scoring():
    model = FakeCrossEncoder([0.0])
    await LocalReranker("m", model_factory=lambda: model).score("q", ["x" * 10_000])
    assert len(model.calls[0][1][0]) == rr.MAX_CHARS_PER_PASSAGE


async def test_model_loads_once_even_with_concurrent_requests():
    loads = []

    def factory():
        import time
        loads.append(1)
        time.sleep(0.05)                    # caricamento lento: le altre richieste arrivano mentre è in corso
        return FakeCrossEncoder([0.0])

    r = LocalReranker("m", model_factory=factory)
    await asyncio.gather(*(r.score("q", ["t"]) for _ in range(5)))
    assert len(loads) == 1 and r.is_loaded


async def test_calculations_are_serialized():
    active = {"now": 0, "max": 0}

    class Slow:
        def rerank(self, query, documents, batch_size=64):
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
            import time
            time.sleep(0.02)
            active["now"] -= 1
            return iter([0.0] * len(list(documents)))

    r = LocalReranker("m", model_factory=Slow)
    await asyncio.gather(*(r.score("q", ["t"]) for _ in range(4)))
    assert active["max"] == 1


@pytest.mark.parametrize("bad", [[1.0], [1.0, 2.0, 3.0], [float("nan"), 1.0], [float("inf"), 0.0]])
async def test_unusable_model_output_is_an_error_not_a_silent_wrong_ranking(bad):
    with pytest.raises(RerankerError):
        await LocalReranker("m", model_factory=lambda: FakeCrossEncoder(bad)).score("q", ["a", "b"])


async def test_runtime_failure_becomes_a_reranker_error():
    class Broken:
        def rerank(self, *a, **k):
            raise RuntimeError("onnx esploso")

    with pytest.raises(RerankerError, match="onnx esploso"):
        await LocalReranker("m", model_factory=Broken).score("q", ["a"])


async def test_load_errors_are_explained_and_the_next_attempt_can_succeed():
    state = {"n": 0}

    def flaky():
        state["n"] += 1
        if state["n"] == 1:
            raise ConnectionError("huggingface.co irraggiungibile")
        return FakeCrossEncoder([0.0])

    r = LocalReranker("jinaai/x", cache_dir="/dati/modelli", model_factory=flaky)
    with pytest.raises(RerankerError) as exc:
        await r.score("q", ["a"])
    assert "jinaai/x" in str(exc.value) and "/dati/modelli" in str(exc.value) and "internet" in str(exc.value)
    assert not r.is_loaded
    assert await r.score("q", ["a"]) == [0.5]


async def test_missing_library_and_batch_size_validation():
    def no_lib():
        raise ImportError("fastembed")

    with pytest.raises(RerankerError, match="fastembed"):
        await LocalReranker("m", model_factory=no_lib).warmup()
    with pytest.raises(ValueError):
        LocalReranker("m", batch_size=0)


@pytest.mark.parametrize("exc, expected", [
    (OSError(28, "No space left"), "Spazio su disco"),
    (RuntimeError("External data path escapes model directory"), "ONNX Runtime rifiuta"),
    (RuntimeError("boh"), "Impossibile caricare"),
])
async def test_describe_load_error(exc, expected):
    assert expected in rr.describe_load_error("m", "/c", exc)


# ------------------------------------------------------------------ factory fastembed

async def test_factory_downloads_when_the_cache_is_empty_and_loads_offline_when_it_is_not(monkeypatch, tmp_path):
    import fastembed.rerank.cross_encoder as ce

    seen: list[dict] = []

    class Recorder:
        def __init__(self, **kw):
            seen.append(kw)

    monkeypatch.setattr(ce, "TextCrossEncoder", Recorder)
    cache = tmp_path / "modelli"
    rr.fastembed_reranker_factory("jinaai/x", str(cache), threads=6)()
    assert seen[-1] == {"model_name": "jinaai/x", "cache_dir": str(cache), "threads": 6, "local_files_only": False}
    (cache / "models--jinaai--x").mkdir()
    rr.fastembed_reranker_factory("jinaai/x", str(cache), threads=0)()
    assert seen[-1]["local_files_only"] is True and seen[-1]["threads"] is None


async def test_factory_falls_back_to_download_when_the_local_cache_is_incomplete(monkeypatch, tmp_path):
    import fastembed.rerank.cross_encoder as ce

    seen: list[bool] = []

    class Picky:
        def __init__(self, local_files_only, **kw):
            seen.append(local_files_only)
            if local_files_only:
                raise ValueError("cache incompleta")

    monkeypatch.setattr(ce, "TextCrossEncoder", Picky)
    (tmp_path / "models--jinaai--x").mkdir()
    rr.fastembed_reranker_factory("jinaai/x", str(tmp_path), 0)()
    assert seen == [True, False]


async def test_factory_repairs_symlinked_external_data(monkeypatch, tmp_path):
    import fastembed.rerank.cross_encoder as ce

    snap = tmp_path / "models--jinaai--x" / "snapshots" / "abc"
    blobs = tmp_path / "models--jinaai--x" / "blobs"
    snap.mkdir(parents=True)
    blobs.mkdir(parents=True)
    (blobs / "h").write_bytes(b"pesi")
    (snap / "model.onnx_data").symlink_to(blobs / "h")
    attempts: list[bool] = []

    class Strict:
        def __init__(self, local_files_only, **kw):
            attempts.append(local_files_only)
            if (snap / "model.onnx_data").is_symlink():
                raise RuntimeError("External data path escapes model directory")

    monkeypatch.setattr(ce, "TextCrossEncoder", Strict)
    rr.fastembed_reranker_factory("jinaai/x", str(tmp_path), 0)()
    assert not (snap / "model.onnx_data").is_symlink() and (snap / "model.onnx_data").read_bytes() == b"pesi"
    assert attempts == [True, True]


async def test_supported_rerankers_exist_in_fastembed():
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    known = {m["model"] for m in TextCrossEncoder.list_supported_models()}
    assert set(rr.SUPPORTED_RERANKERS) <= known


async def test_get_reranker_is_none_when_disabled_and_configured_when_set(monkeypatch):
    for model in ("", "jinaai/jina-reranker-v2-base-multilingual"):
        s = Settings(EMBEDDING_DIM=None, RERANKER_MODEL=model, RERANKER_BATCH_SIZE=3, EMBEDDING_CACHE_DIR="/m")
        monkeypatch.setattr(rr, "get_settings", lambda s=s: s)
        rr.get_reranker.cache_clear()
        got = rr.get_reranker()
        if model:
            assert isinstance(got, LocalReranker) and got.model_name == model
            assert got.batch_size == 3 and got.cache_dir == "/m"
        else:
            assert got is None
    rr.get_reranker.cache_clear()


# ------------------------------------------------------------------ configurazione

async def test_reranker_settings_defaults_and_validation(monkeypatch):
    # I default non devono dipendere dal .env né dalle variabili d'ambiente di chi esegue i test
    # (nel container reale RERANKER_MODEL e RERANKER_MIN_SCORE sono impostati).
    for name in ("RERANKER_MODEL", "RERANK_CANDIDATES", "RERANKER_MIN_SCORE", "RERANKER_BATCH_SIZE"):
        monkeypatch.delenv(name, raising=False)
    s = Settings(_env_file=None, EMBEDDING_DIM=None)
    assert (s.RERANKER_MODEL, s.RERANK_CANDIDATES, s.RERANKER_MIN_SCORE, s.RERANKER_BATCH_SIZE) == ("", 10, 0.0, 8)
    assert Settings(EMBEDDING_DIM=None, RERANKER_MODEL="  ").RERANKER_MODEL == ""
    assert Settings(EMBEDDING_DIM=None, RERANKER_MODEL="BAAI/bge-reranker-base").RERANKER_MODEL == "BAAI/bge-reranker-base"
    with pytest.raises(ValidationError, match="non supportato"):
        Settings(EMBEDDING_DIM=None, RERANKER_MODEL="mio/modello")
    for field in ("RERANK_CANDIDATES", "RERANKER_BATCH_SIZE"):
        with pytest.raises(ValidationError):
            Settings(EMBEDDING_DIM=None, **{field: 0})
    for bad in (-0.1, 1.1):
        with pytest.raises(ValidationError, match="RERANKER_MIN_SCORE"):
            Settings(EMBEDDING_DIM=None, RERANKER_MIN_SCORE=bad)


# ------------------------------------------------------------------ integrazione nella ricerca della chat

class FakeReranker:
    """Punteggio 0..1 deciso dal contenuto: una parola chiave nel testo vale quanto dice la tabella."""

    def __init__(self, table=None, error=None):
        self.table = table or {}
        self.error = error
        self.queries: list[str] = []

    async def score(self, query, texts):
        self.queries.append(query)
        if self.error:
            raise self.error
        return [next((v for k, v in self.table.items() if k in t), 0.0) for t in texts]


@pytest.fixture
def search_by_query(monkeypatch):
    """hybrid_search finto: restituisce candidati diversi per domanda e registra le chiamate."""
    state = {"calls": [], "by_query": {}, "default": []}

    async def fake(**kw):
        state["calls"].append(kw)
        stats = kw.get("stats")
        hits = state["by_query"].get(kw["query"], state["default"])
        if stats is not None:
            stats["best_similarity"] = max((h.similarity for h in hits), default=None)
        return [h for h in hits if h.similarity >= kw["min_similarity"]][: kw["top_k"]]

    monkeypatch.setattr(ctx, "hybrid_search", fake)
    return type("S", (), state | {"state": state})


CANDIDATES = lambda: [  # noqa: E731
    hit(1, "cronoprogramma: il primo giorno è il 25/09", sim=0.31),
    hit(2, "storia del diritto: Pufendorf e Thomasius", sim=0.36),
    hit(3, "porta 8000 per il backend", sim=0.28),
]


async def test_reranker_replaces_the_cosine_threshold_and_orders_by_relevance(session_factory, tmp_path, search_by_query):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    search_by_query.state["default"] = CANDIDATES()
    fake = FakeReranker({"cronoprogramma": 0.91, "Pufendorf": 0.02, "porta 8000": 0.4})
    async with session_factory() as db:
        built = await _build(db, user.id, settings=settings(SEARCH_MIN_SIMILARITY=0.31, RERANKER_MIN_SCORE=0.1,
                                                            CONTEXT_DOC_TOP_K=3), reranker=fake)
    assert built.documents_status == "found"
    # "porta 8000" ha coseno 0.28 (sotto la soglia) ma il reranker lo giudica pertinente: entra.
    assert [s.chunk_index for s in built.sources] == [1, 3]
    assert [s.relevance for s in built.sources] == [0.91, 0.4]
    assert built.sources[0].similarity == 0.31 and built.best_relevance == 0.91
    # Il passaggio "storia del diritto" (coseno più alto di tutti!) è escluso dal reranker.
    assert 2 not in [s.chunk_index for s in built.sources]
    call = search_by_query.calls[0]
    assert call["min_similarity"] == 0.0 and call["top_k"] == 10      # candidati ampi, niente soglia di coseno


async def test_order_follows_the_reranker_even_when_the_cosine_says_the_opposite(session_factory, tmp_path, search_by_query):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    search_by_query.state["default"] = [hit(1, "porta 8000", sim=0.45), hit(2, "cronoprogramma 25/09", sim=0.30)]
    fake = FakeReranker({"porta": 0.3, "cronoprogramma": 0.9})
    async with session_factory() as db:
        built = await _build(db, user.id, reranker=fake)
    assert [s.chunk_index for s in built.sources] == [2, 1]


async def test_nothing_above_the_rerank_threshold_means_not_in_the_documents(session_factory, tmp_path, search_by_query):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    search_by_query.state["default"] = CANDIDATES()
    fake = FakeReranker({"cronoprogramma": 0.05, "Pufendorf": 0.04})
    async with session_factory() as db:
        built = await _build(db, user.id, settings=settings(RERANKER_MIN_SCORE=0.2), reranker=fake)
    assert built.documents_status == "none_found" and built.sources == []
    assert built.best_relevance == 0.05 and built.rerank_min_score == 0.2
    assert "Nessun passaggio" in built.messages[0]["content"]


async def test_each_sub_question_is_scored_against_itself_and_results_are_merged_by_best_relevance(
    session_factory, tmp_path, search_by_query
):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    q = "dimmi il primo giorno del cronoprogramma e su che porta gira il backend"
    search_by_query.state["by_query"] = {
        q: [hit(1, "cronoprogramma 25/09", sim=0.27)],
        "dimmi il primo giorno del cronoprogramma": [hit(1, "cronoprogramma 25/09", sim=0.33)],
        "su che porta gira il backend": [hit(3, "porta 8000", sim=0.3), hit(1, "cronoprogramma 25/09", sim=0.2)],
    }

    class PerQuery(FakeReranker):
        async def score(self, query, texts):
            self.queries.append(query)
            return [0.8 if ("cronoprogramma" in t and "cronoprogramma" in query) or ("porta" in t and "porta" in query) else 0.01
                    for t in texts]

    fake = PerQuery()
    async with session_factory() as db:
        built = await _build(db, user.id, new_messages=[{"role": "user", "content": q}],
                             settings=settings(RERANKER_MIN_SCORE=0.5), reranker=fake)
    assert fake.queries == [q, "dimmi il primo giorno del cronoprogramma", "su che porta gira il backend"]
    assert sorted(s.chunk_index for s in built.sources) == [1, 3]       # ognuna delle due richieste trova il suo passaggio
    assert len({s.chunk_index for s in built.sources}) == 2             # senza doppioni


async def test_top_k_is_still_the_cap_and_candidates_never_go_below_it(session_factory, tmp_path, search_by_query):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    search_by_query.state["default"] = [hit(i, f"cronoprogramma {i}", sim=0.4) for i in range(1, 8)]
    fake = FakeReranker({"cronoprogramma": 0.9})
    async with session_factory() as db:
        built = await _build(db, user.id, settings=settings(CONTEXT_DOC_TOP_K=4, RERANK_CANDIDATES=2), reranker=fake)
    assert len(built.sources) == 4
    assert search_by_query.calls[0]["top_k"] == 4                      # max(RERANK_CANDIDATES, top_k)


@pytest.mark.parametrize("error", [RerankerError("modello non scaricato"), RuntimeError("boom")])
async def test_a_failing_reranker_falls_back_to_the_cosine_search_and_never_breaks_the_chat(
    session_factory, tmp_path, search_by_query, error
):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    search_by_query.state["default"] = CANDIDATES()
    async with session_factory() as db:
        built = await _build(db, user.id, settings=settings(SEARCH_MIN_SIMILARITY=0.30), reranker=FakeReranker(error=error))
    # ripiego: soglia di coseno 0.30 → passano 0.31 e 0.36, non 0.28
    assert built.documents_status == "found"
    assert sorted(s.chunk_index for s in built.sources) == [1, 2]
    assert all(s.relevance is None for s in built.sources)


async def test_without_a_reranker_nothing_changes(session_factory, tmp_path, search_by_query):
    user, _ = await _user_with_doc(session_factory, tmp_path)
    search_by_query.state["default"] = CANDIDATES()
    async with session_factory() as db:
        built = await _build(db, user.id, settings=settings(SEARCH_MIN_SIMILARITY=0.30, CONTEXT_DOC_TOP_K=3))
    assert sorted(s.chunk_index for s in built.sources) == [1, 2]
    assert built.best_relevance is None and built.rerank_min_score is None
    assert search_by_query.calls[0]["min_similarity"] == 0.30


async def test_search_failure_with_a_reranker_is_still_reported_as_unavailable(session_factory, tmp_path, monkeypatch):
    async def boom(**kw):
        raise RuntimeError("qdrant giù")

    monkeypatch.setattr(ctx, "hybrid_search", boom)
    user, _ = await _user_with_doc(session_factory, tmp_path)
    async with session_factory() as db:
        built = await _build(db, user.id, reranker=FakeReranker())
    assert built.documents_status == "unavailable"


# ------------------------------------------------------------------ persistenza e API

async def test_relevance_is_serialized_and_old_saved_sources_without_it_still_load():
    refs = ctx.sources_from_hits([SearchHit(point_id="p", doc_id="d", filename="f.pdf", pagina=2, chunk_index=3,
                                            text="t", similarity=0.3456789, score=0.1, relevance=0.912345)])
    assert refs[0].relevance == 0.9123 and refs[0].similarity == 0.3457
    assert ctx.load_sources(ctx.dump_sources(refs))[0]["relevance"] == 0.9123
    old = json.dumps([{"n": 1, "doc_id": "d", "filename": "f.pdf", "pagina": 1, "chunk_index": 0, "text": "t", "similarity": 0.4}])
    assert ctx.load_sources(old) == [{"n": 1, "doc_id": "d", "filename": "f.pdf", "pagina": 1, "chunk_index": 0,
                                      "text": "t", "similarity": 0.4, "relevance": None, "by_position": False}]
    no_rerank = ctx.sources_from_hits([hit(1)])
    assert no_rerank[0].relevance is None and no_rerank[0].by_position is False


def test_positional_hits_are_flagged_and_the_flag_survives_saving():
    pos = SearchHit(point_id="p", doc_id="d", filename="f.pdf", pagina=1, chunk_index=0, text="t",
                    similarity=0.0, score=0.0, sources=["posizione"])
    refs = ctx.sources_from_hits([pos, hit(2)])
    assert [r.by_position for r in refs] == [True, False]
    assert [x["by_position"] for x in ctx.load_sources(ctx.dump_sources(refs))] == [True, False]


async def _enable_reranker(api, monkeypatch, fake, **settings_kw):
    from app.api import completions
    from app.main import app
    from app.services.reranker import get_reranker

    api.settings.CONTEXT_DOC_TOP_K = 3
    for k, v in settings_kw.items():
        setattr(api.settings, k, v)
    monkeypatch.setattr(completions, "get_settings", lambda: api.settings)
    app.dependency_overrides[get_reranker] = lambda: fake


async def _ask(api, text="derivata"):
    body = {"chat_id": None, "model": "auto", "messages": [{"role": "user", "content": text}], "search_all": True}
    resp = await api.client.post("/chat/completions", json=body)
    assert resp.status_code == 200
    return [json.loads(b[6:]) for b in resp.text.split("\n\n") if b.startswith("data: ") and b != "data: [DONE]"]


@pytest.fixture
def omni_ok(monkeypatch):
    import httpx

    real = httpx.AsyncClient

    def handler(request):
        payload = json.loads(request.content)
        if payload.get("stream") is False:
            return httpx.Response(200, json={"choices": [{"message": {"content": "Titolo"}}]})
        body = f"data: {json.dumps({'choices': [{'delta': {'content': 'ok'}}]})}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})

    def make(**kw):
        return real(**kw) if "transport" in kw else real(transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(httpx, "AsyncClient", make)


async def test_chat_sends_relevance_in_the_sources_event_and_stores_it(api, omni_ok, monkeypatch):
    from tests.pdf_factory import sample_pdf

    await upload(api, sample_pdf())
    await _enable_reranker(api, monkeypatch, FakeReranker({"": 0.77}), RERANKER_MIN_SCORE=0.5)
    events = await _ask(api)
    sources = next(e for e in events if e.get("event") == "sources")["sources"]
    assert sources and all(s["relevance"] == 0.77 for s in sources)
    chat_id = next(e for e in events if e.get("event") == "session_ready")["chat_id"]
    stored = (await api.client.get(f"/chats/{chat_id}")).json()["messages"]
    assert all(s["relevance"] == 0.77 for s in stored[-1]["sources"])


async def test_no_relevant_documents_event_reports_the_reranker_numbers(api, omni_ok, monkeypatch):
    from tests.pdf_factory import sample_pdf

    await upload(api, sample_pdf())
    await _enable_reranker(api, monkeypatch, FakeReranker({"": 0.03}), RERANKER_MIN_SCORE=0.4)
    events = await _ask(api)
    ev = next(e for e in events if e.get("event") == "no_relevant_documents")
    assert ev["best_relevance"] == 0.03 and ev["rerank_min_score"] == 0.4
    assert not any(e.get("event") == "sources" for e in events)


# ------------------------------------------------------------------ strumento di calibrazione (colla con il database e il reranker)

@pytest.fixture
def calibration_env(monkeypatch, session_factory, test_settings):
    import app.core.config as config
    import app.database as database
    import app.services.embeddings as embeddings
    import app.services.qdrant_store as qdrant_store_mod
    import app.services.reranker as reranker_mod
    import app.services.search as search_mod

    state = {"reranker": None, "calls": []}

    async def fake_search(**kw):
        state["calls"].append(kw)
        return [
            SearchHit(point_id="a", doc_id="d", filename="storia.pdf", pagina=38, chunk_index=1,
                      text="Pufendorf e Thomasius", similarity=0.36, score=0.03),
            SearchHit(point_id="b", doc_id="d", filename="crono.pdf", pagina=8, chunk_index=2,
                      text="primo giorno 25/09", similarity=0.31, score=0.02),
        ]

    test_settings.RERANK_CANDIDATES = 10
    monkeypatch.setattr(database, "async_session_factory", session_factory)
    monkeypatch.setattr(config, "get_settings", lambda: test_settings)
    monkeypatch.setattr(qdrant_store_mod, "get_qdrant_store", lambda: object())
    monkeypatch.setattr(embeddings, "get_embedder", lambda: object())
    monkeypatch.setattr(reranker_mod, "get_reranker", lambda: state["reranker"])
    monkeypatch.setattr(search_mod, "hybrid_search", fake_search)
    return state


async def test_calibration_measures_cosine_and_reranker_on_the_same_candidates(calibration_env, session_factory, tmp_path):
    from app.tools.calibrate_search import IN_TOPIC, Question, measure
    await _user_with_doc(session_factory, tmp_path)
    calibration_env["reranker"] = FakeReranker({"primo giorno": 0.88, "Pufendorf": 0.03})
    out = await measure([Question("primo giorno?", IN_TOPIC)], None)
    m = out[0]
    assert m.similarity == 0.36 and m.where == "storia.pdf p.38"                     # miglior coseno: il passaggio SBAGLIATO
    assert m.relevance == 0.88 and m.where_relevance == "crono.pdf p.8"              # il reranker sceglie quello giusto


async def test_calibration_without_a_reranker_or_with_the_flag_off_measures_only_the_cosine(calibration_env, session_factory, tmp_path):
    from app.tools.calibrate_search import IN_TOPIC, Question, measure
    await _user_with_doc(session_factory, tmp_path)
    q = [Question("primo giorno?", IN_TOPIC)]
    assert (await measure(q, None))[0].relevance is None                              # RERANKER_MODEL vuoto
    calibration_env["reranker"] = FakeReranker({"": 0.9})
    assert (await measure(q, None, use_reranker=False))[0].relevance is None          # --no-rerank


async def test_calibration_cli_flag_is_wired(monkeypatch, tmp_path, capsys):
    import app.tools.calibrate_search as cs

    seen = {}

    async def fake_measure(questions, username, use_reranker=True):
        seen["use_reranker"] = use_reranker
        return [cs.Measurement(q, 0.4 if q.kind == cs.IN_TOPIC else 0.2, "f.pdf p.1") for q in questions]

    monkeypatch.setattr(cs, "measure", fake_measure)
    f = tmp_path / "d.txt"
    f.write_text("domanda in tema\n# fuori contesto\ndomanda fuori\n", encoding="utf-8")
    # main() usa asyncio.run: in un thread ha il suo event loop, separato da quello del test.
    assert await asyncio.to_thread(cs.main, [str(f), "--no-rerank"]) == 0
    assert seen["use_reranker"] is False and "SEARCH_MIN_SIMILARITY=" in capsys.readouterr().out
    assert await asyncio.to_thread(cs.main, [str(f)]) == 0 and seen["use_reranker"] is True
