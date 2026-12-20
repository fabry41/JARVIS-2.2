"""Router primario con Decision 1 (Fase 10, blocco 10.1): il modello propone, Kill Switch e soglie decidono; ogni problema = fallback."""
import json

import httpx
import pytest

from app.services import decision_router as dr
from app.services import router as route_logic
from app.services.decision_client import DecisionClient
from app.services.router import RouteContext
from tests.decision_support import FakeDecisionApi, decision_settings


@pytest.fixture(autouse=True)
def _fresh_stats():
    dr.get_decision_stats().reset()
    yield
    dr.get_decision_stats().reset()


OPEN = dict(terminal_blocked=False, filesystem_blocked=False, host_terminal_blocked=True, knowledge_blocked=False,
            external_blocked=True, external_available=False)


def ctx(**kw):
    return RouteContext(**{**OPEN, **kw})


async def run(tmp_path, message, *, route="direct", confidence=0.95, web=0.05, own=0.05, c=None, record=True, api=None, **settings_update):
    api = api or FakeDecisionApi(route, confidence, web, own)
    settings = decision_settings(tmp_path, **settings_update)
    c = c or ctx()
    client = DecisionClient(transport=api.transport)
    heuristic = route_logic.decide(message, c, settings)
    out = await dr.decide_with_model(message, c, settings, client, heuristic, record=record)
    return out, heuristic, api, settings


def log_events(settings):
    try:
        return [json.loads(l) for l in open(settings.DECISION_LOG_FILE, encoding="utf-8")]
    except FileNotFoundError:
        return []


# ------------------------------------------------------------------------------------------------ percorso normale

async def test_il_modello_decide_e_concorda_con_l_euristica(tmp_path):
    out, heur, api, settings = await run(tmp_path, "esegui lo script test.py nel terminale", route="agent")
    assert out.route == "agent" and out.source == "decision" and "terminal_run" in out.allowed_tools
    assert out.engine["source"] == "decision" and out.engine["agree"] is True and out.engine["model_route"] == "agent"
    assert out.reasons[0].startswith("Decision 1: «agent»")
    assert len(api.requests) == 1 and log_events(settings) == []        # un accordo non si scrive nel registro (solo contato)
    snap = dr.get_decision_stats().snapshot()
    assert snap["by_source"] == {"decision": 1} and snap["agree"] == 1 and snap["agreement_rate"] == 1.0


async def test_disaccordo_registrato_con_anteprima_e_probabilita(tmp_path):
    out, heur, _, settings = await run(tmp_path, "Quanta memoria libera ho sul pc?", route="agent", confidence=0.9)
    assert heur.route == "direct" and out.route == "agent" and out.engine["agree"] is False
    [ev] = log_events(settings)
    assert ev["kind"] == "disagreement" and ev["heuristic_route"] == "direct" and ev["model_route"] == "agent" and ev["final_route"] == "agent"
    assert ev["message"] == "Quanta memoria libera ho sul pc?" and ev["probabilities"]["agent"] == 0.9 and "ts" in ev
    snap = dr.get_decision_stats().snapshot()
    assert snap["disagree"] == 1 and snap["disagreements"] == {"direct→agent": 1} and snap["recent"][0]["kind"] == "disagreement"


# ------------------------------------------------------------------------------------------------ fallback

@pytest.mark.parametrize("respond,reason", [
    (lambda r, b: httpx.Response(500, json={}), "server_error"),
    (lambda r, b: httpx.Response(429, json={}), "rate_limited"),
    (lambda r, b: httpx.Response(401, json={}), "auth"),
    (lambda r, b: httpx.Response(200, json={"answers": {}}), "invalid_response"),
    (lambda r, b: (_ for _ in ()).throw(httpx.ConnectError("dns")), "network"),
])
async def test_errori_del_servizio_lasciano_la_decisione_euristica(tmp_path, respond, reason):
    api = FakeDecisionApi()
    api.respond = respond
    out, heur, _, settings = await run(tmp_path, "esegui lo script test.py nel terminale", api=api)
    assert out is heur and out.source == "heuristic" and out.route == "agent"           # identica a prima di Decision 1
    assert out.engine["source"] == "heuristic-fallback" and out.engine["reason"] == reason
    assert dr.get_decision_stats().snapshot()["fallback_by_reason"] == {reason: 1}
    assert [e["kind"] for e in log_events(settings)] == ["fallback"]


async def test_timeout_e_fallback(tmp_path):
    import asyncio
    api = FakeDecisionApi()

    async def slow(r, b):
        await asyncio.sleep(2)
    api.respond = slow
    out, _, _, _ = await run(tmp_path, "ciao", api=api, DECISION_TIMEOUT_S=0.2)
    assert out.engine["reason"] == "timeout" and out.route == "direct"


@pytest.mark.parametrize("update,reason", [({"DECISION_ENABLED": False}, "disabled"), ({"GEMINI_API_KEY": ""}, "no_api_key")])
async def test_disattivato_o_senza_chiave_fallback_silenzioso(tmp_path, update, reason):
    out, _, api, settings = await run(tmp_path, "ciao", **update)
    assert out.engine["reason"] == reason and api.requests == []
    assert log_events(settings) == []                                                   # fallback «di routine»: contato, non scritto
    assert dr.get_decision_stats().snapshot()["fallback_by_reason"] == {reason: 1}


async def test_messaggio_con_segreti_non_parte_e_non_finisce_nel_registro(tmp_path):
    out, _, api, settings = await run(tmp_path, "usa la chiave sk-abcdefghijklmnop1234 per il test", DECISION_ROUTER_PRIVACY_FILTER=True)
    assert out.engine["reason"] == "privacy_blocked" and api.requests == []
    assert "sk-abcdef" not in json.dumps(dr.get_decision_stats().snapshot()) and log_events(settings) == []


async def test_confidenza_sotto_soglia_e_fallback_con_la_proposta_visibile(tmp_path):
    out, heur, _, settings = await run(tmp_path, "esegui lo script test.py nel terminale", route="direct", confidence=0.55)
    assert out is heur and out.route == "agent"
    assert out.engine["reason"] == "low_confidence" and out.engine["model_route"] == "direct" and out.engine["model_confidence"] == 0.55
    assert [e["kind"] for e in log_events(settings)] == ["fallback"]


async def test_la_soglia_e_configurabile(tmp_path):
    out, _, _, _ = await run(tmp_path, "ciao", route="direct", confidence=0.7, DECISION_MIN_CONFIDENCE=0.8)
    assert out.engine["reason"] == "low_confidence"
    out, _, _, _ = await run(tmp_path, "ciao", route="direct", confidence=0.7, DECISION_MIN_CONFIDENCE=0.6)
    assert out.engine["source"] == "decision"


async def test_un_client_che_solleva_non_ferma_la_chat(tmp_path):
    class Boom:
        async def ask(self, *a, **k):
            raise RuntimeError("bug")
    settings = decision_settings(tmp_path)
    heur = route_logic.decide("ciao", ctx(), settings)
    out = await dr.decide_with_model("ciao", ctx(), settings, Boom(), heur)
    assert out is heur and out.engine["reason"] == "internal_error"


# ------------------------------------------------------------------------------------------------ i blocchi vincono

async def test_kill_switch_vincono_sul_modello(tmp_path):
    c = ctx(terminal_blocked=True, filesystem_blocked=True, host_terminal_blocked=True, knowledge_blocked=True)
    out, _, _, _ = await run(tmp_path, "ciao", route="agent", confidence=0.99, c=c)
    assert out.route == "direct" and out.degraded_reason == "agent_tools_blocked" and out.allowed_tools is None
    assert out.engine["source"] == "decision" and out.engine["model_route"] == "agent" and out.engine["agree"] is True


async def test_esecuzione_richiesta_con_terminale_bloccato_degrada_anche_se_il_modello_dice_agente(tmp_path):
    c = ctx(terminal_blocked=True, host_terminal_blocked=True, filesystem_blocked=False)
    out, _, _, _ = await run(tmp_path, "esegui lo script test.py nel terminale", route="agent", c=c)
    assert out.route == "direct" and out.degraded_reason == "terminal_blocked"          # i motivi dell'euristica restano nel gate


async def test_il_modello_non_apre_il_web_con_external_bloccato(tmp_path):
    out, _, _, _ = await run(tmp_path, "che tempo fa a Bari?", route="web", web=0.9, c=ctx(external_available=True, external_blocked=True))
    assert out.route == "direct" and out.degraded_reason == "external_blocked"
    out, _, _, _ = await run(tmp_path, "che tempo fa a Bari?", route="web", web=0.9, c=ctx(external_available=False))
    assert out.route == "direct" and out.degraded_reason == "web_unavailable"


async def test_web_consentito_se_disponibile(tmp_path):
    out, _, _, _ = await run(tmp_path, "che tempo fa a Bari?", route="web", web=0.9, c=ctx(external_available=True, external_blocked=False))
    assert out.route == "web" and out.degraded_reason is None


async def test_costi_omniroute_con_external_bloccato_non_diventano_un_agente_senza_strumenti(tmp_path):
    c = ctx(external_available=True, external_blocked=True, terminal_blocked=True, filesystem_blocked=True)
    out, _, _, _ = await run(tmp_path, "quanto ho speso su OmniRoute questo mese?", route="agent", c=c)
    assert out.route == "direct" and out.degraded_reason == "external_blocked"           # il motivo del modello non nasconde «solo costi»


async def test_strumenti_web_all_agente_solo_se_il_modello_vede_il_web(tmp_path):
    c = ctx(external_available=True, external_blocked=False)
    out, _, _, _ = await run(tmp_path, "cerca le novità e salva un file", route="agent", web=0.9, c=c)
    assert out.route == "agent" and "omniroute_web_search" in out.allowed_tools
    out, _, _, _ = await run(tmp_path, "esegui lo script a.py", route="agent", web=0.05, c=c)
    assert "omniroute_web_search" not in out.allowed_tools


async def test_agente_con_confidenza_sotto_la_soglia_agente_viene_degradato(tmp_path):
    out, _, _, _ = await run(tmp_path, "boh", route="agent", confidence=0.62, DECISION_MIN_CONFIDENCE=0.6)   # sopra la soglia del modello, sotto quella dell'agente
    assert out.route == "direct" and out.degraded_reason == "low_confidence"
    out, _, _, _ = await run(tmp_path, "boh", route="agent", confidence=0.62)                  # con la soglia di default (0,65) decide l'euristica
    assert out.engine["source"] == "heuristic-fallback" and out.engine["reason"] == "low_confidence"


async def test_rag_senza_documenti_e_risposta_diretta(tmp_path):
    out, _, _, _ = await run(tmp_path, "riassumi il capitolo 3", route="rag")
    assert out.route == "direct" and "nessun documento selezionato: risposta diretta" in out.reasons
    out, _, _, _ = await run(tmp_path, "riassumi il capitolo 3", route="rag", c=ctx(has_documents=True))
    assert out.route == "rag"


# ------------------------------------------------------------------------------------------------ regole di contesto

async def test_documenti_propri_citati_senza_selezione_vanno_all_agente(tmp_path):
    c = ctx(unified_retrieval=True)
    out, heur, _, _ = await run(tmp_path, "cosa dicono i miei appunti sul teorema?", route="direct", own=0.9, c=c)
    assert out.route == "agent" and route_logic.OWN_DATA_REASON in out.reasons and out.engine["overrides"] == ["own_data"]


async def test_composito_conoscenza_piu_web(tmp_path):
    c = ctx(unified_retrieval=True, has_documents=True, external_available=True, external_blocked=False)
    out, _, _, _ = await run(tmp_path, "confronta i miei appunti con le novità online", route="rag", web=0.9, own=0.9, c=c)
    assert out.route == "agent" and route_logic.COMPOSITE_REASON in out.reasons and out.engine["overrides"] == ["composite"]


async def test_cartella_di_lavoro_attiva_continua_con_l_agente(tmp_path):
    out, _, _, _ = await run(tmp_path, "correggi i refusi", route="direct", c=ctx(workdir_active=True))
    assert out.route == "agent" and out.engine["overrides"] == ["workdir"] and route_logic.WORKDIR_REASON in out.reasons


async def test_fonti_del_grafo_scelte_portano_all_agente(tmp_path):
    out, _, _, _ = await run(tmp_path, "parlami di questo", route="rag", c=ctx(unified_retrieval=True, graph_scope=True))
    assert out.route == "agent" and out.engine["overrides"] == ["graph_scope"] and out.confidence == 0.9


async def test_le_regole_di_contesto_non_aggirano_i_blocchi(tmp_path):
    c = ctx(unified_retrieval=True, graph_scope=True, knowledge_blocked=True, terminal_blocked=True, filesystem_blocked=True, host_terminal_blocked=True)
    out, _, _, _ = await run(tmp_path, "parlami di questo", route="rag", c=c)
    assert out.route == "direct" and out.degraded_reason == "knowledge_blocked"


async def test_le_regole_di_contesto_non_scattano_senza_motivo(tmp_path):
    out, _, _, _ = await run(tmp_path, "ciao", route="direct", c=ctx(unified_retrieval=True))
    assert out.route == "direct" and out.engine["overrides"] == []


# ------------------------------------------------------------------------------------------------ registro e contatori

async def test_classify_non_sporca_contatori_ne_registro(tmp_path):
    out, _, api, settings = await run(tmp_path, "Quanta memoria libera ho sul pc?", route="agent", record=False)
    assert out.route == "agent" and len(api.requests) == 1
    assert dr.get_decision_stats().snapshot()["total"] == 0 and log_events(settings) == []


async def test_il_registro_ruota(tmp_path):
    settings = decision_settings(tmp_path, DECISION_LOG_MAX_BYTES=400)
    log = dr.DecisionLog()
    for i in range(10):
        log.append(settings, {"kind": "fallback", "message": "x" * 100, "n": i})
    import os
    main, old = settings.DECISION_LOG_FILE, settings.DECISION_LOG_FILE + ".1"
    assert os.path.exists(old) and os.path.getsize(main) <= 400
    assert json.loads(open(main).read().splitlines()[-1])["n"] == 9


async def test_registro_non_scrivibile_non_solleva(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    settings = decision_settings(tmp_path, DECISION_LOG_FILE=str(blocker / "sub" / "events.jsonl"))
    dr.DecisionLog().append(settings, {"kind": "fallback"})   # la «cartella» è un file: OSError gestito


def test_correzione_manuale_registrata(tmp_path):
    settings = decision_settings(tmp_path)
    dr.record_correction(settings, auto_route="direct", manual_route="agent", engine_source="decision", message="Quanta memoria libera ho?", chat_id="c1")
    dr.record_correction(settings, auto_route="rag", manual_route="direct", engine_source="heuristic-fallback", message=None, chat_id=None)
    snap = dr.get_decision_stats().snapshot()
    assert snap["corrections"] == 2 and snap["corrections_by_pair"] == {"direct→agent": 1, "rag→direct": 1}
    assert snap["corrections_on_decision"] == 1 and snap["corrections_on_fallback"] == 1
    events = log_events(settings)
    assert events[0]["kind"] == "correction" and events[0]["message"] == "Quanta memoria libera ho?" and events[0]["chat_id"] == "c1"


def test_la_correzione_non_scrive_messaggi_con_segreti(tmp_path):
    settings = decision_settings(tmp_path)
    dr.record_correction(settings, auto_route="direct", manual_route="agent", engine_source="decision", message="password: hunter2hunter2", chat_id=None)
    assert log_events(settings)[0]["message"] is None


def test_snapshot_non_contiene_la_chiave(tmp_path):
    settings = decision_settings(tmp_path)
    snap = dr.snapshot(settings, DecisionClient())
    assert settings.GEMINI_API_KEY not in json.dumps(snap) and snap["client"]["configured"] is True
    assert snap["thresholds"]["min_confidence"] == settings.DECISION_MIN_CONFIDENCE


# ------------------------------------------------------------------------------------------------ riga di contesto (10.2c)

from app.services.router import RouteContext  # noqa: E402
from tests.decision_support import FakeDecisionApi, decision_settings  # noqa: E402
from app.services.decision_client import DecisionClient  # noqa: E402

MSG2 = "ora aggiungi la colonna dei totali"


def test_riga_di_contesto_per_modalita():
    assert dr.context_hint(RouteContext(), "off") is None
    assert dr.context_hint(RouteContext(workdir_active=True), "workdir") == "[Contesto della chat — file già presenti nella cartella di lavoro: sì]\nRichiesta dell'utente:"
    assert "documenti" not in dr.context_hint(RouteContext(has_documents=True), "workdir")            # «workdir» non parla dei documenti
    assert dr.context_hint(RouteContext(), "all") == "[Contesto della chat — documenti selezionati dall'utente: no; file già presenti nella cartella di lavoro: no]\nRichiesta dell'utente:"
    assert "documenti selezionati dall'utente: sì; file già presenti nella cartella di lavoro: no" in dr.context_hint(RouteContext(has_documents=True), "all")
    named = RouteContext(named_documents=("segreto_contratto.pdf",))
    assert "documenti selezionati dall'utente: sì" in dr.context_hint(named, "all") and "segreto_contratto" not in dr.context_hint(named, "all")


def test_la_domanda_sulla_rotta_segue_la_modalita():
    q = lambda m: dr.build_questions(m)["rotta"]["instructions"]   # noqa: E731
    assert q("off") == dr.ROUTE_QUESTION == dr.build_questions()["rotta"]["instructions"]
    assert "cartella di lavoro" in q("workdir") and "documenti selezionati" not in q("workdir")
    assert "«rag»" in q("all") and "sempre «agent», anche partendo dai documenti selezionati" in q("all")   # clausola sul file: regressione misurata
    assert dr.build_questions("all")["serve_web"] == dr.build_questions("off")["serve_web"]


@pytest.mark.parametrize("mode,expected", [("off", MSG2), ("workdir", None), ("all", None)])
async def test_il_modello_riceve_contesto_e_messaggio_intero(tmp_path, mode, expected):
    api = FakeDecisionApi(route="agent", confidence=0.9)
    settings = decision_settings(tmp_path, DECISION_CONTEXT_HINTS=mode)
    ctx = RouteContext(has_documents=True, workdir_active=True)
    heuristic = dr.route_logic.decide(MSG2, ctx, settings)
    await dr.decide_with_model(MSG2, ctx, settings, DecisionClient(transport=api.transport), heuristic, record=False)
    sent = api.bodies[0]
    assert sent["input"] == (expected if expected else dr.context_hint(ctx, mode) + "\n" + MSG2)
    assert sent["questions"]["rotta"]["instructions"] == dr.build_questions(mode)["rotta"]["instructions"]


def test_i_default_sono_quelli_misurati_e_i_vecchi_valori_si_convertono():
    from app.core.config import Settings
    d = Settings(_env_file=None)
    assert d.DECISION_CONTEXT_HINTS == "all" and d.DECISION_MIN_CONFIDENCE == 0.65
    for raw, want in [("false", "off"), ("true", "all"), ("WORKDIR", "workdir"), (" all ", "all"), (False, "off"), (True, "all")]:
        assert Settings(_env_file=None, DECISION_CONTEXT_HINTS=raw).DECISION_CONTEXT_HINTS == want
    with pytest.raises(ValueError, match="off, workdir o all"):
        Settings(_env_file=None, DECISION_CONTEXT_HINTS="boh")


async def test_il_contesto_non_aggira_il_taglio_ne_il_filtro_privacy_ne_il_messaggio_vuoto(tmp_path):
    api = FakeDecisionApi()
    s = decision_settings(tmp_path, DECISION_MAX_INPUT_CHARS=50)
    client = DecisionClient(transport=api.transport)
    hint = dr.context_hint(RouteContext(), "all")
    assert (await client.ask(s, "x" * 500, dr.build_questions("all"), context=hint)).ok
    assert api.bodies[0]["input"] == hint + "\n" + "x" * 50                      # il taglio riguarda solo il messaggio
    assert (await client.ask(s, "   ", dr.build_questions("all"), context=hint)).reason == "empty_input"
    assert (await client.ask(s, "leggi il file .env", dr.build_questions("all"), context=hint)).reason == "privacy_blocked"
    assert len(api.bodies) == 1


# ------------------------------------------------------------------------------------------------ interruttore DECISION_ROUTER_ALLOW_PATHS

SOFT = ["apri C:\\Users\\Giovanni\\Documents\\relazione.docx", "controlla la cartella /workspace/progetto", "esegui Get-Disk e dimmi le dimensioni"]
HARD = ["leggi il file .env", "chiave AIzaSyA1234567890abcdefghijklmnop", "mostra C:\\Users\\x\\.ssh\\id_rsa", "password: hunter2hunter2",
        "usa Get-Disk con la chiave AIzaSyA1234567890abcdefghijklmnop", "apri C:\\Users\\x\\secrets\\db.txt"]


@pytest.mark.parametrize("message", SOFT)
async def test_interruttore_spento_blocca_percorsi_e_comandi(tmp_path, message):
    out, _, api, _ = await run(tmp_path, message, DECISION_ROUTER_ALLOW_PATHS=False, DECISION_ROUTER_PRIVACY_FILTER=True)
    assert out.engine["reason"] == "privacy_blocked" and api.requests == []


@pytest.mark.parametrize("message", SOFT)
async def test_interruttore_acceso_lascia_passare_percorsi_e_comandi(tmp_path, message):
    out, _, api, _ = await run(tmp_path, message, DECISION_ROUTER_ALLOW_PATHS=True)
    assert out.source == "decision" and len(api.requests) == 1


@pytest.mark.parametrize("message", HARD)
async def test_i_segreti_restano_bloccati_anche_con_l_interruttore_acceso(tmp_path, message):
    out, _, api, _ = await run(tmp_path, message, DECISION_ROUTER_ALLOW_PATHS=True, DECISION_ROUTER_PRIVACY_FILTER=True)
    assert out.engine["reason"] == "privacy_blocked" and api.requests == [], message


def test_l_interruttore_e_acceso_di_default_e_non_tocca_il_registro(tmp_path):
    assert decision_settings(tmp_path).DECISION_ROUTER_ALLOW_PATHS is True
    assert dr.preview("apri C:\\Users\\x\\file.txt") is None            # il registro non scrive mai percorsi, interruttore o no


@pytest.mark.parametrize("message", HARD)
async def test_senza_filtro_privacy_va_tutto_a_decision(tmp_path, message):
    out, _, api, _ = await run(tmp_path, message)
    assert out.source == "decision" and len(api.requests) == 1, message
