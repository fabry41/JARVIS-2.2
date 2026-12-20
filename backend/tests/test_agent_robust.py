"""Robustezza dell'agente emersa dal collaudo del Blocco 1: menzione del tag nel discorso e risposta vuota del gateway."""
from __future__ import annotations

import pytest

from app.services.agent import AgentError, FinalAnswer, FormatProblem, ToolRequest, parse_reply
from tests.test_agent import run_agent, world  # noqa: F401


@pytest.mark.parametrize("text", [
    "Non ho emesso alcun blocco `<tool_call>`, quindi non c'è nulla da riscrivere.",
    "Il formato «<tool_call>» serve a chiamare gli strumenti.",
    'Uso il tag "<tool_call>" solo per chiamare strumenti.',
])
def test_mentioning_the_tag_is_a_final_answer(text):
    assert isinstance(parse_reply(text), FinalAnswer)


def test_truncated_call_is_still_a_format_problem():
    assert isinstance(parse_reply('Leggo il file.\n<tool_call>\n{"name": "fs_read", "argum'), FormatProblem)
    assert isinstance(parse_reply("<tool_call>"), FormatProblem)


def test_real_calls_still_parse():
    assert isinstance(parse_reply('<tool_call>{"name":"fs_read","arguments":{}}</tool_call>'), ToolRequest)
    assert isinstance(parse_reply('<tool_call>{"name":"fs_read","arguments":{}}'), ToolRequest)


async def test_empty_gateway_reply_is_retried_once(world):
    err = AgentError("omniroute_inband_error", "OmniRoute ha segnalato un errore: No valid response generated. Try updating messages")
    outcome, em, llm, _ = await run_agent(world, [err, "Ecco la risposta."])
    assert outcome.status == "completed" and outcome.final_text == "Ecco la risposta." and len(llm.calls) == 2


async def test_second_empty_reply_is_reported(world):
    err = AgentError("omniroute_inband_error", "OmniRoute ha segnalato un errore: No valid response generated. Try updating messages")
    outcome, em, llm, _ = await run_agent(world, [err, err])
    assert outcome.status != "completed" and len(llm.calls) == 2


async def test_other_gateway_errors_are_not_retried(world):
    err = AgentError("omniroute_inband_error", "OmniRoute ha segnalato un errore: quota esaurita")
    outcome, em, llm, _ = await run_agent(world, [err, "mai usata"])
    assert outcome.status != "completed" and len(llm.calls) == 1


def test_model_specific_tag_variant_is_a_call():
    req = parse_reply('<dots_function_call> {"name":"knowledge_search","arguments":{"query":"x"}} </tool_call>')
    assert isinstance(req, ToolRequest) and req.name == "knowledge_search"


def test_gate_hides_variant_tag():
    from app.services.streaming import ToolCallGate
    gate = ToolCallGate()
    shown = gate.feed("Cerco. ") + gate.feed('<dots_function_call> {"name":"x"}')
    assert shown == "Cerco. " and gate.blocked


def test_prompt_rule_forbids_giving_up_without_search():
    from app.services.agent import KNOWLEDGE_SEARCH_RULE
    assert "NON dire mai" in KNOWLEDGE_SEARCH_RULE and "fs_*" in KNOWLEDGE_SEARCH_RULE


# ------------------------------------------------------------------------------ ragionamento trapelato (</think> senza apertura)

LEAK = "<tool_call>, in italiano. Non devo menzionare istruzioni private.</think>Ecco la risposta."


def test_leaked_reasoning_before_close_think_is_dropped_and_the_answer_survives():
    parsed = parse_reply(LEAK)
    assert isinstance(parsed, FinalAnswer) and parsed.text == "Ecco la risposta."


def test_leaked_reasoning_before_a_real_tool_call_is_dropped_too():
    call = '<tool_call>{"name": "knowledge_search", "arguments": {"query": "pitagora"}}</tool_call>'
    parsed = parse_reply("Devo cercare <tool_call> nei documenti.</think>" + call)
    assert isinstance(parsed, ToolRequest) and parsed.name == "knowledge_search"


def test_a_complete_think_block_and_an_empty_remainder_are_untouched():
    assert parse_reply("<think>ragiono</think>Risposta.").text == "<think>ragiono</think>Risposta."   # lo separa il flusso, non il parser
    assert isinstance(parse_reply("solo pensiero</think>"), FinalAnswer)        # niente dopo: non si inventa una risposta vuota
