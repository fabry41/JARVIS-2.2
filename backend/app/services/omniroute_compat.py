"""
Compatibilità con OmniRoute 3.8.5x (analisi d'impatto del changelog).

Regola: OmniRoute è lo Scudo (routing, quota, costi); NON interpreta né riscrive la logica di JARVIS.
Qui vivono solo tre cose, tutte «trasporto»:
  1. `omniroute_headers`: intestazioni che chiedono a OmniRoute di NON toccare il payload (compressione off).
  2. `inband_error`: dopo l'«early keepalive» OmniRoute risponde 200 + text/event-stream anche se poi il
     provider fallisce; l'errore arriva DENTRO lo stream (`data: {"error": {...}}`), non come status HTTP.
  3. `parse_sse_line`: tollera `data:` con o senza spazio e ignora commenti/keepalive (`: ...`).
"""
from __future__ import annotations

import json
from typing import Any

# `x-omniroute-compression: off` è un piano esplicito (vince su qualunque combo/impostazione di compressione).
COMPRESSION_HEADER = "x-omniroute-compression"


def omniroute_headers(api_key: str) -> dict[str, str]:
    headers = {COMPRESSION_HEADER: "off"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def parse_sse_line(line: str) -> str | None:
    """Restituisce il payload di una riga `data:`; None per commenti (`: keepalive`), `event:`, `id:` e righe vuote."""
    line = line.strip()
    if not line.startswith("data:"):
        return None
    return line[5:].lstrip()


def inband_error(chunk: Any) -> tuple[str, str] | None:
    """Se `chunk` è un frame d'errore OmniRoute restituisce (codice, messaggio), altrimenti None.

    Riconosce `{"error": {...}}`, `{"error": "testo"}` e `{"type": "error", ...}`; legge `type/code/error_type`,
    `message` e, se presenti, `status_code` e `retry_after_seconds`."""
    if not isinstance(chunk, dict):
        return None
    err = chunk.get("error")
    if err is None and chunk.get("type") == "error":
        err = chunk
    if err is None:
        return None
    if isinstance(err, str):
        return "upstream_error", err[:300]
    if not isinstance(err, dict):
        return "upstream_error", str(err)[:300]
    code = str(err.get("code") or err.get("error_type") or err.get("type") or chunk.get("error_type") or "upstream_error")
    msg = str(err.get("message") or err.get("detail") or "errore sconosciuto")[:300]
    status = err.get("status_code") or chunk.get("status_code")
    retry = err.get("retry_after_seconds") or chunk.get("retry_after_seconds")
    extra = (f" [HTTP {status}]" if status else "") + (f" (riprova tra {retry}s)" if retry else "")
    return code, msg + extra


def explain_omniroute_error(code: str, message: str) -> str:
    """Messaggio per l'utente: distingue i rifiuti dello Scudo dai guasti del modello."""
    low = f"{code} {message}".lower()
    if "injection" in low:
        return "Lo Scudo di OmniRoute (guardia anti prompt-injection) ha bloccato la richiesta: " + message
    if any(k in low for k in ("quota", "strict", "zero-cost", "zero_cost", "credit", "budget", "402")):
        return "Lo Scudo di OmniRoute ha negato la richiesta per quota/costo: " + message
    if "context_length" in low or "context length" in low:
        return "Contesto troppo lungo per i modelli disponibili: " + message
    if "all_targets" in low or "cooling" in low or "circuit" in low:
        return "Tutti i modelli del combo sono momentaneamente non disponibili: " + message
    return "OmniRoute ha segnalato un errore: " + message
