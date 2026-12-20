"""Router Fast-Track (Blocco 5.5): classificazione, confidenza, degradazione sicura, spareggio, statistiche."""
import pytest

from app.core.config import Settings
from app.services import router as r
from app.services.router import AGENT, DIRECT, RAG, WEB, RouteContext

S = Settings(_env_file=None)
OPEN = RouteContext(has_documents=False, terminal_blocked=False, filesystem_blocked=False, external_blocked=False, external_available=True)
DOCS = RouteContext(has_documents=True, terminal_blocked=False, filesystem_blocked=False, external_blocked=False, external_available=True)


def decide(msg, ctx=OPEN, settings=S):
    return r.decide(msg, ctx, settings)


# (messaggio, percorso atteso senza documenti)
CORPUS_OPEN = [
    ("ciao", DIRECT),
    ("Grazie mille!", DIRECT),
    ("Qual è la capitale della Francia?", DIRECT),
    ("traduci in inglese: buongiorno a tutti", DIRECT),
    ("quanto fa 17 per 23", DIRECT),
    ("spiegami come funziona il garbage collector", DIRECT),
    ("scrivi una funzione python che ordina una lista", DIRECT),
    ("scrivimi una classe per gestire un carrello", DIRECT),
    ("cosa fa questo codice: def f(x): return x*2", DIRECT),
    ("scrivi una poesia sull'autunno", DIRECT),
    ("che differenza c'è tra lista e tupla in python", DIRECT),
    ("esegui lo script test.py nel terminale", AGENT),
    ("lancia pytest e dimmi cosa fallisce", AGENT),
    ("apri il terminale e mostrami la versione di python", AGENT),
    ("leggi il file config.py nel progetto", AGENT),
    ("controlla la cartella del progetto e dimmi quali file ci sono", AGENT),
    ("```bash\nls -la\n```", AGENT),
    ("pip install requests", AGENT),
    ("cerca online le ultime notizie su Python 3.14", WEB),
    ("cerca sul web quanto costa un Raspberry Pi 5", WEB),
    ("meteo a Roma", WEB),
    ("ultime notizie sulla Serie A", WEB),
    ("leggi https://example.com/articolo e riassumilo", WEB),
]


@pytest.mark.parametrize("message,expected", CORPUS_OPEN)
def test_corpus_senza_documenti(message, expected):
    d = decide(message)
    assert d.route == expected, (d.route, d.confidence, d.scores, d.reasons)


CORPUS_DOCS = [
    ("riassumi il capitolo 3", RAG),
    ("interrogami sugli appunti", RAG),
    ("cosa dice il documento sulla fotosintesi?", RAG),
    ("ciao", DIRECT),
    ("cerca online le ultime notizie sul processore", WEB),
    ("esegui lo script test.py nel terminale", AGENT),
]


@pytest.mark.parametrize("message,expected", CORPUS_DOCS)
def test_corpus_con_documenti(message, expected):
    d = decide(message, DOCS)
    assert d.route == expected, (d.route, d.scores, d.reasons)


def test_senza_documenti_il_rag_non_viene_mai_scelto():
    for message, _ in CORPUS_OPEN + CORPUS_DOCS:
        assert decide(message).route != RAG, message
    d = decide("riassumi il documento che ti ho dato")
    assert d.route == DIRECT and any("nessun documento" in x or "nessuno è selezionato" in x for x in d.reasons)


def test_scrivere_codice_non_costa_un_agente():
    assert decide("scrivi una funzione che legge un file csv").route == DIRECT
    # ma se chiede di eseguirlo sul progetto, serve l'agente
    assert decide("scrivi una funzione e poi esegui lo script nel terminale").route == AGENT


def test_dati_espliciti_in_scores_e_confidenza_in_range():
    for message, _ in CORPUS_OPEN:
        d = decide(message)
        assert set(d.scores) == {DIRECT, RAG, WEB, AGENT}
        assert all(0.0 <= v <= 1.0 for v in d.scores.values())
        assert 0.0 <= d.confidence <= 0.99


def test_confidenza_premia_il_vincitore_netto():
    clear = r._confidence({DIRECT: 0.3, RAG: 0.0, WEB: 0.0, AGENT: 0.9}, AGENT)
    assert clear == pytest.approx(0.9)  # la base della risposta diretta non è un concorrente
    close = r._confidence({DIRECT: 0.3, RAG: 0.0, WEB: 0.8, AGENT: 0.0}, WEB)  # web contro...
    assert close == pytest.approx(0.8)
    contested = r._confidence({DIRECT: 0.3, RAG: 0.7, WEB: 0.8, AGENT: 0.0}, WEB)
    assert contested == pytest.approx(0.8 * (1 - 0.35)) and contested < close
    assert r._confidence({DIRECT: 0.3, RAG: 0.0, WEB: 0.9, AGENT: 0.9}, AGENT) == pytest.approx(0.9)  # compito misto
    assert r._confidence({DIRECT: 0.5, RAG: 0.0, WEB: 0.0, AGENT: 0.4}, DIRECT) == pytest.approx(0.5 * (1 - 0.2))


def test_noisy_or():
    assert r._noisy_or([]) == 0.0
    assert r._noisy_or([0.5, 0.5]) == pytest.approx(0.75)
    assert r._noisy_or([1.0, 0.2]) == pytest.approx(1.0)


# ------------------------------------------------------------------------------------------ degradazione

def test_terminale_bloccato_degrada_a_diretta():
    ctx = RouteContext(terminal_blocked=True, filesystem_blocked=False, external_blocked=True, external_available=False)
    d = decide("esegui lo script test.py nel terminale", ctx)
    assert d.route == DIRECT and d.degraded_reason == "terminal_blocked" and d.suggested == AGENT
    assert d.allowed_tools is None


def test_terminale_bloccato_ma_lettura_file_resta_agente_senza_terminale():
    ctx = RouteContext(terminal_blocked=True, filesystem_blocked=False, external_blocked=True, external_available=False)
    d = decide("leggi il file config.py nel progetto", ctx)
    assert d.route == AGENT
    assert d.allowed_tools == ["fs_list_roots", "fs_list_dir", "fs_read_file", "lightrag_search", "handoff_map", "handoff_extract", "source_read", "workdir_read", "workdir_snapshot", "workdir_diff", "workdir_restore", "workdir_recover", "original_apply", "original_undo", "digest_plan", "digest_run", "digest_read", "study_create", "file_create", "image_generate", "saved_tool_list", "saved_tool_run", "saved_tool_save"]


def test_kill_switch_conoscenza_toglie_solo_lightrag_search_dall_agente():
    ctx = RouteContext(terminal_blocked=True, filesystem_blocked=False, external_blocked=True, external_available=False, knowledge_blocked=True)
    d = decide("leggi il file config.py nel progetto", ctx)
    assert d.route == AGENT and d.allowed_tools == ["fs_list_roots", "fs_list_dir", "fs_read_file", "handoff_map", "handoff_extract", "workdir_read", "workdir_snapshot", "workdir_diff", "workdir_restore", "workdir_recover", "original_apply", "original_undo", "digest_plan", "digest_run", "digest_read", "saved_tool_list", "saved_tool_run", "saved_tool_save"]


KNOWLEDGE_PROMPTS = [
    "usa lightrag_search per trovare cosa dice l'Handoff sul Blocco 7.2",
    "Cerca nel grafo come si collegano indicizzazione e Kill Switch",
    "interroga la base di conoscenza sulle decisioni architetturali",
    "quali sono le relazioni tra i concetti nei miei documenti?",
    "come si collega il modulo kg_indexer ai file del progetto?",
]


@pytest.mark.parametrize("msg", KNOWLEDGE_PROMPTS)
def test_richieste_sulla_conoscenza_vanno_all_agente_con_lightrag_search(msg):
    # con documenti selezionati una domanda generica sulle «relazioni nei documenti» può legittimamente restare RAG
    for ctx in (OPEN, DOCS) if ("lightrag" in msg or "grafo" in msg or "conoscenza" in msg) else (OPEN,):
        d = decide(msg, ctx)
        assert d.route == AGENT and d.degraded_reason is None, (msg, d.to_dict())
        assert "lightrag_search" in d.allowed_tools


def test_conoscenza_con_terminale_e_file_bloccati_funziona_ancora():
    ctx = RouteContext(terminal_blocked=True, filesystem_blocked=True, external_blocked=True, external_available=False)
    d = decide("usa lightrag_search per cercare nel grafo", ctx)
    assert d.route == AGENT and d.allowed_tools == ["lightrag_search", "source_read", "study_create", "file_create", "image_generate", "saved_tool_list", "saved_tool_run", "saved_tool_save"]


def test_conoscenza_bloccata_degrada_la_richiesta_sul_grafo():
    ctx = RouteContext(terminal_blocked=False, filesystem_blocked=False, knowledge_blocked=True)
    d = decide("usa lightrag_search per cercare nel grafo", ctx)
    assert d.route == DIRECT and d.degraded_reason == "knowledge_blocked" and d.allowed_tools is None


def test_agente_forzato_con_terminale_e_file_bloccati_ha_lightrag_search():
    ctx = RouteContext(terminal_blocked=True, filesystem_blocked=True)
    d = r.force(AGENT, ctx, S)
    assert d.route == AGENT and d.allowed_tools == ["lightrag_search", "source_read", "study_create", "file_create", "image_generate", "saved_tool_list", "saved_tool_run", "saved_tool_save"]
    blocked = r.force(AGENT, RouteContext(terminal_blocked=True, filesystem_blocked=True, knowledge_blocked=True), S)
    assert blocked.route != AGENT and blocked.degraded_reason == "agent_tools_blocked"


def test_la_conoscenza_non_sposta_le_richieste_normali():
    for msg in ("ciao", "riassumi il capitolo 3", "traduci in inglese: buongiorno", "esegui lo script test.py nel terminale"):
        assert "lightrag_search" not in (decide(msg).allowed_tools or []) or msg.startswith("esegui")


def test_terminale_e_file_bloccati_degradano_sempre():
    ctx = RouteContext(terminal_blocked=True, filesystem_blocked=True)
    d = decide("leggi il file config.py nel progetto", ctx)
    assert d.route == DIRECT and d.degraded_reason == "agent_tools_blocked"


def test_agente_ha_il_terminale_solo_se_sbloccato():
    d = decide("esegui lo script test.py nel terminale")
    assert d.route == AGENT and "terminal_run" in d.allowed_tools
    assert not any(t.startswith("omniroute_") for t in d.allowed_tools)  # nessun web se non c'entra


def test_compito_misto_aggiunge_il_web_solo_se_disponibile():
    msg = "cerca online la sintassi di argparse, poi esegui lo script nel terminale"
    d = decide(msg)
    assert d.route == AGENT and "omniroute_web_search" in d.allowed_tools
    blocked = RouteContext(terminal_blocked=False, external_blocked=True, external_available=True)
    d2 = decide(msg, blocked)
    assert d2.route == AGENT and not any(t.startswith("omniroute_") for t in d2.allowed_tools)


def test_web_non_disponibile_o_bloccato_degrada():
    d = decide("cerca online le ultime notizie su Python", RouteContext(external_available=False, external_blocked=False))
    assert d.route == DIRECT and d.degraded_reason == "web_unavailable"
    d = decide("cerca online le ultime notizie su Python", RouteContext(external_available=True, external_blocked=True))
    assert d.route == DIRECT and d.degraded_reason == "external_blocked"


def test_sotto_soglia_degrada_ma_sopra_no():
    msg = "quanto costa un Raspberry Pi 5"  # un solo indizio debole
    low = S.model_copy(update={"ROUTER_MIN_CONFIDENCE_WEB": 0.9})
    d = decide(msg, OPEN, low)
    assert d.route == DIRECT and d.degraded_reason == "low_confidence" and d.suggested == WEB
    ok = S.model_copy(update={"ROUTER_MIN_CONFIDENCE_WEB": 0.5})
    assert decide(msg, OPEN, ok).route == WEB


def test_soglia_agente():
    msg = "pytest"
    strict = S.model_copy(update={"ROUTER_MIN_CONFIDENCE_AGENT": 0.95})
    d = decide(msg, OPEN, strict)
    assert d.route == DIRECT and d.degraded_reason == "low_confidence"
    assert decide(msg, OPEN, S.model_copy(update={"ROUTER_MIN_CONFIDENCE_AGENT": 0.5})).route == AGENT


def test_degradazione_con_documenti_preferisce_rag():
    ctx = RouteContext(has_documents=True, terminal_blocked=True)
    d = decide("esegui lo script test.py nel terminale", ctx)
    assert d.degraded_reason == "terminal_blocked" and d.route == RAG
    # senza documenti la stessa richiesta degrada a diretta
    assert decide("esegui lo script test.py nel terminale", RouteContext(terminal_blocked=True)).route == DIRECT


def test_router_disattivato_non_sceglie_mai_costoso():
    off = S.model_copy(update={"ROUTER_ENABLED": False})
    for message, _ in CORPUS_OPEN:
        assert decide(message, OPEN, off).route == DIRECT
        assert decide(message, DOCS, off).route == RAG
    assert decide("ciao", OPEN, off).source == "disabled"


# ------------------------------------------------------------------------------------------ scelta esplicita

def test_force_salta_le_soglie_ma_non_i_kill_switch():
    strict = S.model_copy(update={"ROUTER_MIN_CONFIDENCE_AGENT": 0.99, "ROUTER_MIN_CONFIDENCE_WEB": 0.99})
    d = r.force(AGENT, OPEN, strict)
    assert d.route == AGENT and d.source == "forced" and "terminal_run" in d.allowed_tools
    assert r.force(WEB, OPEN, strict).route == WEB
    blocked = RouteContext(terminal_blocked=True, filesystem_blocked=True, knowledge_blocked=True)  # nessuno strumento utile
    d = r.force(AGENT, blocked, S)
    assert d.route == DIRECT and d.degraded_reason == "agent_tools_blocked"
    d = r.force(WEB, RouteContext(external_available=True, external_blocked=True), S)
    assert d.route == DIRECT and d.degraded_reason == "external_blocked"
    assert r.force(RAG, OPEN, S).route == DIRECT  # senza documenti non c'è su cosa cercare
    assert r.force(RAG, DOCS, S).route == RAG


# ------------------------------------------------------------------------------------------ spareggio LLM

@pytest.mark.parametrize("text,expected", [
    ('{"route":"agent","confidence":0.9}', ("agent", 0.9)),
    ('Ecco: {"route": "web", "confidence": 1}', ("web", 1.0)),
    ('{"route":"rag","confidence":0}', ("rag", 0.0)),
])
def test_verdetto_valido(text, expected):
    assert r.parse_llm_verdict(text) == expected


@pytest.mark.parametrize("text", [
    "", "nessun json", '{"route":"hack","confidence":0.9}', '{"route":"agent"}', '{"route":"agent","confidence":"alta"}',
    '{"route":"agent","confidence":1.5}', '{"route":"agent","confidence":true}', '{"route":"agent","confidence":-0.1}', "[1,2]",
])
def test_verdetto_non_valido(text):
    assert r.parse_llm_verdict(text) is None


class FakeLlm:
    def __init__(self, text=None, exc=None):
        self.text, self.exc, self.calls = text, exc, []

    async def complete(self, messages, model):
        self.calls.append((messages, model))
        if self.exc:
            raise self.exc
        from app.services.agent import LlmReply
        return LlmReply(text=self.text)


def degraded_decision(settings):
    ctx = OPEN
    return r.decide("quanto costa un Raspberry Pi 5", ctx, settings), ctx


@pytest.mark.asyncio
async def test_spareggio_serve_solo_se_attivo_e_per_low_confidence():
    strict = S.model_copy(update={"ROUTER_MIN_CONFIDENCE_WEB": 0.9})
    d, _ = degraded_decision(strict)
    assert d.degraded_reason == "low_confidence"
    assert not r.needs_tiebreak(d, strict)  # spento di default
    on = strict.model_copy(update={"ROUTER_LLM_ENABLED": True})
    assert r.needs_tiebreak(d, on)
    forced = r.force(AGENT, RouteContext(terminal_blocked=True, filesystem_blocked=True), on)
    assert not r.needs_tiebreak(forced, on)  # degradazione per blocco, non per confidenza
    assert not r.needs_tiebreak(decide("ciao", OPEN, on), on)


@pytest.mark.asyncio
async def test_spareggio_conferma_e_resta_soggetto_alle_soglie():
    on = S.model_copy(update={"ROUTER_MIN_CONFIDENCE_WEB": 0.9, "ROUTER_LLM_ENABLED": True})
    d, ctx = degraded_decision(on)
    llm = FakeLlm('{"route":"web","confidence":0.95}')
    out = await r.tiebreak(d, "quanto costa un Raspberry Pi 5", ctx, on, llm)
    assert out.route == WEB and out.source == "llm"
    assert llm.calls[0][1] == on.ROUTER_LLM_MODEL
    assert llm.calls[0][0][1]["content"] == "quanto costa un Raspberry Pi 5"
    # il modello sicuro al 60% non supera la soglia 0.9: resta economico
    out = await r.tiebreak(d, "x", ctx, on, FakeLlm('{"route":"web","confidence":0.6}'))
    assert out.route == DIRECT and out.degraded_reason == "low_confidence"


@pytest.mark.asyncio
async def test_spareggio_non_puo_aggirare_i_kill_switch():
    on = S.model_copy(update={"ROUTER_LLM_ENABLED": True})
    blocked = RouteContext(terminal_blocked=True, filesystem_blocked=True, external_blocked=True)
    d = r.decide("ciao", blocked, on)
    out = await r.tiebreak(d, "ciao", blocked, on, FakeLlm('{"route":"agent","confidence":1.0}'))
    assert out.route == DIRECT and out.degraded_reason == "agent_tools_blocked"


@pytest.mark.asyncio
@pytest.mark.parametrize("llm", [
    FakeLlm(exc=RuntimeError("giù")), FakeLlm("testo libero"), FakeLlm('{"route":"x","confidence":1}'),
])
async def test_spareggio_con_anomalie_mantiene_la_decisione(llm):
    on = S.model_copy(update={"ROUTER_MIN_CONFIDENCE_WEB": 0.9, "ROUTER_LLM_ENABLED": True})
    d, ctx = degraded_decision(on)
    out = await r.tiebreak(d, "quanto costa un Raspberry Pi 5", ctx, on, llm)
    assert out is d


@pytest.mark.asyncio
async def test_spareggio_timeout():
    import asyncio

    class Slow:
        async def complete(self, messages, model):
            await asyncio.sleep(5)

    on = S.model_copy(update={"ROUTER_MIN_CONFIDENCE_WEB": 0.9, "ROUTER_LLM_ENABLED": True, "ROUTER_LLM_TIMEOUT_S": 1})
    d, ctx = degraded_decision(on)
    assert await r.tiebreak(d, "x", ctx, on, Slow()) is d


# ------------------------------------------------------------------------------------------ statistiche

def test_statistiche():
    st = r.RouterStats()
    assert st.snapshot()["total"] == 0 and st.snapshot()["agent_share"] == 0.0
    st.record(decide("ciao"))
    st.record(decide("esegui lo script test.py nel terminale"))
    blocked = RouteContext(terminal_blocked=True, filesystem_blocked=True)
    st.record(decide("esegui lo script test.py nel terminale", blocked))
    snap = st.snapshot()
    assert snap["total"] == 3 and snap["by_route"][AGENT] == 1 and snap["by_route"][DIRECT] == 2
    assert snap["degraded"] == 1 and snap["by_degraded_reason"] == {"agent_tools_blocked": 1}
    assert snap["agent_runs_avoided"] == 2 and snap["agent_share"] == pytest.approx(0.333, abs=1e-3)
    st.reset()
    assert st.snapshot()["total"] == 0


def test_decisione_serializzabile():
    d = decide("esegui lo script test.py nel terminale").to_dict()
    assert d["route"] == AGENT and isinstance(d["allowed_tools"], list) and set(d["scores"]) == {DIRECT, RAG, WEB, AGENT}


# ------------------------------------------------------------------------------------ casi che hanno ucciso mutanti

def test_senza_documenti_il_punteggio_rag_e_attenuato():
    no_docs = decide("riassumi il capitolo 3").scores
    with_docs = decide("riassumi il capitolo 3", DOCS).scores
    assert no_docs[RAG] < 0.3 < 0.8 < with_docs[RAG]
    assert no_docs[RAG] < no_docs[DIRECT]


def test_esempio_di_codice_con_comando_di_sviluppo_non_diventa_agente():
    # «pytest» da solo è un comando (agente), ma «scrivi un esempio … con pytest» è solo scrittura di codice
    assert decide("pytest").route == AGENT
    d = decide("scrivi un esempio di codice con pytest")
    assert d.route == DIRECT and d.scores[AGENT] < 0.4
    assert decide("scrivimi uno snippet che usa git status").route == DIRECT


def test_indirizzo_con_verbo_di_lettura_ha_peso_misurato():
    assert 0.6 <= decide("leggi https://example.com/a e riassumilo").scores[WEB] < 0.8
    assert 0.25 <= decide("che bello https://example.com/a").scores[WEB] < 0.4  # senza verbo di lettura: indizio debole
    assert decide("che bello https://example.com/a").route == DIRECT


@pytest.mark.asyncio
async def test_spareggio_limita_il_messaggio_inviato_al_modello():
    on = S.model_copy(update={"ROUTER_MIN_CONFIDENCE_WEB": 0.9, "ROUTER_LLM_ENABLED": True})
    d, ctx = degraded_decision(on)
    llm = FakeLlm('{"route":"direct","confidence":0.9}')
    await r.tiebreak(d, "x" * 9000, ctx, on, llm)
    assert len(llm.calls[0][0][1]["content"]) == 2000


def test_falsi_positivi_noti_restano_economici():
    for message in [
        "parlami del progetto Manhattan",
        "che significa exit code 1?",
        "spiegami cos'è una shell in informatica",
        "scrivi una poesia sul terminale dell'aeroporto",
        "come si usa git commit",
    ]:
        d = decide(message)
        assert d.route in {DIRECT, WEB}, (message, d.route, d.scores, d.reasons)
        assert d.route != AGENT, (message, d.scores, d.reasons)


# ------------------------------------------------------------------------------------ spareggio per richieste implicite

IMPLICITA = "Quanta memoria libera ho sul pc?"


def test_richiesta_implicita_e_diretta_con_bassa_confidenza():
    d = decide(IMPLICITA)
    assert d.route == DIRECT and d.degraded_reason is None and d.confidence < S.ROUTER_LLM_BELOW


def test_spareggio_scatta_per_diretta_incerta_solo_se_attivo():
    d = decide(IMPLICITA)
    assert not r.needs_tiebreak(d, S, OPEN)  # spento di default
    on = S.model_copy(update={"ROUTER_LLM_ENABLED": True})
    assert r.needs_tiebreak(d, on, OPEN) and r.needs_tiebreak(d, on)
    # una diretta sicura (saluto) non costa una chiamata
    assert not r.needs_tiebreak(decide("ciao", OPEN, on), on, OPEN)
    # soglia configurabile
    low = on.model_copy(update={"ROUTER_LLM_BELOW": 0.2})
    assert not r.needs_tiebreak(d, low, OPEN)


def test_spareggio_inutile_se_non_esiste_un_percorso_migliore():
    on = S.model_copy(update={"ROUTER_LLM_ENABLED": True})
    nothing = RouteContext(terminal_blocked=True, filesystem_blocked=True, external_blocked=True, external_available=False)
    assert not r.needs_tiebreak(decide(IMPLICITA, nothing, on), on, nothing)
    only_docs = RouteContext(has_documents=True, terminal_blocked=True, filesystem_blocked=True)
    assert r.needs_tiebreak(r.RouteDecision(DIRECT, 0.3, {}, source="heuristic"), on, only_docs)
    web_only = RouteContext(terminal_blocked=True, filesystem_blocked=True, external_available=True, external_blocked=False)
    assert r.needs_tiebreak(decide(IMPLICITA, web_only, on), on, web_only)


def test_spareggio_non_scatta_se_la_decisione_non_e_euristica():
    on = S.model_copy(update={"ROUTER_LLM_ENABLED": True})
    assert not r.needs_tiebreak(r.force(DIRECT, OPEN, on), on, OPEN)


@pytest.mark.asyncio
async def test_spareggio_promuove_la_richiesta_implicita_ad_agente():
    on = S.model_copy(update={"ROUTER_LLM_ENABLED": True})
    d = decide(IMPLICITA, OPEN, on)
    out = await r.tiebreak(d, IMPLICITA, OPEN, on, FakeLlm('{"route":"agent","confidence":0.9}'))
    assert out.route == AGENT and out.source == "llm" and "terminal_run" in out.allowed_tools
    blocked = RouteContext(terminal_blocked=True, filesystem_blocked=True)
    out = await r.tiebreak(d, IMPLICITA, blocked, on, FakeLlm('{"route":"agent","confidence":0.9}'))
    assert out.route == DIRECT and out.degraded_reason == "agent_tools_blocked"


@pytest.mark.asyncio
async def test_lo_spareggio_non_si_ripete_su_una_decisione_del_modello():
    on = S.model_copy(update={"ROUTER_LLM_ENABLED": True, "ROUTER_MIN_CONFIDENCE_AGENT": 0.99})
    d = decide(IMPLICITA, OPEN, on)
    out = await r.tiebreak(d, IMPLICITA, OPEN, on, FakeLlm('{"route":"agent","confidence":0.5}'))
    assert out.source == "llm" and out.degraded_reason == "low_confidence"
    assert not r.needs_tiebreak(out, on, OPEN)


def test_cerca_senza_online_e_un_indizio_debole_che_degrada():
    d = decide("cerca in che anno è nata l'italia?")
    assert d.route == DIRECT and d.suggested == WEB and d.degraded_reason == "low_confidence"
    on = S.model_copy(update={"ROUTER_LLM_ENABLED": True})
    assert r.needs_tiebreak(decide("cerca in che anno è nata l'italia?", OPEN, on), on, OPEN)
    assert decide("cerca online in che anno è nata l'italia").route == WEB

# --- saluto iniziale e meteo (regressione: «Ciao JARVIS, fai una ricerca sul web…» finiva in risposta diretta)
from app.services.router import RouteContext as _Ctx, decide as _decide, strip_leading_greeting as _strip

_WEB_CTX = _Ctx(has_documents=False, terminal_blocked=True, filesystem_blocked=False, external_blocked=False, external_available=True)


def test_saluto_iniziale_non_batte_la_ricerca_web():
    msg = "Ciao JARVIS, fai una ricerca sul web per vedere che tempo fa oggi a Bari e dimmi se devo prendere l'ombrello."
    d = _decide(msg, _WEB_CTX, S)
    assert d.route == "web" and d.degraded_reason is None


def test_saluto_con_prezzo_e_meteo_diretto_vanno_al_web():
    assert _decide("Ciao, qual è il prezzo di una FIAT Panda?", _WEB_CTX, S).route == "web"
    assert _decide("Che tempo fa oggi a Bari?", _WEB_CTX, S).route == "web"


def test_saluto_da_solo_o_domanda_concettuale_restano_diretti():
    assert _decide("Ciao", _WEB_CTX, S).route == "direct"
    assert _decide("Ciao, cosa significa polimorfismo?", _WEB_CTX, S).route == "direct"


def test_strip_leading_greeting():
    assert _strip("Ciao JARVIS, cerca online X") == "cerca online X"
    assert _strip("Ciao") == "Ciao"
    assert _strip("Ok, esegui lo script") == "esegui lo script"


def test_web_degrada_se_il_blocco_esterno_e_attivo_anche_con_saluto():
    blocked = _Ctx(external_blocked=True, external_available=True)
    d = _decide("Ciao, fai una ricerca sul web per il meteo a Bari", blocked, S)
    assert d.route == "direct" and d.degraded_reason == "external_blocked"


# --- costi e quote di OmniRoute: devono arrivare all'agente con i tool MCP di sola lettura
from app.services.router import OPS_TOOLS as _OPS


def test_domande_su_costi_e_quote_vanno_all_agente_con_i_tool_ops():
    for msg in ["Quanto ho speso oggi con OmniRoute?", "Controlla la quota residua dei provider",
                "Mostrami il cost report del mese", "Ciao JARVIS, quanta quota mi resta su OmniRoute?"]:
        d = _decide(msg, _WEB_CTX, S)
        assert d.route == "agent", msg
        assert set(_OPS) <= set(d.allowed_tools or []), msg
        assert "terminal_run" not in (d.allowed_tools or []), msg


def test_costi_con_blocco_esterno_degradano_e_non_espongono_i_tool_ops():
    blocked = _Ctx(external_blocked=True, external_available=True, filesystem_blocked=False)
    d = _decide("Quanto ho speso oggi con OmniRoute?", blocked, S)
    assert d.route == "direct" and d.degraded_reason == "external_blocked" and d.allowed_tools is None
    absent = _Ctx(external_blocked=False, external_available=False)
    assert _decide("Quanto ho speso oggi con OmniRoute?", absent, S).degraded_reason == "web_unavailable"


def test_tool_ops_non_compaiono_per_richieste_normali():
    d = _decide("Fai una ricerca sul web per il meteo a Bari", _WEB_CTX, S)
    assert d.route == "web" and d.allowed_tools is None
    d = _decide("Esegui lo script nel terminale", _Ctx(terminal_blocked=False, external_blocked=False, external_available=True), S)
    assert not (set(_OPS) & set(d.allowed_tools or []))


def test_followup_di_azione_in_chat_con_cartella_di_lavoro_va_all_agente():
    decide = _decide
    from app.core.config import Settings
    s = Settings(_env_file=None)
    base = RouteContext(terminal_blocked=False)
    for msg in ("correggi i refusi", "non mentire devi agire e correggere i refusi", "riprova"):
        assert decide(msg, base, s).route == DIRECT                                          # senza file di lavoro resta diretto
        d = decide(msg, RouteContext(terminal_blocked=False, workdir_active=True), s)
        assert d.route == AGENT and d.allowed_tools
    # una domanda qualunque non diventa agente solo perché la cartella ha file
    assert decide("che cos'è un'epoca storica?", RouteContext(terminal_blocked=False, workdir_active=True), s).route == DIRECT
