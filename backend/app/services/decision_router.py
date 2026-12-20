"""
Router primario con Gemini Decision 1 (Fase 10, blocco 10.1).

Come funziona (il modello PROPONE, i Kill Switch e le soglie DECIDONO):

1. `/chat/auto` calcola SEMPRE la decisione euristica (locale, nessun I/O): è il FALLBACK e il termine di confronto.
2. Se non c'è una scelta forzata dell'utente, si pone a Decision 1 una sola richiesta con tre domande sul testo del messaggio
   (`rotta` choice: direct/rag/web/agent; `serve_web` e `docs_propri` sì/no). Al modello va SOLO il testo del messaggio
   (filtro privacy in `decision_client`); mai documenti, comandi host, percorsi, segreti.
3. Qualunque problema (errore, timeout, risposta non valida, interruttore aperto, chiave assente, uso disattivato, privacy,
   confidenza sotto `DECISION_MIN_CONFIDENCE`) → si tiene la decisione euristica con `engine = {"source": "heuristic-fallback",
   "reason": …}`. La chat non dipende mai dal modello.
4. Se il modello risponde bene, la sua proposta passa dalle STESSE soglie e dagli STESSI Kill Switch dell'euristica
   (`router.gate`): un blocco attivo vince sempre; il modello non può riaprire nulla né concedere strumenti.
5. Regole di CONTESTO (il modello non vede selezione dei documenti, cartella di lavoro, fonti del grafo scelte): possono solo
   ALZARE la richiesta verso l'agente (stessi casi dell'euristica) e sono registrate in `engine.overrides`.
6. Ogni disaccordo con l'euristica, ogni fallback «anomalo» e ogni correzione manuale dell'utente finiscono in
   `DECISION_LOG_FILE` (una riga JSON ciascuno) e nei contatori di `GET /router/decision`.
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.logging_config import get_logger
from app.services import decision_client as dc
from app.services import router as route_logic
from app.services.router import AGENT, DIRECT, RAG, WEB, RouteContext, RouteDecision

logger = get_logger("decision_router")

Q_ROUTE, Q_WEB, Q_OWN = "rotta", "serve_web", "docs_propri"

# Pesi delle regole di contesto = quelli dell'euristica corrispondente (soglia agente: ROUTER_MIN_CONFIDENCE_AGENT).
CONTEXT_CONFIDENCE = {"graph_scope": 0.90, "composite": 0.80, "own_data": 0.80, "workdir": 0.75}
PREVIEW_CHARS = 160
RECENT_EVENTS = 50
# Fallback «di routine»: contati, ma non scritti nel registro (non dicono nulla sull'affidabilità del modello).
QUIET_FALLBACKS = frozenset({dc.DISABLED, dc.NO_KEY, dc.BREAKER_OPEN, dc.PRIVACY, dc.EMPTY})


HINTS_OFF, HINTS_WORKDIR, HINTS_ALL = "off", "workdir", "all"
ROUTE_QUESTION = "Quale rotta serve a questa richiesta?"
# Istruzioni aggiunte alla domanda sulla rotta, per modalità. Misura del 2026-12-02: con «all» il modello mandava a «rag» le richieste
# di CREARE un file partendo dai documenti selezionati (crea un pdf…), quindi la clausola sul file è parte della modalità.
ROUTE_HINT_TEXT = {
    HINTS_WORKDIR: (" Prima della richiesta c'è il contesto della chat: se ci sono file già nella cartella di lavoro, "
                    "i seguiti sul lavoro in corso (modifica, rigenera, aggiungi, sistema) usano «agent»."),
    HINTS_ALL: (" Prima della richiesta c'è il contesto della chat: con documenti selezionati, le domande sul loro contenuto usano «rag»; "
                "con file già nella cartella di lavoro, i seguiti sul lavoro in corso (modifica, rigenera, aggiungi, sistema) usano «agent». "
                "Creare, esportare o salvare un file, un'immagine o un documento usa sempre «agent», anche partendo dai documenti selezionati."),
}


def context_hint(ctx: RouteContext, mode: str = HINTS_ALL) -> str | None:
    """Riga di contesto per il modello: SOLO sì/no (mai nomi di file, percorsi o contenuti). None se la modalità è «off»."""
    yes = lambda flag: "sì" if flag else "no"   # noqa: E731
    if mode == HINTS_WORKDIR:
        return f"[Contesto della chat — file già presenti nella cartella di lavoro: {yes(ctx.workdir_active)}]\nRichiesta dell'utente:"
    if mode == HINTS_ALL:
        return (f"[Contesto della chat — documenti selezionati dall'utente: {yes(ctx.perimeter)}; "
                f"file già presenti nella cartella di lavoro: {yes(ctx.workdir_active)}]\nRichiesta dell'utente:")
    return None


def build_questions(hints: str = HINTS_OFF) -> dict[str, dict[str, Any]]:
    """Le tre domande. Le opzioni di una «choice» sono le CHIAVI di `criteria`; il tipo sì/no si scrive «noul».
    `hints`: la domanda sulla rotta spiega come usare la riga di contesto (devono andare insieme: stessa modalità in `context_hint`)."""
    return {
        Q_ROUTE: {
            "type": "choice",
            "instructions": ROUTE_QUESTION + ROUTE_HINT_TEXT.get(hints, ""),
            "criteria": {
                DIRECT: "Risposta diretta di testo, senza strumenti.",
                RAG: "Serve il materiale dell'utente: documenti, appunti o dispense.",
                WEB: "Servono informazioni aggiornate dal web.",
                AGENT: "Serve un file, un'immagine, un comando o strumenti.",
            },
        },
        Q_WEB: {
            "type": "noul",
            "instructions": "La richiesta richiede informazioni aggiornate o recenti dal web (notizie, prezzi, meteo, versioni, risultati)?",
        },
        Q_OWN: {
            "type": "noul",
            "instructions": "L'utente si riferisce esplicitamente ai propri documenti, appunti, dispense o file caricati (per esempio «nei miei appunti», «il mio PDF»)?",
        },
    }


# ------------------------------------------------------------------------------------------------ registro su file

def preview(message: str) -> str | None:
    """Anteprima del messaggio per il registro; None se contiene qualcosa che non deve essere scritto (stesso filtro dell'invio)."""
    if dc.privacy_block_reason(message) is not None:
        return None
    flat = " ".join(message.split())
    return flat[:PREVIEW_CHARS] + ("…" if len(flat) > PREVIEW_CHARS else "")


class DecisionLog:
    """Registro JSONL con rotazione a una copia (`.1`). Non solleva mai: un disco pieno non deve fermare la chat."""

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def append(self, settings: Settings, event: dict[str, Any]) -> None:
        try:
            path = Path(settings.DECISION_LOG_FILE)
            line = json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **event}, ensure_ascii=False)
            with self._lock:
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.exists() and path.stat().st_size + len(line.encode("utf-8")) + 1 > settings.DECISION_LOG_MAX_BYTES:
                    os.replace(path, path.with_name(path.name + ".1"))
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("Registro delle decisioni non scrivibile (%s)", type(exc).__name__)


# ------------------------------------------------------------------------------------------------ contatori

class DecisionStats:
    """Contatori in memoria (si azzerano al riavvio; il registro su file resta)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clear()

    def _clear(self) -> None:
        self.total = 0
        self.by_source: dict[str, int] = {}
        self.fallback_by_reason: dict[str, int] = {}
        self.agree = 0
        self.disagree = 0
        self.disagreements: dict[str, int] = {}          # «rotta euristica→rotta finale scelta con il modello»
        self.overrides: dict[str, int] = {}              # regole di contesto scattate
        self.corrections = 0
        self.corrections_by_pair: dict[str, int] = {}    # «rotta automatica→rotta scelta a mano»
        self.corrections_on_decision = 0                 # correzioni di decisioni prese dal MODELLO
        self.corrections_on_fallback = 0                 # correzioni di decisioni prese dall'euristica di ripiego
        self.recent: deque[dict[str, Any]] = deque(maxlen=RECENT_EVENTS)

    def reset(self) -> None:
        with self._lock:
            self._clear()

    def record_decision(self, engine: dict[str, Any], event: dict[str, Any] | None) -> None:
        with self._lock:
            self.total += 1
            source = str(engine.get("source"))
            self.by_source[source] = self.by_source.get(source, 0) + 1
            if source == "heuristic-fallback":
                reason = str(engine.get("reason"))
                self.fallback_by_reason[reason] = self.fallback_by_reason.get(reason, 0) + 1
            else:
                for name in engine.get("overrides") or []:
                    self.overrides[name] = self.overrides.get(name, 0) + 1
                if engine.get("agree"):
                    self.agree += 1
                else:
                    self.disagree += 1
                    pair = f"{engine.get('heuristic_route')}→{engine.get('final_route')}"
                    self.disagreements[pair] = self.disagreements.get(pair, 0) + 1
            if event is not None:
                self.recent.appendleft(event)

    def record_correction(self, pair: str, engine_source: str | None, event: dict[str, Any]) -> None:
        with self._lock:
            self.corrections += 1
            self.corrections_by_pair[pair] = self.corrections_by_pair.get(pair, 0) + 1
            if engine_source == "decision":
                self.corrections_on_decision += 1
            elif engine_source == "heuristic-fallback":
                self.corrections_on_fallback += 1
            self.recent.appendleft(event)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            used_model = self.agree + self.disagree
            fallbacks = self.by_source.get("heuristic-fallback", 0)
            return {
                "total": self.total, "by_source": dict(self.by_source),
                "fallback_rate": round(fallbacks / self.total, 3) if self.total else 0.0,
                "fallback_by_reason": dict(self.fallback_by_reason),
                "agree": self.agree, "disagree": self.disagree,
                "agreement_rate": round(self.agree / used_model, 3) if used_model else None,
                "disagreements": dict(self.disagreements), "overrides": dict(self.overrides),
                "corrections": self.corrections, "corrections_by_pair": dict(self.corrections_by_pair),
                "corrections_on_decision": self.corrections_on_decision, "corrections_on_fallback": self.corrections_on_fallback,
                "recent": list(self.recent),
            }


_stats = DecisionStats()
_log = DecisionLog()


def get_decision_stats() -> DecisionStats:
    return _stats


def get_decision_log() -> DecisionLog:
    return _log


# ------------------------------------------------------------------------------------------------ decisione

def _fallback(heuristic: RouteDecision, reason: str, result: dc.DecisionResult | None = None, **extra: Any) -> RouteDecision:
    heuristic.engine = {
        "source": "heuristic-fallback", "reason": reason, "heuristic_route": heuristic.route,
        "latency_ms": result.latency_ms if result is not None else None, **extra,
    }
    return heuristic


def _context_rules(route: str, reasons: list[str], ctx: RouteContext, reasons_h: dict[str, list[str]], p_web: float, p_own: float) -> tuple[str, list[str], list[str], float | None]:
    """Regole di contesto: possono solo portare la richiesta all'agente (come l'euristica). Restituisce (rotta, motivi, nomi delle regole, confidenza)."""
    applied: list[str] = []
    weights: list[float] = []
    reasons = list(reasons)

    def add(reason: str) -> None:
        if reason not in reasons:
            reasons.append(reason)

    own = p_own >= 0.5 or ctx.perimeter
    if ctx.unified_retrieval and own and p_web >= 0.5:
        add(route_logic.COMPOSITE_REASON); applied.append("composite"); weights.append(CONTEXT_CONFIDENCE["composite"])
    elif ctx.unified_retrieval and not ctx.perimeter and p_own >= 0.5:
        add(route_logic.OWN_DATA_REASON); applied.append("own_data"); weights.append(CONTEXT_CONFIDENCE["own_data"])
    if ctx.graph_scope:
        add(route_logic.KNOWLEDGE_REASON); applied.append("graph_scope"); weights.append(CONTEXT_CONFIDENCE["graph_scope"])
    if route_logic.WORKDIR_REASON in reasons_h[AGENT]:
        add(route_logic.WORKDIR_REASON); applied.append("workdir"); weights.append(CONTEXT_CONFIDENCE["workdir"])
    if applied and route != AGENT:
        return AGENT, reasons, applied, max(weights)     # alza la richiesta verso l'agente: è un «override» registrato
    return route, reasons, [], None                       # già agente (i motivi aggiunti servono al gate) o nessuna regola scattata


async def decide_with_model(
    message: str, ctx: RouteContext, settings: Settings, client: dc.DecisionClient, heuristic: RouteDecision,
    *, record: bool = True,
) -> RouteDecision:
    """Decisione primaria con Decision 1; `heuristic` è la decisione euristica già calcolata (e già passata dal gate).
    Restituisce `heuristic` (con `engine` di fallback) oppure una nuova decisione `source="decision"`. Non solleva."""
    try:
        return await _decide(message, ctx, settings, client, heuristic, record)
    except Exception as exc:  # noqa: BLE001 — la chat non dipende MAI dal modello decisionale
        logger.warning("Router primario: errore imprevisto (%s): si usa l'euristica", type(exc).__name__)
        _finish(settings, message, _fallback(heuristic, dc.INTERNAL), None, record)
        return heuristic


async def _decide(message: str, ctx: RouteContext, settings: Settings, client: dc.DecisionClient, heuristic: RouteDecision, record: bool) -> RouteDecision:
    _, reasons_h = route_logic.heuristic_scores(message, ctx)
    mode = settings.DECISION_CONTEXT_HINTS
    allow = dc.SOFT_PRIVACY if settings.DECISION_ROUTER_ALLOW_PATHS else frozenset()
    result = await client.ask(settings, message, build_questions(mode), context=context_hint(ctx, mode), allow_privacy=allow,
                              skip_privacy=not settings.DECISION_ROUTER_PRIVACY_FILTER)
    if not result.ok or result.answers is None:
        return _finish(settings, message, _fallback(heuristic, result.reason or dc.INTERNAL, result, detail=result.detail), None, record)

    answers = result.answers
    route_ans = answers[Q_ROUTE]
    model_route, confidence, probs = route_ans["choice"], route_ans["confidence"], route_ans["probabilities"]
    if confidence < settings.DECISION_MIN_CONFIDENCE:
        return _finish(settings, message, _fallback(heuristic, dc.LOW_CONFIDENCE, result, model_route=model_route, model_confidence=round(confidence, 3)), None, record)

    p_web, p_own = answers[Q_WEB]["p"], answers[Q_OWN]["p"]
    scores = {r: probs.get(r, 0.0) for r in route_logic.ROUTES}
    scores[WEB] = max(scores[WEB], p_web)      # compito misto: l'agente può avere anche gli strumenti web (stessa regola dell'euristica)
    reasons = [f"{route_logic.MODEL_REASON_PREFIX} «{model_route}» ({confidence:.2f})"] + [r for r in reasons_h[model_route]]
    route, reasons, overrides, forced_conf = _context_rules(model_route, reasons, ctx, reasons_h, p_web, p_own)
    candidate = RouteDecision(route, forced_conf if forced_conf is not None else confidence, scores, reasons, source="decision", suggested=route)
    final = route_logic.gate(candidate, ctx, settings, reasons_h)
    final.engine = {
        "source": "decision", "reason": None,
        "model_route": model_route, "model_confidence": round(confidence, 3),
        "heuristic_route": heuristic.route, "final_route": final.route, "agree": final.route == heuristic.route,
        "overrides": overrides if route != model_route else [], "latency_ms": result.latency_ms, "tokens": result.tokens,
    }
    event = None
    if not final.engine["agree"]:
        event = {
            "kind": "disagreement", "message": preview(message), "heuristic_route": heuristic.route, "model_route": model_route,
            "final_route": final.route, "model_confidence": round(confidence, 3),
            "probabilities": {k: round(v, 3) for k, v in probs.items()}, "serve_web": round(p_web, 3), "docs_propri": round(p_own, 3),
            "overrides": final.engine["overrides"], "degraded_reason": final.degraded_reason,
        }
    return _finish(settings, message, final, event, record)


def _finish(settings: Settings, message: str, decision: RouteDecision, event: dict[str, Any] | None, record: bool) -> RouteDecision:
    """Contatori e registro (solo per le richieste vere di /chat/auto: `record=False` per /router/classify)."""
    engine = decision.engine or {}
    if record:
        if event is None and engine.get("source") == "heuristic-fallback":
            reason = engine.get("reason")
            if reason not in QUIET_FALLBACKS:
                event = {"kind": "fallback", "message": preview(message), "reason": reason, "heuristic_route": engine.get("heuristic_route"),
                         "model_route": engine.get("model_route"), "model_confidence": engine.get("model_confidence"), "detail": engine.get("detail")}
        if engine:
            _stats.record_decision(engine, {**event, "ts": time.time()} if event else None)
        if event is not None:
            _log.append(settings, event)
    return decision


# ------------------------------------------------------------------------------------------------ correzioni manuali

def record_correction(settings: Settings, *, auto_route: str, manual_route: str, engine_source: str | None, message: str | None, chat_id: str | None) -> dict[str, Any]:
    """L'utente ha cambiato a mano la rotta dopo una decisione automatica: il segnale di verità più prezioso per valutare il modello."""
    pair = f"{auto_route}→{manual_route}"
    event = {"kind": "correction", "auto_route": auto_route, "manual_route": manual_route, "engine_source": engine_source,
             "message": preview(message) if message else None, "chat_id": chat_id}
    _stats.record_correction(pair, engine_source, {**event, "ts": time.time()})
    _log.append(settings, event)
    return event


def snapshot(settings: Settings, client: dc.DecisionClient) -> dict[str, Any]:
    """Tutto ciò che mostra la Diagnostica: stato del client (interruttore, latenze, errori) + contatori del router."""
    return {"client": client.snapshot(settings), "routing": _stats.snapshot(),
            "thresholds": {"min_confidence": settings.DECISION_MIN_CONFIDENCE, "timeout_s": settings.DECISION_TIMEOUT_S,
                           "breaker_failures": settings.DECISION_BREAKER_FAILURES, "breaker_cooldown_s": settings.DECISION_BREAKER_COOLDOWN_S}}
