"""Client LLM dell'agente verso OmniRoute (Blocco 5.4): una risposta completa, errori con codici stabili."""
import json

import httpx
import pytest

from app.core.config import Settings
from app.services.agent import AgentError, OmniRouteLlm


def make(handler, **overrides):
    settings = Settings(_env_file=None, OMNIROUTE_BASE_URL="http://omni.test/v1", OMNIROUTE_API_KEY="sk-xyz", **overrides)
    return OmniRouteLlm(settings, transport=httpx.MockTransport(handler))


def ok(message, finish="stop"):
    return lambda request: httpx.Response(200, json={"choices": [{"message": message, "finish_reason": finish}]})


async def test_request_shape_and_plain_answer():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "  ciao  "}, "finish_reason": "stop"}]})

    llm = make(handler, CHAT_MAX_TOKENS=777)
    reply = await llm.complete([{"role": "user", "content": "hi"}], "jarvis-worker")
    await llm.aclose()
    (request,) = seen
    payload = json.loads(request.content)
    assert request.url.path == "/v1/chat/completions" and request.headers["authorization"] == "Bearer sk-xyz"
    assert payload == {"model": "jarvis-worker", "messages": [{"role": "user", "content": "hi"}], "stream": False, "max_tokens": 777}
    assert reply.text == "ciao" and reply.reasoning == "" and reply.finish_reason == "stop"


async def test_max_tokens_is_omitted_when_not_configured():
    seen = []
    llm = make(lambda r: (seen.append(json.loads(r.content)), httpx.Response(200, json={"choices": [{"message": {"content": "x"}}]}))[1], CHAT_MAX_TOKENS=0)
    await llm.complete([], "auto")
    assert "max_tokens" not in seen[0]


async def test_reasoning_is_separated_from_the_answer():
    llm = make(ok({"content": "<think>penso</think>Risposta", "reasoning_content": "ragiono. "}))
    reply = await llm.complete([], "auto")
    assert reply.text == "Risposta" and reply.reasoning == "ragiono. penso"


async def test_content_in_parts_format_is_joined():
    llm = make(ok({"content": [{"type": "text", "text": "uno "}, {"type": "text", "text": "due"}, "ignorato"]}))
    assert (await llm.complete([], "auto")).text == "uno due"


async def test_empty_content_gives_an_empty_reply():
    assert (await make(ok({"content": None})).complete([], "auto")).text == ""


@pytest.mark.parametrize("exc,code", [
    (httpx.ConnectError("no"), "omniroute_unreachable"), (httpx.ReadTimeout("lento"), "omniroute_timeout"),
    (httpx.RemoteProtocolError("chiuso"), "omniroute_unreachable"),
])
async def test_network_errors_have_stable_codes(exc, code):
    def boom(request):
        raise exc

    with pytest.raises(AgentError) as info:
        await make(boom).complete([], "auto")
    assert info.value.code == code and "sk-xyz" not in info.value.message


@pytest.mark.parametrize("response", [
    httpx.Response(200, text="non json"), httpx.Response(200, json={"choices": []}), httpx.Response(200, json={"x": 1}),
    httpx.Response(200, json=[1]),
])
async def test_invalid_replies_are_reported(response):
    with pytest.raises(AgentError) as info:
        await make(lambda r: response).complete([], "auto")
    assert info.value.code == "omniroute_invalid_reply"


async def test_http_errors_are_reported_without_leaking_the_body():
    with pytest.raises(AgentError) as info:
        await make(lambda r: httpx.Response(502, text="dettagli interni sk-xyz")).complete([], "auto")
    assert info.value.code == "omniroute_http_error" and "502" in info.value.message and "interni" not in info.value.message
