"""Sonda di Decision 1: stampa i formati grezzi e non rivela mai la chiave."""
import httpx

from app.tools import decision_probe as dp
from tests.decision_support import decision_settings

KEY = "AIza-test-key-0123456789abcdef"


async def test_la_sonda_fa_quattro_richieste_e_non_stampa_la_chiave(tmp_path, capsys):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        body = json.loads(request.content)
        seen.append((request.headers["x-goog-api-key"], body["model"], list(body["questions"])))
        if request.headers["x-goog-api-key"] != KEY:
            return httpx.Response(401, json={"error": {"code": 401, "message": f"bad key {KEY}"}})
        if body["model"] != "gemini-decision-1":
            return httpx.Response(404, json={"error": {"code": "not_found", "message": "Requested model not found"}})
        return httpx.Response(200, json={"answers": {}})

    code = await dp.probe(decision_settings(tmp_path), transport=httpx.MockTransport(handler))
    out = capsys.readouterr().out
    assert code == 0 and len(seen) == 4
    assert seen[1][2] == ["qualita"] and seen[2][0] == "chiave-non-valida-prova" and seen[3][1] == "gemini-decision-inesistente"
    assert KEY not in out and "HTTP 401" in out and "HTTP 404" in out and "HTTP 200" in out


async def test_senza_chiave_non_chiama_nulla(tmp_path, capsys):
    code = await dp.probe(decision_settings(tmp_path, GEMINI_API_KEY=""), transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(AssertionError("non doveva chiamare"))))
    assert code == 2 and "GEMINI_API_KEY assente" in capsys.readouterr().out
