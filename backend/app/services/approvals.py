"""
Broker delle approvazioni umane (Fase 5, Blocco 5.2).

Un'operazione che esce dal perimetro sicuro (vedi `terminal_risk`) NON parte finché l'utente non la approva:
l'esecutore crea una richiesta, resta in attesa e prosegue solo con un'approvazione esplicita.
Nessuna risposta entro il timeout = negata (fail-closed).

Il broker è in memoria (un solo processo, un solo utente): se il backend si riavvia, le richieste in attesa
decadono e le operazioni non partono. L'approvazione è legata alla richiesta esatta (stesso testo, stessa
esecuzione): non esiste un «approva tutto».

Il Blocco 5.4 collegherà `subscribe()` allo stream SSE (evento `human_approval_required`).
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.core.logging_config import get_logger

logger = get_logger("approvals")

PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
EXPIRED = "expired"
CANCELLED = "cancelled"

_HISTORY_SIZE = 100


class ApprovalError(Exception):
    """Errore nella gestione di una richiesta. `code` è stabile; `message` è per l'utente."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


@dataclass
class ApprovalRequest:
    id: str
    tool: str
    summary: str
    reasons: list[dict[str, str]]
    details: dict[str, Any]
    actor: str
    chat_id: str | None
    created_ts: float
    expires_ts: float
    status: str = PENDING
    decided_by: str | None = None
    decided_ts: float | None = None
    note: str | None = None
    scope: str = "once"            # "once" | "chat": ampiezza dell'approvazione (Blocco 8.3, solo se la richiesta la offre)
    _future: "asyncio.Future[bool] | None" = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tool": self.tool,
            "summary": self.summary,
            "reasons": self.reasons,
            "details": self.details,
            "actor": self.actor,
            "chat_id": self.chat_id,
            "status": self.status,
            "created_at": _iso(self.created_ts),
            "expires_at": _iso(self.expires_ts),
            "decided_by": self.decided_by,
            "decided_at": _iso(self.decided_ts) if self.decided_ts else None,
            "note": self.note,
            "scope": self.scope,
        }


@dataclass(frozen=True)
class ApprovalDecision:
    approval_id: str
    approved: bool
    status: str  # approved | rejected | expired | cancelled
    decided_by: str | None
    scope: str = "once"


class ApprovalBroker:
    def __init__(
        self,
        *,
        timeout_s: float,
        max_pending: int = 10,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._timeout_s = timeout_s
        self._max_pending = max_pending
        self._clock = clock
        self._pending: dict[str, ApprovalRequest] = {}
        self._history: deque[ApprovalRequest] = deque(maxlen=_HISTORY_SIZE)
        self._subscribers: list[Callable[[dict[str, Any]], None]] = []
        # Blocco 11.2: se `away_probe(chat_id)` dice che nessun client sta guardando la chat (iPhone in background) l'attesa
        # si allunga fino a `away_timeout_s` (poi: negata). Senza sonda (o con utente presente) vale il tempo normale.
        self.away_probe: Callable[[str | None], bool] | None = None
        self.away_timeout_s: float = 0.0
        self.poll_s: float = 2.0   # ogni quanto si ricontrolla se l'utente è via o tornato

    # ---------------------------------------------------------------------------------------- eventi

    def subscribe(self, callback: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """Registra un ascoltatore di eventi (`human_approval_required`, `approval_resolved`). Restituisce l'annullamento."""
        self._subscribers.append(callback)

        def unsubscribe() -> None:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

        return unsubscribe

    def _emit(self, event_type: str, request: ApprovalRequest) -> None:
        event = {"type": event_type, "approval": request.to_dict()}
        for callback in list(self._subscribers):
            try:
                callback(event)
            except Exception:  # noqa: BLE001 — un ascoltatore difettoso non deve bloccare l'approvazione
                logger.exception("Ascoltatore delle approvazioni in errore")

    # ------------------------------------------------------------------------------------- richieste

    def _finish(self, request: ApprovalRequest, status: str, decided_by: str | None, note: str | None = None) -> None:
        request.status = status
        request.decided_by = decided_by
        request.decided_ts = self._clock()
        request.note = note
        self._pending.pop(request.id, None)
        self._history.append(request)
        self._emit("approval_resolved", request)

    async def request(
        self,
        *,
        tool: str,
        summary: str,
        reasons: list[dict[str, str]],
        details: dict[str, Any],
        actor: str,
        chat_id: str | None = None,
        on_created: Callable[[ApprovalRequest], None] | None = None,
    ) -> ApprovalDecision:
        """
        Crea una richiesta e attende la decisione umana. Restituisce sempre una decisione (mai eccezioni per
        rifiuto o scadenza); solleva ApprovalError solo se ci sono troppe richieste in attesa.
        """
        if len(self._pending) >= self._max_pending:
            raise ApprovalError(
                "too_many_pending",
                f"Ci sono già {self._max_pending} richieste in attesa di approvazione: risolvile prima.",
            )
        now = self._clock()
        loop = asyncio.get_running_loop()
        req = ApprovalRequest(
            id=uuid.uuid4().hex[:16],
            tool=tool,
            summary=summary,
            reasons=reasons,
            details=details,
            actor=actor,
            chat_id=chat_id,
            created_ts=now,
            expires_ts=now + self._timeout_s,
            _future=loop.create_future(),
        )
        self._pending[req.id] = req
        logger.warning("Approvazione richiesta (%s) per %s: %s", req.id, tool, summary)
        if on_created is not None:
            try:
                on_created(req)
            except BaseException:
                self._finish(req, CANCELLED, None, "Richiesta non registrata (errore interno).")
                raise
        self._emit("human_approval_required", req)
        try:
            approved = await self._wait(req, loop)
        except asyncio.TimeoutError:
            if req.status == PENDING:
                self._finish(req, EXPIRED, None, "Nessuna risposta entro il tempo massimo.")
                return ApprovalDecision(req.id, False, EXPIRED, None)
            # La decisione è arrivata nell'istante della scadenza: vale quella dell'utente.
            return ApprovalDecision(req.id, req.status == APPROVED, req.status, req.decided_by, req.scope)
        except asyncio.CancelledError:
            if req.status == PENDING:
                self._finish(req, CANCELLED, None, "Operazione annullata mentre attendeva l'approvazione.")
            raise
        return ApprovalDecision(req.id, approved, req.status, req.decided_by, req.scope)

    def _is_away(self, chat_id: str | None) -> bool:
        if self.away_probe is None or self.away_timeout_s <= self._timeout_s:
            return False
        try:
            return bool(self.away_probe(chat_id))
        except Exception:  # noqa: BLE001 — una sonda difettosa vale «presente»: tempo normale, mai più lungo
            return False

    async def _wait(self, req: ApprovalRequest, loop: asyncio.AbstractEventLoop) -> bool:
        """Attende la decisione; solleva TimeoutError a scadenza. La scadenza si ricalcola ogni pochi secondi:
        - utente via (nessun client collegato): si arriva fino a `away_timeout_s` dalla richiesta;
        - utente che torna dopo essere stato via: ha almeno il tempo normale da quando è tornato (altrimenti la richiesta
          scadrebbe un attimo prima che possa toccare [Approva]);
        - utente sempre presente: il tempo normale, come prima."""
        started = loop.time()
        deadline = started + self._timeout_s
        was_away = False
        while True:
            away = self._is_away(req.chat_id)
            if away:
                deadline = max(deadline, started + self.away_timeout_s)
            elif was_away:
                deadline = max(deadline, loop.time() + self._timeout_s)
            was_away = away
            req.expires_ts = req.created_ts + (deadline - started)
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise asyncio.TimeoutError
            try:
                return await asyncio.wait_for(asyncio.shield(req._future), timeout=min(remaining, self.poll_s))
            except asyncio.TimeoutError:
                if req._future.done():
                    return req._future.result()
                continue

    def decide(
        self, approval_id: str, approved: bool, actor: str, note: str | None = None, scope: str = "once"
    ) -> ApprovalRequest:
        """
        Registra la decisione dell'utente. Solleva ApprovalError se la richiesta non esiste o non è più in attesa.
        `scope="chat"` («approva questo tipo di comando per tutta la chat») è valido solo per una richiesta che lo
        offre (`details["remember_kind"]`) e solo se si approva: altrimenti `invalid_scope`, senza decidere nulla.
        """
        if scope not in ("once", "chat"):
            raise ApprovalError("invalid_scope", "Ampiezza dell'approvazione non valida.")
        req = self._pending.get(approval_id)
        if req is None:
            known = next((r for r in self._history if r.id == approval_id), None)
            if known is not None:
                raise ApprovalError("already_decided", f"La richiesta è già stata chiusa ({known.status}).")
            raise ApprovalError("not_found", "Richiesta di approvazione non trovata.")
        if self._clock() >= req.expires_ts:
            self._finish(req, EXPIRED, None, "Scaduta prima della risposta.")
            if req._future is not None and not req._future.done():
                req._future.set_result(False)
            raise ApprovalError("expired", "La richiesta è scaduta: l'operazione non è stata eseguita.")
        if scope == "chat" and not (approved and req.details.get("remember_kind")):
            raise ApprovalError("invalid_scope", "Questa richiesta si può approvare solo per questa volta.")
        req.scope = scope
        self._finish(req, APPROVED if approved else REJECTED, actor, note)
        if req._future is not None and not req._future.done():
            req._future.set_result(bool(approved))
        logger.warning("Approvazione %s %s da %s", approval_id, "CONCESSA" if approved else "NEGATA", actor)
        return req

    # --------------------------------------------------------------------------------------- lettura

    def pending(self) -> list[dict[str, Any]]:
        return [r.to_dict() for r in sorted(self._pending.values(), key=lambda r: r.created_ts)]

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        return [r.to_dict() for r in list(self._history)[-limit:]][::-1]

    def get(self, approval_id: str) -> dict[str, Any] | None:
        req = self._pending.get(approval_id) or next((r for r in self._history if r.id == approval_id), None)
        return req.to_dict() if req else None


# ------------------------------------------------------------------------------- approvazioni per chat (8.3)

class GrantStore:
    """
    «Approva questo tipo di comando per tutta la chat» (terminale host, Blocco 8.3): famiglie di comandi gialli
    già approvate, per chat. Solo in memoria (si perdono al riavvio, come le richieste) e mai per il rosso: la
    chiave arriva da `host_risk.grant_key`. Chi chiama RIVALUTA ogni comando: il permesso copre solo quella famiglia.
    """

    _MAX_KINDS_PER_CHAT = 50
    _MAX_CHATS = 500

    def __init__(self) -> None:
        self._grants: dict[str, dict[str, float]] = {}

    def add(self, chat_id: str | None, kind: str) -> bool:
        if not chat_id or not kind:
            return False
        if chat_id not in self._grants and len(self._grants) >= self._MAX_CHATS:
            self._grants.pop(next(iter(self._grants)))
        kinds = self._grants.setdefault(chat_id, {})
        if kind not in kinds and len(kinds) >= self._MAX_KINDS_PER_CHAT:
            return False
        kinds[kind] = time.time()
        return True

    def has(self, chat_id: str | None, kind: str | None) -> bool:
        return bool(chat_id and kind and kind in self._grants.get(chat_id, {}))

    def list(self, chat_id: str | None = None) -> dict[str, list[str]]:
        if chat_id is not None:
            return {chat_id: sorted(self._grants.get(chat_id, {}))} if chat_id in self._grants else {}
        return {c: sorted(k) for c, k in self._grants.items()}

    def revoke(self, chat_id: str | None = None, kind: str | None = None) -> int:
        """Revoca una famiglia, tutte quelle di una chat o (senza argomenti) tutte. Restituisce quante ne ha tolte."""
        if chat_id is None:
            n = sum(len(k) for k in self._grants.values())
            self._grants.clear()
            return n
        kinds = self._grants.get(chat_id)
        if not kinds:
            return 0
        if kind is None:
            n = len(kinds)
            del self._grants[chat_id]
            return n
        if kinds.pop(kind, None) is None:
            return 0
        if not kinds:
            del self._grants[chat_id]
        return 1
