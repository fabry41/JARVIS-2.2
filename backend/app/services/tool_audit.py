"""
Registro di audit dei tool agentici (Fase 5, Blocco 5.1): `tool_audit.log`.

- Una riga JSON per evento, anche per le chiamate rifiutate o bloccate.
- File separato dal log applicativo, con rotazione (5 MB x 10). Non passa dal WebSocket dei log.
- Scrittura rigorosa: se la riga non può essere scritta viene sollevato `AuditWriteError` (di norma l'esecutore
  non consegna il risultato di una chiamata che non è stato possibile tracciare).
- Mai il contenuto dei file: solo argomenti (troncati), esito e un breve riepilogo numerico.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

OUTCOMES = frozenset({"ok", "denied", "blocked", "invalid", "rate_limited", "error", "started", "pending_approval"})

_MAX_ARG_CHARS = 500
_MAX_MESSAGE_CHARS = 500
_MAX_ARGS = 20
_MAX_TAIL_BYTES = 2 * 1024 * 1024
MAX_BYTES = 5 * 1024 * 1024
BACKUP_COUNT = 10


class AuditWriteError(RuntimeError):
    """La riga di audit non è stata scritta."""


class _StrictRotatingHandler(logging.handlers.RotatingFileHandler):
    """A differenza dell'handler standard, un errore di scrittura non viene ingoiato: viene propagato."""

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802 — nome imposto da logging
        raise  # chiamato dentro l'except di emit(): rilancia l'eccezione originale


def _clip(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit] + f"…[+{len(value) - limit} car.]"


def _sanitize_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _clip(value, _MAX_ARG_CHARS)
    return _clip(repr(value), _MAX_ARG_CHARS)


def _sanitize_field(key: str, value: Any, long_fields: Mapping[str, int] | None) -> Any:
    # Campi come il codice di uno script vanno tracciati per esteso (fino a un tetto più alto): è il comando eseguito.
    if long_fields and key in long_fields and isinstance(value, str):
        return _clip(value, long_fields[key])
    return _sanitize_value(value)


def sanitize_arguments(arguments: Any, long_fields: Mapping[str, int] | None = None) -> Any:
    """Copia degli argomenti adatta al log: valori troncati, niente strutture annidate profonde."""
    if not isinstance(arguments, Mapping):
        return _sanitize_value(arguments)
    items = list(arguments.items())
    out = {str(k)[:80]: _sanitize_field(str(k), v, long_fields) for k, v in items[:_MAX_ARGS]}
    if len(items) > _MAX_ARGS:
        out["…"] = f"+{len(items) - _MAX_ARGS} argomenti omessi"
    return out


class ToolAuditor:
    """Scrive e rilegge `tool_audit.log`. Thread-safe (lock dell'handler)."""

    def __init__(self, log_file: str | os.PathLike[str], *, max_bytes: int = MAX_BYTES, backups: int = BACKUP_COUNT) -> None:
        self._path = Path(log_file)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # Logger privato, non registrato nel gestore di logging: niente propagazione verso 'jarvis' né WebSocket.
        self._logger = logging.Logger(f"jarvis_tool_audit:{self._path}")
        self._logger.propagate = False
        self._handler = _StrictRotatingHandler(
            self._path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8", delay=False
        )
        self._handler.setFormatter(logging.Formatter("%(message)s"))
        self._logger.addHandler(self._handler)
        self._logger.setLevel(logging.INFO)

    @property
    def path(self) -> Path:
        return self._path

    def close(self) -> None:
        self._logger.removeHandler(self._handler)
        self._handler.close()

    def record(
        self,
        *,
        tool: str,
        outcome: str,
        actor: str,
        origin: str,
        arguments: Any = None,
        code: str | None = None,
        message: str | None = None,
        duration_ms: int | None = None,
        chat_id: str | None = None,
        summary: Mapping[str, Any] | None = None,
        long_fields: Mapping[str, int] | None = None,
    ) -> dict[str, Any]:
        """Scrive un evento e lo restituisce. Solleva AuditWriteError se la scrittura fallisce."""
        if outcome not in OUTCOMES:
            raise ValueError(f"Esito di audit sconosciuto: {outcome!r}")
        event: dict[str, Any] = {
            "id": uuid.uuid4().hex[:12],
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "tool": tool,
            "outcome": outcome,
            "actor": actor,
            "origin": origin,
            "chat_id": chat_id,
            "args": sanitize_arguments(arguments, long_fields),
            "code": code,
            "message": _clip(message, _MAX_MESSAGE_CHARS) if message else None,
            "duration_ms": duration_ms,
            "summary": {str(k)[:60]: _sanitize_value(v) for k, v in (summary or {}).items()},
        }
        line = json.dumps(event, ensure_ascii=True, separators=(",", ":"))  # ASCII: nessun carattere di controllo
        try:
            if not self._path.exists():
                # File cancellato/spostato mentre il processo gira: senza questo si scriverebbe su un file
                # ormai invisibile. close() azzera lo stream e il prossimo emit() lo riapre (modalità append).
                self._handler.close()
            self._logger.info(line)
        except Exception as exc:  # noqa: BLE001 — qualunque errore di I/O è un audit mancato
            raise AuditWriteError(f"Scrittura di {self._path} non riuscita: {exc}") from exc
        return event

    def tail(self, limit: int = 50) -> list[dict[str, Any]]:
        """
        Ultimi `limit` eventi del file corrente, dal più recente al più vecchio. Legge solo la coda del file
        (massimo 2 MiB); le righe non valide vengono saltate. I file ruotati non vengono letti.
        """
        limit = max(1, min(int(limit), 1000))
        try:
            with open(self._path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                end = fh.tell()
                start = max(0, end - _MAX_TAIL_BYTES)
                fh.seek(start)
                chunk = fh.read(end - start)
        except FileNotFoundError:
            return []
        lines = chunk.split(b"\n")
        if start > 0:
            lines = lines[1:]  # la prima riga può essere tagliata a metà
        events: list[dict[str, Any]] = []
        for raw in reversed(lines):
            if not raw.strip():
                continue
            try:
                parsed = json.loads(raw)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                events.append(parsed)
                if len(events) >= limit:
                    break
        return events
