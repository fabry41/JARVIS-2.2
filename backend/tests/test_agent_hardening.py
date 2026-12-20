"""Blocco 5.5 – parsing tollerante di <tool_call> e compattazione dell'output verso il modello."""
import json

import pytest

from app.services.agent import (
    FinalAnswer, FormatProblem, ToolRequest, compact_traceback, condense_output, condense_result, loads_lenient,
    parse_reply,
)


def _req(text):
    r = parse_reply(text)
    assert isinstance(r, ToolRequest), r
    return r


def test_tag_chiuso_normale():
    r = _req('Controllo.\n<tool_call>{"name":"terminal_run","arguments":{"command":"ls"}}</tool_call>')
    assert (r.name, r.arguments, r.thought) == ("terminal_run", {"command": "ls"}, "Controllo.")


def test_tag_non_chiuso_con_json_completo():
    r = _req('<tool_call>{"name":"terminal_run","arguments":{"command":"ls"}}')
    assert r.arguments == {"command": "ls"}


def test_tag_non_chiuso_con_json_troncato_e_problema():
    r = parse_reply('<tool_call>{"name":"terminal_run","arguments":{"command":"ls')
    assert isinstance(r, FormatProblem) and "non è chiuso" in r.message


def test_graffe_dentro_stringhe_non_rompono_il_bilanciamento():
    r = _req('<tool_call>{"name":"t","arguments":{"command":"echo \\"}\\" {x}"}}')
    assert r.arguments == {"command": 'echo "}" {x}'}


def test_varianti_del_tag_e_spazi():
    for open_, close in [("<tool-call>", "</tool-call>"), ("< tool_call >", "</ tool_call >"),
                         ("<TOOL_CALL>", "</TOOL_CALL>"), ("<function_call>", "</function_call>")]:
        assert _req(f'{open_}{{"name":"a","arguments":{{}}}}{close}').name == "a"


def test_recinto_markdown_dentro_al_tag():
    r = _req('<tool_call>\n```json\n{"name":"a","arguments":{"x":1}}\n```\n</tool_call>')
    assert r.arguments == {"x": 1}


def test_virgola_finale_e_virgolette_tipografiche():
    r = _req('<tool_call>{"name":"a","arguments":{"x":1,},}</tool_call>')
    assert r.arguments == {"x": 1}
    r = _req('<tool_call>{“name”:“a”,“arguments”:{“x”:“y”}}</tool_call>')
    assert r.arguments == {"x": "y"}


def test_a_capo_veri_dentro_le_stringhe():
    raw = '<tool_call>{"name":"terminal_run","arguments":{"command":"python -c \'\nprint(1)\n\'"}}</tool_call>'
    assert "\n" in _req(raw).arguments["command"]


def test_dizionario_python_con_apici_singoli():
    r = _req("<tool_call>{'name': 'a', 'arguments': {'ok': True, 'n': None}}</tool_call>")
    assert r.arguments == {"ok": True, "n": None}


def test_argomenti_come_stringa_json():
    r = _req('<tool_call>{"name":"a","arguments":"{\\"x\\": 2}"}</tool_call>')
    assert r.arguments == {"x": 2}


def test_alias_dei_campi_e_arguments_assenti():
    assert _req('<tool_call>{"tool":"a","args":{"x":1}}</tool_call>').arguments == {"x": 1}
    assert _req('<tool_call>{"name":"a"}</tool_call>').arguments == {}


def test_json_nudo_solo_se_e_tutta_la_risposta():
    assert _req('{"name":"a","arguments":{"x":1}}').name == "a"
    assert _req('```json\n{"name":"a","arguments":{"x":1}}\n```').name == "a"
    # JSON d'esempio dentro una spiegazione NON è una chiamata
    r = parse_reply('Ecco un esempio: {"name":"a","arguments":{}} e basta.')
    assert isinstance(r, FinalAnswer)
    # un JSON qualunque dell'utente non è una chiamata
    assert isinstance(parse_reply('{"nome":"Mario","eta":3}'), FinalAnswer)


def test_piu_blocchi_conta_gli_extra():
    r = _req('<tool_call>{"name":"a","arguments":{}}</tool_call><tool_call>{"name":"b","arguments":{}}</tool_call>')
    assert r.name == "a" and r.extra_calls == 1


@pytest.mark.parametrize("raw", [
    '<tool_call>non è json</tool_call>',
    '<tool_call>[1,2]</tool_call>',
    '<tool_call>{"arguments":{}}</tool_call>',
    '<tool_call>{"name":"","arguments":{}}</tool_call>',
    '<tool_call>{"name":"a","arguments":[1]}</tool_call>',
    '<tool_call>{"name":"a","arguments":"non json"}</tool_call>',
])
def test_casi_irrecuperabili_sono_problemi_di_formato(raw):
    assert isinstance(parse_reply(raw), FormatProblem)


def test_vuoto_e_testo_semplice():
    assert isinstance(parse_reply("  "), FormatProblem)
    assert parse_reply("Ciao") == FinalAnswer("Ciao")


def test_loads_lenient_rifiuta_codice_python():
    with pytest.raises(ValueError):
        loads_lenient("__import__('os').system('id')")


# --------------------------------------------------------------------------------------- compattazione

def _traceback(frames):
    lines = ["Traceback (most recent call last):"]
    for i in range(frames):
        lines += [f'  File "/app/m{i}.py", line {i + 1}, in f{i}', f"    call_{i}()"]
    lines.append("ValueError: boom finale")
    return "\n".join(lines)


def test_traceback_lungo_tiene_ultimi_frame_e_errore():
    out = compact_traceback(_traceback(40))
    assert "ValueError: boom finale" in out and "m39.py" in out and "m38.py" in out and "m37.py" in out
    assert "m36.py" not in out and "m0.py" not in out
    assert "37 frame del traceback omessi" in out
    assert out.startswith("Traceback (most recent call last):")


def test_traceback_corto_resta_uguale():
    tb = _traceback(3)
    assert compact_traceback(tb) == tb


def test_righe_ripetute_e_ansi():
    text = "\x1b[31mrosso\x1b[0m\n" + "ciao\n" * 500 + "fine"
    out = condense_output(text, 4000)
    assert "\x1b" not in out and "rosso" in out and "fine" in out
    assert out.count("ciao") == 1 and "si ripete altre 499 volte" in out


def test_il_limite_e_rispettato_e_la_coda_si_conserva():
    text = "\n".join(f"riga {i}" for i in range(5000)) + "\nERRORE FINALE"
    out = condense_output(text, 600)
    assert len(out) < 900 and "ERRORE FINALE" in out and "riga 0" in out


def test_condense_result_tocca_solo_i_campi_di_output():
    value = {"stdout": "a\n" * 300, "exit_code": 1, "nota": "x" * 5000, "nested": [{"stderr": _traceback(30)}]}
    out = condense_result(value, 800)
    assert out["exit_code"] == 1
    assert "si ripete" in out["stdout"]
    assert len(out["nota"]) < 1200
    assert "frame del traceback omessi" in out["nested"][0]["stderr"]


def test_due_cicli_con_traceback_enorme_restano_piccoli():
    payload = {"stdout": "", "stderr": _traceback(2000) + "\n" + "x" * 50000, "exit_code": 1}
    size = len(json.dumps(condense_result(payload, 3000), ensure_ascii=False))
    assert 2 * size < 8000


def test_il_feedback_al_modello_e_compattato():
    from types import SimpleNamespace

    from app.core.config import Settings
    from app.services.agent import AgentEngine

    settings = Settings(_env_file=None)
    engine = AgentEngine(SimpleNamespace(), settings, None)
    payload = {"data": {"stdout": "", "stderr": _traceback(500) + "\n" + "x" * 30000, "exit_code": 1}}
    _, text = engine._model_feedback("terminal_run", "failed", payload)
    assert "frame del traceback omessi" in text or "caratteri omessi" in text
    assert len(text) < settings.AGENT_RESULT_MAX_CHARS * 4
    ripetuto = {"data": {"stdout": "ciao\n" * 400}}
    _, text = engine._model_feedback("terminal_run", "success", ripetuto)
    assert "si ripete altre 399 volte" in text and text.count("ciao") < 5
