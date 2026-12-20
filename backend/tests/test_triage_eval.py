"""Valutazione del triage dei segmenti (Fase 10, blocco 10.3): set etichettati, misure, esecuzione e riga di comando."""
import json
from collections import Counter

import httpx
import pytest

from app.services import decision_client as dc
from app.services import segment_triage as st
from app.services.decision_client import DecisionClient, privacy_block_reason
from app.services.kg_extract import Segment
from app.tools import triage_eval as te
from tests.decision_support import FakeDecisionApi, decision_settings
from tests.test_segment_triage import triage_answers


def case(id="c", text="Il teorema di Pitagora collega i lati di un triangolo rettangolo e si dimostra con aree.", expected="contenuto", tags=()):
    return te.TriageCase(id, text, expected, tuple(tags))


def res(expected, p_service=None, p_own=0.5, kind="indice", local=False, fallback=None, id="r", tags=(), latency=None):
    answers = None
    if p_service is not None:
        crit = [st.CONTENT, *st.SERVICE_KINDS]
        probs = {c: 0.0 for c in crit}
        probs[st.CONTENT] = 1.0 - p_service
        probs[kind] = p_service
        chosen = max(probs, key=probs.get)
        answers = {st.Q_KIND: {"type": "choice", "choice": chosen, "confidence": probs[chosen], "probabilities": probs},
                   st.Q_OWN: {"type": "noul", "p": p_own, "confidence": 0.9}}
    return te.TriageResult(case(id, "t", expected, tags), answers, fallback, local, latency)


# ------------------------------------------------------------------------------------------------ set

@pytest.fixture(scope="module")
def sets():
    return te.load_cases([te.BUILTIN_SET]), te.load_cases([te.HOLDOUT_SET])


def test_i_due_set_hanno_dimensione_e_copertura(sets):
    tuning, holdout = sets
    for cases, min_n in ((tuning, 80), (holdout, 50)):
        assert len(cases) >= min_n
        by = Counter(c.expected for c in cases)
        assert set(by) == set(te.LABELS) and min(by.values()) >= 3
        assert sum(c.is_service for c in cases) >= 25 and by["contenuto"] >= 25
        tags = {t for c in cases for t in c.tags}
        assert {"servizio", "prosa", "difficile", "glossario", "codice", "formule", "meta_argomento", "citazioni_nel_testo"} <= tags


def test_set_di_controllo_e_separato_da_quello_di_taratura(sets):
    tuning, holdout = sets
    assert {c.text.strip() for c in tuning}.isdisjoint({c.text.strip() for c in holdout})
    assert {c.id for c in tuning}.isdisjoint({c.id for c in holdout})
    assert te.HOLDOUT_SET not in te.default_sets()


def test_nessun_segmento_dei_set_e_bloccato_dal_filtro_privacy_ne_e_vuoto_in_locale(sets):
    for cases in sets:
        for c in cases:
            assert privacy_block_reason(st.excerpt(c.text, 1000)) is None, c.id
            assert not st.is_blank(Segment(0, "x", "[pagina 1]\n" + c.text)), c.id      # tutti passano dal modello: si misura il modello


def test_i_casi_difficili_sono_etichettati_contenuto(sets):
    for cases in sets:
        hard = [c for c in cases if "difficile" in c.tags]
        assert hard and all(c.expected == "contenuto" for c in hard)
        assert all(c.expected != "contenuto" for c in cases if "servizio" in c.tags)


# ------------------------------------------------------------------------------------------------ lettura

@pytest.mark.parametrize("line,fragment", [("{rotto", "JSON non valido"), ("[1]", "oggetto JSON"), ('{"text": "", "expected": "indice"}', "text"),
                                           ('{"text": "x", "expected": "boh"}', "expected"), ('{"text": "x", "expected": "indice", "tags": "a"}', "tags")])
def test_righe_malformate_danno_errore_con_la_riga(line, fragment):
    with pytest.raises(ValueError) as exc:
        te.parse_cases(["# nota", line], "mio.jsonl")
    assert fragment in str(exc.value) and "mio.jsonl, riga 2" in str(exc.value)


def test_set_vuoto_e_id_duplicati(tmp_path):
    f = tmp_path / "a.jsonl"
    f.write_text('{"id":"a","text":"x","expected":"indice"}\n{"id":"a","text":"y","expected":"vuoto"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicati"):
        te.load_cases([f])
    g = tmp_path / "g.jsonl"
    g.write_text("# niente\n", encoding="utf-8")
    with pytest.raises(ValueError, match="vuoto"):
        te.load_cases([g])


# ------------------------------------------------------------------------------------------------ misure

def test_would_skip_segue_la_regola_di_produzione():
    assert te.would_skip(res("indice", 0.95, p_own=0.05), 0.90, st.MAX_CONCEPTS_P)
    assert te.would_skip(res("indice", 0.90, p_own=0.25), 0.90, st.MAX_CONCEPTS_P)
    assert not te.would_skip(res("indice", 0.89, p_own=0.05), 0.90, st.MAX_CONCEPTS_P)
    assert not te.would_skip(res("indice", 0.95, p_own=0.26), 0.90, st.MAX_CONCEPTS_P)
    assert te.would_skip(res("indice", 0.95, p_own=0.9), 0.90, None)                  # senza la conferma
    assert te.would_skip(res("vuoto", local=True), 0.99, 0.0) and not te.would_skip(res("indice", fallback="timeout"), 0.5, 1.0)


def test_summarize_falsi_salti_salti_giusti_e_recall():
    rs = [res("indice", 0.97, 0.05, id="s1"), res("bibliografia", 0.92, 0.10, kind="bibliografia", id="s2"),
          res("note_legali", 0.60, 0.10, kind="note_legali", id="s3"),                 # servizio ma troppo incerto: non saltato
          res("contenuto", 0.95, 0.10, kind="indice", id="c1", tags=["difficile", "glossario"]),     # FALSO SALTO
          res("contenuto", 0.10, 0.95, id="c2", tags=["prosa"]), res("contenuto", 0.95, 0.60, id="c3", tags=["difficile"])]   # c3: la conferma lo salva
    s = te.summarize(rs, threshold=0.90)
    assert (s["n"], s["n_service"], s["n_content"]) == (6, 3, 3)
    assert s["false_skips"] == 1 and s["right_skips"] == 2 and s["recall"] == pytest.approx(0.6667, abs=1e-3) and s["saved_share"] == 0.5
    assert [e["id"] for e in s["false_skip_cases"]] == ["c1"] and [e["id"] for e in s["missed_cases"]] == ["s3"]
    assert s["by_tag"]["glossario"] == {"n": 1, "false_skips": 1} and s["by_tag"]["prosa"] == {"n": 1, "false_skips": 0}
    assert s["by_kind"]["indice"] == {"n": 1, "skipped": 1} and s["by_kind"]["note_legali"] == {"n": 1, "skipped": 0}
    assert s["confusion"]["contenuto"]["indice"] == 2 and s["confusion"]["indice"]["indice"] == 1


def test_scan_con_e_senza_conferma_e_soglia_consigliata():
    rs = [res("indice", 0.99, 0.02, id="s"), res("contenuto", 0.93, 0.80, id="c", kind="indice", tags=["difficile"])]
    s = te.summarize(rs, threshold=0.90)
    sweep = {x["threshold"]: x for x in s["sweep"]}
    assert sweep[0.9]["false_skips"] == 0 and sweep[0.9]["false_skips_no_own_check"] == 1       # la conferma «concetti propri» salva il contenuto
    assert sweep[0.95]["false_skips_no_own_check"] == 0 and sweep[0.95]["right_skips_no_own_check"] == 1
    assert s["recommended_threshold"] == 0.5                                                      # la più bassa a zero falsi salti (con conferma)
    bad = te.summarize([res("contenuto", 0.99, 0.0, kind="indice", id="x")])
    assert bad["recommended_threshold"] is None and "NON attivare" in te.format_report(bad)


def test_vuoti_locali_contano_come_salti_giusti_e_i_ripiegi_si_contano():
    s = te.summarize([res("vuoto", local=True), res("indice", fallback="rate_limited"), res("contenuto", fallback="timeout")])
    assert s["right_skips"] == 1 and s["false_skips"] == 0 and s["fallbacks"] == {"rate_limited": 1, "timeout": 1}


def test_rapporto_contiene_le_sezioni():
    text = te.format_report(te.summarize([res("indice", 0.97, 0.05, id="s1", latency=200), res("contenuto", 0.95, 0.1, kind="indice", id="c1", tags=["difficile"])]))
    for part in ("Valutazione triage", "FALSI SALTI 1", "Scan della soglia", "← in uso", "c1 [difficile]", "Tipo scelto dal modello", "Latenza"):
        assert part in text, part


# ------------------------------------------------------------------------------------------------ esecuzione e riga di comando

async def test_run_cases_chiama_il_modello_e_salta_i_vuoti_in_locale(tmp_path):
    api = FakeDecisionApi()
    api.respond = lambda req, body: httpx.Response(200, json=triage_answers(body, "indice", 0.97, 0.04))
    cases = [case("a", expected="indice"), case("b", text="  12 \n", expected="vuoto"), case("c", text="Un altro testo abbastanza lungo da contare come contenuto reale e utile.")]
    out = await te.run_cases(decision_settings(tmp_path), cases, rpm=100_000, concurrency=2, client=DecisionClient(transport=api.transport))
    assert [r.case.id for r in out] == ["a", "b", "c"] and len(api.requests) == 2
    assert out[1].local_empty and out[0].answers is not None and out[0].latency_ms is not None


async def test_un_errore_del_servizio_diventa_ripiego_e_non_ferma_la_misura(tmp_path):
    api = FakeDecisionApi()
    api.respond = lambda req, body: httpx.Response(429, json={"error": {"code": 429, "message": "q"}})
    out = await te.run_cases(decision_settings(tmp_path), [case("a"), case("b", text=case().text + " bis")], rpm=100_000, concurrency=1,
                             client=DecisionClient(transport=api.transport))
    assert [r.fallback for r in out] == ["rate_limited", "rate_limited"] and te.summarize(out)["fallbacks"] == {"rate_limited": 2}


def test_impostazioni_di_prova_non_si_fermano_per_il_tetto_giornaliero(tmp_path):
    s = te.eval_settings(decision_settings(tmp_path, DECISION_TRIAGE_DAILY_MAX=3, DECISION_TRIAGE_ENABLED=False))
    assert s.DECISION_TRIAGE_DAILY_MAX >= 1_000_000 and s.DECISION_TRIAGE_ENABLED and s.DECISION_BREAKER_FAILURES >= 1000


def test_main_errori_di_uso(tmp_path, capsys):
    s = decision_settings(tmp_path)
    assert te.main(["--limit", "2"], settings=decision_settings(tmp_path, GEMINI_API_KEY="")) == 2 and "GEMINI_API_KEY assente" in capsys.readouterr().err
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{rotto\n", encoding="utf-8")
    assert te.main(["--set", str(bad)], settings=s) == 2 and "Set non valido" in capsys.readouterr().err
    assert te.main(["--tag", "inesistente"], settings=s) == 2 and "Nessun caso" in capsys.readouterr().err
    assert te.main(["--rpm", "500"], settings=s) == 2 and te.main(["--threshold", "2"], settings=s) == 2


def test_main_scrive_il_rapporto_e_usa_la_soglia_scelta(tmp_path, monkeypatch, capsys):
    seen = {}

    async def fake_run(settings, cases, **kw):
        seen["n"] = len(cases)
        return [res(c.expected, 0.97, 0.05, kind=("indice" if c.is_service else "indice")) for c in cases]
    monkeypatch.setattr(te, "run_cases", fake_run)
    out = tmp_path / "r.json"
    s = decision_settings(tmp_path)
    assert te.main(["--set", str(te.HOLDOUT_SET), "--limit", "5", "--threshold", "0.95", "--out", str(out)], settings=s) == 0
    data = json.loads(out.read_text(encoding="utf-8"))["summary"]
    assert seen["n"] == 5 and data["threshold"] == 0.95 and data["n"] == 5
    assert "Valutazione triage" in capsys.readouterr().out
    assert te.main(["--set", str(te.HOLDOUT_SET), "--limit", "3", "--out", str(out)], settings=s) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["summary"]["threshold"] == s.DECISION_TRIAGE_MIN_CONFIDENCE
