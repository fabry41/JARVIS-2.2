"""Protocollo AG-UI (Blocco 5.4): numerazione degli eventi, codifica SSE, riduzione dei testi lunghi."""
import json

import pytest

from app.services import agui


def test_events_are_numbered_and_carry_run_and_chat():
    em = agui.RunEmitter("r1", "chat-9")
    first = em.emit(agui.RUN_STARTED, model="auto")
    second = em.emit(agui.ACTION_PROPOSED, action_id="r1-a1", tool="fs_list_roots")
    assert (first["seq"], second["seq"]) == (1, 2)
    assert first["event"] == "run_started" and first["run_id"] == "r1" and first["chat_id"] == "chat-9"
    assert first["ts"].endswith("+00:00") and second["tool"] == "fs_list_roots"
    assert em.events == [first, second] and em.queue.qsize() == 2


def test_unknown_event_types_are_rejected():
    with pytest.raises(ValueError):
        agui.RunEmitter("r", "c").emit("evento_inventato")


def test_run_finished_is_emitted_once_and_validates_status():
    em = agui.RunEmitter("r", "c")
    with pytest.raises(ValueError):
        em.emit(agui.RUN_FINISHED, status="boh")
    assert em.finished is False  # un tentativo non valido non chiude l'esecuzione
    em.emit(agui.RUN_FINISHED, status="completed")
    assert em.emit(agui.RUN_FINISHED, status="stopped") == {}
    assert [e["status"] for e in em.events if e["event"] == "run_finished"] == ["completed"]


def test_close_puts_the_end_marker_after_the_events():
    em = agui.RunEmitter("r", "c")
    em.emit(agui.MESSAGE, content="ciao")
    em.close()
    assert em.queue.get_nowait()["content"] == "ciao" and em.queue.get_nowait() is None


def test_sse_encoding_is_one_json_line_and_keeps_non_ascii():
    line = agui.encode_sse({"event": "message", "content": "perché\nvai"})
    assert line.startswith("data: ") and line.endswith("\n\n") and line.count("\n") == 2  # l'a-capo è escapato
    assert json.loads(line[6:]) == {"event": "message", "content": "perché\nvai"} and "perché" in line


def test_head_tail_clip_keeps_the_end_where_errors_are():
    text = "INIZIO" + "x" * 1000 + "ERRORE-FINALE"
    clipped = agui.head_tail_clip(text, 100)
    assert clipped.startswith("INIZIO") and clipped.endswith("ERRORE-FINALE") and "caratteri omessi" in clipped
    assert len(clipped) < 160 and agui.head_tail_clip("corto", 100) == "corto"


def test_clip_value_limits_strings_lists_and_depth():
    data = {"stdout": "a" * 500, "n": 3, "ok": True, "none": None, "items": list(range(150)), "deep": {"a": {"b": {"c": {"d": {"e": {"f": {"g": 1}}}}}}}}
    out = agui.clip_value(data, 50)
    assert len(out["stdout"]) < 120 and out["n"] == 3 and out["ok"] is True and out["none"] is None
    assert len(out["items"]) == 101 and "altri 50" in out["items"][-1]
    assert "[…]" in json.dumps(out["deep"], ensure_ascii=False)
    assert isinstance(agui.clip_value(object(), 50), str)
    assert data["stdout"] == "a" * 500  # l'originale non cambia
