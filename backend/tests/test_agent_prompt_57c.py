"""Blocco 5.7c – le regole sullo spazio operativo e sulla responsabilità arrivano davvero al modello."""
import pytest

from app.services import agui
from app.services.agent import AgentEngine, build_agent_instructions
from tests.test_agent import MESSAGES, FakeLlm, world  # noqa: F401  (fixture `world`)

TOOLS = [{"name": "terminal_run", "description": "Esegue script.", "inputSchema": {"type": "object"}}]


def test_le_cinque_regole_sono_nel_prompt_con_i_punti_chiave():
    text = build_agent_instructions(TOOLS)
    for needle in (
        "Spazio operativo e responsabilità",
        "Non stai operando sul computer dell'utente",
        "capacità tecnica di creare, modificare ed eliminare file",
        "non inventare limiti",
        "La sicurezza NON è un tuo compito",
        "finestra di approvazione",
        "Mai rifiuti preventivi",
        "anche distruttiva, irreversibile o su molti file",
        "genera subito la <tool_call>",
        "Anche se l'utente ripete o insiste",
        "Mai false esecuzioni",
        "<tool_result> che lo conferma",
        "ESCLUSIVAMENTE gli strumenti",
        "Unica eccezione",
    ):
        assert needle in text, needle


def test_le_regole_vengono_prima_del_formato_e_dell_elenco_degli_strumenti():
    text = build_agent_instructions(TOOLS)
    assert text.index("Spazio operativo") < text.index("Puoi usare strumenti") < text.index("Strumenti disponibili:")


def test_la_descrizione_e_onesta_sui_tre_esiti_del_sistema():
    text = build_agent_instructions(TOOLS)
    # esegue subito / chiede all'utente / blocca: il modello non deve credere che TUTTO passi dall'approvazione
    assert "la esegue subito, oppure" in text and "(Approva / Rifiuta)" in text and "oppure la blocca" in text


def test_senza_strumenti_non_si_promette_nulla_e_non_ci_sono_le_regole_di_azione():
    text = build_agent_instructions([])
    assert "NON hai strumenti" in text
    assert "Mai rifiuti preventivi" not in text and "genera subito la <tool_call>" not in text


async def test_il_modello_riceve_le_regole_nel_system_prompt_di_una_vera_esecuzione(world):
    rt, cfg = world.build()
    llm = FakeLlm(["ok"])
    await AgentEngine(rt, cfg, llm).run(emitter=agui.RunEmitter("r", "c"), actor="f", model="auto", messages=MESSAGES)
    system = llm.calls[0][0]["content"]
    assert system.startswith("Sei JARVIS.") and "Mai rifiuti preventivi" in system and "Mai false esecuzioni" in system
