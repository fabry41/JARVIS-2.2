"""Separazione ragionamento/risposta dei modelli reasoning: unit test del separatore e dei chunk SSE."""
import json

import pytest

from app.services.reasoning import ReasoningSplitter, reasoning_from_delta, strip_reasoning, transform_chunk


def run(chunks):
    """Passa i chunk al separatore e restituisce (ragionamento, risposta) complessivi."""
    sp = ReasoningSplitter()
    reasoning, answer = [], []
    for c in chunks:
        r, a = sp.feed(c)
        reasoning.append(r)
        answer.append(a)
    r, a = sp.flush()
    reasoning.append(r)
    answer.append(a)
    return "".join(reasoning), "".join(answer)


def test_plain_answer_passes_through_unchanged():
    assert run(["Ciao ", "mondo"]) == ("", "Ciao mondo")


def test_think_block_in_a_single_chunk():
    assert run(["<think>penso io</think>Ecco la risposta"]) == ("penso io", "Ecco la risposta")


@pytest.mark.parametrize("tag", ["think", "thinking", "reasoning", "thought", "THINK", "Think"])
def test_all_supported_tags_any_case(tag):
    assert run([f"<{tag}>x</{tag}>ok"]) == ("x", "ok")


def test_tags_split_in_every_possible_way():
    text = "<think>Okay, vediamo</think>\n\nRisposta **finale**"
    for size in range(1, len(text) + 1):
        pieces = [text[i:i + size] for i in range(0, len(text), size)]
        reasoning, answer = run(pieces)
        assert reasoning == "Okay, vediamo", f"size={size}"
        assert answer == "Risposta **finale**", f"size={size}"


def test_leading_whitespace_before_the_tag_and_after_it_is_dropped():
    assert run(["\n  <think>a</think>\n\nb"]) == ("a", "b")


def test_unclosed_think_counts_as_reasoning_and_leaves_no_answer():
    assert run(["<think>sto ancora pensando"]) == ("sto ancora pensando", "")


def test_consecutive_blocks_at_the_start_are_all_reasoning():
    assert run(["<think>uno</think><think>due</think>B"]) == ("unodue", "B")


def test_a_tag_after_the_answer_has_started_is_plain_text():
    assert run(["<think>uno</think>A<think>due</think>B"]) == ("uno", "A<think>due</think>B")


def test_text_that_only_looks_like_a_tag_is_not_swallowed():
    assert run(["<b>grassetto</b> e <thin"]) == ("", "<b>grassetto</b> e <thin")
    assert run(["<thi"]) == ("", "<thi")                         # trattenuto, poi rilasciato dal flush


def test_answer_may_mention_think_tag_later_without_being_cut():
    assert run(["Usa il tag <think> per i pensieri"]) == ("", "Usa il tag <think> per i pensieri")


def test_close_tag_split_across_chunks_is_not_leaked_into_reasoning():
    reasoning, answer = run(["<think>abc</th", "ink>fine"])
    assert (reasoning, answer) == ("abc", "fine")


def test_strip_reasoning_on_saved_history():
    assert strip_reasoning("<think>pensiero</think>\n\nRisposta") == "Risposta"
    assert strip_reasoning("Nessun pensiero") == "Nessun pensiero"
    assert strip_reasoning("") == ""
    # solo pensiero (troncato): meglio il testo originale che un messaggio vuoto
    assert strip_reasoning("<think>solo pensiero") == "<think>solo pensiero"


# ---------------------------------------------------------------------------
# Chunk SSE
# ---------------------------------------------------------------------------
def chunk(**delta):
    return {"id": "x", "choices": [{"index": 0, "delta": delta}]}


def test_reasoning_from_delta_reads_both_field_names():
    assert reasoning_from_delta({"reasoning_content": "a"}) == "a"
    assert reasoning_from_delta({"reasoning": "b"}) == "b"
    assert reasoning_from_delta({"reasoning_content": "", "reasoning": "c"}) == "c"
    assert reasoning_from_delta({"content": "x"}) == ""


def test_normal_chunk_is_forwarded_untouched():
    sp = ReasoningSplitter()
    c = chunk(content="Ciao")
    forward, answer, reasoning = transform_chunk(c, sp)
    assert forward is c and answer == "Ciao" and reasoning == ""


def test_reasoning_content_only_chunk_is_dropped_and_reported():
    sp = ReasoningSplitter()
    forward, answer, reasoning = transform_chunk(chunk(reasoning_content="Okay, penso", content=""), sp)
    assert forward is None and answer == "" and reasoning == "Okay, penso"


def test_chunk_with_both_fields_keeps_only_the_answer():
    sp = ReasoningSplitter()
    forward, answer, reasoning = transform_chunk(chunk(reasoning_content="r", content="risposta"), sp)
    assert answer == "risposta" and reasoning == "r"
    assert forward["choices"][0]["delta"] == {"content": "risposta"}


def test_think_tags_inside_content_are_rewritten():
    sp = ReasoningSplitter()
    f1, a1, r1 = transform_chunk(chunk(content="<think>pen"), sp)
    f2, a2, r2 = transform_chunk(chunk(content="so</think>Ciao"), sp)
    assert (f1, a1, r1) == (None, "", "pen")
    assert a2 == "Ciao" and r2 == "so" and f2["choices"][0]["delta"]["content"] == "Ciao"


def test_finish_reason_chunk_is_always_forwarded():
    sp = ReasoningSplitter()
    c = {"choices": [{"index": 0, "delta": {"reasoning_content": "x"}, "finish_reason": "length"}]}
    forward, answer, reasoning = transform_chunk(c, sp)
    assert forward is not None and forward["choices"][0]["finish_reason"] == "length"
    assert "reasoning_content" not in forward["choices"][0]["delta"] and reasoning == "x"


def test_chunks_without_choices_or_delta_pass_through():
    sp = ReasoningSplitter()
    usage = {"usage": {"total_tokens": 3}, "choices": []}
    assert transform_chunk(usage, sp) == (usage, "", "")
    odd = {"choices": [{"message": {"content": "x"}}]}
    assert transform_chunk(odd, sp) == (odd, "", "")


def test_forwarded_chunks_are_json_serialisable():
    sp = ReasoningSplitter()
    forward, _, _ = transform_chunk(chunk(role="assistant", reasoning_content="r"), sp)
    assert json.loads(json.dumps(forward))["choices"][0]["delta"] == {"role": "assistant"}
