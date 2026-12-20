"""
Protocollo AG-UI di JARVIS (Fase 5, Blocco 5.4): eventi strutturati che l'agente invia al frontend via SSE.

Ogni evento è una riga `data: {json}` + riga vuota, nello stesso stile degli altri eventi della chat
(`{"event": "<tipo>", ...}`). Campi comuni a TUTTI gli eventi:
  event    tipo (vedi sotto)         run_id  identificatore dell'esecuzione        chat_id  chat associata
  seq      numero progressivo (da 1) ts      istante ISO 8601 UTC

Ciclo di vita dell'esecuzione
  run_started          model, tools[] (nome, categoria, mayRequireApproval)
  reasoning            step, content            ragionamento del modello (mai nella risposta)
  thought              step, content            testo scritto dal modello prima di chiamare uno strumento
  message              content                  risposta finale in linguaggio naturale
  run_error            code, message            l'esecuzione si è fermata per un errore
  run_finished         status (completed | max_steps | failed | stopped), steps, tool_calls, duration_ms, reason?
                       reason (solo con status=max_steps): «max_attempts» = tentativi falliti consecutivi esauriti
                       (AGENT_MAX_ATTEMPTS); assente = passi esauriti (AGENT_MAX_STEPS).
  warning              code, message            problema non fatale (es. risposta non salvata)

Streaming (Blocco 5.5b) — eventi PROVVISORI emessi mentre il modello scrive, prima degli eventi canonici:
  reasoning_delta      step, content            frammento di ragionamento
  text_delta           step, content            frammento di testo del turno: sarà la risposta finale (`message`) oppure
                                                il testo prima di uno strumento (`thought`). Mai il blocco <tool_call>.
  text_reset           step                     il testo provvisorio del turno va scartato (risposta malformata, si riprova)
  Gli eventi canonici (`reasoning`, `thought`, `message`) arrivano a fine turno con il contenuto COMPLETO e sostituiscono
  i frammenti: un client che ignora i `*_delta` funziona comunque. I frammenti non sono conservati in `events`.

Piano di lavoro (Fase 6.4) — «Pianifica → Scrivi → Esegui → Valuta → Consegna»:
  plan                 step, revision, steps[{title, status}], reason?
                       il modello ha registrato (revision=1) o rivisto il piano con lo pseudo-strumento `agent_plan`.
                       status di ogni passo: pending | in_progress | done | failed | skipped. Ogni evento contiene il piano
                       COMPLETO: il frontend sostituisce quello precedente. Non è un'azione (niente action_*): non esegue nulla.

Artefatti interattivi (Fase 7.6):
  artifact             action_id, kind ("quiz" | "flashcards"), artifact{...}
                       contenuto da mostrare come scheda interattiva (contratto di study_generate, `version`). Segue
                       action_success dello strumento che l'ha creato; il modello NON riceve il contenuto, solo l'esito.

File e immagini (Fase 9.12):
  file                 action_id, file{id, name, mime, size, kind ("file" | "image"), created, expires}
                       file creato da `file_create` o `image_generate`; si scarica con GET /files/{id}. Segue action_success.

Azioni (uno strumento chiamato dal modello). Stesso action_id per tutti gli eventi della stessa azione:
  action_proposed          action_id, step, tool, category, arguments, may_require_approval
  action_running           action_id                    l'esecuzione è iniziata (può essere in attesa di approvazione)
  human_approval_required  action_id, approval{id, summary, reasons[], details, expires_at, ...}
                           → il frontend mostra Approva/Rifiuta e chiama POST /tools/approvals/{id}
  approval_resolved        action_id, approval{status: approved|rejected|expired|cancelled, ...}
  action_output            action_id, stream("stdout"|"stderr"), content, truncated?
                           output del terminale IN DIRETTA mentre l'azione gira (effimero: non conservato in `events`).
                           Il risultato completo e definitivo resta quello di action_success/action_failed: un client che
                           ignora `action_output` funziona comunque. `truncated`: oltre il tetto non si inviano altri frammenti.
  action_success           action_id, duration_ms, audit_id, result
  action_failed            action_id, code, message, recoverable, duration_ms, audit_id, result?
                           recoverable=true: lo strumento ha girato ma ha fallito (es. exit≠0, timeout):
                           il modello legge stdout/stderr e può correggersi.

Gli eventi di azione sono sempre in ordine: proposed → running → [approval…] → success|failed.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any

RUN_STARTED = "run_started"
REASONING = "reasoning"
THOUGHT = "thought"
MESSAGE = "message"
RUN_ERROR = "run_error"
RUN_FINISHED = "run_finished"
WARNING = "warning"
ACTION_PROPOSED = "action_proposed"
ACTION_RUNNING = "action_running"
HUMAN_APPROVAL_REQUIRED = "human_approval_required"
APPROVAL_RESOLVED = "approval_resolved"
ACTION_SUCCESS = "action_success"
ACTION_FAILED = "action_failed"
TEXT_DELTA = "text_delta"
REASONING_DELTA = "reasoning_delta"
TEXT_RESET = "text_reset"
ACTION_OUTPUT = "action_output"
PLAN = "plan"
ARTIFACT = "artifact"
FILE = "file"

EPHEMERAL_TYPES = frozenset({TEXT_DELTA, REASONING_DELTA, TEXT_RESET, ACTION_OUTPUT})  # solo sullo stream, non in `events`

EVENT_TYPES = frozenset({
    RUN_STARTED, REASONING, THOUGHT, MESSAGE, RUN_ERROR, RUN_FINISHED, WARNING, ACTION_PROPOSED, ACTION_RUNNING,
    HUMAN_APPROVAL_REQUIRED, APPROVAL_RESOLVED, ACTION_SUCCESS, ACTION_FAILED, TEXT_DELTA, REASONING_DELTA, TEXT_RESET,
    ACTION_OUTPUT, PLAN, ARTIFACT, FILE,
})
RUN_STATUSES = frozenset({"completed", "max_steps", "failed", "stopped"})

_CLIP_MARK = "\n[… {n} caratteri omessi …]\n"


def head_tail_clip(text: str, limit: int) -> str:
    """Tiene l'inizio (1/4) e soprattutto la FINE (3/4): in un log gli errori stanno in coda."""
    if limit < 1 or len(text) <= limit:
        return text
    head = limit // 4
    tail = limit - head
    return text[:head] + _CLIP_MARK.format(n=len(text) - limit) + text[len(text) - tail:]


def clip_value(value: Any, limit: int, _depth: int = 0) -> Any:
    """Copia di `value` con ogni stringa ridotta a `limit` caratteri (testa+coda). Profondità e liste limitate."""
    if isinstance(value, str):
        return head_tail_clip(value, limit)
    if _depth >= 6:
        return "[…]"
    if isinstance(value, dict):
        return {str(k)[:100]: clip_value(v, limit, _depth + 1) for k, v in list(value.items())[:60]}
    if isinstance(value, (list, tuple)):
        items = [clip_value(v, limit, _depth + 1) for v in list(value)[:100]]
        if len(value) > 100:
            items.append(f"[… altri {len(value) - 100} elementi …]")
        return items
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return head_tail_clip(str(value), limit)


def encode_sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, separators=(',', ':'))}\n\n"


KEEPALIVE = ": keepalive\n\n"


class RunEmitter:
    """Numera gli eventi di un'esecuzione e li consegna a una coda letta dallo stream SSE."""

    def __init__(self, run_id: str, chat_id: str, queue: "asyncio.Queue[dict[str, Any] | None] | None" = None) -> None:
        self.run_id = run_id
        self.chat_id = chat_id
        self.queue: asyncio.Queue[dict[str, Any] | None] = queue if queue is not None else asyncio.Queue()
        self.events: list[dict[str, Any]] = []
        self._seq = 0
        self.finished = False
        # Più lettori (Blocco 11.2): oltre alla coda storica, ogni client collegato ha una coda propria. Un client che
        # riattacca (iPhone tornato in primo piano) riceve prima gli eventi persistenti che si è perso, poi quelli nuovi.
        self._subscribers: list["asyncio.Queue[dict[str, Any] | None]"] = []
        self.closed = False
        # Ascoltatori sincroni (es. notifiche): chiamati a ogni evento, mai bloccanti; gli errori non fermano l'esecuzione.
        self.listeners: list[Any] = []

    def emit(self, event_type: str, **fields: Any) -> dict[str, Any]:
        if event_type not in EVENT_TYPES:
            raise ValueError(f"Evento AG-UI sconosciuto: {event_type!r}")
        if event_type == RUN_FINISHED:
            if fields.get("status") not in RUN_STATUSES:
                raise ValueError(f"Stato di run_finished non valido: {fields.get('status')!r}")
            if self.finished:
                return {}
            self.finished = True
        self._seq += 1
        event = {
            "event": event_type, "run_id": self.run_id, "chat_id": self.chat_id, "seq": self._seq,
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **fields,
        }
        if event_type not in EPHEMERAL_TYPES:
            self.events.append(event)
        self.queue.put_nowait(event)
        for sub in list(self._subscribers):
            sub.put_nowait(event)
        for listener in list(self.listeners):
            try:
                listener(event)
            except Exception:  # noqa: BLE001 — un ascoltatore difettoso non deve fermare l'agente
                pass
        return event

    def subscribe(self, after_seq: int = 0) -> "asyncio.Queue[dict[str, Any] | None]":
        """Nuovo lettore: riceve gli eventi persistenti con `seq > after_seq` già emessi e poi quelli futuri; `None` = fine.
        Gli eventi effimeri (token, output dal vivo) non si rigiocano."""
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        for event in self.events:
            if event["seq"] > after_seq:
                queue.put_nowait(event)
        if self.closed:
            queue.put_nowait(None)
        else:
            self._subscribers.append(queue)
        return queue

    def unsubscribe(self, queue: "asyncio.Queue[dict[str, Any] | None]") -> None:
        if queue in self._subscribers:
            self._subscribers.remove(queue)

    @property
    def attached(self) -> int:
        """Quanti client stanno guardando questa esecuzione adesso."""
        return len(self._subscribers)

    def close(self) -> None:
        """Segnala la fine del flusso allo stream SSE."""
        self.closed = True
        self.queue.put_nowait(None)
        for sub in list(self._subscribers):
            sub.put_nowait(None)
        self._subscribers.clear()
