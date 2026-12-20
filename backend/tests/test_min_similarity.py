"""Soglia di pertinenza (min_similarity) e strumento di calibrazione."""
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.models.schemas import SearchRequest
from app.tools.calibrate_search import (
    IN_TOPIC,
    OFF_TOPIC,
    Measurement,
    Question,
    format_report,
    main,
    parse_questions,
    recommend_threshold,
)
from tests.pdf_factory import sample_pdf
from tests.phase2_support import (  # noqa: F401
    api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings, upload,
)
from tests.test_search import StubStore, StubEmbedder, _search, point

pytestmark = pytest.mark.asyncio


# ------------------------------------------------------------------ servizio di ricerca

async def test_min_similarity_drops_hits_below_the_threshold_before_top_k():
    dense = [point("lontano", [0, 1]), point("medio", [1, 1]), point("vicino", [1, 0])]
    hits = await _search(StubStore(dense, []), vec=(1.0, 0.0), top_k=1, min_similarity=0.5)
    # il filtro precede il taglio: "lontano" (1° per RRF ma coseno 0) è escluso e top_k=1 non lo restituisce
    assert [h.point_id for h in hits] == ["medio"]


async def test_min_similarity_zero_keeps_everything_and_one_keeps_only_identical_direction():
    dense = [point("A", [1, 0]), point("B", [0, 1]), point("C", [1, 1])]
    assert len(await _search(StubStore(dense, []), vec=(1.0, 0.0), top_k=10, min_similarity=0.0)) == 3
    only = await _search(StubStore(dense, []), vec=(1.0, 0.0), top_k=10, min_similarity=1.0)
    assert [h.point_id for h in only] == ["A"]


async def test_nothing_above_threshold_returns_an_empty_list():
    dense = [point("A", [0, 1])]
    assert await _search(StubStore(dense, []), vec=(1.0, 0.0), top_k=5, min_similarity=0.3) == []


async def test_bm25_only_hit_below_threshold_is_dropped_too():
    sparse = [point("parole_uguali_ma_altro_argomento", [0, 1])]
    assert await _search(StubStore([], sparse), vec=(1.0, 0.0), top_k=5, min_similarity=0.3) == []


async def test_threshold_is_inclusive():
    hits = await _search(StubStore([point("A", [3, 4])], []), vec=(1.0, 0.0), top_k=5, min_similarity=0.6)
    assert len(hits) == 1  # coseno esattamente 0.6


# ------------------------------------------------------------------ schema, config, endpoint

async def test_request_validates_min_similarity_range():
    assert SearchRequest(query="x").min_similarity is None
    assert SearchRequest(query="x", min_similarity=0.3).min_similarity == 0.3
    for bad in (-0.1, 1.5):
        with pytest.raises(ValidationError):
            SearchRequest(query="x", min_similarity=bad)


async def test_settings_default_is_off_and_rejects_out_of_range():
    assert Settings(SEARCH_MIN_SIMILARITY=0.25, EMBEDDING_DIM=None).SEARCH_MIN_SIMILARITY == 0.25
    for bad in (-0.01, 1.01):
        with pytest.raises(ValidationError):
            Settings(SEARCH_MIN_SIMILARITY=bad, EMBEDDING_DIM=None)
    # il default dichiarato (indipendente dal .env di chi esegue i test): soglia spenta
    assert Settings.model_fields["SEARCH_MIN_SIMILARITY"].default == 0.0


async def _indexed(api):
    resp = await upload(api, sample_pdf())
    assert resp.status_code in (200, 201, 202)
    return resp


async def test_endpoint_uses_server_default_and_request_overrides_it(api):
    await _indexed(api)
    api.settings.SEARCH_MIN_SIMILARITY = 0.0  # il .env locale può avere una soglia: qui si parte da "spenta"
    base = (await api.client.post("/search", json={"query": "derivata", "top_k": 5})).json()
    assert base["total"] > 0 and base["min_similarity"] == 0.0

    api.settings.SEARCH_MIN_SIMILARITY = 0.9999
    strict = (await api.client.post("/search", json={"query": "derivata", "top_k": 5})).json()
    assert strict["min_similarity"] == 0.9999 and strict["total"] < base["total"]

    over = (await api.client.post("/search", json={"query": "derivata", "top_k": 5, "min_similarity": 0.0})).json()
    assert over["min_similarity"] == 0.0 and over["total"] == base["total"]


async def test_endpoint_returns_empty_results_not_an_error_when_nothing_is_pertinent(api):
    await _indexed(api)
    resp = await api.client.post("/search", json={"query": "derivata", "min_similarity": 1.0})
    body = resp.json()
    assert resp.status_code == 200  # "non trovato" non è un errore
    assert body["total"] == len(body["results"]) and all(r["similarity"] >= 1.0 for r in body["results"])
    assert body["min_similarity"] == 1.0


async def test_endpoint_rejects_invalid_threshold(api):
    resp = await api.client.post("/search", json={"query": "x", "min_similarity": 2})
    assert resp.status_code == 422


# ------------------------------------------------------------------ calibrazione (puro)

def M(kind, sim, where="a.pdf p.1"):
    return Measurement(Question("domanda", kind), sim, where)


async def test_parse_questions_sections_comments_and_blank_lines():
    text = "﻿# commento\n\nCos'è un autovalore?\nSeconda?\n# FUORI  contesto\nQuanti pesci?\n# altro commento\nTerza fuori\n"
    qs = parse_questions(text)
    assert [(q.text, q.kind) for q in qs] == [
        ("Cos'è un autovalore?", IN_TOPIC), ("Seconda?", IN_TOPIC),
        ("Quanti pesci?", OFF_TOPIC), ("Terza fuori", OFF_TOPIC),
    ]
    assert parse_questions("\n# solo commenti\n") == []


async def test_recommendation_when_groups_are_separated_favors_recall():
    rec = recommend_threshold([M(IN_TOPIC, 0.345), M(IN_TOPIC, 0.41), M(OFF_TOPIC, 0.227), M(OFF_TOPIC, 0.2)])
    assert rec.separated and rec.threshold == pytest.approx(0.227 + (0.345 - 0.227) / 3, abs=1e-3)
    assert 0.227 < rec.threshold < (0.227 + 0.345) / 2   # più vicina al caso fuori contesto che al punto medio


async def test_recommendation_with_a_tiny_margin_is_cautious_not_the_separation_point():
    # dati reali dell'utente: peggiore in tema 0.361, migliore fuori contesto 0.350
    inside = [0.361, 0.378, 0.394, 0.466, 0.578, 0.490, 0.577]
    outside = [0.227, 0.318, 0.264, 0.193, 0.248, 0.350]
    rec = recommend_threshold([M(IN_TOPIC, v) for v in inside] + [M(OFF_TOPIC, v) for v in outside])
    assert rec.weak and rec.separated and rec.threshold == pytest.approx(0.311)
    assert rec.threshold < min(inside) and "ATTENZIONE" in rec.message and "2 domande su 6" in rec.message


async def test_recommendation_with_a_comfortable_margin_is_not_weak():
    rec = recommend_threshold([M(IN_TOPIC, 0.50), M(OFF_TOPIC, 0.30)])
    assert rec.separated and not rec.weak


async def test_recommendation_when_groups_overlap_never_loses_a_true_answer_and_warns():
    rec = recommend_threshold([M(IN_TOPIC, 0.30), M(IN_TOPIC, 0.40), M(OFF_TOPIC, 0.32), M(OFF_TOPIC, 0.2)])
    assert not rec.separated and rec.threshold < 0.30 and "ATTENZIONE" in rec.message
    assert "1 domande su 2" in rec.message


@pytest.mark.parametrize("ms", [[], [M(IN_TOPIC, 0.3)], [M(OFF_TOPIC, 0.2)], [M(IN_TOPIC, None), M(OFF_TOPIC, 0.2)]])
async def test_recommendation_needs_both_groups(ms):
    rec = recommend_threshold(ms)
    assert rec.threshold is None and "Servono" in rec.message


async def test_format_report_shows_each_question_and_the_env_line():
    ms = [M(IN_TOPIC, 0.345, "cronoprogramma.pdf p.1"), M(OFF_TOPIC, 0.227, "diritto.pdf p.2"), M(OFF_TOPIC, None, "—")]
    report = format_report(ms, recommend_threshold(ms))
    assert "0.345" in report and "cronoprogramma.pdf p.1" in report and "—" in report
    assert "SEARCH_MIN_SIMILARITY=0.266" in report


async def test_main_reports_unreadable_and_empty_files(tmp_path, capsys):
    assert main([str(tmp_path / "manca.txt")]) == 2
    empty = tmp_path / "v.txt"
    empty.write_text("# niente\n", encoding="utf-8")
    assert main([str(empty)]) == 2
    assert "non contiene domande" in capsys.readouterr().err


# ------------------------------------------------------------------ calibrazione del reranker

def _mr(kind, sim, rel, where="f.pdf p.1"):
    return Measurement(Question("domanda", kind), sim, where, relevance=rel, where_relevance=where)


async def test_recommend_threshold_can_work_on_the_reranker_column():
    ms = [_mr(IN_TOPIC, 0.31, 0.92), _mr(IN_TOPIC, 0.36, 0.71), _mr(OFF_TOPIC, 0.35, 0.06), _mr(OFF_TOPIC, 0.30, 0.02)]
    cosine = recommend_threshold(ms)
    rerank = recommend_threshold(ms, "relevance")
    assert not cosine.separated                      # col coseno i gruppi si sovrappongono (0.31 < 0.35)…
    assert rerank.separated and not rerank.weak      # …col reranker no: è il motivo per cui serve
    assert 0.06 < rerank.threshold < 0.71


async def test_report_shows_the_relevance_column_and_both_env_lines_only_when_the_reranker_was_used():
    ms = [_mr(IN_TOPIC, 0.31, 0.92, "doc.pdf p.4"), _mr(OFF_TOPIC, 0.30, 0.02, "doc.pdf p.9")]
    report = format_report(ms, recommend_threshold(ms), recommend_threshold(ms, "relevance"))
    assert "rilevanza" in report and "0.920" in report and "doc.pdf p.4" in report
    assert "SEARCH_MIN_SIMILARITY=" in report and "RERANKER_MIN_SCORE=" in report
    plain = [Measurement(Question("d", IN_TOPIC), 0.4, "f.pdf p.1"), Measurement(Question("d", OFF_TOPIC), 0.2, "f.pdf p.2")]
    text = format_report(plain, recommend_threshold(plain))
    assert "rilevanza" not in text and "RERANKER_MIN_SCORE" not in text
