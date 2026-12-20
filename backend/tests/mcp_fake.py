"""Falso server MCP di OmniRoute (ASGI puro) per i test del client e dei tool esterni: nessuna rete reale."""
import json
import uuid
from typing import Any

import httpx

BIG_TEXT = "x" * 50000

DEFAULT_TOOLS: list[dict[str, Any]] = [
    {"name": "omniroute_web_search", "description": "Ricerca web.", "inputSchema": {
        "type": "object", "properties": {
            "query": {"type": "string", "maxLength": 200},
            "maxResults": {"type": "integer", "minimum": 1, "maximum": 10},
        }, "required": ["query"], "additionalProperties": False}},
    {"name": "omniroute_web_fetch", "description": "Recupera una pagina.", "inputSchema": {
        "type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}},
    {"name": "omniroute_cost_report", "description": "Costi.", "inputSchema": {
        "type": "object", "properties": {"period": {"type": "string", "enum": ["day", "week", "month"]}}}},
    {"name": "omniroute_check_quota", "description": "Quota.", "inputSchema": {"type": "object", "properties": {}}},
    # Pericolosi: esistono sul server ma JARVIS non deve mai vederli né chiamarli.
    {"name": "omniroute_memory_clear", "description": "Cancella la memoria.", "inputSchema": {"type": "object"}},
    {"name": "omniroute_switch_combo", "description": "Cambia combo.", "inputSchema": {"type": "object"}},
]


class FakeOmniRoute:
    """Si usa come `httpx.ASGITransport(app=fake)`. Registra ogni richiesta in `requests`."""

    def __init__(self, *, api_key: str = "", sse: bool = False, tools: list[dict[str, Any]] | None = None,
                 page_size: int | None = None) -> None:
        self.api_key = api_key
        self.sse = sse
        self.tools = list(DEFAULT_TOOLS if tools is None else tools)
        self.page_size = page_size
        self.sessions: set[str] = set()
        self.requests: list[dict[str, Any]] = []
        self.deleted: list[str] = []
        self.call_results: dict[str, Any] = {}
        self.forget_sessions_once = False

    # ------------------------------------------------------------------------------------ utilità test

    def methods(self) -> list[str]:
        return [r["method"] for r in self.requests if r["http"] == "POST"]

    def tool_calls(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r.get("method") == "tools/call"]

    # ----------------------------------------------------------------------------------------- ASGI

    async def __call__(self, scope, receive, send):
        assert scope["type"] == "http"
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        body = b""
        while True:
            msg = await receive()
            body += msg.get("body", b"")
            if not msg.get("more_body"):
                break
        record: dict[str, Any] = {"http": scope["method"], "path": scope["path"], "headers": headers}
        self.requests.append(record)

        async def reply(status: int, payload: Any = None, extra: dict[str, str] | None = None, raw: bytes | None = None,
                        ctype: str = "application/json"):
            data = raw if raw is not None else (b"" if payload is None else json.dumps(payload).encode())
            hdrs = [(b"content-type", ctype.encode()), *[(k.encode(), v.encode()) for k, v in (extra or {}).items()]]
            await send({"type": "http.response.start", "status": status, "headers": hdrs})
            await send({"type": "http.response.body", "body": data})

        if scope["path"] != "/api/mcp/stream":
            return await reply(404, {"error": "no"})
        if self.api_key and headers.get("authorization") != f"Bearer {self.api_key}":
            return await reply(403, {"error": {"code": "LOCAL_ONLY", "message": "solo localhost"}})
        if scope["method"] == "DELETE":
            self.deleted.append(headers.get("mcp-session-id", ""))
            self.sessions.discard(headers.get("mcp-session-id", ""))
            return await reply(200, {})
        message = json.loads(body or b"{}")
        record["method"] = message.get("method")
        record["params"] = message.get("params")
        method = message.get("method")
        if method == "initialize":
            sid = uuid.uuid4().hex
            self.sessions.add(sid)
            return await self._rpc_reply(reply, message, {
                "protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"},
            }, {"mcp-session-id": sid})
        sid = headers.get("mcp-session-id")
        if self.forget_sessions_once:
            self.forget_sessions_once = False
            self.sessions.clear()
        if sid not in self.sessions:
            return await reply(404, {"error": "sessione sconosciuta"})
        if method == "notifications/initialized":
            return await reply(202)
        if method == "tools/list":
            cursor = (message.get("params") or {}).get("cursor")
            tools, nxt = self.tools, None
            if self.page_size:
                start = int(cursor or 0)
                tools = self.tools[start:start + self.page_size]
                nxt = str(start + self.page_size) if start + self.page_size < len(self.tools) else None
            result: dict[str, Any] = {"tools": tools}
            if nxt:
                result["nextCursor"] = nxt
            return await self._rpc_reply(reply, message, result)
        if method == "tools/call":
            params = message["params"]
            name = params["name"]
            if name not in {t["name"] for t in self.tools}:
                return await self._rpc_reply(reply, message, error={"code": -32602, "message": f"tool sconosciuto {name}"})
            canned = self.call_results.get(name)
            if canned is None:
                text = f"risultato di {name} per {json.dumps(params.get('arguments'), sort_keys=True)}"
                canned = {"content": [{"type": "text", "text": text}]}
            return await self._rpc_reply(reply, message, canned)
        return await self._rpc_reply(reply, message, error={"code": -32601, "message": "metodo non supportato"})

    async def _rpc_reply(self, reply, message, result=None, extra=None, error=None):
        envelope: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
        if error is not None:
            envelope["error"] = error
        else:
            envelope["result"] = result
        if self.sse:
            ping = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info"}}
            raw = (f"event: message\ndata: {json.dumps(ping)}\n\n"
                   f"event: message\ndata: {json.dumps(envelope)}\n\n").encode()
            return await reply(200, raw=raw, extra=extra, ctype="text/event-stream")
        return await reply(200, envelope, extra)


def transport_for(fake: FakeOmniRoute) -> httpx.ASGITransport:
    return httpx.ASGITransport(app=fake)
