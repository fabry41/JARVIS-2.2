"""/chat/auto, /router/classify e /router/decision* con Decision 1 (Fase 10, blocco 10.1), end-to-end sull'app."""
import json

import httpx
import pytest

from app.main import app
from app.services import decision_router as dr
from app.services.activity import dump_activity, load_activity
from app.services.decision_client import DecisionClient, get_decision_client
from tests.decision_support import FakeDecisionApi
from tests.test_agent_api import FakeLlm
from tests.test_auto_chat import au, auto, route_event  # noqa: F401
from tests.knowledge_support import kg_engine, kg_factory, kg_settings  # noqa: F401
from tests.test_agent_api import (  # noqa: F401
    api, db_engine, fake_embedder, kinds, qdrant_store, session_factory, test_settings, ag,
)

KEY = "AIza-test-key-0123456789abcdef"


@pytest.fixture
def dec(au):
    dr.get_decision_stats().reset()
    fake = FakeDecisionApi()
    client = DecisionClient(transport=fake.transport)
    app.dependency_overrides[get_decision_client] = lambda: client
    au.set(GEMINI_API_KEY=KEY, DECISION_ENABLED=True)
    au.fake_decision, au.decision_client = fake, client
    yield au
    dr.get_decision_stats().reset()


async def test_la_rotta_decisa_porta_la_fonte_decision(dec):
    dec.fake_decision.route = "direct"
    dec.state.llm = FakeLlm([])
    stream, events = await auto({"message": "ciao"})
    d = route_event(events)
    assert stream.status == 200 and d["route"] == "direct" and d["source"] == "decision"
    assert d["engine"]["source"] == "decision" and d["engine"]["model_route"] == "direct" and d["engine"]["agree"] is True
    assert "Risposta " in "".join(e["choices"][0]["delta"]["content"] for e in events if "choices" in e)   # la chat risponde davvero
    assert len(dec.fake_decision.requests) == 1 and dec.fake_decision.bodies[0]["input"].endswith("Richiesta dell'utente:\nciao")


async def test_il_modello_puo_scegliere_l_agente(dec):
    dec.runtime.policy.set_blocked("terminal", False)
    dec.fake_decision.route = "agent"
    dec.state.llm = FakeLlm(["Hai 3 GB liberi."])
    _, events = await auto({"message": "Quanta memoria libera ho sul pc?"})
    d = route_event(events)
    assert d["route"] == "agent" and d["engine"]["agree"] is False and d["stream"] == "agui" and d["source"] == "decision"
    assert d["allowed_tools"] and "terminal_run" in d["allowed_tools"]


async def test_modello_in_errore_la_chat_risponde_con_l_euristica(dec):
    dec.fake_decision.respond = lambda r, b: httpx.Response(503, json={})
    dec.state.llm = FakeLlm([])
    stream, events = await auto({"message": "ciao"})
    d = route_event(events)
    assert stream.status == 200 and d["route"] == "direct" and d["source"] == "heuristic"
    assert d["engine"] == {"source": "heuristic-fallback", "reason": "server_error", "heuristic_route": "direct", "latency_ms": d["engine"]["latency_ms"], "detail": None}
    assert any("choices" in e for e in events)


async def test_il_kill_switch_vince_sul_modello_end_to_end(dec):
    for cat in ("terminal", "filesystem", "knowledge", "host_terminal"):
        dec.runtime.policy.set_blocked(cat, True)
    dec.fake_decision.route = "agent"
    dec.state.llm = FakeLlm([])
    _, events = await auto({"message": "ciao"})
    d = route_event(events)
    assert d["route"] == "direct" and d["degraded_reason"] == "agent_tools_blocked" and dec.state.llms == []


async def test_scelta_forzata_non_chiama_il_modello(dec):
    dec.state.llm = FakeLlm(["ok"])
    _, events = await auto({"message": "ciao", "force_route": "web"})
    d = route_event(events)
    assert d["source"] == "forced" and "engine" not in d and dec.fake_decision.requests == []


async def test_router_spento_non_chiama_il_modello(dec):
    dec.set(ROUTER_ENABLED=False)
    dec.state.llm = FakeLlm([])
    _, events = await auto({"message": "ciao"})
    assert route_event(events)["source"] == "disabled" and dec.fake_decision.requests == []


async def test_senza_chiave_si_usa_l_euristica_senza_richieste(dec):
    dec.set(GEMINI_API_KEY="")
    dec.state.llm = FakeLlm([])
    _, events = await auto({"message": "ciao"})
    d = route_event(events)
    assert d["engine"]["reason"] == "no_api_key" and d["source"] == "heuristic" and dec.fake_decision.requests == []


async def test_il_testo_dei_documenti_non_parte_mai_verso_google(dec):
    dec.state.llm = FakeLlm([])
    await auto({"message": "ciao"})
    sent = json.dumps(dec.fake_decision.bodies[0])
    assert set(dec.fake_decision.bodies[0]) == {"model", "input", "questions"} and KEY not in sent


async def test_classify_mostra_engine_ma_non_conta(dec):
    dec.fake_decision.route = "agent"
    dec.runtime.policy.set_blocked("terminal", False)
    data = (await dec.api.client.post("/router/classify", json={"message": "Quanta memoria libera ho sul pc?"})).json()
    assert data["route"] == "agent" and data["engine"]["source"] == "decision"
    assert dr.get_decision_stats().snapshot()["total"] == 0 and route_snapshot_total() == 0


def route_snapshot_total():
    from app.services import router as r
    return r.get_router_stats().snapshot()["total"]


async def test_endpoint_decision_stats(dec):
    dec.state.llm = FakeLlm([])
    await auto({"message": "ciao"})
    data = (await dec.api.client.get("/router/decision")).json()
    assert data["client"]["enabled"] is True and data["client"]["configured"] is True and data["client"]["model"] == "gemini-decision-1"
    assert data["routing"]["by_source"] == {"decision": 1} and data["client"]["breaker"]["state"] == "closed"
    assert KEY not in json.dumps(data)


async def test_endpoint_prova_connessione(dec):
    dec.fake_decision.route, dec.fake_decision.confidence = "agent", 0.99
    data = (await dec.api.client.post("/router/decision/test")).json()
    assert data["ok"] is True and data["route"] == "agent" and data["confidence"] == 0.99 and data["tokens"] == 190
    dec.fake_decision.respond = lambda r, b: httpx.Response(401, json={"error": {"code": 401, "message": "API key not valid"}})
    data = (await dec.api.client.post("/router/decision/test")).json()
    assert data["ok"] is False and data["reason"] == "auth" and data["http_status"] == 401 and KEY not in json.dumps(data)


async def test_endpoint_correzioni(dec):
    r = await dec.api.client.post("/router/corrections", json={"auto_route": "direct", "manual_route": "agent", "engine_source": "decision", "message": "ciao", "chat_id": "c1"})
    assert r.status_code == 202 and r.json() == {"recorded": True}
    snap = (await dec.api.client.get("/router/decision")).json()["routing"]
    assert snap["corrections"] == 1 and snap["corrections_by_pair"] == {"direct→agent": 1} and snap["corrections_on_decision"] == 1


@pytest.mark.parametrize("body", [
    {"auto_route": "direct", "manual_route": "direct"},
    {"auto_route": "direct", "manual_route": "altro"},
    {"auto_route": "direct", "manual_route": "agent", "extra": 1},
    {"manual_route": "agent"},
])
async def test_correzioni_non_valide_rifiutate(dec, body):
    r = await dec.api.client.post("/router/corrections", json=body)
    assert r.status_code == 422
    assert (await dec.api.client.get("/router/decision")).json()["routing"]["corrections"] == 0


def test_l_engine_si_salva_nell_attivita_della_chat():
    route = {"route": "direct", "source": "decision", "confidence": 0.9, "engine": {"source": "decision", "model_route": "direct"}, "segreto": "x"}
    stored = load_activity(dump_activity(route, None))
    assert stored["route"]["engine"] == {"source": "decision", "model_route": "direct"} and "segreto" not in stored["route"]
