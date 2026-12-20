"""Client MCP (Blocco 5.3): handshake, sessioni, SSE/JSON, paginazione, errori e limiti. Server finto in-process."""
import httpx
import pytest

from app.services.mcp_client import McpClient, McpError, _parse_sse
from tests.mcp_fake import BIG_TEXT, FakeOmniRoute, transport_for

URL = "http://omniroute.test/api/mcp/stream"
KEY = "sk-chiave-segretissima"


def client_for(fake, **kw):
    kw.setdefault("timeout_s", 5)
    return McpClient(URL, kw.pop("api_key", fake.api_key), transport=transport_for(fake), **kw)


async def test_handshake_and_session_are_reused():
    fake = FakeOmniRoute(api_key=KEY)
    client = client_for(fake)
    tools = await client.list_tools()
    assert {t["name"] for t in tools} >= {"omniroute_web_search", "omniroute_web_fetch"}
    await client.call_tool("omniroute_check_quota", {})
    assert fake.methods() == ["initialize", "notifications/initialized", "tools/list", "tools/call"]  # un solo handshake
    init = fake.requests[0]
    assert init["params"]["protocolVersion"] == "2025-03-26" and init["params"]["clientInfo"]["name"] == "jarvis"
    assert "mcp-session-id" not in init["headers"]
    session = {r["headers"].get("mcp-session-id") for r in fake.requests[1:]}
    assert len(session) == 1 and None not in session  # stessa sessione dopo l'initialize
    assert all(r["headers"]["authorization"] == f"Bearer {KEY}" for r in fake.requests)
    assert "text/event-stream" in init["headers"]["accept"] and "application/json" in init["headers"]["accept"]
    await client.aclose()


async def test_no_authorization_header_without_key():
    fake = FakeOmniRoute()
    client = client_for(fake, api_key="")
    await client.list_tools()
    assert all("authorization" not in r["headers"] for r in fake.requests)
    await client.aclose()


async def test_event_stream_responses_are_understood():
    fake = FakeOmniRoute(sse=True)  # ogni risposta arriva preceduta da una notifica che va ignorata
    client = client_for(fake)
    result = await client.call_tool("omniroute_web_search", {"query": "ciao"})
    assert result["content"][0]["text"].startswith("risultato di omniroute_web_search")
    await client.aclose()


async def test_tools_list_follows_pagination():
    fake = FakeOmniRoute(page_size=2)
    client = client_for(fake)
    tools = await client.list_tools()
    assert [t["name"] for t in tools] == [t["name"] for t in fake.tools]
    pages = [r for r in fake.requests if r.get("method") == "tools/list"]
    assert len(pages) == 3 and [p["params"].get("cursor") for p in pages] == [None, "2", "4"]
    await client.aclose()


async def test_lost_session_is_reopened_once_transparently():
    fake = FakeOmniRoute()
    client = client_for(fake)
    await client.list_tools()
    fake.forget_sessions_once = True  # il server riavviato non conosce più la sessione (404)
    result = await client.call_tool("omniroute_check_quota", {})
    assert result["content"]
    assert fake.methods().count("initialize") == 2
    await client.aclose()


async def test_session_that_keeps_failing_is_not_retried_forever():
    fake = FakeOmniRoute()
    client = client_for(fake)
    await client.list_tools()
    original = fake.__call__

    async def always_forget(scope, receive, send):
        fake.sessions.clear()
        await original(scope, receive, send)

    fake_transport = httpx.ASGITransport(app=always_forget)
    client._transport = fake_transport
    client._http = None
    with pytest.raises(McpError) as info:
        await client.call_tool("omniroute_check_quota", {})
    assert info.value.code in {"external_session_lost", "external_protocol"}
    assert fake.methods().count("initialize") <= 3  # tentativo + una riapertura, non un ciclo infinito


async def test_auth_failure_explains_the_local_only_rule_without_leaking_the_key():
    fake = FakeOmniRoute(api_key=KEY)
    client = client_for(fake, api_key="chiave-sbagliata-123")
    with pytest.raises(McpError) as info:
        await client.list_tools()
    assert info.value.code == "external_auth"
    assert "403" in info.value.message and "mcp:connect" in info.value.message
    assert "chiave-sbagliata-123" not in info.value.message and KEY not in info.value.message
    assert not client.has_session


async def test_jsonrpc_errors_become_mcp_errors():
    fake = FakeOmniRoute()
    client = client_for(fake)
    with pytest.raises(McpError) as info:
        await client.call_tool("omniroute_inesistente", {})
    assert info.value.code == "external_rpc_error" and "tool sconosciuto" in info.value.message
    await client.aclose()


async def test_response_size_is_capped():
    fake = FakeOmniRoute()
    fake.call_results["omniroute_web_fetch"] = {"content": [{"type": "text", "text": BIG_TEXT}]}
    client = client_for(fake, max_response_bytes=10_000)
    with pytest.raises(McpError) as info:
        await client.call_tool("omniroute_web_fetch", {"url": "https://example.com"})
    assert info.value.code == "external_response_too_large"
    await client.aclose()


@pytest.mark.parametrize("exc,code", [
    (httpx.ConnectError("rifiutata"), "external_unreachable"),
    (httpx.ReadTimeout("lento"), "external_timeout"),
    (httpx.RemoteProtocolError("chiuso"), "external_unreachable"),
])
async def test_network_failures_have_stable_codes(exc, code):
    def boom(request):
        raise exc

    client = McpClient(URL, KEY, transport=httpx.MockTransport(boom), timeout_s=2)
    with pytest.raises(McpError) as info:
        await client.list_tools()
    assert info.value.code == code and KEY not in info.value.message


@pytest.mark.parametrize("status,code", [
    (400, "external_protocol"), (429, "external_rate_limited"), (500, "external_http_error"), (302, "external_http_error"),
])
async def test_http_statuses_are_mapped_and_redirects_are_not_followed(status, code):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(status, headers={"location": "http://evil.test/"}, text="no")

    client = McpClient(URL, KEY, transport=httpx.MockTransport(handler), timeout_s=2)
    with pytest.raises(McpError) as info:
        await client.list_tools()
    assert info.value.code == code
    assert seen == [URL]  # nessuna richiesta verso l'host del redirect (la chiave non lo raggiunge)


async def test_a_slow_drip_response_hits_the_overall_deadline():
    import asyncio
    import time

    class Drip(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(100):
                await asyncio.sleep(0.2)
                yield b" "

    client = McpClient(URL, "", transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Drip())), timeout_s=1)
    started = time.monotonic()
    with pytest.raises(McpError) as info:
        await client.list_tools()
    assert info.value.code == "external_timeout" and time.monotonic() - started < 3  # un byte ogni tanto non aggira il limite


async def test_garbage_replies_are_protocol_errors_not_crashes():
    client = McpClient(URL, "", transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>no</html>")), timeout_s=2)
    with pytest.raises(McpError) as info:
        await client.list_tools()
    assert info.value.code == "external_protocol"


async def test_close_ends_the_server_session():
    fake = FakeOmniRoute()
    client = client_for(fake)
    await client.list_tools()
    session = fake.requests[1]["headers"]["mcp-session-id"]
    await client.aclose()
    assert fake.deleted == [session] and fake.sessions == set()
    await client.aclose()  # idempotente


@pytest.mark.parametrize("url", ["", "ftp://x/y", "omniroute.test/api", "http://"])
def test_invalid_urls_are_refused(url):
    with pytest.raises(McpError) as info:
        McpClient(url)
    assert info.value.code == "external_not_configured"


def test_sse_parser_handles_multiline_data_comments_and_garbage():
    body = ": ping\n\nevent: message\ndata: {\"a\":\ndata: 1}\n\ndata: non-json\n\ndata:{\"b\":2}\n"
    assert _parse_sse(body) == [{"a": 1}, {"b": 2}]
