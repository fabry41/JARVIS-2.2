"""Blocco 5.7b – il modello mescola ragionamento e chiamata: il parser deve estrarre comunque la chiamata."""
import json

import pytest

from app.services import agui
from app.services.agent import (
    AgentEngine, AgentError, FinalAnswer, FormatProblem, LlmReply, ToolRequest, build_agent_instructions,
    loads_lenient, native_calls_text, parse_reply,
)
from tests.test_agent import MESSAGES, FakeLlm, world  # noqa: F401  (fixture `world`)


def _req(text):
    r = parse_reply(text)
    assert isinstance(r, ToolRequest), r
    return r


# ----------------------------------------------------------------------- ragionamento prima della chiamata
def test_titolo_di_ragionamento_prima_del_tag_diventa_thought():
    r = _req('**Planning safe deletion command**\n\nCancello i file.\n<tool_call>{"name":"terminal_run","arguments":{"language":"bash","code":"rm -f a.txt"}}</tool_call>')
    assert r.name == "terminal_run" and r.arguments["code"] == "rm -f a.txt"
    assert r.thought == "**Planning safe deletion command**\n\nCancello i file."


def test_chiamata_in_recinto_json_senza_tag_dopo_il_ragionamento():
    r = _req('**Identifying missing await keyword**\n\n```json\n{"name":"terminal_run","arguments":{"language":"python","code":"print(1)"}}\n```')
    assert r.arguments == {"language": "python", "code": "print(1)"}
    assert r.thought == "**Identifying missing await keyword**"


def test_chiamata_nuda_in_coda_dopo_un_testo():
    r = _req('Procedo.\n{"name":"fs_list_roots","arguments":{}}')
    assert (r.name, r.thought) == ("fs_list_roots", "Procedo.")


def test_ordine_invertito_delle_chiavi():
    assert _req('{"arguments":{"x":1},"name":"fs_read_file"}').arguments == {"x": 1}


def test_tag_con_attributi_e_chiusura_al_plurale():
    r = _req('<tool_call name="x">{"name":"a","arguments":{"k":"v"}}</tool_calls>')
    assert (r.name, r.arguments) == ("a", {"k": "v"})
    assert _req('<tool_calls>{"name":"a","arguments":{}}</tool_calls>').name == "a"


# ----------------------------------------------------------------------------- JSON con apici non escapati
def test_apici_doppi_non_escapati_nel_codice_python():
    raw = '{"name":"terminal_run","arguments":{"language":"python","code":"print("ciao")\\nx = {"a": 1}\\nprint(x["a"])"}}'
    r = _req(f"<tool_call>{raw}</tool_call>")
    assert r.arguments["code"] == 'print("ciao")\nx = {"a": 1}\nprint(x["a"])'
    assert r.arguments["language"] == "python"


def test_apici_non_escapati_con_altri_argomenti_dopo():
    raw = '{"name":"terminal_run","arguments":{"code":"echo "ok" && ls","language":"bash","timeout_s":30}}'
    r = _req(f"<tool_call>{raw}</tool_call>")
    assert r.arguments == {"code": 'echo "ok" && ls', "language": "bash", "timeout_s": 30}


def test_dizionario_python_dentro_il_codice_non_chiude_la_stringa_prima_del_tempo():
    raw = '{"name":"terminal_run","arguments":{"language":"python","code":"d = {"k": "v"}\\nprint(d)\\nprint("fine")"}}'
    r = _req(f"<tool_call>{raw}</tool_call>")
    assert r.arguments["code"] == 'd = {"k": "v"}\nprint(d)\nprint("fine")'


def test_il_json_valido_non_passa_dal_ripiego():
    assert loads_lenient('{"a": "x\\"y"}') == {"a": 'x"y'}  # escape corretto: stesso risultato di json.loads


def test_ripiego_valori_non_stringa():
    r = _req('<tool_call>{"name":"a","arguments":{"code":"print("x")","flag":true,"n":-2.5,"v":null,"l":[1,2]}}</tool_call>')
    assert r.arguments == {"code": 'print("x")', "flag": True, "n": -2.5, "v": None, "l": [1, 2]}


def test_json_irrecuperabile_resta_un_errore_di_formato_con_il_formato_corretto():
    p = parse_reply("<tool_call>{non è json}</tool_call>")
    assert isinstance(p, FormatProblem) and "Formato esatto" in p.message


# ------------------------------------------------------------------------------------- falsi positivi
@pytest.mark.parametrize("text", [
    'Ecco un esempio: {"name": "Mario", "eta": 3}',
    'La struttura è {"name": "x", "arguments": 1} come vedi, e poi altro testo.',
    "Nessuna chiamata qui.",
    '{"name": "Mario"}',
])
def test_testo_normale_o_json_non_chiamata_resta_risposta_finale(text):
    p = parse_reply(text)
    assert isinstance(p, FinalAnswer) and p.text == text


def test_risposta_vuota_ricorda_il_formato():
    p = parse_reply("   ")
    assert isinstance(p, FormatProblem) and "Formato esatto" in p.message


def test_il_prompt_impone_la_sintassi_e_mostra_un_esempio_del_terminale():
    text = build_agent_instructions([{"name": "terminal_run", "description": "d", "inputSchema": {}}])
    assert "INIZIA con <tool_call>" in text and "NIENTE dopo </tool_call>" in text and "apici singoli" in text
    assert '"name": "terminal_run", "arguments": {"language": "python"' in text
    assert "Esempio (terminale)" in build_agent_instructions([{"name": "terminal_run", "description": "d", "inputSchema": {}}])
    assert "Esempio (terminale)" not in build_agent_instructions([{"name": "fs_read_file", "description": "d", "inputSchema": {}}])


# ------------------------------------------------------------------------------------ chiamate native
def test_chiamate_native_riscritte_nel_protocollo():
    text = native_calls_text([("terminal_run", '{"language":"bash","code":"ls"}'), ("", "x"), ("fs_list_roots", "")])
    assert _req(text).arguments == {"language": "bash", "code": "ls"}
    assert text.count("<tool_call>") == 2


def test_argomenti_nativi_illeggibili_diventano_errore_di_formato():
    assert isinstance(parse_reply(native_calls_text([("terminal_run", "{rotto")])), FormatProblem)


# ------------------------------------------------------------------------------------------ nel ciclo
def call(name, **a):
    if name.startswith(("terminal_", "fs_")):
        a.setdefault("human_explanation", "Esegue l'operazione di prova.")
    return f"<tool_call>{json.dumps({'name': name, 'arguments': a})}</tool_call>"


async def _run(world, replies):
    rt, cfg = world.build()
    llm = FakeLlm(replies)
    em = agui.RunEmitter("r1", "c1")
    try:
        outcome = await AgentEngine(rt, cfg, llm).run(emitter=em, actor="f", model="auto", messages=MESSAGES)
    except Exception:  # pragma: no cover
        raise
    return outcome, em, llm


async def test_ciclo_ragionamento_misto_e_chiamata_in_recinto_viene_eseguita(world):
    reply = '**Planning**\n\n```json\n{"name":"fs_list_roots","arguments":{"human_explanation":"Elenco le cartelle autorizzate."}}\n```'
    outcome, em, _ = await _run(world, [reply, "Fatto."])
    assert outcome.status == "completed" and outcome.tool_calls == 1
    kinds = [e["event"] for e in em.events]
    assert kinds == ["run_started", "thought", "action_proposed", "action_running", "action_success", "message", "run_finished"]
    assert [e for e in em.events if e["event"] == "thought"][0]["content"] == "**Planning**"


async def test_risposta_vuota_con_la_chiamata_nel_ragionamento_si_usa_quella(world):
    outcome, em, _ = await _run(world, [LlmReply(text="", reasoning="Devo elencare.\n" + call("fs_list_roots")), "Fatto."])
    assert outcome.tool_calls == 1 and outcome.status == "completed"


async def test_risposta_vuota_senza_chiamata_nel_ragionamento_non_diventa_una_risposta(world):
    reply = LlmReply(text="", reasoning="Penso soltanto, senza chiamare nulla.")
    outcome, em, llm = await _run(world, [reply, "Ok, ecco la risposta."])
    assert outcome.tool_calls == 0 and outcome.final_text == "Ok, ecco la risposta."
    assert "Errore di formato" in llm.calls[1][-1]["content"] and "Formato esatto" in llm.calls[1][-1]["content"]


async def test_invalid_model_output_mostra_l_ultima_risposta_ricevuta(world):
    bad = "<tool_call>{non json</tool_call>"
    rt, cfg = world.build()
    em = agui.RunEmitter("r1", "c1")
    await AgentEngine(rt, cfg, FakeLlm([bad, bad, bad, bad])).run(emitter=em, actor="f", model="auto", messages=MESSAGES)
    err = [e for e in em.events if e["event"] == "run_error"][0]
    assert err["code"] == "invalid_model_output"
    assert "Ultima risposta ricevuta: «<tool_call>{non json</tool_call>»" in err["message"]
    assert "Formato esatto" not in err["message"]


async def test_risposta_davvero_vuota_viene_ripetuta_in_silenzio(world, monkeypatch):
    async def _no_sleep(_): return None
    monkeypatch.setattr("app.services.agent.asyncio.sleep", _no_sleep)
    outcome, em, llm = await _run(world, ["", "  ", "Ecco la risposta."])
    assert outcome.status == "completed" and outcome.final_text == "Ecco la risposta."
    # nessun messaggio di errore di formato aggiunto alla conversazione
    assert all("Errore di formato" not in m["content"] for m in llm.calls[-1])
    assert outcome.steps == 1


async def test_risposte_vuote_oltre_il_limite_danno_ancora_errore(world, monkeypatch):
    async def _no_sleep(_): return None
    monkeypatch.setattr("app.services.agent.asyncio.sleep", _no_sleep)
    rt, cfg = world.build()
    em = agui.RunEmitter("r1", "c1")
    await AgentEngine(rt, cfg, FakeLlm([""] * 12)).run(emitter=em, actor="f", model="auto", messages=MESSAGES)
    err = [e for e in em.events if e["event"] == "run_error"][0]
    assert err["code"] == "invalid_model_output"


PROMISE = "Perfetto: procedo con l'audit in sola lettura. Prima registro il piano di lavoro."


def test_rileva_la_promessa_senza_chiamata():
    from app.services.agent import looks_like_unfulfilled_promise as f
    assert f(PROMISE) and f("Ora controllo i file di configurazione.")
    assert not f("Il servizio funziona: la porta 20128 risponde e la versione è 3.8.55.")
    assert not f("Vuoi che proceda con l'audit?")
    assert not f("")
    assert not f("Procedo. " + "x" * 600)


async def test_promessa_senza_chiamata_viene_sollecitata_e_poi_si_agisce(world):
    outcome, em, llm = await _run(world, [PROMISE, call("fs_list_roots"), "Fatto: ecco le cartelle."])
    assert outcome.tool_calls == 1 and outcome.final_text == "Fatto: ecco le cartelle."
    assert "non hai scritto la chiamata" in llm.calls[1][-1]["content"]


async def test_promessa_ripetuta_oltre_il_limite_diventa_risposta(world):
    outcome, em, llm = await _run(world, [PROMISE, PROMISE, PROMISE])
    assert outcome.status == "completed" and outcome.final_text == PROMISE and outcome.tool_calls == 0



async def test_solo_ragionamento_per_piu_volte_viene_corretto_con_richiamo_piu_netto_e_poi_funziona(world):
    r = LlmReply(text="", reasoning="Devo usare host_terminal_run...")
    outcome, em, llm = await _run(world, [r, r, r, "Ecco fatto."])             # 3 volte di fila: prima il limite era 2 e finiva in errore
    assert outcome.status == "completed" and outcome.final_text == "Ecco fatto."
    assert "solo ragionamento" not in llm.calls[1][-1]["content"]              # al primo errore basta il formato
    assert "solo ragionamento" in llm.calls[2][-1]["content"]                  # dal secondo il richiamo è netto


async def test_solo_ragionamento_senza_fine_alla_fine_da_errore(world):
    r = LlmReply(text="", reasoning="Penso e basta.")
    rt, cfg = world.build()
    em = agui.RunEmitter("r1", "c1")
    await AgentEngine(rt, cfg, FakeLlm([r] * 12)).run(emitter=em, actor="f", model="auto", messages=MESSAGES)
    assert [e for e in em.events if e["event"] == "run_error"][0]["code"] == "invalid_model_output"


class _ModelSpy(FakeLlm):
    def __init__(self, replies):
        super().__init__(replies)
        self.models: list[str] = []

    async def complete(self, messages, model):
        self.models.append(model)
        return await super().complete(messages, model)


async def test_modello_di_riserva_dopo_due_risposte_con_solo_ragionamento(world):
    rt, cfg = world.build()
    cfg.AGENT_RETRY_MODEL = "combo-riserva"
    r = LlmReply(text="", reasoning="Devo usare host_terminal_run...")
    llm = _ModelSpy([r, r, "Ecco fatto."])
    em = agui.RunEmitter("r1", "c1")
    outcome = await AgentEngine(rt, cfg, llm).run(emitter=em, actor="f", model="auto", messages=MESSAGES)
    assert outcome.final_text == "Ecco fatto." and llm.models == ["auto", "auto", "combo-riserva"]


async def test_senza_modello_di_riserva_si_resta_sul_modello_scelto(world):
    r = LlmReply(text="", reasoning="Penso.")
    rt, cfg = world.build()
    llm = _ModelSpy([r, r, "Ok."])
    em = agui.RunEmitter("r1", "c1")
    await AgentEngine(rt, cfg, llm).run(emitter=em, actor="f", model="auto", messages=MESSAGES)
    assert set(llm.models) == {"auto"}


# ------------------------------------------------------------------ formato di chiamata adattivo (tag -> recinto)
async def test_solo_ragionamento_passa_al_formato_recinto_e_la_chiamata_in_recinto_viene_eseguita(world):
    from app.services.agent import AgentEngine
    AgentEngine._fence_models.discard("auto")
    fence = '```json\n{"name":"fs_list_roots","arguments":{"human_explanation":"Elenco le cartelle."}}\n```'
    outcome, em, llm = await _run(world, [LlmReply(text="", reasoning="Penso."), fence, "Fatto."])
    assert outcome.tool_calls == 1 and outcome.status == "completed"
    first_sys, second_sys = llm.calls[0][0]["content"], llm.calls[1][0]["content"]
    assert "<tool_call>" in first_sys and "<tool_call>" not in second_sys and "```json" in second_sys
    assert "auto" in AgentEngine._fence_models
    AgentEngine._fence_models.discard("auto")


async def test_formato_tag_fisso_non_cambia(world):
    from app.services.agent import AgentEngine
    AgentEngine._fence_models.discard("auto")
    rt, cfg = world.build()
    cfg.AGENT_CALL_FORMAT = "tag"
    llm = FakeLlm([LlmReply(text="", reasoning="Penso."), "Ok."])
    await AgentEngine(rt, cfg, llm).run(emitter=agui.RunEmitter("r1", "c1"), actor="f", model="auto", messages=MESSAGES)
    assert all("<tool_call>" in c[0]["content"] for c in llm.calls) and not AgentEngine._fence_models


async def test_run_successiva_parte_gia_in_recinto(world):
    from app.services.agent import AgentEngine
    AgentEngine._fence_models.add("auto")
    try:
        _, _, llm = await _run(world, ["Ciao."])
        assert "<tool_call>" not in llm.calls[0][0]["content"]
    finally:
        AgentEngine._fence_models.discard("auto")
