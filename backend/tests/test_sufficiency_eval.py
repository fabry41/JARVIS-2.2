"""Valutazione del controllo «bastano?» (Fase 10, blocco 10.4): set etichettati, misure, esecuzione e riga di comando."""
import json
from collections import Counter

import httpx
import pytest

from app.services import evidence_check as ec
from app.services.decision_client import DecisionClient, privacy_block_reason
from app.tools import sufficiency_eval as se
from tests.decision_support import FakeDecisionApi, decision_settings
from tests.test_evidence_check import enough_response


def case(id="c", query="Qual è la capitale?", passages=("Roma è la capitale d'Italia.",), expected="basta", tags=()):
    return se.SufficiencyCase(id, query, tuple(passages), expected, tuple(tags))


def res(expected, p, id="r", tags=(), fallback=None, latency=None):
    return se.SufficiencyResult(case(id, expected=expected, tags=tags), p, fallback, latency)


# ------------------------------------------------------------------------------------------------ set

@pytest.fixture(scope="module")
def sets():
    return se.load_cases([se.BUILTIN_SET]), se.load_cases([se.HOLDOUT_SET])


def test_i_due_set_hanno_dimensione_e_copertura(sets):
    tuning, holdout = sets
    for cases, min_n in ((tuning, 45), (holdout, 30)):
        assert len(cases) >= min_n
        by = Counter(c.expected for c in cases)
        assert set(by) == set(se.LABELS) and min(by.values()) >= 15
        tags = {t for c in cases for t in c.tags}
        assert {"diretta", "stesso_argomento", "fuori_tema"} <= tags


def test_set_di_controllo_e_separato_da_quello_di_taratura(sets):
    tuning, holdout = sets
    assert {c.query.strip() for c in tuning}.isdisjoint({c.query.strip() for c in holdout})
    assert {p for c in tuning for p in c.passages}.isdisjoint({p for c in holdout for p in c.passages})
    assert {c.id for c in tuning}.isdisjoint({c.id for c in holdout})
    assert se.HOLDOUT_SET not in se.default_sets()


def test_ogni_gruppo_di_passaggi_ha_la_domanda_con_risposta_e_quella_senza(sets):
    for cases in sets:
        by_passages: dict[tuple, set] = {}
        for c in cases:
            by_passages.setdefault(c.passages, set()).add(c.expected)
        both = [k for k, v in by_passages.items() if v == {"basta", "non_basta"}]
        assert len(both) >= len(by_passages) - 1       # tutti i gruppi hanno entrambe le etichette


def test_nessun_caso_e_bloccato_dal_filtro_privacy(sets):
    for cases in sets:
        for c in cases:
            text = ec.build_input(c.query, c.evidence, 5, 600)
            assert privacy_block_reason(text) is None, c.id


def test_le_domande_senza_risposta_non_ripetono_il_testo_dei_passaggi(sets):
    for cases in sets:
        for c in cases:
            if "stesso_argomento" in c.tags:
                long_words = {w.lower() for w in c.query.replace("?", "").split() if len(w) > 7}
                body = " ".join(c.passages).lower()
                assert sum(w in body for w in long_words) <= 2, c.id        # non deve essere banale: la risposta non c'è davvero


# ------------------------------------------------------------------------------------------------ lettura

@pytest.mark.parametrize("line,fragment", [("{rotto", "JSON non valido"), ("[1]", "oggetto JSON"),
                                           ('{"query": "", "passages": ["a"], "expected": "basta"}', "query"),
                                           ('{"query": "q", "passages": [], "expected": "basta"}', "passages"),
                                           ('{"query": "q", "passages": ["a"], "expected": "boh"}', "expected"),
                                           ('{"query": "q", "passages": ["a"], "expected": "basta", "tags": "a"}', "tags")])
def test_righe_malformate_danno_errore_con_la_riga(line, fragment):
    with pytest.raises(ValueError) as exc:
        se.parse_cases(["# nota", line], "mio.jsonl")
    assert fragment in str(exc.value) and "mio.jsonl, riga 2" in str(exc.value)


def test_set_vuoto_e_id_duplicati(tmp_path):
    f = tmp_path / "a.jsonl"
    f.write_text('{"id":"a","query":"q","passages":["p"],"expected":"basta"}\n{"id":"a","query":"r","passages":["p"],"expected":"non_basta"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicati"):
        se.load_cases([f])
    g = tmp_path / "g.jsonl"
    g.write_text("# niente\n", encoding="utf-8")
    with pytest.raises(ValueError, match="vuoto"):
        se.load_cases([g])


# ------------------------------------------------------------------------------------------------ misure

def test_would_warn_segue_la_regola_di_produzione():
    assert se.would_warn(res("non_basta", 0.15), 0.85) and se.would_warn(res("non_basta", 0.0), 0.85)
    assert not se.would_warn(res("non_basta", 0.16), 0.85) and not se.would_warn(res("basta", 0.9), 0.85)
    assert not se.would_warn(res("non_basta", None, fallback="timeout"), 0.5)
    assert se.would_warn(res("non_basta", 0.5), 0.5) and not se.would_warn(res("non_basta", 0.51), 0.5)   # confine esatto: ≤, non <
    for p in (0.0, 0.03, 0.15, 0.16, 0.5, 0.9):                                     # stessa regola di evidence_check.decide
        assert se.would_warn(res("basta", p), 0.85) == ec.decide({ec.Q_ENOUGH: {"p": p}}, 0.85).warn


def test_summarize_falsi_allarmi_lacune_e_recall():
    rs = [res("basta", 0.95, id="b1", tags=["diretta"]), res("basta", 0.10, id="b2", tags=["calcolo"]),          # b2: FALSO ALLARME
          res("non_basta", 0.02, id="n1", tags=["stesso_argomento"]), res("non_basta", 0.40, id="n2", tags=["stesso_argomento"]),   # n2: lacuna non vista
          res("non_basta", 0.05, id="n3", tags=["fuori_tema"])]
    s = se.summarize(rs, threshold=0.85)
    assert (s["n"], s["n_enough"], s["n_lacking"]) == (5, 2, 3)
    assert s["false_alarms"] == 1 and s["right_alarms"] == 2 and s["false_alarm_rate"] == 0.5 and s["recall"] == pytest.approx(0.6667, abs=1e-3)
    assert [e["id"] for e in s["false_alarm_cases"]] == ["b2"] and [e["id"] for e in s["missed_cases"]] == ["n2"]
    assert s["by_tag"]["stesso_argomento"] == {"n": 2, "expected": "non_basta", "errors": 1}
    assert s["by_tag"]["calcolo"]["errors"] == 1 and s["by_tag"]["fuori_tema"]["errors"] == 0
    assert s["confusion"]["basta"] == {"p>=0.5": 1, "p<0.5": 1} and s["confusion"]["non_basta"] == {"p>=0.5": 0, "p<0.5": 3}


def test_scan_e_soglia_consigliata():
    rs = [res("basta", 0.30, id="b"), res("non_basta", 0.02, id="n")]
    s = se.summarize(rs, threshold=0.85)
    sweep = {x["threshold"]: x for x in s["sweep"]}
    assert sweep[0.5]["false_alarms"] == 1 and sweep[0.7]["false_alarms"] == 1      # 0,30 ≤ 1 − 0,7: ancora allarme
    assert sweep[0.8]["false_alarms"] == 0 and sweep[0.8]["right_alarms"] == 1
    assert sweep[0.97]["right_alarms"] == 1 and sweep[0.97]["recall"] == 1.0 and sweep[0.99]["right_alarms"] == 0
    assert s["recommended_threshold"] == 0.8                                                       # la più bassa a zero falsi allarmi
    bad = se.summarize([res("basta", 0.0, id="x")])
    assert bad["recommended_threshold"] is None and "darebbe card inutili" in se.format_report(bad)


def test_i_ripiegi_non_contano_come_avvisi_e_si_contano():
    s = se.summarize([res("non_basta", None, fallback="rate_limited"), res("basta", None, fallback="timeout"), res("basta", 0.9)])
    assert s["false_alarms"] == 0 and s["right_alarms"] == 0 and s["fallbacks"] == {"rate_limited": 1, "timeout": 1}


def test_rapporto_contiene_le_sezioni():
    text = se.format_report(se.summarize([res("basta", 0.05, id="b1", tags=["diretta"], latency=200), res("non_basta", 0.02, id="n1", tags=["fuori_tema"])]))
    for part in ("Valutazione «bastano?»", "FALSI ALLARMI 1/1", "Scan della soglia", "← in uso", "b1 [diretta]", "Verdetto del modello", "Latenza"):
        assert part in text, part


# ------------------------------------------------------------------------------------------------ esecuzione e riga di comando

async def test_run_cases_chiama_il_modello_con_domanda_e_passaggi(tmp_path):
    api = FakeDecisionApi()
    api.respond = enough_response(0.04)
    cases = [case("a"), case("b", query="Altro?")]
    out = await se.run_cases(decision_settings(tmp_path), cases, rpm=100_000, concurrency=2, client=DecisionClient(transport=api.transport))
    assert [r.case.id for r in out] == ["a", "b"] and len(api.requests) == 2
    assert all(r.p_enough == pytest.approx(0.04) and r.latency_ms is not None for r in out)
    assert "Domanda: Qual è la capitale?" in api.bodies[0]["input"] or "Domanda: Altro?" in api.bodies[0]["input"]


async def test_un_errore_del_servizio_diventa_ripiego_e_non_ferma_la_misura(tmp_path):
    api = FakeDecisionApi()
    api.respond = lambda req, body: httpx.Response(429, json={"error": {"code": 429, "message": "q"}})
    out = await se.run_cases(decision_settings(tmp_path), [case("a"), case("b", query="Altro?")], rpm=100_000, concurrency=1,
                             client=DecisionClient(transport=api.transport))
    assert [r.fallback for r in out] == ["rate_limited", "rate_limited"] and se.summarize(out)["fallbacks"] == {"rate_limited": 2}


def test_impostazioni_di_prova_non_si_fermano_per_il_tetto_giornaliero(tmp_path):
    s = se.eval_settings(decision_settings(tmp_path, DECISION_SUFFICIENCY_DAILY_MAX=3, DECISION_SUFFICIENCY_ENABLED=False))
    assert s.DECISION_SUFFICIENCY_DAILY_MAX >= 1_000_000 and s.DECISION_SUFFICIENCY_ENABLED and s.DECISION_BREAKER_FAILURES >= 1000


def test_main_errori_di_uso(tmp_path, capsys):
    s = decision_settings(tmp_path)
    assert se.main(["--limit", "2"], settings=decision_settings(tmp_path, GEMINI_API_KEY="")) == 2 and "GEMINI_API_KEY assente" in capsys.readouterr().err
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{rotto\n", encoding="utf-8")
    assert se.main(["--set", str(bad)], settings=s) == 2 and "Set non valido" in capsys.readouterr().err
    assert se.main(["--tag", "inesistente"], settings=s) == 2 and "Nessun caso" in capsys.readouterr().err
    assert se.main(["--rpm", "500"], settings=s) == 2 and se.main(["--threshold", "2"], settings=s) == 2


def test_main_scrive_il_rapporto_e_usa_la_soglia_scelta(tmp_path, monkeypatch, capsys):
    seen = {}

    async def fake_run(settings, cases, **kw):
        seen["n"] = len(cases)
        return [res(c.expected, 0.02 if c.expected == "non_basta" else 0.95) for c in cases]
    monkeypatch.setattr(se, "run_cases", fake_run)
    out = tmp_path / "r.json"
    s = decision_settings(tmp_path)
    assert se.main(["--set", str(se.HOLDOUT_SET), "--limit", "5", "--threshold", "0.95", "--out", str(out)], settings=s) == 0
    data = json.loads(out.read_text(encoding="utf-8"))["summary"]
    assert seen["n"] == 5 and data["threshold"] == 0.95 and data["n"] == 5
    assert "Valutazione «bastano?»" in capsys.readouterr().out
    assert se.main(["--set", str(se.HOLDOUT_SET), "--limit", "3", "--out", str(out)], settings=s) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["summary"]["threshold"] == s.DECISION_SUFFICIENCY_MIN_CONFIDENCE


def test_ogni_domanda_con_risposta_parla_dei_suoi_passaggi(sets):
    """Guardia contro etichette agganciate al gruppo sbagliato: una domanda «basta» deve condividere almeno DUE parole
    (prime 5 lettere, parole di 5+ lettere) con i propri passaggi: con UNA sola parola in comune («ottobre») un
    referto medico passerebbe per un estratto conto."""
    for cases in sets:
        for c in cases:
            if c.expected != "basta":
                continue
            stems = {w[:5] for w in "".join(ch if ch.isalpha() else " " for ch in c.query.lower()).split() if len(w) >= 5}
            body = "".join(ch if ch.isalpha() else " " for ch in " ".join(c.passages).lower())
            assert sum(stem in body for stem in stems) >= 2, f"{c.id}: «{c.query}» non c'entra con i suoi passaggi"
