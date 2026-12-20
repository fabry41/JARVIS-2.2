"""Valutazione di Decision 1 (Fase 10, blocco 10.2): set etichettato, misure, esecuzione e riga di comando."""
import json
from collections import Counter

import httpx
import pytest

from app.services import decision_client as dc
from app.services import decision_router as dr
from app.services.decision_client import DecisionClient, privacy_block_reason
from app.tools import decision_eval as ev
from tests.decision_support import FakeDecisionApi, decision_settings


def case(id="c1", message="ciao", expected="direct", tags=(), **ctx):
    return ev.EvalCase(id, message, expected, ctx, tuple(tags))


def res(expected, heuristic, final, conf=None, model=None, fallback=None, tags=(), latency=None, tokens=None, id="r"):
    return ev.CaseResult(case(id, "m", expected, tags), heuristic, final, model, conf, fallback, latency, tokens)


# ------------------------------------------------------------------------------------------------ set interno

@pytest.fixture(scope="module")
def builtin():
    return ev.load_cases([ev.BUILTIN_SET])


def test_set_interno_ha_dimensione_e_copertura(builtin):
    assert 100 <= len(builtin) <= 200
    by_route = Counter(c.expected for c in builtin)
    assert set(by_route) == {"direct", "rag", "web", "agent"} and min(by_route.values()) >= 20
    tags = {t for c in builtin for t in c.tags}
    assert {"composito", "ambiguo", "file", "dati_personali", "workdir", "grafo", "privacy", "followup"} <= tags
    assert len({c.id for c in builtin}) == len(builtin)


def test_i_contesti_del_set_sono_coerenti_con_le_etichette(builtin):
    for c in builtin:
        if c.expected == "rag":                     # il RAG ha senso solo con un perimetro di documenti
            assert c.ctx.get("has_documents") or c.ctx.get("named_documents"), c.id
        if "workdir" in c.tags:
            assert c.ctx.get("workdir_active"), c.id
        if "grafo" in c.tags:
            assert c.ctx.get("graph_scope"), c.id


def test_le_etichette_privacy_coincidono_con_il_filtro_reale(builtin):
    """Un caso «privacy» deve essere davvero bloccato, e nessun altro messaggio del set deve esserlo (andrebbe a Google? no: andrebbe all'euristica)."""
    for c in builtin:
        assert ("privacy" in c.tags) == (privacy_block_reason(c.message) is not None), c.id


def test_nessun_messaggio_del_set_contiene_chiavi_o_segreti(builtin):
    assert not any("AIza" in c.message or "sk-" in c.message for c in builtin)


# ------------------------------------------------------------------------------------------------ lettura del set

@pytest.mark.parametrize("line,fragment", [
    ("{non json", "JSON non valido"),
    ("[1, 2]", "oggetto JSON"),
    ('{"message": "", "expected": "direct"}', "message"),
    ('{"message": "x", "expected": "boh"}', "expected"),
    ('{"message": "x", "expected": "rag", "ctx": {"magia": 1}}', "ctx"),
    ('{"message": "x", "expected": "rag", "tags": "ambiguo"}', "tags"),
])
def test_righe_malformate_danno_errore_con_la_riga(line, fragment):
    with pytest.raises(ValueError) as exc:
        ev.parse_cases(["# commento", "", line], "mio.jsonl")
    assert fragment in str(exc.value) and "mio.jsonl, riga 3" in str(exc.value)


def test_commenti_e_righe_vuote_sono_ignorati_e_l_id_di_default_e_stabile():
    cases = ev.parse_cases(["# nota", "", '{"message": "ciao", "expected": "direct"}'], "x/utente.jsonl")
    assert len(cases) == 1 and cases[0].id == "utente:3" and cases[0].ctx == {} and cases[0].tags == ()


def test_id_duplicati_e_set_vuoto_sono_rifiutati(tmp_path):
    f = tmp_path / "a.jsonl"
    f.write_text('{"id":"a","message":"x","expected":"direct"}\n{"id":"a","message":"y","expected":"web"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicato"):
        ev.load_cases([f])
    g = tmp_path / "vuoto.jsonl"
    g.write_text("# niente\n", encoding="utf-8")
    with pytest.raises(ValueError, match="vuoto"):
        ev.load_cases([g])


def test_contesto_di_prova_e_tutto_sbloccato_con_le_condizioni_del_caso():
    ctx = ev.build_context(case(has_documents=True, workdir_active=True, graph_scope=True, named_documents=["a.pdf"]))
    assert not (ctx.terminal_blocked or ctx.host_terminal_blocked or ctx.filesystem_blocked or ctx.knowledge_blocked or ctx.external_blocked)
    assert ctx.external_available and ctx.unified_retrieval
    assert ctx.has_documents and ctx.workdir_active and ctx.graph_scope and ctx.named_documents == ("a.pdf",)
    bare = ev.build_context(case())
    assert not (bare.has_documents or bare.workdir_active or bare.graph_scope or bare.named_documents)


# ------------------------------------------------------------------------------------------------ misure

def test_summarize_accuratezze_confusione_e_correzioni():
    rs = [
        res("agent", "direct", "agent", 0.95, "agent", tags=["file"], latency=200, tokens=100, id="a"),       # corretto dal modello
        res("web", "web", "direct", 0.70, "direct", tags=["file"], latency=400, tokens=100, id="b"),          # peggiorato dal modello
        res("rag", "rag", "rag", 0.65, "rag", latency=300, tokens=100, id="c"),
        res("direct", "agent", "agent", 0.55, "agent", id="d"),                                              # sbagliano entrambi
        res("direct", "direct", "direct", fallback="timeout", id="e"),
    ]
    s = ev.summarize(rs)
    assert s["n"] == 5 and s["heuristic_accuracy"] == 0.6 and s["final_accuracy"] == 0.6
    assert s["fixed_by_model"] == 1 and s["broken_by_model"] == 1
    assert s["model_decided"] == 4 and s["model_decided_rate"] == 0.8
    assert s["confusion"]["agent"]["agent"] == 1 and s["confusion"]["web"]["direct"] == 1 and s["confusion"]["direct"]["agent"] == 1
    assert s["by_tag"]["file"] == {"n": 2, "heuristic": 0.5, "final": 0.5}
    assert s["by_route"]["direct"]["n"] == 2 and s["by_route"]["direct"]["final"] == 0.5
    assert s["fallback"] == {"timeout": 1}
    assert s["latency_ms"] == {"p50": 300, "p95": 400, "max": 400} and s["tokens"] == 300
    assert [e["id"] for e in s["errors"]] == ["b", "d"] and s["errors"][0]["model_route"] == "direct"


def test_calibrazione_per_fascia():
    rs = [res("direct", "web", "direct", 0.97, "direct"), res("direct", "web", "direct", 0.99, "direct"),
          res("direct", "web", "agent", 0.65, "agent"), res("web", "web", "web", 0.66, "web")]
    bands = {(b["from"], b["to"]): b for b in ev.summarize(rs)["bands"]}
    assert bands[(0.95, 1.0)]["n"] == 2 and bands[(0.95, 1.0)]["model_accuracy"] == 1.0 and bands[(0.95, 1.0)]["heuristic_accuracy"] == 0.0
    assert bands[(0.6, 0.7)]["n"] == 2 and bands[(0.6, 0.7)]["model_accuracy"] == 0.5
    assert bands[(0.0, 0.6)]["n"] == 0 and bands[(0.0, 0.6)]["model_accuracy"] is None


def test_scan_delle_soglie_e_soglia_consigliata():
    # Il modello sbaglia quando è poco sicuro (0.62) e ha ragione quando è molto sicuro (0.9+); l'euristica è giusta sul caso incerto.
    rs = [res("agent", "direct", "agent", 0.95, "agent", id="1"), res("agent", "direct", "agent", 0.92, "agent", id="2"),
          res("web", "web", "agent", 0.62, "agent", id="3"), res("direct", "direct", "web", 0.64, "web", id="4")]
    s = ev.summarize(rs, min_confidence=0.6)
    sweep = {x["threshold"]: x for x in s["sweep"]}
    assert sweep[0.5]["coverage"] == 1.0 and sweep[0.5]["hybrid_accuracy"] == 0.5          # decide sempre il modello: 2/4
    assert sweep[0.65]["coverage"] == 0.5 and sweep[0.65]["accuracy_when_model_decides"] == 1.0 and sweep[0.65]["heuristic_on_same"] == 0.0
    assert sweep[0.65]["hybrid_accuracy"] == 1.0                                               # 2 corretti dal modello + 2 dall'euristica
    assert sweep[0.95]["coverage"] == 0.25 and sweep[0.95]["hybrid_accuracy"] == 0.75
    assert s["recommended_threshold"] == 0.65 and s["current_threshold"] == 0.6                # a parità vince la soglia più bassa (0.65, 0.7, 0.75… tutte 1.0)


def test_senza_modello_lo_scan_ricade_sull_euristica():
    s = ev.summarize([res("direct", "direct", "direct", fallback="timeout"), res("web", "direct", "direct", fallback="timeout")])
    assert all(x["coverage"] == 0.0 and x["accuracy_when_model_decides"] is None and x["hybrid_accuracy"] == 0.5 for x in s["sweep"])
    assert s["model_decided"] == 0 and s["bands"][0]["model_accuracy"] is None


def test_privacy_conta_i_bloccati():
    rs = [res("agent", "agent", "agent", fallback=dc.PRIVACY, tags=["privacy"]), res("agent", "agent", "agent", 0.9, "agent", tags=["privacy"])]
    assert ev.summarize(rs)["privacy"] == {"n": 2, "blocked": 1}


def test_percentili():
    assert ev._percentile([], 0.5) is None and ev._percentile([5], 0.95) == 5
    assert ev._percentile(list(range(1, 101)), 0.5) in (50, 51) and ev._percentile(list(range(1, 101)), 0.95) == 95


def test_rapporto_contiene_le_sezioni_e_gli_errori():
    s = ev.summarize([res("agent", "direct", "direct", 0.9, "direct", id="x1")])
    text = ev.format_report(s)
    for part in ("Valutazione router", "Matrice di confusione", "Calibrazione", "Scan della soglia", "← consigliata", "x1: atteso agent", "N piccolo"):
        assert part in text, part
    solo = ev.format_report(s, heuristic_only=True)
    assert "Calibrazione" not in solo and "--heuristic-only" in solo


# ------------------------------------------------------------------------------------------------ esecuzione

def test_impostazioni_di_prova_non_filtrano_per_confidenza_e_non_aprono_l_interruttore(tmp_path):
    base = decision_settings(tmp_path, DECISION_MIN_CONFIDENCE=0.9, DECISION_TIMEOUT_S=0.5, DECISION_ENABLED=False)
    s = ev.eval_settings(base)
    assert s.DECISION_MIN_CONFIDENCE == 0.0 and s.DECISION_ENABLED and s.DECISION_BREAKER_FAILURES >= 1000
    assert 4.0 <= s.DECISION_TIMEOUT_S <= ev.MAX_TIMEOUT_S
    assert base.DECISION_MIN_CONFIDENCE == 0.9                       # l'originale non cambia


async def test_run_cases_conserva_l_ordine_non_tocca_i_contatori_e_non_usa_la_rete_vera(tmp_path):
    api = FakeDecisionApi(route="agent", confidence=0.9, web=0.05, own=0.05)
    client = DecisionClient(transport=api.transport)
    settings = decision_settings(tmp_path)
    before = dr.get_decision_stats().snapshot() if hasattr(dr.get_decision_stats(), "snapshot") else None
    cases = [case(f"c{i}", m, e) for i, (m, e) in enumerate([("crea un pdf del riassunto", "agent"), ("ciao", "direct"), ("che tempo fa a Bari?", "web")])]
    out = await ev.run_cases(settings, cases, heuristic_only=False, rpm=200_000, concurrency=2, client=client)
    assert [r.case.id for r in out] == ["c0", "c1", "c2"] and len(api.bodies) == 3
    assert all(r.used_model and r.model_route == "agent" and r.model_confidence == 0.9 and r.latency_ms is not None for r in out)
    assert out[0].final_route == "agent" and out[0].heuristic_route == "agent"
    import os
    # record=False: nessun evento sul registro e nessun contatore toccato
    assert not os.path.exists(settings.DECISION_LOG_FILE)
    if before is not None:
        assert dr.get_decision_stats().snapshot() == before


async def test_errore_del_servizio_diventa_ripiego_e_non_ferma_la_misura(tmp_path):
    api = FakeDecisionApi()
    api.respond = lambda req, body: httpx.Response(429, json={"error": {"code": 429, "message": "quota"}})
    out = await ev.run_cases(decision_settings(tmp_path), [case("a", "ciao"), case("b", "grazie")], heuristic_only=False,
                             rpm=200_000, concurrency=1, client=DecisionClient(transport=api.transport))
    assert [r.fallback_reason for r in out] == ["rate_limited", "rate_limited"] and all(not r.used_model for r in out)
    assert all(r.final_route == r.heuristic_route for r in out)
    assert ev.summarize(out)["fallback"] == {"rate_limited": 2}


async def test_cadenza_rispetta_le_richieste_al_minuto(tmp_path):
    api = FakeDecisionApi()
    times: list[float] = []
    import time

    def respond(req, body):
        times.append(time.monotonic())
        from tests.decision_support import answers_for
        return httpx.Response(200, json=answers_for(body))
    api.respond = respond
    await ev.run_cases(decision_settings(tmp_path), [case(str(i), "ciao") for i in range(4)], heuristic_only=False,
                       rpm=600, concurrency=4, client=DecisionClient(transport=api.transport))      # 1 richiesta ogni 0,1 s
    gaps = [b - a for a, b in zip(sorted(times), sorted(times)[1:])]
    assert len(times) == 4 and min(gaps) >= 0.07


async def test_heuristic_only_non_chiama_nessuno(tmp_path):
    api = FakeDecisionApi()
    out = await ev.run_cases(decision_settings(tmp_path), [case("a", "crea un pdf del riassunto", "agent")], heuristic_only=True,
                             rpm=60, concurrency=1, client=DecisionClient(transport=api.transport))
    assert api.requests == [] and out[0].final_route == out[0].heuristic_route == "agent" and out[0].fallback_reason == "heuristic_only"


# ------------------------------------------------------------------------------------------------ riga di comando

def test_main_heuristic_only_scrive_il_rapporto_json(tmp_path, capsys):
    out = tmp_path / "r.json"
    code = ev.main(["--heuristic-only", "--limit", "20", "--out", str(out)], settings=decision_settings(tmp_path))
    assert code == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["heuristic_only"] is True and data["summary"]["n"] == 20
    printed = capsys.readouterr().out
    assert "Valutazione router" in printed and "20 messaggi" not in printed.split("===")[0]


def test_main_senza_chiave_si_ferma_con_messaggio(tmp_path, capsys):
    assert ev.main(["--limit", "3"], settings=decision_settings(tmp_path, GEMINI_API_KEY="")) == 2
    assert "GEMINI_API_KEY assente" in capsys.readouterr().err


def test_main_set_non_valido_e_filtri_vuoti(tmp_path, capsys):
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{rotto\n", encoding="utf-8")
    s = decision_settings(tmp_path)
    assert ev.main(["--set", str(bad), "--heuristic-only"], settings=s) == 2 and "Set non valido" in capsys.readouterr().err
    assert ev.main(["--tag", "inesistente", "--heuristic-only"], settings=s) == 2 and "Nessun caso" in capsys.readouterr().err
    assert ev.main(["--rpm", "500", "--heuristic-only"], settings=s) == 2
    assert ev.main(["--set", str(tmp_path / "manca.jsonl"), "--heuristic-only"], settings=s) == 2


def test_main_filtra_per_categoria_e_legge_il_set_personale(tmp_path):
    mine = tmp_path / "mio.jsonl"
    mine.write_text('{"id":"u1","message":"crea un pdf","expected":"agent","tags":["mio"]}\n', encoding="utf-8")
    out = tmp_path / "r.json"
    assert ev.main(["--set", str(mine), "--heuristic-only", "--out", str(out)], settings=decision_settings(tmp_path)) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["summary"]["n"] == 1
    out2 = tmp_path / "r2.json"
    assert ev.main(["--tag", "privacy", "--heuristic-only", "--out", str(out2)], settings=decision_settings(tmp_path)) == 0
    sm = json.loads(out2.read_text(encoding="utf-8"))["summary"]
    assert sm["n"] == 0 and sm["n_total"] == 6 and sm["privacy"]["n"] == 6


def test_il_set_personale_viene_letto_solo_se_esiste(tmp_path, monkeypatch):
    monkeypatch.setattr(ev, "USER_SET", tmp_path / "manca.jsonl")
    assert ev.default_sets() == [ev.BUILTIN_SET]
    present = tmp_path / "mio.jsonl"
    present.write_text("", encoding="utf-8")
    monkeypatch.setattr(ev, "USER_SET", present)
    assert ev.default_sets() == [ev.BUILTIN_SET, present]


def test_estremi_delle_fasce_sono_inclusi_in_basso_ed_esclusi_in_alto():
    rs = [res("direct", "direct", "direct", c, "direct") for c in (0.6, 0.9, 0.95, 1.0)]
    bands = {(b["from"], b["to"]): b["n"] for b in ev.summarize(rs)["bands"]}
    assert bands[(0.6, 0.7)] == 1 and bands[(0.9, 0.95)] == 1 and bands[(0.95, 1.0)] == 2 and bands[(0.0, 0.6)] == 0 and bands[(0.8, 0.9)] == 0


def test_i_messaggi_privacy_non_entrano_nelle_accuratezze_ma_si_contano_a_parte():
    rs = [res("direct", "direct", "direct", 0.9, "direct", id="ok"),
          res("agent", "direct", "direct", fallback=dc.PRIVACY, tags=["privacy"], id="p1"),
          res("agent", "direct", "direct", 0.9, "direct", tags=["privacy"], id="p2", latency=500, tokens=7)]
    s = ev.summarize(rs)
    assert s["n"] == 1 and s["n_total"] == 3 and s["final_accuracy"] == 1.0 and s["heuristic_accuracy"] == 1.0
    assert s["errors"] == [] and s["confusion"]["agent"]["direct"] == 0 and s["by_route"]["agent"]["n"] == 0
    assert "privacy" not in s["by_tag"] and s["privacy"] == {"n": 2, "blocked": 1}
    assert s["fallback"] == {dc.PRIVACY: 1} and s["latency_ms"]["max"] == 500 and s["tokens"] == 7    # latenza e token contano tutte le chiamate
    assert "1 messaggi valutati (+ 2 «privacy» a parte)" in ev.format_report(s)


def test_main_hints_sceglie_la_modalita_di_contesto(tmp_path, monkeypatch):
    seen = {}

    async def fake_run(settings, cases, **kw):
        seen["hints"] = settings.DECISION_CONTEXT_HINTS
        return [ev.CaseResult(c, c.expected, c.expected) for c in cases]
    monkeypatch.setattr(ev, "run_cases", fake_run)
    s = decision_settings(tmp_path)
    assert ev.main(["--limit", "2", "--out", str(tmp_path / "a.json")], settings=s) == 0 and seen["hints"] == "all"          # default del backend
    assert ev.main(["--hints", "all", "--limit", "2", "--out", str(tmp_path / "b.json")], settings=s) == 0 and seen["hints"] == "all"
    assert ev.main(["--hints", "workdir", "--limit", "2", "--out", str(tmp_path / "c.json")], settings=s) == 0 and seen["hints"] == "workdir"


# ------------------------------------------------------------------------------------------------ set di controllo (mai usato per tarare)

HOLDOUT = ev.BUILTIN_SET.parent / "decision_set_holdout.jsonl"


def test_set_di_controllo_e_separato_dal_set_di_taratura():
    tuning, holdout = ev.load_cases([ev.BUILTIN_SET]), ev.load_cases([HOLDOUT])
    assert len(holdout) >= 50 and set(Counter(c.expected for c in holdout)) == {"direct", "rag", "web", "agent"}
    assert {c.message.strip().lower() for c in tuning}.isdisjoint({c.message.strip().lower() for c in holdout})   # nessun messaggio in comune
    assert {c.id for c in tuning}.isdisjoint({c.id for c in holdout})
    assert all(privacy_block_reason(c.message) is None for c in holdout)       # niente casi «privacy»: tutti vanno al modello
    assert HOLDOUT not in ev.default_sets()                                      # non entra nelle misure di taratura per sbaglio
    for c in holdout:
        if c.expected == "rag":
            assert c.ctx.get("has_documents") or c.ctx.get("named_documents"), c.id
