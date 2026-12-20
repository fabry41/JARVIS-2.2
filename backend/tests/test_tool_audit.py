"""tool_audit.log (Blocco 5.1): formato, rotazione, scrittura rigorosa, lettura della coda."""
import json
import logging

import pytest

from app.services.tool_audit import AuditWriteError, ToolAuditor, sanitize_arguments


@pytest.fixture
def auditor(tmp_path):
    a = ToolAuditor(tmp_path / "logs" / "tool_audit.log")
    yield a
    a.close()


def rec(auditor, **kw):
    base = dict(tool="fs_read_file", outcome="ok", actor="admin", origin="api", arguments={"path": "/w/a.txt"})
    base.update(kw)
    return auditor.record(**base)


def lines(auditor):
    return [json.loads(x) for x in auditor.path.read_text(encoding="utf-8").splitlines()]


def test_creates_the_log_directory_and_writes_one_json_line_per_event(auditor):
    rec(auditor)
    rec(auditor, outcome="denied", code="outside_allowlist", message="fuori")
    events = lines(auditor)
    assert len(events) == 2
    assert [e["outcome"] for e in events] == ["ok", "denied"]
    for e in events:
        assert {"id", "ts", "tool", "outcome", "actor", "origin", "args", "code", "message", "duration_ms", "summary"} <= set(e)
    assert events[1]["code"] == "outside_allowlist"
    assert events[0]["id"] != events[1]["id"]
    assert events[0]["ts"].endswith("+00:00")


def test_record_returns_the_written_event(auditor):
    event = rec(auditor, chat_id="c1", duration_ms=7, summary={"bytes": 12})
    assert event == lines(auditor)[0]
    assert event["chat_id"] == "c1" and event["duration_ms"] == 7 and event["summary"] == {"bytes": 12}


def test_unknown_outcome_is_rejected(auditor):
    with pytest.raises(ValueError):
        rec(auditor, outcome="forse")
    assert not auditor.path.read_text(encoding="utf-8")  # nulla è stato scritto


def test_newlines_and_control_characters_cannot_forge_log_lines(auditor):
    rec(auditor, arguments={"path": '/x\n{"outcome":"ok","tool":"finto"}\r\x1b[31m'}, message="a\nb")
    raw = auditor.path.read_text(encoding="utf-8")
    assert raw.count("\n") == 1  # una sola riga, terminata una volta
    assert "\x1b" not in raw and "\r" not in raw
    (event,) = lines(auditor)
    assert event["tool"] == "fs_read_file"  # l'evento finto resta testo dentro un valore
    assert "finto" in event["args"]["path"]


def test_long_values_are_truncated_and_marked(auditor):
    rec(auditor, arguments={"path": "p" * 5000, **{f"k{i}": i for i in range(40)}}, message="m" * 5000)
    (event,) = lines(auditor)
    assert len(event["args"]["path"]) < 600 and "car.]" in event["args"]["path"]
    assert len(event["message"]) < 600
    assert event["args"]["…"].startswith("+")  # argomenti oltre il tetto: omessi ma dichiarati
    assert len(event["args"]) <= 21


def test_sanitize_arguments_handles_non_dict_and_exotic_values():
    assert sanitize_arguments("testo") == "testo"
    assert sanitize_arguments(None) is None
    out = sanitize_arguments({"a": {1, 2}, "b": b"x", "c": True, "d": 1.5})
    assert out["c"] is True and out["d"] == 1.5
    assert isinstance(out["a"], str) and isinstance(out["b"], str)


def test_tail_returns_newest_first_and_respects_limit(auditor):
    for i in range(10):
        rec(auditor, arguments={"n": i})
    tail = auditor.tail(3)
    assert [e["args"]["n"] for e in tail] == [9, 8, 7]
    assert len(auditor.tail(100)) == 10


def test_tail_skips_corrupt_lines_and_handles_missing_file(auditor, tmp_path):
    rec(auditor, arguments={"n": 1})
    with open(auditor.path, "a", encoding="utf-8") as fh:
        fh.write("riga rovinata\n{\"parziale\":\n")
    rec(auditor, arguments={"n": 2})
    assert [e["args"]["n"] for e in auditor.tail(10)] == [2, 1]
    assert ToolAuditor(tmp_path / "altro" / "audit.log").tail(5) == []


def test_tail_reads_only_the_end_of_a_huge_file(auditor, monkeypatch):
    from app.services import tool_audit

    monkeypatch.setattr(tool_audit, "_MAX_TAIL_BYTES", 2000)
    for i in range(200):
        rec(auditor, arguments={"n": i})
    tail = auditor.tail(1000)
    assert 0 < len(tail) < 200  # la coda è limitata dalla finestra
    assert tail[0]["args"]["n"] == 199
    assert all(isinstance(e["args"]["n"], int) for e in tail)  # nessuna riga tagliata a metà è stata accettata


def test_rotation_keeps_backups(tmp_path):
    a = ToolAuditor(tmp_path / "rot" / "audit.log", max_bytes=1500, backups=2)
    try:
        for i in range(40):
            a.record(tool="t", outcome="ok", actor="u", origin="api", arguments={"n": i})
    finally:
        a.close()
    files = sorted(p.name for p in (tmp_path / "rot").iterdir())
    assert "audit.log" in files and "audit.log.1" in files
    assert "audit.log.3" not in files  # rispetta il numero di backup


def test_does_not_leak_into_application_loggers(auditor, caplog):
    with caplog.at_level(logging.DEBUG):
        rec(auditor)
    assert not [r for r in caplog.records if "fs_read_file" in r.getMessage()]


def test_write_failure_is_raised_not_swallowed(auditor, monkeypatch):
    def broken(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(auditor._handler.stream, "write", broken)  # il file è aperto: la scrittura fallisce
    with pytest.raises(AuditWriteError):
        rec(auditor)


def test_log_file_deleted_while_running_is_recreated(auditor):
    rec(auditor, arguments={"n": 1})
    auditor.path.unlink()
    rec(auditor, arguments={"n": 2})
    assert auditor.path.exists()
    assert [e["args"]["n"] for e in lines(auditor)] == [2]  # la riga non è finita in un file invisibile
