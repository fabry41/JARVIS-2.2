"""Test della ricerca ibrida: fusione RRF (app/services/search.py) ed endpoint POST /search."""
import math
from types import SimpleNamespace

import pytest
from qdrant_client import models

from app.models import database_models as dm
from app.services.embeddings import EmbeddingError
from app.services.search import RRF_K, SearchFilters, build_filter, cosine, hybrid_search
from tests.pdf_factory import make_pdf, sample_pdf
from tests.phase2_support import (  # noqa: F401
    api,
    db_engine,
    fake_embedder,
    parse_sse,
    qdrant_store,
    session_factory,
    test_settings,
    upload,
)

pytestmark = pytest.mark.asyncio


# ======================================================= fusione RRF (unit, senza Qdrant)

def point(pid: str, vector: list[float] | None, **payload):
    base = {"doc_id": "d1", "filename": "a.pdf", "pagina": 1, "chunk_index": 0, "text": f"testo {pid}"}
    return SimpleNamespace(id=pid, payload={**base, **payload},
                           vector={"dense": vector} if vector is not None else None)


class StubStore:
    def __init__(self, dense, sparse_pts):
        self.legs = {"dense": dense, "sparse": sparse_pts}
        self.calls: list[tuple[str, int]] = []
        self.filters: list = []

    async def search_leg(self, *, using, query, query_filter, limit):
        self.calls.append((using, limit))
        self.filters.append(query_filter)
        return self.legs[using]


class StubEmbedder:
    def __init__(self, vec):
        self.vec = vec

    async def embed_query(self, text):
        return self.vec


async def _search(store, query="derivata", vec=(1.0, 0.0), **kw):
    return await hybrid_search(store=store, embedder=StubEmbedder(list(vec)), query=query, user_id="u1",
                               allowed_doc_ids=["d1"], **kw)


async def test_rrf_score_is_the_sum_of_reciprocal_ranks_across_both_legs():
    dense = [point("A", [1, 0]), point("B", [0, 1]), point("C", [1, 1])]
    sparse = [point("C", [1, 1]), point("D", [0, 1]), point("A", [1, 0])]
    hits = {h.point_id: h for h in await _search(StubStore(dense, sparse), top_k=10)}
    assert hits["A"].score == pytest.approx(1 / (RRF_K + 1) + 1 / (RRF_K + 3))   # 1° dense, 3° sparse
    assert hits["C"].score == pytest.approx(1 / (RRF_K + 3) + 1 / (RRF_K + 1))   # 3° dense, 1° sparse
    assert hits["B"].score == pytest.approx(1 / (RRF_K + 2))                      # solo dense
    assert hits["D"].score == pytest.approx(1 / (RRF_K + 2))                      # solo sparse


async def test_results_found_by_both_legs_outrank_those_found_by_one_and_sources_are_reported():
    dense = [point("solo_dense", [1, 0]), point("entrambi", [1, 0])]
    sparse = [point("entrambi", [1, 0]), point("solo_sparse", [0, 1])]
    hits = await _search(StubStore(dense, sparse), top_k=10)
    assert hits[0].point_id == "entrambi" and hits[0].sources == ["dense", "sparse"]
    by_id = {h.point_id: h for h in hits}
    assert by_id["solo_dense"].sources == ["dense"] and by_id["solo_sparse"].sources == ["sparse"]


async def test_similarity_is_the_exact_cosine_even_for_hits_found_only_by_bm25():
    dense = [point("A", [1, 0])]
    sparse = [point("B", [3, 4])]                       # trovato solo da BM25: il coseno viene dal vettore
    hits = {h.point_id: h for h in await _search(StubStore(dense, sparse), vec=(1.0, 0.0), top_k=5)}
    assert hits["A"].similarity == pytest.approx(1.0)
    assert hits["B"].similarity == pytest.approx(3 / 5)  # (1,0)·(3,4) / (1·5)


async def test_hit_without_a_dense_vector_gets_zero_similarity_instead_of_crashing():
    hits = await _search(StubStore([], [point("X", None)]), top_k=5)
    assert hits[0].similarity == 0.0


async def test_top_k_truncates_and_ties_break_by_similarity():
    dense = [point(f"p{i}", [1, 0]) for i in range(5)]
    assert len(await _search(StubStore(dense, []), top_k=3)) == 3
    a, b = point("lontano", [0, 1]), point("vicino", [1, 0])
    sparse = [a]
    dense = [b]                                          # stesso score RRF (1° in una gamba ciascuno)
    hits = await _search(StubStore(dense, sparse), vec=(1.0, 0.0), top_k=5)
    assert [h.point_id for h in hits] == ["vicino", "lontano"]


async def test_query_without_searchable_words_skips_the_bm25_leg():
    store = StubStore([point("A", [1, 0])], [point("Z", [1, 0])])
    hits = await _search(store, query="?!? ...", top_k=5)
    assert [c[0] for c in store.calls] == ["dense"]
    assert [h.point_id for h in hits] == ["A"]


async def test_candidates_limit_is_passed_to_each_leg_and_no_allowed_docs_means_no_work():
    store = StubStore([point("A", [1, 0])], [point("B", [1, 0])])
    await _search(store, top_k=5, candidates=77)
    assert sorted(store.calls) == [("dense", 77), ("sparse", 77)]

    empty = StubStore([], [])
    out = await hybrid_search(store=empty, embedder=StubEmbedder([1.0]), query="x", user_id="u1", allowed_doc_ids=[])
    assert out == [] and empty.calls == []


async def test_filter_always_contains_user_and_allowed_documents_plus_requested_metadata():
    flt = build_filter("u1", ["d1", "d2"], SearchFilters(corso="Analisi 1", doc_type="slide"))
    keys = {c.key: c.match for c in flt.must}
    assert keys["user_id"].value == "u1" and keys["doc_id"].any == ["d1", "d2"]
    assert keys["corso"].value == "Analisi 1" and keys["doc_type"].value == "slide"
    assert set(keys) == {"user_id", "doc_id", "corso", "doc_type"}                 # nessun filtro non richiesto


async def test_cosine_edge_cases():
    assert cosine([1, 0], [1, 0]) == pytest.approx(1.0)
    assert cosine([1, 0], [0, 1]) == pytest.approx(0.0)
    assert cosine([1, 0], [-1, 0]) == pytest.approx(-1.0)
    assert cosine([0, 0], [1, 1]) == 0.0
    assert math.isclose(cosine([2, 2], [1, 1]), 1.0)


# ======================================================= endpoint (indicizzazione vera, Qdrant in memoria)

DOC_B = make_pdf([
    ["La crittografia RSA usa chiavi pubbliche e private basate sui numeri primi."],
    ["Il protocollo TLS protegge la trasmissione dei dati sulla rete."],
])


async def _corpus(api):
    a = parse_sse((await upload(api, sample_pdf(), filename="analisi.pdf", corso="Analisi 1", doc_type="appunti")).text)[-1]["document"]
    b = parse_sse((await upload(api, DOC_B, filename="sicurezza.pdf", corso="Cybersecurity", doc_type="slide")).text)[-1]["document"]
    return a, b


async def _search_api(api, query, **body):
    return await api.client.post("/search", json={"query": query, **body})


async def test_lexical_query_finds_the_right_page_through_the_bm25_leg(api):
    a, b = await _corpus(api)
    resp = await _search_api(api, "pitagora")
    assert resp.status_code == 200
    body = resp.json()
    top = body["results"][0]
    assert (top["doc_id"], top["filename"], top["pagina"]) == (a["id"], "analisi.pdf", 2)
    assert "sparse" in top["sources"] and "Pitagora" in top["text"]
    assert (top["corso"], top["doc_type"]) == ("Analisi 1", "appunti")
    assert body["total"] == len(body["results"]) and body["embedding_model"] == "test/fake-8"
    assert isinstance(body["took_ms"], int) and body["took_ms"] >= 0 and body["query"] == "pitagora"


async def test_exact_chunk_text_is_found_by_both_legs_with_similarity_one(api):
    await _corpus(api)
    points, _ = await api.store.client.scroll(api.store.collection, with_payload=True, limit=50)
    target = next(p.payload for p in points if "TLS" in p.payload["text"])
    body = (await _search_api(api, target["text"])).json()
    top = body["results"][0]
    assert top["chunk_index"] == target["chunk_index"] and top["doc_id"] == target["doc_id"]
    assert top["similarity"] == pytest.approx(1.0, abs=1e-5) and top["sources"] == ["dense", "sparse"]
    assert top["score"] > body["results"][1]["score"]


async def test_search_is_accent_insensitive_like_the_indexing(api):
    parse_sse((await upload(api, make_pdf([["Perché la derivata esiste solo se la funzione è continua."]]))).text)
    top = (await _search_api(api, "perche continua")).json()["results"][0]
    assert "sparse" in top["sources"] and "Perché" in top["text"]


async def test_metadata_and_document_filters_restrict_results(api):
    a, b = await _corpus(api)
    only = lambda r: {x["doc_id"] for x in r.json()["results"]}
    assert only(await _search_api(api, "teorema", filters={"corso": "Analisi 1"})) == {a["id"]}
    assert only(await _search_api(api, "teorema", filters={"corso": "Cybersecurity"})) <= {b["id"]}
    assert only(await _search_api(api, "dati", filters={"doc_type": "slide"})) <= {b["id"]}
    assert only(await _search_api(api, "teorema", filters={"doc_ids": [b["id"]]})) <= {b["id"]}
    assert (await _search_api(api, "teorema", filters={"corso": "Inesistente"})).json()["results"] == []
    assert (await _search_api(api, "teorema", filters={"corso": "analisi 1"})).json()["results"] == []   # corrispondenza esatta


async def test_top_k_limits_the_number_of_results(api):
    await _corpus(api)
    assert len((await _search_api(api, "teorema", top_k=2)).json()["results"]) == 2
    assert len((await _search_api(api, "teorema", top_k=1)).json()["results"]) == 1


async def test_users_only_ever_see_their_own_documents(api):
    a, _ = await _corpus(api)
    api.state["user"] = "altro"
    parse_sse((await upload(api, make_pdf([["Documento privato dell'altro utente sul teorema"]]), filename="privato.pdf")).text)
    mine = (await _search_api(api, "teorema")).json()["results"]
    assert mine and {r["filename"] for r in mine} == {"privato.pdf"}
    api.state["user"] = "tester"
    theirs = (await _search_api(api, "teorema")).json()["results"]
    assert "privato.pdf" not in {r["filename"] for r in theirs}
    forced = await _search_api(api, "teorema", filters={"doc_ids": [mine[0]["doc_id"]]})   # id di un altro utente
    assert forced.json()["results"] == []


async def test_only_indexed_documents_are_searched(api):
    a, b = await _corpus(api)
    async with api.factory() as session:
        for doc_id, status in ((a["id"], "stale"), (b["id"], "processing")):
            doc = await session.get(dm.Document, doc_id)
            doc.status = status
            session.add(doc)
        await session.commit()
    api.embedder.queries.clear()
    assert (await _search_api(api, "teorema")).json()["results"] == []
    assert api.embedder.queries == []            # nessun documento ricercabile: nessun embedding calcolato


async def test_search_with_no_documents_at_all_returns_empty_without_touching_the_model(api):
    body = (await _search_api(api, "qualunque cosa")).json()
    assert body["results"] == [] and body["total"] == 0 and api.embedder.queries == []


@pytest.mark.parametrize("payload", [
    {"query": ""}, {"query": "   "}, {"query": "x" * 2001}, {"query": "ok", "top_k": 0}, {"query": "ok", "top_k": 51},
    {"query": "ok", "candidates": 5}, {"query": "ok", "candidates": 201}, {}, {"query": "ok", "filters": {"doc_ids": ["x"] * 201}},
])
async def test_invalid_requests_are_rejected_with_422(api, payload):
    assert (await api.client.post("/search", json=payload)).status_code == 422


async def test_query_is_trimmed_before_use(api):
    await _corpus(api)
    body = (await _search_api(api, "   pitagora  ")).json()
    assert body["query"] == "pitagora" and api.embedder.queries[-1] == "pitagora"


async def test_embedding_model_failure_is_a_503_with_the_reason(api):
    await _corpus(api)
    api.embedder.error = EmbeddingError("modello non caricabile: disco pieno")
    resp = await _search_api(api, "teorema")
    assert resp.status_code == 503 and "disco pieno" in resp.json()["message"]


async def test_qdrant_down_is_a_503(api, monkeypatch):
    await _corpus(api)

    async def down(**kwargs):
        raise ConnectionError("qdrant spento")

    monkeypatch.setattr(api.store, "search_leg", down)
    resp = await _search_api(api, "teorema")
    assert resp.status_code == 503 and "Qdrant" in resp.json()["message"]


async def test_results_are_deterministic_for_the_same_query(api):
    await _corpus(api)
    first = (await _search_api(api, "teorema derivata")).json()["results"]
    second = (await _search_api(api, "teorema derivata")).json()["results"]
    assert [(r["doc_id"], r["chunk_index"]) for r in first] == [(r["doc_id"], r["chunk_index"]) for r in second]


async def test_custom_validator_errors_are_a_422_with_readable_details_never_a_500(api):
    """Regressione: ValueError nel ctx dell'errore non era serializzabile e dava un 500."""
    resp = await api.client.post("/search", json={"query": "   "})
    assert resp.status_code == 422
    body = resp.json()
    assert body["error"] is True and body["status_code"] == 422
    assert "La domanda non può essere vuota." in str(body["details"])
