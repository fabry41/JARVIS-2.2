"""
Client MCP minimale (JSON-RPC 2.0 su HTTP «streamable») per il server MCP nativo di OmniRoute (Fase 5, Blocco 5.3).

Niente SDK ufficiale: richiederebbe versioni di pydantic/starlette diverse da quelle fissate nel progetto.
Copre solo ciò che serve: `initialize` + `notifications/initialized`, `tools/list` (con paginazione), `tools/call`
e chiusura della sessione (`DELETE`). Le risposte possono arrivare come JSON semplice o come `text/event-stream`.

Scelte di sicurezza:
- nessun redirect seguito (l'header Authorization non deve mai finire su un altro host);
- dimensione massima della risposta (letta a blocchi, interrotta al superamento);
- la chiave API non compare mai in errori o log;
- ogni errore diventa `McpError(code, message)` con codice stabile e messaggio leggibile in italiano.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.core.logging_config import get_logger

logger = get_logger("mcp_client")

PROTOCOL_VERSION = "2025-03-26"
_MAX_PAGES = 10
_SESSION_HEADER = "mcp-session-id"


class McpError(Exception):
    """Errore del client MCP. `code` è stabile (usato anche nell'audit), `message` è per l'utente."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _parse_sse(body: str) -> list[Any]:
    """Estrae i messaggi JSON da un flusso `text/event-stream` (un evento = righe `data:` fino a riga vuota)."""
    messages: list[Any] = []
    data_lines: list[str] = []

    def flush() -> None:
        if data_lines:
            payload = "\n".join(data_lines)
            data_lines.clear()
            try:
                messages.append(json.loads(payload))
            except ValueError:
                pass  # evento non JSON (es. commento/ping): ignorato

    for raw in body.splitlines():
        line = raw.rstrip("\r")
        if line == "":
            flush()
        elif line.startswith("data:"):
            data_lines.append(line[5:].removeprefix(" "))
    flush()
    return messages


class McpClient:
    def __init__(
        self,
        url: str,
        api_key: str = "",
        *,
        timeout_s: float = 30.0,
        max_response_bytes: int = 2 * 1024 * 1024,
        transport: httpx.AsyncBaseTransport | None = None,
        client_name: str = "jarvis",
        client_version: str = "2.2",
    ) -> None:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise McpError("external_not_configured", "URL del server MCP non valido (serve http:// o https://).")
        self._url = url
        self._api_key = api_key
        self._timeout = timeout_s
        self._max_bytes = max_response_bytes
        self._transport = transport
        self._client_info = {"name": client_name, "version": client_version}
        self._http: httpx.AsyncClient | None = None
        self._session_id: str | None = None
        self._next_id = 0
        self._lock = asyncio.Lock()  # serializza initialize/riapertura sessione

    @property
    def url(self) -> str:
        return self._url

    @property
    def has_session(self) -> bool:
        return self._session_id is not None

    # ------------------------------------------------------------------------------------------ HTTP

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                transport=self._transport,
                timeout=httpx.Timeout(self._timeout, connect=min(10.0, self._timeout)),
                follow_redirects=False,
            )
        return self._http

    def _headers(self, with_session: bool) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        if with_session and self._session_id:
            headers[_SESSION_HEADER] = self._session_id
        return headers

    async def _post(self, message: dict[str, Any], *, with_session: bool = True) -> tuple[httpx.Response, bytes]:
        """POST con lettura a blocchi e tetto di dimensione. Traduce gli errori di rete in McpError."""
        try:
            # Scadenza TOTALE della richiesta: i timeout di httpx valgono per singola operazione e un server che
            # manda un byte ogni tanto li aggira.
            async with asyncio.timeout(self._timeout), self._client().stream(
                "POST", self._url, content=json.dumps(message), headers=self._headers(with_session)
            ) as resp:
                chunks: list[bytes] = []
                size = 0
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > self._max_bytes:
                        raise McpError(
                            "external_response_too_large",
                            f"La risposta del server MCP supera il limite di {self._max_bytes // 1024} KiB.",
                        )
                    chunks.append(chunk)
                return resp, b"".join(chunks)
        except McpError:
            raise
        except TimeoutError as exc:
            raise McpError("external_timeout", f"Il server MCP non ha risposto entro {int(self._timeout)} secondi.") from exc
        except httpx.TimeoutException as exc:
            raise McpError("external_timeout", f"Il server MCP non ha risposto entro {int(self._timeout)} secondi.") from exc
        except httpx.ConnectError as exc:
            raise McpError(
                "external_unreachable", "Server MCP di OmniRoute non raggiungibile (controlla OMNIROUTE_BASE_URL e che sia acceso)."
            ) from exc
        except httpx.HTTPError as exc:
            raise McpError("external_unreachable", f"Errore di rete verso il server MCP ({type(exc).__name__}).") from exc

    @staticmethod
    def _raise_for_status(resp: httpx.Response, body: bytes) -> None:
        status = resp.status_code
        if status < 300:
            return  # (i redirect non vengono seguiti: un 3xx è un errore)
        snippet = body[:300].decode("utf-8", errors="replace")
        if status in (401, 403):
            hint = ""
            if "LOCAL_ONLY" in snippet:
                hint = (
                    " OmniRoute accetta /api/mcp solo da localhost: da Docker serve una chiave con scope «manage» "
                    "o «mcp:connect» in OMNIROUTE_API_KEY."
                )
            raise McpError("external_auth", f"Il server MCP ha rifiutato l'accesso (HTTP {status}).{hint}")
        if status == 404:
            raise McpError("external_session_lost", "Sessione MCP non trovata (HTTP 404).")
        if status == 400:
            raise McpError(
                "external_protocol",
                "Il server MCP ha rifiutato la richiesta (HTTP 400): verifica che in OmniRoute MCP sia attivo "
                "(mcpEnabled) e che il trasporto sia «streamable-http».",
            )
        if status == 429:
            raise McpError("external_rate_limited", "Il server MCP chiede di rallentare (HTTP 429).")
        raise McpError("external_http_error", f"Il server MCP ha risposto con un errore (HTTP {status}).")

    @staticmethod
    def _extract_reply(resp: httpx.Response, body: bytes, request_id: int) -> dict[str, Any]:
        ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
        text = body.decode("utf-8", errors="replace")
        try:
            if ctype == "text/event-stream":
                candidates = _parse_sse(text)
            else:
                parsed = json.loads(text)
                candidates = parsed if isinstance(parsed, list) else [parsed]
        except ValueError as exc:
            raise McpError("external_protocol", "Risposta del server MCP non valida (JSON non leggibile).") from exc
        for msg in candidates:
            if isinstance(msg, dict) and msg.get("id") == request_id and ("result" in msg or "error" in msg):
                return msg
        raise McpError("external_protocol", "Il server MCP non ha restituito la risposta attesa.")

    # ---------------------------------------------------------------------------------------- sessione

    async def _initialize(self) -> None:
        self._session_id = None
        self._next_id += 1
        request_id = self._next_id
        resp, body = await self._post(
            {
                "jsonrpc": "2.0", "id": request_id, "method": "initialize",
                "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": self._client_info},
            },
            with_session=False,
        )
        self._raise_for_status(resp, body)
        reply = self._extract_reply(resp, body, request_id)
        if "error" in reply:
            raise McpError("external_protocol", f"Inizializzazione MCP rifiutata: {self._error_text(reply['error'])}")
        session = resp.headers.get(_SESSION_HEADER)
        self._session_id = session or None
        # Notifica «initialized»: nessuna risposta attesa (202). Un errore qui non è fatale per server tolleranti.
        try:
            note, note_body = await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
            if note.status_code in (401, 403):
                self._raise_for_status(note, note_body)
        except McpError as exc:
            if exc.code in {"external_auth", "external_unreachable", "external_timeout"}:
                raise

    @staticmethod
    def _error_text(error: Any) -> str:
        if isinstance(error, dict):
            return str(error.get("message") or error.get("code") or "errore sconosciuto")[:300]
        return str(error)[:300]

    async def _ensure_session(self) -> None:
        async with self._lock:
            if self._session_id is None:
                await self._initialize()

    async def _rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        """Richiesta JSON-RPC con una sola riapertura automatica se la sessione è scaduta."""
        for attempt in (1, 2):
            await self._ensure_session()
            self._next_id += 1
            request_id = self._next_id
            message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
            if params is not None:
                message["params"] = params
            resp, body = await self._post(message)
            try:
                self._raise_for_status(resp, body)
            except McpError as exc:
                if exc.code == "external_session_lost" and attempt == 1:
                    async with self._lock:
                        self._session_id = None
                    continue
                raise
            reply = self._extract_reply(resp, body, request_id)
            if "error" in reply:
                err = reply["error"]
                code = err.get("code") if isinstance(err, dict) else None
                if code in (-32001, -32600) and attempt == 1 and "session" in self._error_text(err).lower():
                    async with self._lock:
                        self._session_id = None
                    continue
                raise McpError("external_rpc_error", f"Il server MCP ha risposto con un errore: {self._error_text(err)}")
            return reply.get("result")
        raise McpError("external_session_lost", "Sessione MCP non recuperabile.")  # pragma: no cover

    # ------------------------------------------------------------------------------------------ API

    async def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(_MAX_PAGES):
            result = await self._rpc("tools/list", {"cursor": cursor} if cursor else {})
            if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
                raise McpError("external_protocol", "Risposta tools/list non valida.")
            tools.extend(t for t in result["tools"] if isinstance(t, dict) and isinstance(t.get("name"), str))
            cursor = result.get("nextCursor")
            if not cursor:
                return tools
        logger.warning("tools/list: troppe pagine, elenco troncato a %d tool", len(tools))
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await self._rpc("tools/call", {"name": name, "arguments": arguments})
        if not isinstance(result, dict):
            raise McpError("external_protocol", "Risposta tools/call non valida.")
        return result

    async def aclose(self) -> None:
        """Chiude la sessione sul server (best effort) e la connessione HTTP."""
        http, session = self._http, self._session_id
        self._http, self._session_id = None, None
        if http is None:
            return
        try:
            if session:
                try:
                    await http.delete(self._url, headers={**self._headers(False), _SESSION_HEADER: session}, timeout=3.0)
                except httpx.HTTPError:
                    pass
        finally:
            await http.aclose()
