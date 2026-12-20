"""
Triage dei segmenti del Grafo con Gemini Decision 1 (Fase 10, blocco 10.3).

Prima di pagare una richiesta di estrazione per un segmento di un DOCUMENTO, si chiede a Decision 1 (gratuito) se il segmento è solo
materiale di servizio: indice, bibliografia, note legali/colophon, frontespizio, pagina vuota. Se sì (con confidenza alta) non si estrae.

Regole (tutte conservative: saltare per errore costa conoscenza, estrarre per errore costa solo una richiesta):
- FAIL-OPEN: chiave assente, interruttore, privacy, timeout, risposta strana, qualunque errore → il segmento si estrae come prima.
- si salta solo se P(non contenuto) ≥ `DECISION_TRIAGE_MIN_CONFIDENCE` E il modello conferma «nessun concetto proprio»;
- freno: mai più di `DECISION_TRIAGE_MAX_SKIP_RATIO` dei segmenti di una fonte (la decide il chiamante con `can_skip`);
- vale solo per i documenti (non per file di codice del workspace);
- all'esterno va SOLO un estratto (inizio + fine, `DECISION_TRIAGE_EXCERPT_CHARS`), dopo lo STESSO filtro di segreti, chiavi, percorsi
  interni e comandi host dei messaggi (`decision_client.privacy_block_reason`); un estratto bloccato non parte mai;
- client e interruttore SEPARATI da quelli del router: un guaio del triage non spegne la scelta della rotta in chat.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings
from app.core.logging_config import get_logger
from app.services import decision_client as dc
from app.services.kg_extract import Segment

logger = get_logger("segment_triage")

CONTENT = "contenuto"
SERVICE_KINDS = ("indice", "bibliografia", "note_legali", "frontespizio", "vuoto")
Q_KIND, Q_OWN = "tipo", "concetti_propri"
PROMPT_VERSION = "t1"
MIN_REAL_CHARS = 40          # sotto, il segmento è vuoto di fatto: si salta in locale, senza chiamare nessuno
MAX_CONCEPTS_P = 0.25        # il «sì, ha concetti propri» deve essere sotto questa probabilità per saltare
CACHE_SIZE = 4096
TRIAGE_TIMEOUT_S = 5.0
CONTEXT_LINE = "[Estratto di un segmento di documento: inizio e fine, tagliato]"

_MARKER = re.compile(r"^\[pagina \d+\]\s*$", re.M)
_REAL = re.compile(r"[^\W_]", re.U)      # lettere e cifre


def build_questions() -> dict[str, dict[str, Any]]:
    return {
        Q_KIND: {
            "type": "choice",
            "instructions": "Che tipo di materiale è questo estratto di un documento? Nel dubbio scegli «contenuto».",
            "criteria": {
                CONTENT: "Spiegazioni, definizioni, ragionamenti, esempi, dati, tabelle, formule, codice, glossari o altro da imparare o cercare.",
                "indice": "Indice generale, sommario o elenco di capitoli, figure o tabelle con numeri di pagina, senza spiegazioni.",
                "bibliografia": "Bibliografia o elenco di riferimenti e fonti citate, senza commento o spiegazioni proprie.",
                "note_legali": "Note di copyright, licenza, avvertenze legali, informazioni editoriali, colophon.",
                "frontespizio": "Frontespizio, copertina, dedica o ringraziamenti: titolo, autori, istituzione, data.",
                "vuoto": "Pagina vuota o quasi, solo intestazioni e piè di pagina ripetuti.",
            },
        },
        Q_OWN: {
            "type": "noul",
            "instructions": "Il testo contiene spiegazioni, definizioni, ragionamenti, esempi o dati propri, "
                            "oltre a semplici elenchi di riferimenti, titoli con numeri di pagina o avvisi legali?",
        },
    }


def real_text(text: str) -> str:
    """Il testo senza i marcatori «[pagina N]» che il segmentatore aggiunge."""
    return _MARKER.sub("", text).strip()


def excerpt(text: str, limit: int) -> str:
    """Inizio + fine del segmento (al massimo `limit` caratteri). Un segmento breve passa intero."""
    body = real_text(text)
    body = re.sub(r"\n{3,}", "\n\n", body)
    if len(body) <= limit:
        return body
    head = int(limit * 0.7)
    tail = limit - head - 7
    return f"{body[:head].rstrip()}\n[…]\n{body[-tail:].lstrip()}"


@dataclass(frozen=True)
class TriageVerdict:
    skip: bool
    kind: str = CONTENT                  # tipo di materiale di servizio, o «contenuto»
    p_service: float | None = None       # probabilità che NON sia contenuto
    p_own: float | None = None           # probabilità del «sì, ha concetti propri»
    reason: str = "model"                # model | local_empty | uno dei codici di fallback di decision_client | disabled
    latency_ms: int | None = None


def decide(answers: dict[str, dict[str, Any]], min_confidence: float) -> TriageVerdict:
    """Regola di decisione, pura. Salta solo se il modello è sicuro che NON sia contenuto E conferma che non ha concetti propri."""
    probs = answers[Q_KIND]["probabilities"]
    p_service = max(0.0, 1.0 - probs.get(CONTENT, 0.0))
    p_own = answers[Q_OWN]["p"]
    kind = max(SERVICE_KINDS, key=lambda k: probs.get(k, 0.0))
    skip = p_service >= min_confidence and p_own <= MAX_CONCEPTS_P
    return TriageVerdict(skip=skip, kind=kind if skip or p_service >= 0.5 else CONTENT, p_service=round(p_service, 3), p_own=round(p_own, 3))


# ------------------------------------------------------------------------------------------------ cadenza, cache, contatori

class Throttle:
    """Cadenza minima tra due richieste a Google (nessun lock: il calcolo è atomico nel ciclo degli eventi)."""

    def __init__(self) -> None:
        self._next = 0.0

    async def wait(self, rpm: int) -> None:
        interval = 60.0 / max(rpm, 1)
        now = time.monotonic()
        start = max(now, self._next)
        self._next = start + interval
        if start > now:
            await asyncio.sleep(start - now)


class DailyCap:
    """Tetto giornaliero (data UTC) di richieste a Google del triage. In memoria: un riavvio lo azzera, e va bene (è una cintura, non un conto)."""

    def __init__(self) -> None:
        self._day, self._count, self._lock = "", 0, threading.Lock()

    def allow(self, limit: int) -> bool:
        today = time.strftime("%Y-%m-%d", time.gmtime())
        with self._lock:
            if today != self._day:
                self._day, self._count = today, 0
            if self._count >= limit:
                return False
            self._count += 1
            return True

    @property
    def used(self) -> int:
        with self._lock:
            return self._count


class VerdictCache:
    """Risposte (non decisioni) già ottenute per lo stesso estratto: ristimare o rilanciare lo stesso documento non richiama Google."""

    def __init__(self, size: int = CACHE_SIZE) -> None:
        self._size, self._data, self._lock = size, OrderedDict(), threading.Lock()

    def get(self, key: str):
        with self._lock:
            value = self._data.get(key)
            if value is not None:
                self._data.move_to_end(key)
            return value

    def put(self, key: str, value) -> None:
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self._size:
                self._data.popitem(last=False)

    def __len__(self) -> int:
        return len(self._data)


class TriageStats:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.asked = self.skipped = self.kept = self.local = self.cached = 0
            self.by_kind: dict[str, int] = {}
            self.fallbacks: dict[str, int] = {}

    def record(self, verdict: TriageVerdict, *, cached: bool = False) -> None:
        with self._lock:
            if verdict.reason == "local_empty":
                self.local += 1
                self.skipped += 1
                self.by_kind["vuoto"] = self.by_kind.get("vuoto", 0) + 1
            elif verdict.reason == "model":
                self.asked += 0 if cached else 1
                self.cached += 1 if cached else 0
                if verdict.skip:
                    self.skipped += 1
                    self.by_kind[verdict.kind] = self.by_kind.get(verdict.kind, 0) + 1
                else:
                    self.kept += 1
            else:
                self.fallbacks[verdict.reason] = self.fallbacks.get(verdict.reason, 0) + 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"asked": self.asked, "cached": self.cached, "skipped": self.skipped, "kept": self.kept, "local_empty": self.local,
                    "by_kind": dict(self.by_kind), "fallbacks": dict(self.fallbacks)}


_client: dc.DecisionClient | None = None
_throttle = Throttle()
_daily = DailyCap()
_cache = VerdictCache()
_stats = TriageStats()


def get_triage_client() -> dc.DecisionClient:
    """Client SEPARATO da quello del router (interruttore e contatori propri)."""
    global _client
    if _client is None:
        _client = dc.DecisionClient()
    return _client


def get_triage_stats() -> TriageStats:
    return _stats


def is_active(settings: Settings) -> bool:
    return bool(settings.DECISION_TRIAGE_ENABLED and settings.DECISION_ENABLED and settings.GEMINI_API_KEY)


def _cache_key(text: str, settings: Settings) -> str:
    return hashlib.sha256(f"{PROMPT_VERSION}\x1f{settings.DECISION_MODEL}\x1f{text}".encode("utf-8")).hexdigest()


# ------------------------------------------------------------------------------------------------ triage

async def triage_segment(settings: Settings, segment: Segment, *, client: dc.DecisionClient | None = None,
                         throttle: Throttle | None = None, cache: VerdictCache | None = None) -> TriageVerdict:
    """Verdetto per un segmento. Non solleva (tranne CancelledError): ogni problema è `skip=False` con il motivo."""
    try:
        return await _triage(settings, segment, client or get_triage_client(), throttle or _throttle, cache if cache is not None else _cache)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — il grafo non dipende MAI dal triage
        logger.warning("Triage: errore imprevisto (%s): il segmento si estrae", type(exc).__name__)
        return TriageVerdict(skip=False, reason=dc.INTERNAL)


async def _triage(settings: Settings, segment: Segment, client: dc.DecisionClient, throttle: Throttle, cache: VerdictCache) -> TriageVerdict:
    if not settings.DECISION_TRIAGE_ENABLED:
        return TriageVerdict(skip=False, reason="disabled")
    if is_blank(segment):
        verdict = TriageVerdict(skip=True, kind="vuoto", p_service=1.0, p_own=0.0, reason="local_empty")
        _stats.record(verdict)
        return verdict
    answers, reason, latency, was_cached = await ask_answers(settings, segment, client, throttle, cache)
    if answers is None:
        verdict = TriageVerdict(skip=False, reason=reason or dc.INTERNAL, latency_ms=latency)
        _stats.record(verdict)
        return verdict
    verdict = decide(answers, settings.DECISION_TRIAGE_MIN_CONFIDENCE)
    verdict = TriageVerdict(**{**verdict.__dict__, "latency_ms": latency})
    _stats.record(verdict, cached=was_cached)
    return verdict


def is_blank(segment: Segment) -> bool:
    """Vuoto di fatto (meno di `MIN_REAL_CHARS` tra lettere e cifre, senza i marcatori di pagina)."""
    return len(_REAL.findall(real_text(segment.text))) < MIN_REAL_CHARS


async def ask_answers(settings: Settings, segment: Segment, client: dc.DecisionClient, throttle: Throttle, cache: VerdictCache | None
                      ) -> tuple[dict[str, dict[str, Any]] | None, str | None, int | None, bool]:
    """Le RISPOSTE del modello sull'estratto del segmento: (risposte | None, motivo del ripiego, latenza, da cache). È l'unico punto che
    manda qualcosa a Google: lo usano sia il triage vero sia lo script di misura (`triage_eval`), così misurano la stessa cosa."""
    text = excerpt(segment.text, settings.DECISION_TRIAGE_EXCERPT_CHARS)
    key = _cache_key(text, settings)
    cached = cache.get(key) if cache is not None else None
    if cached is not None:
        return cached, None, None, True
    # Dopo questo punto si può chiamare Google: la cadenza si rispetta solo se la chiamata può davvero partire.
    local = settings.model_copy(update={"DECISION_TIMEOUT_S": TRIAGE_TIMEOUT_S, "DECISION_MAX_INPUT_CHARS": max(2000, len(text))})
    if not is_active(local):
        return None, dc.NO_KEY, None, False
    if dc.privacy_block_reason(text) is not None:
        return None, dc.PRIVACY, None, False
    if not _daily.allow(settings.DECISION_TRIAGE_DAILY_MAX):
        return None, "daily_cap", None, False
    await throttle.wait(settings.DECISION_TRIAGE_RPM)
    result = await client.ask(local, text, build_questions(), context=CONTEXT_LINE)
    if not result.ok or result.answers is None:
        return None, result.reason or dc.INTERNAL, result.latency_ms, False
    if cache is not None:
        cache.put(key, result.answers)
    return result.answers, None, result.latency_ms, False
