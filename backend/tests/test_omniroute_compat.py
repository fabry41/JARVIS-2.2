from app.services.omniroute_compat import (
    COMPRESSION_HEADER, explain_omniroute_error, inband_error, omniroute_headers, parse_sse_line,
)


def test_headers_force_compression_off_and_bearer():
    h = omniroute_headers("sk-x")
    assert h[COMPRESSION_HEADER] == "off" and h["Authorization"] == "Bearer sk-x"
    assert "Authorization" not in omniroute_headers("")


def test_parse_sse_line_variants():
    assert parse_sse_line('data: {"a":1}') == '{"a":1}'
    assert parse_sse_line('data:{"a":1}') == '{"a":1}'
    assert parse_sse_line(": keepalive") is None
    assert parse_sse_line("event: error") is None
    assert parse_sse_line("") is None


def test_inband_error_shapes():
    assert inband_error({"choices": [{"delta": {"content": "x"}}]}) is None
    assert inband_error({"choices": [], "usage": {"total_tokens": 3}}) is None
    code, msg = inband_error({"error": {"message": "quota finita", "type": "quota_exhausted", "status_code": 429, "retry_after_seconds": 30}})
    assert code == "quota_exhausted" and "quota finita" in msg and "429" in msg and "30s" in msg
    assert inband_error({"error": "boom"}) == ("upstream_error", "boom")
    assert inband_error({"type": "error", "message": "m", "code": "c"}) == ("c", "m")


def test_explain():
    assert "anti prompt-injection" in explain_omniroute_error("prompt_injection_blocked", "x")
    assert "quota/costo" in explain_omniroute_error("quota_exhausted", "x")
    assert "non disponibili" in explain_omniroute_error("all_targets_cooling_down", "x")
