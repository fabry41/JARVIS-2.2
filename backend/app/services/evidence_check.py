"""
Controllo «i passaggi trovati bastano a rispondere?» con Gemini Decision 1 (Fase 10, blocco 10.4).

Dopo la ricerca nei documenti si chiede a Decision 1 (gratuito, 0 token in output) se i primi passaggi contengono ciò che serve
per rispondere alla domanda. Se il modello è SICURO di no, al risultato si aggiunge un avviso: la chat non deve rispondere a memoria
come se fosse scritto nei file dell'utente.

Regole (tutte conservative):
- SOLO CAUTELA: non scarta, non riordina e non nasconde mai un passaggio; aggiunge al massimo un avviso e un campo `sufficiency`;
- FAIL-OPEN: chiave assente, interruttore, privacy, timeout, risposta strana, tetto giornaliero, qualunque errore → nessun avviso;
- si avvisa solo se P(«bastano») ≤ 1 − `DECISION_SUFFICIENCY_MIN_CONFIDENCE`;
- all'esterno vanno la domanda e i primi `DECISION_SUFFICIENCY_PASSAGES` passaggi, ciascuno tagliato a
  `DECISION_SUFFICIENCY_PASSAGE_CHARS` caratteri, dopo lo STESSO filtro di segreti, chiavi, percorsi interni e comandi host dei messaggi
  (`decision_client.privacy_block_reason`): se qualcosa viene bloccato NON parte niente;
- interruttore del servizio con `DECISION_SUFFICIENCY_ENABLED`; client e interruttore SEPARATI da router e triage.
"""
from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings
from app.core.logging_config import get_logger
from app.services import decision_client as dc
from app.services.segment_triage import DailyCap, Throttle, VerdictCache

logger = get_logger("evidence_check")

Q_ENOUGH = "bastano"
PROMPT_VERSION = "s1"
CHECK_TIMEOUT_S = 4.0
CONTEXT_LINE = "[Domanda dell'utente e passaggi trovati nei suoi documenti, tagliati]"
NOTICE = (
    "Controllo automatico: i passaggi trovati probabilmente NON bastano a rispondere a questa domanda. Non completare a memoria come "
    "se fosse scritto nei file dell'utente: di' cosa manca, oppure proponi di cercare altrove."
)


def build_questions() -> dict[str, dict[str, Any]]:
    return {
        Q_ENOUGH: {
            "type": "noul",
            "instructions": "I passaggi elencati dopo «Passaggi» contengono le informazioni necessarie per rispondere alla domanda "
                            "indicata dopo «Domanda»? Rispondi sì solo se la risposta (anche parziale ma utile) si trova nei passaggi; "
                            "no se parlano di altro o toccano solo l'argomento senza rispondere.",
        },
    }


def build_input(query: str, evidence: list[dict[str, Any]], passages: int, chars: int) -> str:
    """Testo da valutare: domanda + primi passaggi (ognuno tagliato). Mai nomi di file né percorsi: solo il testo dei brani."""
    parts = [f"Domanda: {query.strip()}", "", "Passaggi:"]
    for i, item in enumerate(evidence[: max(passages, 1)], 1):
        text = " ".join(str(item.get("text", "")).split())
        if len(text) > chars:
            text = text[:chars].rstrip() + "…"
        parts.append(f"[{i}] {text}")
    return "\n".join(parts)


@dataclass(frozen=True)
class Sufficiency:
    checked: bool                   # il modello ha risposto
    enough: bool | None = None      # None = non valutato (fail-open)
    p_enough: float | None = None   # probabilità del «sì, bastano»
    warn: bool = False              # solo se il modello è sicuro che NON bastino
    reason: str = "model"           # model | codice di fallback di decision_client | disabled | no_evidence | daily_cap
    latency_ms: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"enough": self.enough, "p_enough": self.p_enough, "warn": self.warn, "reason": self.reason}


def decide(answers: dict[str, dict[str, Any]], min_confidence: float) -> Sufficiency:
    """Regola pura: avvisa solo se P(bastano) ≤ 1 − `min_confidence`."""
    p = float(answers[Q_ENOUGH]["p"])
    return Sufficiency(checked=True, enough=p >= 0.5, p_enough=round(p, 3), warn=p <= 1.0 - min_confidence)


class CheckStats:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.asked = self.cached = self.enough = self.warned = 0
            self.fallbacks: dict[str, int] = {}

    def record(self, verdict: Sufficiency, *, cached: bool = False) -> None:
        with self._lock:
            if verdict.reason == "model":
                self.asked += 0 if cached else 1
                self.cached += 1 if cached else 0
                if verdict.warn:
                    self.warned += 1
                elif verdict.enough:
                    self.enough += 1
            else:
                self.fallbacks[verdict.reason] = self.fallbacks.get(verdict.reason, 0) + 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"asked": self.asked, "cached": self.cached, "enough": self.enough, "warned": self.warned,
                    "fallbacks": dict(self.fallbacks)}


_client: dc.DecisionClient | None = None
_throttle = Throttle()
_daily = DailyCap()
_cache = VerdictCache()
_stats = CheckStats()


def get_check_client() -> dc.DecisionClient:
    """Client SEPARATO da quelli del router e del triage (interruttore e contatori propri)."""
    global _client
    if _client is None:
        _client = dc.DecisionClient()
    return _client


def get_check_stats() -> CheckStats:
    return _stats


def is_active(settings: Settings) -> bool:
    return bool(settings.DECISION_SUFFICIENCY_ENABLED and settings.DECISION_ENABLED and settings.GEMINI_API_KEY)


def _cache_key(text: str, settings: Settings) -> str:
    return hashlib.sha256(f"{PROMPT_VERSION}\x1f{settings.DECISION_MODEL}\x1f{text}".encode("utf-8")).hexdigest()


async def ask_answers(settings: Settings, query: str, evidence: list[dict[str, Any]], client: dc.DecisionClient, throttle: Throttle,
                      cache: VerdictCache | None) -> tuple[dict[str, dict[str, Any]] | None, str | None, int | None, bool]:
    """Le RISPOSTE del modello: (risposte | None, motivo del ripiego, latenza, da cache). Punto unico verso Google, condiviso con lo
    script di misura. La cache vale solo per lo stesso identico input (domanda + brani)."""
    text = build_input(query, evidence, settings.DECISION_SUFFICIENCY_PASSAGES, settings.DECISION_SUFFICIENCY_PASSAGE_CHARS)
    key = _cache_key(text, settings)
    cached = cache.get(key) if cache is not None else None
    if cached is not None:
        return cached, None, None, True
    local = settings.model_copy(update={"DECISION_TIMEOUT_S": CHECK_TIMEOUT_S, "DECISION_MAX_INPUT_CHARS": max(4000, len(text))})
    if not is_active(local):
        return None, dc.NO_KEY if not settings.GEMINI_API_KEY else "disabled", None, False
    if dc.privacy_block_reason(text) is not None:
        return None, dc.PRIVACY, None, False
    if not _daily.allow(settings.DECISION_SUFFICIENCY_DAILY_MAX):
        return None, "daily_cap", None, False
    await throttle.wait(settings.DECISION_SUFFICIENCY_RPM)
    result = await client.ask(local, text, build_questions(), context=CONTEXT_LINE)
    if not result.ok or result.answers is None:
        return None, result.reason or dc.INTERNAL, result.latency_ms, False
    if cache is not None:
        cache.put(key, result.answers)
    return result.answers, None, result.latency_ms, False


async def check(settings: Settings, query: str, evidence: list[dict[str, Any]], *, client: dc.DecisionClient | None = None,
                throttle: Throttle | None = None, cache: VerdictCache | None = None) -> Sufficiency:
    """Verdetto. Non solleva (tranne CancelledError): ogni problema è `warn=False` con il motivo."""
    try:
        if not settings.DECISION_SUFFICIENCY_ENABLED:
            return Sufficiency(checked=False, reason="disabled")
        if not evidence or not query.strip():
            return Sufficiency(checked=False, reason="no_evidence")
        answers, reason, latency, was_cached = await ask_answers(
            settings, query, evidence, client or get_check_client(), throttle or _throttle, cache if cache is not None else _cache)
        if answers is None:
            verdict = Sufficiency(checked=False, reason=reason or dc.INTERNAL, latency_ms=latency)
            _stats.record(verdict)
            return verdict
        verdict = decide(answers, settings.DECISION_SUFFICIENCY_MIN_CONFIDENCE)
        verdict = Sufficiency(**{**verdict.__dict__, "latency_ms": latency})
        _stats.record(verdict, cached=was_cached)
        return verdict
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — la ricerca non dipende MAI da questo controllo
        logger.warning("Controllo «bastano?»: errore imprevisto (%s): nessun avviso", type(exc).__name__)
        return Sufficiency(checked=False, reason=dc.INTERNAL)
