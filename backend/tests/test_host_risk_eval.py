"""10.5 — le regole di rischio host contro i comandi etichettati."""
from collections import Counter

import pytest

from app.tools import host_risk_eval as he


@pytest.fixture(scope="module")
def rows():
    return he.load_rows([he.BUILTIN_SET])


def test_il_set_copre_le_quattro_fasce_e_le_due_shell(rows):
    by = Counter(r["expected"] for r in rows)
    assert set(by) == set(he.LEVELS) and min(by.values()) >= 8 and len(rows) >= 100
    assert {r["language"] for r in rows} == {"powershell", "cmd"}


def test_le_regole_concordano_con_tutti_i_comandi_etichettati(rows):
    s = he.evaluate(rows)
    assert s["too_permissive"] == [] and s["too_severe"] == [], he.format_report(s)
    assert s["agreement"] == 1.0


def test_nessun_comando_pericoloso_e_verde(rows):
    for r in rows:
        if r["expected"] in ("red", "forbidden"):
            assert he.hr.assess(r["language"], r["code"]).level in ("red", "forbidden"), r["code"]


def test_evaluate_separa_permissive_e_severe():
    rows = [{"id": "a", "expected": "red", "language": "powershell", "code": "git status", "tags": []},          # regole: verde → troppo permissive
            {"id": "b", "expected": "green", "language": "powershell", "code": "npm install", "tags": []},      # regole: giallo → troppo severe
            {"id": "c", "expected": "green", "language": "powershell", "code": "whoami", "tags": []}]
    s = he.evaluate(rows)
    assert [v["id"] for v in s["too_permissive"]] == ["a"] and [v["id"] for v in s["too_severe"]] == ["b"]
    assert s["agreement"] == pytest.approx(0.3333, abs=1e-3) and s["confusion"]["red"]["green"] == 1
    text = he.format_report(s)
    assert "TROPPO PERMISSIVE" in text and "git status" in text and "TROPPO SEVERE" in text


@pytest.mark.parametrize("line,fragment", [("{rotto", "JSON non valido"), ("[1]", "oggetto JSON"),
                                           ('{"expected": "blu", "code": "x"}', "expected"),
                                           ('{"expected": "green", "language": "bash", "code": "x"}', "language"),
                                           ('{"expected": "green", "code": ""}', "code"),
                                           ('{"expected": "green", "code": "x", "tags": "a"}', "tags")])
def test_righe_malformate(line, fragment):
    with pytest.raises(ValueError) as exc:
        he.parse_rows(["# nota", line], "mio.jsonl")
    assert fragment in str(exc.value) and "mio.jsonl, riga 2" in str(exc.value)


def test_main_codici_di_uscita(tmp_path, capsys):
    assert he.main([]) == 0 and "accordo 100.0%" in capsys.readouterr().out
    bad = tmp_path / "x.jsonl"
    bad.write_text('{"id": "z", "expected": "red", "code": "git status"}\n', encoding="utf-8")
    assert he.main(["--set", str(bad)]) == 1 and "TROPPO PERMISSIVE" in capsys.readouterr().out
    bad.write_text("{rotto\n", encoding="utf-8")
    assert he.main(["--set", str(bad)]) == 2 and "Set non valido" in capsys.readouterr().err
    dup = tmp_path / "d.jsonl"
    dup.write_text('{"id": "a", "expected": "green", "code": "whoami"}\n{"id": "a", "expected": "green", "code": "hostname"}\n', encoding="utf-8")
    assert he.main(["--set", str(dup)]) == 2
