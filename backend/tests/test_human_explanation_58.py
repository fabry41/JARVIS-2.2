"""Blocco 5.8 – «Traduttore di sicurezza»: ogni chiamata locale dell'agente porta una spiegazione in italiano semplice."""
import asyncio
import json

import pytest

from app.services import agui
from app.services.agent import (
    AgentEngine, build_agent_instructions, clean_explanation, needs_explanation,
)
from app.services.local_tools import TerminalRunArgs
from tests.test_agent import MESSAGES, FakeLlm, requires_sandbox, wait_pending, world  # noqa: F401  (fixture `world`)

EXPL = "Elenco le cartelle che hai autorizzato."


def raw(name, **arguments):
    return f"<tool_call>{json.dumps({'name': name, 'arguments': arguments})}</tool_call>"


def of(em, kind):
    return [e for e in em.events if e["event"] == kind]


async def run(world, replies, **settings):
    rt, cfg = world.build(**settings)
    llm = FakeLlm(replies)
    em = agui.RunEmitter("r1", "c1")
    outcome = await AgentEngine(rt, cfg, llm).run(emitter=em, actor="f", model="auto", messages=MESSAGES)
    return outcome, em, llm, rt


# --------------------------------------------------------------------------------------------- funzioni
@pytest.mark.parametrize("value,expected", [
    ("  Cancello   i file\ndella cartella Download.  ", "Cancello i file della cartella Download."),
    ("x" * 400, "x" * 299 + "…"),
    ("corto", None), ("   ", None), ("", None), (None, None), (123, None), (["a"], None),
])
def test_clean_explanation(value, expected):
    assert clean_explanation(value) == expected


def test_chi_deve_spiegare():
    assert needs_explanation({"category": "terminal"}) and needs_explanation({"category": "filesystem"})
    assert not needs_explanation({"category": "external"}) and not needs_explanation(None)


def test_schema_mostrato_al_modello_rende_obbligatorio_il_campo_senza_toccare_il_catalogo():
    terminal = {"name": "terminal_run", "category": "terminal", "description": "d", "inputSchema": {
        "type": "object", "required": ["code"], "properties": {"code": {"type": "string"}}}}
    web = {"name": "omniroute_web_search", "category": "external", "description": "d", "inputSchema": {
        "type": "object", "required": ["query"], "properties": {"query": {"type": "string"}}}}
    text = build_agent_instructions([terminal, web])
    lines = {ln.split(":")[0].strip("- "): ln for ln in text.splitlines() if "argomenti (JSON Schema)" in ln or ln.startswith("- ")}
    term_schema = next(ln for ln in text.splitlines() if "argomenti (JSON Schema)" in ln and "human_explanation" in ln)
    assert '"required":["code","human_explanation"]' in term_schema
    web_line = text.splitlines()[[i for i, ln in enumerate(text.splitlines()) if ln.startswith("- omniroute_web_search")][0] + 1]
    assert "human_explanation" not in web_line
    assert terminal["inputSchema"] == {"type": "object", "required": ["code"], "properties": {"code": {"type": "string"}}}
    assert lines  # il prompt elenca entrambi
    assert "human_explanation" in text.split("Strumenti disponibili:")[0] and "NON tecnica" in text


def test_le_chiamate_dirette_via_api_non_sono_obbligate():
    assert TerminalRunArgs(language="bash", code="ls").human_explanation is None


# ------------------------------------------------------------------------------------------- nel ciclo
async def test_senza_spiegazione_l_azione_non_parte_e_il_modello_riceve_la_correzione(world):
    outcome, em, llm, _ = await run(world, [raw("fs_list_roots"), raw("fs_list_roots", human_explanation=EXPL), "Fatto."])
    assert outcome.status == "completed" and outcome.tool_calls == 1  # solo la seconda chiamata è un'azione
    assert len(of(em, "action_proposed")) == 1 and of(em, "action_proposed")[0]["arguments"]["human_explanation"] == EXPL
    feedback = llm.calls[1][-1]["content"]
    assert "Errore di formato" in feedback and "human_explanation" in feedback and "persona non tecnica" in feedback


@pytest.mark.parametrize("bad", ["ok", "   ", "", None, 42])
async def test_spiegazione_troppo_breve_o_non_testo_viene_rifiutata(world, bad):
    outcome, em, _, _ = await run(world, [raw("fs_list_roots", human_explanation=bad), raw("fs_list_roots", human_explanation=EXPL), "ok"])
    assert outcome.tool_calls == 1 and len(of(em, "action_proposed")) == 1


async def test_tre_dimenticanze_di_fila_fermano_l_esecuzione_con_un_errore_chiaro(world):
    outcome, em, _, _ = await run(world, [raw("fs_list_roots")] * 3)
    assert outcome.status == "failed" and outcome.tool_calls == 0
    err = of(em, "run_error")[0]
    assert err["code"] == "invalid_model_output" and "human_explanation" in err["message"]
    assert of(em, "action_proposed") == []


async def test_la_spiegazione_viene_ripulita_e_accorciata_prima_dell_esecuzione(world):
    long = "Leggo il contenuto della cartella.\n\n   " + "molto " * 100
    _, em, _, _ = await run(world, [raw("fs_list_roots", human_explanation=long), "ok"])
    shown = of(em, "action_proposed")[0]["arguments"]["human_explanation"]
    assert "\n" not in shown and "  " not in shown and 200 < len(shown) <= 300 and shown.endswith("…")


async def test_gli_strumenti_esterni_non_richiedono_spiegazione(world):
    outcome, em, _, _ = await run(world, [raw("omniroute_web_search", query="test"), "ok"])
    assert len(of(em, "action_proposed")) == 1 and outcome.status == "completed"
    assert "human_explanation" not in of(em, "action_proposed")[0]["arguments"]


async def test_cambiare_solo_la_spiegazione_non_aggira_il_rilevamento_delle_ripetizioni(world):
    calls = [raw("fs_list_roots", human_explanation=f"Elenco le cartelle, tentativo numero {i}.") for i in range(4)]
    _, em, _, _ = await run(world, [*calls, "Rinuncio."])
    failed = of(em, "action_failed")
    assert [f["code"] for f in failed] == ["repeated_call", "repeated_call"] or any(f["code"] == "repeated_call" for f in failed)
    assert len(of(em, "action_success")) == 2  # AGENT_MAX_REPEATS: le prime due vanno, le altre no


@requires_sandbox
async def test_la_spiegazione_arriva_alla_finestra_di_approvazione(world):
    rt, cfg = world.build()
    em = agui.RunEmitter("r1", "c1")
    code = "curl http://127.0.0.1:9"
    reply = raw("terminal_run", language="bash", code=code, human_explanation="Provo a collegarmi a un indirizzo di rete locale.")
    task = asyncio.create_task(AgentEngine(rt, cfg, FakeLlm([reply, "ok"])).run(emitter=em, actor="f", model="auto", messages=MESSAGES))
    pending = await wait_pending(rt)
    event = of(em, "human_approval_required")[0]
    assert event["approval"]["details"]["human_explanation"] == "Provo a collegarmi a un indirizzo di rete locale."
    assert event["approval"]["details"]["code"] == code  # il codice resta sempre visibile accanto alla spiegazione
    assert event["approval"]["reasons"]  # e i motivi calcolati dal sistema, non dal modello
    rt.approvals.decide(pending["id"], False, "f")  # rifiuto: l'azione non parte
    await asyncio.wait_for(task, timeout=10)
    assert of(em, "action_failed")[0]["code"] == "approval_rejected"
