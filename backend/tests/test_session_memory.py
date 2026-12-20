"""Scratchpad di sessione: formato, validazione, caricamento tollerante, rendering per il prompt."""
import json

import pytest
from pydantic import ValidationError

from app.services import session_memory as sm
from app.services.session_memory import SessionMemory, dump_memory, load_memory, render_for_prompt, size_chars

pytestmark = pytest.mark.asyncio


async def test_empty_memory_defaults_and_is_empty():
    m = SessionMemory()
    assert m.is_empty() and dump_memory(m) == json.dumps(
        {"obiettivo": "", "decisioni": [], "vincoli": [], "fatti": [], "da_fare": []}, separators=(",", ":")
    )


async def test_items_are_cleaned_deduplicated_and_empty_ones_dropped():
    m = SessionMemory(decisioni=["  usa   Qdrant ", "", "   ", "usa Qdrant", "porta 8000"], obiettivo="  rag   locale ")
    assert m.decisioni == ["usa Qdrant", "porta 8000"] and m.obiettivo == "rag locale"


@pytest.mark.parametrize(
    "payload",
    [
        {"sconosciuta": ["x"]},                      # sezione inventata
        {"decisioni": ["x" * (sm.MAX_ITEM_CHARS + 1)]},
        {"obiettivo": "x" * (sm.MAX_GOAL_CHARS + 1)},
        {"fatti": [f"voce {i}" for i in range(sm.MAX_ITEMS_PER_SECTION + 1)]},
        {"vincoli": "non una lista"},
        {"da_fare": [1, 2]},
    ],
)
async def test_strict_validation_rejects_bad_payloads(payload):
    with pytest.raises(ValidationError):
        SessionMemory(**payload)


async def test_limits_are_inclusive():
    SessionMemory(decisioni=["x" * sm.MAX_ITEM_CHARS], obiettivo="y" * sm.MAX_GOAL_CHARS,
                  fatti=[f"v{i}" for i in range(sm.MAX_ITEMS_PER_SECTION)])


async def test_roundtrip_and_size():
    m = SessionMemory(obiettivo="Costruire il RAG", decisioni=["fastembed locale"], vincoli=["porta 8000"])
    assert load_memory(dump_memory(m)) == m
    assert size_chars(m) == len(dump_memory(m))


@pytest.mark.parametrize("raw", [None, "", "   ", "{}", "non json", "[1,2]", "null", "42", '"testo"'])
async def test_load_is_tolerant_with_missing_or_broken_blobs(raw):
    assert load_memory(raw).is_empty()


async def test_load_ignores_unknown_sections_and_recovers_valid_ones():
    raw = json.dumps({"decisioni": ["ok"], "vincoli": "rovinata", "inventata": ["x"], "fatti": ["f"]})
    m = load_memory(raw)
    assert m.decisioni == ["ok"] and m.fatti == ["f"] and m.vincoli == []


async def test_render_is_empty_for_empty_memory_and_lists_sections_otherwise():
    assert render_for_prompt(SessionMemory()) == ""
    text = render_for_prompt(SessionMemory(obiettivo="G", decisioni=["d1"], da_fare=["t1", "t2"]))
    assert text.startswith("## Memoria della sessione")
    assert "Obiettivo: G" in text and "Decisioni prese:\n- d1" in text and "Da fare:\n- t1\n- t2" in text
    assert "Vincoli" not in text and "Fatti" not in text      # le sezioni vuote non compaiono
