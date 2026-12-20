"""Blocco 8.4 — il prompt distingue il sandbox Linux dal computer Windows reale, e solo quando serve."""
from app.services.agent import build_agent_instructions

SANDBOX = {"name": "terminal_run", "description": "Esegue script.", "inputSchema": {"type": "object"}}
HOST = {"name": "host_terminal_run", "description": "Esegue sul PC.", "inputSchema": {"type": "object"}}


def test_without_the_host_tool_the_prompt_has_no_host_terminal_instructions():
    text = build_agent_instructions([SANDBOX])
    assert "Non stai operando sul computer dell'utente" in text
    assert "Terminale host" not in text and "Esempio (terminale host" not in text and "DUE terminali" not in text


def test_with_the_host_tool_the_first_rule_no_longer_claims_the_host_is_unreachable():
    text = build_agent_instructions([SANDBOX, HOST])
    assert "Non stai operando sul computer dell'utente" not in text and "da qui non puoi danneggiarlo" not in text
    assert "DUE terminali" in text and "computer Windows REALE" in text
    assert "capacità tecnica di creare, modificare ed eliminare file" in text        # il resto della regola resta


def test_host_only_session_also_drops_the_false_claim():
    text = build_agent_instructions([HOST])
    assert "Non stai operando sul computer dell'utente" not in text and "Terminale host (Windows)" in text


def test_host_rule_states_the_essentials():
    text = build_agent_instructions([SANDBOX, HOST])
    for needle in (
        "sandbox Linux separato", "NON esistono i file", "PowerShell", "CLI puliti", "uno per chiamata",
        "senza concatenazioni", "chiedono l'approvazione", "una conferma ogni volta", ".env", "NON proporre né eseguire giri alternativi",
        "non interattive", "exit_code",
        "ConvertTo-Json", "--json", "TAGLIATO il centro", "SOLO i campi che servono", "conta le righe ricevute", "--format json", "Start-Process", "programmi grafici",
    ):
        assert needle in text, needle


def test_both_examples_and_the_tool_list_are_present_in_order():
    text = build_agent_instructions([SANDBOX, HOST])
    assert "Esempio (terminale):" in text and "Esempio (terminale host Windows):" in text
    assert text.index("Terminale host (Windows)") < text.index("Esempio") < text.index("Strumenti disponibili:")
    assert text.count("Strumenti disponibili:") == 1
    assert "- host_terminal_run:" in text and "- terminal_run:" in text


def test_host_example_alone_keeps_a_single_tool_list_marker():
    text = build_agent_instructions([HOST])
    assert text.count("Strumenti disponibili:") == 1 and "Esempio (terminale host Windows):" in text


def test_without_host_tool_prompt_points_to_kill_switch():
    from app.services.agent import build_agent_instructions
    text = build_agent_instructions([{"name": "terminal_run", "description": "x", "input_schema": {}}])
    assert "Terminale Host" in text and "Kill Switch" in text
