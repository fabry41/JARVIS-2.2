"""Controllo «i passaggi bastano?» (Fase 10, blocco 10.4): decisione, fail-open, privacy, cadenza/tetto, cache e integrazione nella ricerca."""
from __future__ import annotations

import httpx
import pytest

from app.services import decision_client as dc, evidence_check as ec, retrieval
from app.services.decision_client import DecisionClient
from app.services.segment_triage import DailyCap, Throttle, VerdictCache
from tests.decision_support import FakeDecisionApi, decision_settings
from tests.kg_vec_support import OWNER
from tests.phase2_support import create_user, db_engine, fake_embedder, qdrant_store, session_factory, test_settings  # noqa: F401
from tests.knowledge_support import kg_engine, kg_factory, kg_settings  # noqa: F401
from tests.test_retrieval import TEXT_PIT, base, cfg, deps  # noqa: F401

EVIDENCE = [
    {"layer": "L0", "source": "geometria.pdf", "where": "pagina 3", "text": "Il teorema di Pitagora lega i lati del triangolo.", "score": 0.8},
    {"layer": "L0", "source": "geometria.pdf", "where": "pagina 4", "text": "Gli angoli interni sommano 180 gradi.", "score": 0.6},
]


def enough_response(p: float):
    def respond(req, body):
        return httpx.Response(200, json={"answers": {ec.Q_ENOUGH: {"type": "noul", "noul": p, "confidence": max(p, 1 - p)}},
                                         "usage": {"total_tokens": 900, "total_input_tokens": 900, "total_output_tokens": 0}})
    return respond


def make(tmp_path, p=0.03, **cfg_update):
    settings = decision_settings(tmp_path, **cfg_update)
    api = FakeDecisionApi()
    api.respond = enough_response(p)
    return settings, api, DecisionClient(transport=api.transport)


async def run_check(settings, client, evidence=EVIDENCE, query="Qual è la capitale della Francia?", cache=None, throttle=None):
    return await ec.check(settings, query, evidence, client=client, throttle=throttle or Throttle(), cache=cache if cache is not None else VerdictCache())


# ------------------------------------------------------------------ pura

def test_build_input_truncates_and_never_sends_file_names():
    long = {"text": "parola " * 400, "source": "segreto-contratto.pdf", "where": "pagina 9"}
    text = ec.build_input("Domanda?", [long] * 8, passages=3, chars=100)
    assert text.startswith("Domanda: Domanda?")
    assert text.count("\n[") == 3 and "[4]" not in text            # solo i primi 3
    assert "segreto-contratto" not in text and "pagina 9" not in text
    assert all(len(line) <= 100 + 6 for line in text.splitlines()[3:])


def test_decide_warns_only_when_sure():
    def answers(p):
        return {ec.Q_ENOUGH: {"type": "noul", "p": p, "confidence": 0.9}}
    assert ec.decide(answers(0.05), 0.85).warn is True        # 0.05 <= 0.15
    assert ec.decide(answers(0.15), 0.85).warn is True        # limite incluso
    assert ec.decide(answers(0.16), 0.85).warn is False
    assert ec.decide(answers(0.5), 0.85).warn is False
    v = ec.decide(answers(0.9), 0.85)
    assert v.enough is True and v.warn is False and v.p_enough == 0.9


def test_questions_are_valid_for_the_client():
    dc.check_questions(ec.build_questions())


# ------------------------------------------------------------------ chiamata

async def test_warns_when_model_sure_not_enough(tmp_path):
    settings, api, client = make(tmp_path, p=0.03)
    v = await run_check(settings, client)
    assert v.checked and v.warn and v.enough is False and v.reason == "model"
    body = api.bodies[0]
    assert body["questions"][ec.Q_ENOUGH]["type"] == "noul"
    assert "Domanda: Qual è la capitale della Francia?" in body["input"] and "Gli angoli interni" in body["input"]
    assert "geometria.pdf" not in body["input"]


async def test_no_warning_when_enough(tmp_path):
    settings, _, client = make(tmp_path, p=0.92)
    v = await run_check(settings, client)
    assert v.checked and v.enough is True and not v.warn


async def test_disabled_does_not_call(tmp_path):
    settings, api, client = make(tmp_path, DECISION_SUFFICIENCY_ENABLED=False)
    v = await run_check(settings, client)
    assert not v.checked and not v.warn and v.reason == "disabled" and api.requests == []


async def test_no_key_does_not_call(tmp_path):
    settings, api, client = make(tmp_path, GEMINI_API_KEY="")
    v = await run_check(settings, client)
    assert not v.warn and v.reason == dc.NO_KEY and api.requests == []


async def test_no_evidence_does_not_call(tmp_path):
    settings, api, client = make(tmp_path)
    v = await run_check(settings, client, evidence=[])
    assert v.reason == "no_evidence" and api.requests == []


async def test_privacy_blocks_everything_not_just_the_secret_passage(tmp_path):
    settings, api, client = make(tmp_path)
    secret = {**EVIDENCE[0], "text": "password: Sup3rSegreta123 da non dire a nessuno"}
    v = await run_check(settings, client, evidence=[EVIDENCE[1], secret])
    assert not v.warn and v.reason == dc.PRIVACY and api.requests == []


async def test_privacy_blocks_secret_in_the_question(tmp_path):
    settings, api, client = make(tmp_path)
    v = await run_check(settings, client, query="api_key=AIzaSyA1234567890abcdef usala")
    assert v.reason == dc.PRIVACY and api.requests == []


@pytest.mark.parametrize("status", [429, 500, 503, 404])
async def test_http_errors_are_fail_open(tmp_path, status):
    settings, api, client = make(tmp_path)
    api.respond = lambda req, body: httpx.Response(status, json={"error": {"message": "x"}})
    v = await run_check(settings, client)
    assert v.checked is False and v.warn is False and v.reason != "model"


async def test_invalid_response_is_fail_open(tmp_path):
    settings, api, client = make(tmp_path)
    api.respond = lambda req, body: httpx.Response(200, json={"answers": {}})
    v = await run_check(settings, client)
    assert not v.warn and v.reason == dc.INVALID


async def test_unexpected_exception_is_fail_open(tmp_path):
    settings, _, _ = make(tmp_path)

    class Boom:
        async def ask(self, *a, **k):
            raise RuntimeError("boom")
    v = await run_check(settings, Boom())
    assert not v.warn and v.reason == dc.INTERNAL


async def test_cache_same_input_calls_once(tmp_path):
    settings, api, client = make(tmp_path)
    cache = VerdictCache()
    a = await run_check(settings, client, cache=cache)
    b = await run_check(settings, client, cache=cache)
    assert len(api.requests) == 1 and a.warn and b.warn
    await run_check(settings, client, query="Un'altra domanda?", cache=cache)
    assert len(api.requests) == 2


async def test_daily_cap(tmp_path, monkeypatch):
    settings, api, client = make(tmp_path, DECISION_SUFFICIENCY_DAILY_MAX=1)
    monkeypatch.setattr(ec, "_daily", DailyCap())
    first = await run_check(settings, client, query="uno?")
    second = await run_check(settings, client, query="due?")
    assert first.reason == "model" and second.reason == "daily_cap" and not second.warn and len(api.requests) == 1


# ------------------------------------------------------------------ integrazione nella ricerca

async def test_retrieve_adds_notice_but_keeps_all_evidence(cfg, base, session_factory, qdrant_store, fake_embedder, tmp_path, monkeypatch):
    settings, api, client = make(tmp_path, p=0.02)
    monkeypatch.setattr(ec, "_client", client)
    monkeypatch.setattr(ec, "_throttle", Throttle())
    monkeypatch.setattr(ec, "_cache", VerdictCache())
    c = cfg.model_copy(update={"GEMINI_API_KEY": settings.GEMINI_API_KEY, "DECISION_ENABLED": True, "DECISION_LOG_FILE": settings.DECISION_LOG_FILE})
    res = await retrieval.retrieve(owner=OWNER, query="teorema di Pitagora", settings=c, deps=deps(session_factory, qdrant_store, fake_embedder))
    assert res["found"] and res["evidence"], "il controllo non deve mai togliere passaggi"
    assert ec.NOTICE in res["notice"]
    assert res["sufficiency"]["enough"] is False
    assert len(api.requests) == 1


async def test_retrieve_without_key_is_unchanged(cfg, base, session_factory, qdrant_store, fake_embedder):
    res = await retrieval.retrieve(owner=OWNER, query="teorema di Pitagora", settings=cfg, deps=deps(session_factory, qdrant_store, fake_embedder))
    assert res["found"] and "sufficiency" not in res and ec.NOTICE not in res.get("notice", "")


async def test_retrieve_enough_has_no_notice(cfg, base, session_factory, qdrant_store, fake_embedder, tmp_path, monkeypatch):
    settings, api, client = make(tmp_path, p=0.95)
    monkeypatch.setattr(ec, "_client", client)
    monkeypatch.setattr(ec, "_throttle", Throttle())
    monkeypatch.setattr(ec, "_cache", VerdictCache())
    c = cfg.model_copy(update={"GEMINI_API_KEY": settings.GEMINI_API_KEY, "DECISION_ENABLED": True, "DECISION_LOG_FILE": settings.DECISION_LOG_FILE})
    res = await retrieval.retrieve(owner=OWNER, query="teorema di Pitagora", settings=c, deps=deps(session_factory, qdrant_store, fake_embedder))
    assert res["sufficiency"]["enough"] is True and ec.NOTICE not in res.get("notice", "")


async def test_privacy_check_is_local_before_any_client_call(tmp_path):
    """Doppia difesa: il filtro locale deve fermare l'invio anche se il client non filtrasse."""
    settings, _, _ = make(tmp_path)
    calls = []

    class Recorder:
        async def ask(self, *a, **k):
            calls.append(a)
            raise AssertionError("non doveva partire")
    secret = {**EVIDENCE[0], "text": "password: Sup3rSegreta123 da non dire a nessuno"}
    v = await run_check(settings, Recorder(), evidence=[secret])
    assert v.reason == dc.PRIVACY and calls == []
