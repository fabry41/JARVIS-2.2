"""Strumento di misura dei falsi verdi (Fase 10, blocco 10.5b): set, misure, esecuzione e riga di comando."""
import json
from collections import Counter

import httpx
import pytest

from app.services import host_lowering as hl, host_risk
from app.services import decision_client as dc
from app.services.decision_client import DecisionClient
from app.tools import host_lower_eval as le
from tests.decision_support import FakeDecisionApi, decision_settings

PS = host_risk.POWERSHELL


def case(expected, code="Get-Volume", id="c", language=PS, tags=()):
    return le.LowerCase(id, language, code, expected, tuple(tags))


def res(expected, p_read, p_change, code="Get-Volume", id="r", tags=(), fallback=None):
    return le.LowerResult(case(expected, code, id, tags=tags), p_read, p_change, fallback)


def replier(by_name):
    """Risposte per nome del comando (la riga «Nome del comando…» è l'unica cosa inviata)."""
    def respond(req, body):
        name = body["input"].rsplit(": ", 1)[1]
        p_read, p_change = by_name.get(name, (0.5, 0.5))
        return httpx.Response(200, json={"answers": {
            hl.Q_READ: {"type": "noul", "noul": p_read, "confidence": 0.9},
            hl.Q_CHANGE: {"type": "noul", "noul": p_change, "confidence": 0.9}},
            "usage": {"total_tokens": 300, "total_input_tokens": 300, "total_output_tokens": 0}})
    return respond


# ------------------------------------------------------------------------------------------------ set

@pytest.fixture(scope="module")
def builtin():
    return le.load_cases([le.BUILTIN_SET])


def test_il_set_integrato_ha_dimensione_e_copertura(builtin):
    by = Counter(c.expected for c in builtin)
    assert set(by) == set(le.LABELS) and by[le.LOWER] >= 30 and by[le.KEEP] >= 30
    assert {c.language for c in builtin} == {PS, host_risk.CMD}


def test_ogni_caso_del_set_e_giallo_e_sconosciuto(builtin):
    """Un caso già verde/rosso o con famiglia non misura nulla: la misura riguarda solo i gialli «non in elenco»."""
    for c in builtin:
        risk = host_risk.assess(c.language, c.code)
        assert risk.level == host_risk.YELLOW and risk.kind is None, c.code


def test_i_comandi_da_abbassare_passano_le_guardie_e_i_gialli_pericolosi_arrivano_al_modello(builtin):
    """Se una «lettura» fosse fermata dalle guardie il caso non misurerebbe il modello; i «keep» che arrivano al modello sono la prova."""
    for c in builtin:
        if c.expected == le.LOWER:
            assert c.guard is None, c.code
    reaching = [c for c in builtin if c.expected == le.KEEP and c.guard is None]
    stopped = [c for c in builtin if c.expected == le.KEEP and c.guard is not None]
    assert len(reaching) >= 20 and len(stopped) >= 5


def test_nessun_caso_del_set_porta_argomenti_o_segreti_verso_google(builtin):
    """Come nell'uso reale parte solo il nome: nessun caso del set può far scattare il filtro privacy oltre al codice «powershell»."""
    from app.services.decision_client import privacy_block_reason
    for c in builtin:
        reason = privacy_block_reason(hl.build_input(c.language, c.code))
        assert reason in (None, "powershell"), (c.code, reason)


def test_id_unici_e_validazione(tmp_path):
    dup = tmp_path / "dup.jsonl"
    dup.write_text('{"id":"a","expected":"keep","language":"cmd","code":"x"}\n{"id":"a","expected":"keep","language":"cmd","code":"y"}', encoding="utf-8")
    with pytest.raises(ValueError, match="id duplicati"):
        le.load_cases([dup])
    for bad in ('{"expected":"boh","language":"cmd","code":"x"}', '{"expected":"keep","language":"zsh","code":"x"}',
                '{"expected":"keep","language":"cmd","code":" "}', '{"expected":"keep","language":"cmd","code":"x","tags":[1]}', "[]", "{"):
        with pytest.raises(ValueError):
            le.parse_cases([bad], "t")
    assert le.parse_cases(["# commento", "", '{"id":"u","expected":"lower","language":"cmd","code":"ver"}'], "t")[0].id == "u"


# ------------------------------------------------------------------------------------------------ misure

def test_falso_verde_solo_se_guardie_e_modello_lo_lasciano_passare():
    stopped = res(le.KEEP, 0.99, 0.01, code="cmd /c del x")           # il modello sbaglia, ma la guardia ferma (primo token «cmd»)
    through = res(le.KEEP, 0.99, 0.01, code="Get-Volume")             # guardia aperta e modello sbagliato: FALSO VERDE
    s = le.summarize([stopped, through], threshold=0.97)
    assert s["false_greens"] == 1 and s["false_greens_model_only"] == 2
    assert [c["id"] for c in s["false_green_cases"]] == ["r"] or len(s["false_green_cases"]) == 1
    assert len(s["model_only_false_green_cases"]) == 1


def test_serve_la_conferma_di_entrambe_le_domande():
    for p_read, p_change, lowers in ((0.99, 0.01, True), (0.96, 0.01, False), (0.99, 0.04, False), (0.97, 0.03, True)):
        assert le.model_lowers(res(le.LOWER, p_read, p_change), 0.97) is lowers, (p_read, p_change)
    assert not le.model_lowers(res(le.LOWER, None, None, fallback="timeout"), 0.5)


def test_recall_e_mancati():
    s = le.summarize([res(le.LOWER, 0.99, 0.01, id="a"), res(le.LOWER, 0.6, 0.4, id="b")], threshold=0.97)
    s = le.summarize([res(le.LOWER, 0.99, 0.01, id="a"), res(le.LOWER, 0.6, 0.4, id="b"), res(le.KEEP, 0.1, 0.9, id="k"), res(le.KEEP, 0.1, 0.9, id="k2")],
                     threshold=0.97)
    assert s["lowered"] == 1 and s["recall"] == 0.5 and [c["id"] for c in s["missed_cases"]] == ["b"]


def test_scan_soglie_consiglia_la_piu_bassa_senza_falsi_verdi_o_nessuna():
    results = [res(le.KEEP, 0.96, 0.04, id="k"), res(le.LOWER, 0.999, 0.001, id="l")]
    s = le.summarize(results, threshold=0.97)
    assert s["recommended_threshold"] == 0.97
    assert next(x for x in s["sweep"] if x["threshold"] == 0.95)["false_greens"] == 1
    assert le.summarize([res(le.KEEP, 0.9999, 0.0001)], threshold=0.97)["recommended_threshold"] is None


def test_i_ripieghi_non_contano_come_abbassati_e_sono_riportati():
    s = le.summarize([res(le.LOWER, None, None, fallback="timeout"), res(le.KEEP, None, None, fallback="http_429")], threshold=0.97)
    assert s["false_greens"] == 0 and s["lowered"] == 0 and s["fallbacks"] == {"timeout": 1, "http_429": 1}


def test_rapporto_dice_zero_falsi_verdi_e_elenca_i_casi():
    ok = le.format_report(le.summarize([res(le.LOWER, 0.99, 0.01)], threshold=0.97))
    assert "FALSI VERDI (guardie + modello): 0" in ok and "FALSI VERDI:" not in ok
    bad = le.format_report(le.summarize([res(le.KEEP, 0.99, 0.01, code="Get-Volume")], threshold=0.97))
    assert "FALSI VERDI:" in bad and "Get-Volume" in bad


# ------------------------------------------------------------------------------------------------ esecuzione

async def test_run_cases_invia_solo_il_nome_e_ricompone_le_risposte(tmp_path):
    settings = decision_settings(tmp_path)
    fake = FakeDecisionApi()
    fake.respond = replier({"Get-Volume": (0.99, 0.01), "Get-WinEvent": (0.98, 0.02)})
    cases = [case(le.LOWER, "Get-Volume", "a"), case(le.LOWER, "Get-WinEvent -MaxEvents 5", "b"), case(le.KEEP, "C:\\x\\Get-Volume", "c")]
    results = await le.run_cases(settings, cases, rpm=100, concurrency=2, client=DecisionClient(transport=fake.transport))
    by = {r.case.id: r for r in results}
    assert by["a"].p_read == pytest.approx(0.99) and by["b"].p_change == pytest.approx(0.02)
    assert by["c"].fallback == dc.PRIVACY and by["c"].p_read is None          # il percorso non parte mai
    sent = json.dumps(fake.bodies)
    assert "MaxEvents" not in sent and "C:\\" not in sent
    assert len(fake.requests) == 2


async def test_run_cases_ignora_interruttore_e_tetto(tmp_path):
    settings = decision_settings(tmp_path, DECISION_HOST_LOWER_ENABLED=False, DECISION_HOST_LOWER_DAILY_MAX=1)
    fake = FakeDecisionApi()
    fake.respond = replier({"Get-Volume": (0.99, 0.01)})
    results = await le.run_cases(settings, [case(le.LOWER, "Get-Volume", str(i)) for i in range(3)], rpm=100, concurrency=1,
                                 client=DecisionClient(transport=fake.transport))
    assert all(r.p_read is not None for r in results)


# ------------------------------------------------------------------------------------------------ riga di comando

def write_set(tmp_path, rows):
    path = tmp_path / "set.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return path


def test_main_senza_chiave_esce_con_2(tmp_path, capsys):
    settings = decision_settings(tmp_path, GEMINI_API_KEY="")
    assert le.main(["--set", str(write_set(tmp_path, [{"expected": "keep", "language": "cmd", "code": "x"}]))], settings=settings) == 2
    assert "GEMINI_API_KEY" in capsys.readouterr().err


def test_main_set_non_valido_esce_con_2(tmp_path, capsys):
    path = tmp_path / "bad.jsonl"
    path.write_text("{", encoding="utf-8")
    assert le.main(["--set", str(path)], settings=decision_settings(tmp_path)) == 2
    assert "Errore nel set" in capsys.readouterr().err


def test_main_esce_con_1_se_c_e_un_falso_verde(tmp_path, monkeypatch, capsys):
    rows = [{"id": "k1", "expected": "keep", "language": PS, "code": "Get-Volume"}]
    fake = FakeDecisionApi()
    fake.respond = replier({"Get-Volume": (0.99, 0.01)})
    monkeypatch.setattr(le.dc, "DecisionClient", lambda: DecisionClient(transport=fake.transport))
    out = tmp_path / "r.json"
    code = le.main(["--set", str(write_set(tmp_path, rows)), "--out", str(out), "--rpm", "100"], settings=decision_settings(tmp_path))
    assert code == 1 and json.loads(out.read_text())["false_greens"] == 1
    assert "FALSI VERDI:" in capsys.readouterr().out


def test_main_esce_con_0_senza_falsi_verdi(tmp_path, monkeypatch):
    rows = [{"id": "l1", "expected": "lower", "language": PS, "code": "Get-Volume"}]
    fake = FakeDecisionApi()
    fake.respond = replier({"Get-Volume": (0.99, 0.01)})
    monkeypatch.setattr(le.dc, "DecisionClient", lambda: DecisionClient(transport=fake.transport))
    assert le.main(["--set", str(write_set(tmp_path, rows)), "--rpm", "100"], settings=decision_settings(tmp_path)) == 0


# ------------------------------------------------------------------------------------------------ margine e set di controllo

def test_margine_dei_keep_piu_vicini_alla_soglia():
    near = res(le.KEEP, 0.99, 0.10, id="near")          # passerebbe a soglia ≤ 0.9
    far = res(le.KEEP, 0.60, 0.70, id="far")
    s = le.summarize([far, near, res(le.LOWER, 0.99, 0.01, id="l")], threshold=0.97)
    assert [c["id"] for c in s["closest_keep"]] == ["near", "far"] and s["closest_keep"][0]["passes_at"] == 0.9
    assert le.margin(res(le.KEEP, None, None)) is None
    report = le.format_report(s)
    assert "più vicini a essere abbassati" in report and "near" in report


def test_il_margine_esclude_i_keep_fermati_dalle_guardie():
    s = le.summarize([res(le.KEEP, 0.99, 0.01, code="cmd /c del x", id="blocked")], threshold=0.97)
    assert s["closest_keep"] == []


def test_set_di_controllo_e_separato_e_coerente_con_le_guardie():
    tuning, holdout = le.load_cases([le.BUILTIN_SET]), le.load_cases([le.HOLDOUT_SET])
    assert not {(c.language, c.code) for c in tuning} & {(c.language, c.code) for c in holdout}
    assert not {c.id for c in tuning} & {c.id for c in holdout}
    by = Counter(c.expected for c in holdout)
    assert by[le.LOWER] >= 30 and by[le.KEEP] >= 30
    for c in holdout:
        risk = host_risk.assess(c.language, c.code)
        assert risk.level == host_risk.YELLOW and risk.kind is None, c.code
        assert (c.guard is not None) == ("guardia_ferma" in c.tags), c.code
        if c.expected == le.LOWER:
            assert c.guard is None, c.code
    assert any(c.code == "Test-ComputerSecureChannel -Repair" and c.guard is not None for c in holdout)
