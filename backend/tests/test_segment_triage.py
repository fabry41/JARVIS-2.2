"""Triage dei segmenti del Grafo (Fase 10, blocco 10.3): decisione, fail-open, privacy, cadenza, cache e integrazione nell'indicizzatore."""
from __future__ import annotations

import time

import httpx
import pytest

from app.models import knowledge_models as km  # noqa: F401
from app.services import decision_client as dc
from app.services import kg_indexer, segment_triage as st
from app.services.decision_client import DecisionClient
from app.services.kg_extract import Segment
from app.services.kg_indexer import SourcePlan
from tests.decision_support import FakeDecisionApi
from tests.knowledge_support import fake_llm, kg_engine, kg_factory, kg_settings  # noqa: F401
from tests.phase2_support import test_settings  # noqa: F401
from tests.test_kg_indexer import clean_registry, run  # noqa: F401

LONG = "Il teorema di Pitagora collega i lati di un triangolo rettangolo e si dimostra con aree. " * 3


def seg(idx=0, text=LONG):
    return Segment(idx, f"pagina {idx + 1}", f"[pagina {idx + 1}]\n{text}")


def triage_answers(body, kind="indice", p_service=0.97, p_own=0.05):
    """Risposta valida alle due domande del triage: `kind` vince con `p_service`, «contenuto» prende il resto."""
    criteria = list(body["questions"][st.Q_KIND]["criteria"])
    probs = {c: 0.0 for c in criteria}
    probs[st.CONTENT] = 1.0 - p_service
    probs[kind if kind in probs else "indice"] = p_service if kind != st.CONTENT else 1.0 - p_service
    if kind == st.CONTENT:
        probs[st.CONTENT] = p_service
    chosen = max(probs, key=probs.get)
    return {"answers": {
        st.Q_KIND: {"type": "choice", "choice": chosen, "confidence": probs[chosen], "probabilities": probs},
        st.Q_OWN: {"type": "noul", "noul": p_own, "confidence": max(p_own, 1 - p_own)},
    }, "usage": {"total_tokens": 300, "total_input_tokens": 300, "total_output_tokens": 0}}


def scripted(api, mapping=None, default=("contenuto", 0.97, 0.9)):
    """`mapping`: sottostringa dell'estratto → (tipo, p_service, p_own). Tutto il resto = `default`."""
    def respond(req, body):
        text = body["input"]
        kind, ps, po = next((v for k, v in (mapping or {}).items() if k in text), default)
        return httpx.Response(200, json=triage_answers(body, kind, ps, po))
    api.respond = respond
    return api


@pytest.fixture(autouse=True)
def fresh_triage(monkeypatch):
    st._cache = st.VerdictCache()
    st._throttle = st.Throttle()
    st._daily = st.DailyCap()
    st._stats.reset()
    st._client = None
    yield
    st._client = None
    st._stats.reset()


def tsettings(base, **update):
    d = dict(GEMINI_API_KEY="AIza-test-key-0123456789abcdef", DECISION_ENABLED=True, DECISION_TRIAGE_ENABLED=True, DECISION_TRIAGE_RPM=100_000)
    d.update(update)
    return base.model_copy(update=d)


def use(api):
    st._client = DecisionClient(transport=api.transport)


# ------------------------------------------------------------------------------------------------ pezzi puri

def test_estratto_breve_passa_intero_e_senza_marcatori():
    assert st.excerpt("[pagina 4]\nCiao mondo\n\n[pagina 5]\nAltro", 1000) == "Ciao mondo\n\n\nAltro".replace("\n\n\n", "\n\n")  # i marcatori spariscono
    assert "[pagina" not in st.excerpt("[pagina 4]\nabc", 1000)


def test_estratto_lungo_tiene_inizio_e_fine_nel_limite():
    text = "INIZIO " + "x" * 5000 + " FINE"
    out = st.excerpt(text, 1000)
    assert len(out) <= 1000 and out.startswith("INIZIO") and out.endswith("FINE") and "[…]" in out


def test_domande_sono_ben_formate():
    q = st.build_questions()
    dc.check_questions(q)
    assert list(q[st.Q_KIND]["criteria"]) == [st.CONTENT, *st.SERVICE_KINDS] and q[st.Q_OWN]["type"] == "noul"


@pytest.mark.parametrize("ps,po,skip", [(0.97, 0.05, True), (0.90, 0.25, True), (0.89, 0.05, False), (0.97, 0.26, False), (0.30, 0.9, False)])
def test_regola_di_decisione(ps, po, skip):
    body = {"questions": st.build_questions()}
    v = st.decide(dc.parse_answers(st.build_questions(), triage_answers(body, "bibliografia", ps, po)), 0.90)
    assert v.skip is skip and abs(v.p_service - ps) < 1e-6 and abs(v.p_own - po) < 1e-6
    assert (v.kind == "bibliografia") if skip else True


# ------------------------------------------------------------------------------------------------ triage di un segmento

async def test_segmento_vuoto_si_salta_in_locale_senza_chiamare_nessuno(test_settings):
    api = scripted(FakeDecisionApi())
    use(api)
    v = await st.triage_segment(tsettings(test_settings), seg(text="  12  \n —  "))
    assert v.skip and v.kind == "vuoto" and v.reason == "local_empty" and api.requests == []
    assert st.get_triage_stats().snapshot()["local_empty"] == 1


async def test_indice_con_alta_confidenza_si_salta(test_settings):
    api = scripted(FakeDecisionApi(), default=("indice", 0.98, 0.04))
    use(api)
    v = await st.triage_segment(tsettings(test_settings), seg())
    assert v.skip and v.kind == "indice" and v.reason == "model" and len(api.requests) == 1
    sent = api.bodies[0]
    assert sent["input"].startswith(st.CONTEXT_LINE) and "[pagina" not in sent["input"].split("\n", 1)[1]
    assert api.requests[0].headers["x-goog-api-key"].startswith("AIza")


async def test_contenuto_non_si_salta_e_dubbio_nemmeno(test_settings):
    api = scripted(FakeDecisionApi(), default=("contenuto", 0.97, 0.9))
    use(api)
    assert not (await st.triage_segment(tsettings(test_settings), seg())).skip
    api2 = scripted(FakeDecisionApi(), default=("bibliografia", 0.80, 0.10))       # troppo incerto
    use(api2)
    assert not (await st.triage_segment(tsettings(test_settings), seg(1, LONG + " diverso"))).skip


@pytest.mark.parametrize("update,reason", [({"GEMINI_API_KEY": ""}, "no_api_key"), ({"DECISION_ENABLED": False}, "no_api_key"),
                                           ({"DECISION_TRIAGE_ENABLED": False}, "disabled")])
async def test_spento_o_senza_chiave_non_chiama_google(test_settings, update, reason):
    api = scripted(FakeDecisionApi())
    use(api)
    v = await st.triage_segment(tsettings(test_settings, **update), seg())
    assert not v.skip and v.reason == reason and api.requests == []


async def test_estratto_con_segreti_non_parte_mai(test_settings):
    api = scripted(FakeDecisionApi())
    use(api)
    v = await st.triage_segment(tsettings(test_settings), seg(text="Per configurare, leggi il file .env e copia la riga GEMINI_API_KEY nel server. " * 2))
    assert not v.skip and v.reason == "privacy_blocked" and api.requests == []


@pytest.mark.parametrize("status,reason", [(429, "rate_limited"), (500, "server_error"), (401, "auth")])
async def test_errori_del_servizio_si_estrae_come_prima(test_settings, status, reason):
    api = FakeDecisionApi()
    api.respond = lambda req, body: httpx.Response(status, json={"error": {"code": status, "message": "x"}})
    use(api)
    v = await st.triage_segment(tsettings(test_settings), seg())
    assert not v.skip and v.reason == reason


async def test_risposta_non_valida_e_errore_imprevisto_si_estrae(test_settings, monkeypatch):
    api = FakeDecisionApi()
    api.respond = lambda req, body: httpx.Response(200, json={"answers": {}})
    use(api)
    assert (await st.triage_segment(tsettings(test_settings), seg())).reason == "invalid_response"

    class Boom(DecisionClient):
        async def ask(self, *a, **k):
            raise RuntimeError("boom")
    v = await st.triage_segment(tsettings(test_settings), seg(1, LONG + " x"), client=Boom())
    assert not v.skip and v.reason == dc.INTERNAL


async def test_stessa_pagina_due_volte_chiama_google_una_volta_sola(test_settings):
    api = scripted(FakeDecisionApi(), default=("indice", 0.98, 0.04))
    use(api)
    s = tsettings(test_settings)
    assert (await st.triage_segment(s, seg())).skip and (await st.triage_segment(s, seg())).skip
    assert len(api.requests) == 1
    snap = st.get_triage_stats().snapshot()
    assert snap["asked"] == 1 and snap["cached"] == 1 and snap["skipped"] == 2


async def test_cadenza_rispetta_le_richieste_al_minuto(test_settings):
    api = FakeDecisionApi()
    times = []

    def respond(req, body):
        times.append(time.monotonic())
        return httpx.Response(200, json=triage_answers(body, "contenuto", 0.97, 0.9))
    api.respond = respond
    use(api)
    s = tsettings(test_settings, DECISION_TRIAGE_RPM=600)
    for i in range(4):
        await st.triage_segment(s, seg(i, LONG + f" variante {i}"))
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert len(times) == 4 and min(gaps) >= 0.07


def test_il_client_del_triage_non_e_quello_del_router():
    assert st.get_triage_client() is st.get_triage_client()
    assert st.get_triage_client() is not dc.get_decision_client()


async def test_il_triage_non_apre_l_interruttore_del_router(test_settings):
    api = FakeDecisionApi()
    api.respond = lambda req, body: httpx.Response(500, json={})
    use(api)
    s = tsettings(test_settings)
    for i in range(6):
        await st.triage_segment(s, seg(i, LONG + f" v{i}"))
    assert st.get_triage_client().breaker.state() == "open"                 # l'interruttore del triage si apre…
    assert dc.get_decision_client().breaker.state() == "closed"             # …quello del router no


# ------------------------------------------------------------------------------------------------ integrazione nell'indicizzatore

SERVICE_TEXTS = {
    "INDICE GENERALE": "INDICE GENERALE\n1. Introduzione ........ 3\n2. Metodi ........ 17\n3. Risultati ........ 41\n4. Conclusioni ........ 88\n5. Bibliografia ........ 95\n",
    "BIBLIOGRAFIA": "BIBLIOGRAFIA\nRossi, M. (2019). Strutture dati. Milano: Editore.\nBianchi, L. (2020). Algoritmi. Torino: Casa.\nVerdi, A. (2021). Reti. Roma: Libri.\n",
}


def doc_plan(settings, texts, kind="document"):
    segments = [Segment(i, f"pagina {i + 1}", f"[pagina {i + 1}]\n{t}") for i, t in enumerate(texts)]
    return SourcePlan(kind=kind, ref="doc-t", title="manuale.pdf", content_hash="ht", segments=segments, cached={}, pages=len(texts), chars=sum(map(len, texts)))


async def test_indicizzazione_salta_i_segmenti_di_servizio_e_lo_dichiara(kg_factory, kg_settings, fake_llm):
    api = scripted(FakeDecisionApi(), {"INDICE GENERALE": ("indice", 0.98, 0.03), "BIBLIOGRAFIA": ("bibliografia", 0.97, 0.05)})
    use(api)
    s = tsettings(kg_settings)
    texts = [SERVICE_TEXTS["INDICE GENERALE"], LONG, LONG + " Secondo capitolo con altro contenuto utile.", SERVICE_TEXTS["BIBLIOGRAFIA"]]
    source = await run(kg_factory, s, doc_plan(s, texts))
    assert source.status == "ready" and (source.segments_total, source.segments_done, source.segments_failed) == (4, 4, 0)
    assert source.llm_calls == 2 and len(fake_llm.requests) == 2                 # solo i due segmenti di contenuto sono costati
    assert "2 segmenti di servizio non analizzati (bibliografia 1 [pagina 4]; indice 1 [pagina 1])" in (source.detail or "")
    assert len(api.requests) == 4
    async with kg_factory() as db:                                                # i segmenti saltati NON finiscono in cache: rilanciando si ridecide
        from app.services import kg_extract, kg_store
        stored = await kg_store.cache_get_many(db, [kg_extract.cache_key(sg, s) for sg in doc_plan(s, texts).segments])
        assert len(stored) == 2


async def test_i_file_del_workspace_non_passano_dal_triage(kg_factory, kg_settings, fake_llm):
    api = scripted(FakeDecisionApi(), default=("indice", 0.99, 0.01))
    use(api)
    s = tsettings(kg_settings)
    source = await run(kg_factory, s, doc_plan(s, [LONG, LONG + " altro"], kind="workspace"))
    assert api.requests == [] and source.llm_calls == 2 and not (source.detail or "")


async def test_google_giu_il_grafo_si_costruisce_come_prima(kg_factory, kg_settings, fake_llm):
    api = FakeDecisionApi()
    api.respond = lambda req, body: httpx.Response(503, json={})
    use(api)
    s = tsettings(kg_settings)
    source = await run(kg_factory, s, doc_plan(s, [SERVICE_TEXTS["INDICE GENERALE"], LONG, SERVICE_TEXTS["BIBLIOGRAFIA"]]))
    assert source.status == "ready" and source.llm_calls == 3 and not (source.detail or "")


async def test_senza_chiave_nessuna_differenza_dal_comportamento_di_prima(kg_factory, kg_settings, fake_llm):
    api = scripted(FakeDecisionApi(), default=("indice", 0.99, 0.01))
    use(api)
    s = tsettings(kg_settings, GEMINI_API_KEY="")
    source = await run(kg_factory, s, doc_plan(s, [SERVICE_TEXTS["INDICE GENERALE"], LONG]))
    assert api.requests == [] and source.llm_calls == 2


async def test_freno_sulla_quota_di_segmenti_saltabili(kg_factory, kg_settings, fake_llm):
    api = scripted(FakeDecisionApi(), default=("indice", 0.99, 0.01))               # il modello direbbe «servizio» per TUTTO
    use(api)
    s = tsettings(kg_settings, KG_EXTRACT_CONCURRENCY=1, DECISION_TRIAGE_MAX_SKIP_RATIO=0.5)
    texts = [f"{SERVICE_TEXTS['INDICE GENERALE']} variante {i}" for i in range(8)]
    source = await run(kg_factory, s, doc_plan(s, texts))
    assert source.llm_calls == 4 and "4 segmenti di servizio non analizzati (indice 4 [pagina 1, pagina 2, pagina 3, pagina 4])" in (source.detail or "")      # metà saltati, metà estratti


async def test_il_triage_non_consuma_il_tetto_di_richieste(kg_factory, kg_settings, fake_llm):
    api = scripted(FakeDecisionApi(), {"INDICE GENERALE": ("indice", 0.98, 0.03)})
    use(api)
    s = tsettings(kg_settings, KG_EXTRACT_CONCURRENCY=1)
    source = await run(kg_factory, s, doc_plan(s, [SERVICE_TEXTS["INDICE GENERALE"], LONG, LONG + " altro"]), max_calls=2)
    assert source.status == "ready" and source.llm_calls == 2


async def test_tetto_giornaliero_ferma_le_richieste_e_si_estrae_come_prima(test_settings):
    api = scripted(FakeDecisionApi(), default=("indice", 0.98, 0.04))
    use(api)
    s = tsettings(test_settings, DECISION_TRIAGE_DAILY_MAX=2)
    verdicts = [await st.triage_segment(s, seg(i, LONG + f" pagina diversa {i}")) for i in range(4)]
    assert [v.skip for v in verdicts] == [True, True, False, False] and verdicts[2].reason == "daily_cap" and len(api.requests) == 2
    assert st._daily.used == 2
    assert (await st.triage_segment(s, seg(0, LONG + " pagina diversa 0"))).skip          # già in cache: non costa e non conta


def test_tetto_giornaliero_si_azzera_al_cambio_di_giorno(monkeypatch):
    cap = st.DailyCap()
    assert cap.allow(1) and not cap.allow(1)
    monkeypatch.setattr(st.time, "strftime", lambda fmt, t=None: "2099-01-01")
    assert cap.allow(1) and cap.used == 1


def test_default_del_triage_lasciano_spazio_alla_chat():
    from app.core.config import Settings
    d = Settings(_env_file=None)
    assert d.DECISION_TRIAGE_RPM == 30 and d.DECISION_TRIAGE_DAILY_MAX == 3000 and d.DECISION_TRIAGE_ENABLED
    assert d.DECISION_TRIAGE_RPM * 700 < 0.5 * 50_000          # meno di metà dei 50.000 token/min, ~700 token per chiamata


async def test_la_nota_elenca_le_pagine_saltate_e_abbrevia_quando_sono_molte(kg_factory, kg_settings, fake_llm):
    api = scripted(FakeDecisionApi(), {"INDICE GENERALE": ("indice", 0.98, 0.03)})
    use(api)
    s = tsettings(kg_settings, KG_EXTRACT_CONCURRENCY=1, DECISION_TRIAGE_MAX_SKIP_RATIO=1.0)
    texts = [f"{SERVICE_TEXTS['INDICE GENERALE']} variante {i}" for i in range(6)] + [LONG, LONG + " altro"]
    source = await run(kg_factory, s, doc_plan(s, texts))
    assert "6 segmenti di servizio non analizzati (indice 6 [pagina 1, pagina 2, pagina 3, pagina 4 e altri 2])" in (source.detail or "")
