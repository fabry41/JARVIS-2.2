"""
Client di Gemini Decision 1 (Fase 10, blocco 10.1).

La Decisions API NON genera testo: valuta domande a risposta chiusa su un input condiviso e restituisce probabilità e
confidenza (0 token in output). Endpoint verificato con una prova reale (HTTP 200):

    POST https://generativelanguage.googleapis.com/v1beta/decisions
    x-goog-api-key: <chiave Google AI Studio>
    {"model": "gemini-decision-1", "input": "<testo>", "questions": {"<nome>": {"type": "choice"|"noul", "instructions": "...", "criteria": {...}}}}

Regole di questo modulo (il router lo usa come motore primario, ma la chat NON deve mai dipenderne):
- QUALUNQUE problema (disattivato, chiave assente, interruttore aperto, privacy, timeout, rete, 401/403/404/429/5xx, 400 per
  sicurezza, JSON o forma della risposta non validi, eccezione imprevista) restituisce un `DecisionResult` con `ok=False` e un
  `reason` codificato; `ask` non solleva mai (salvo la cancellazione del task) e non blocca oltre `DECISION_TIMEOUT_S`.
- Interruttore (circuit breaker): dopo `DECISION_BREAKER_FAILURES` errori consecutivi non si chiama più Google per
  `DECISION_BREAKER_COOLDOWN_S` secondi; poi UNA sola chiamata di prova (mezza apertura): se riesce si richiude, se fallisce si riapre.
- Privacy (piano gratuito: Google può usare i dati per migliorare i prodotti): al modello va SOLO il testo del messaggio
  dell'utente, tagliato a `DECISION_MAX_INPUT_CHARS`, e solo se non contiene segreti, chiavi, `.env`/`secrets/`, percorsi interni
  o comandi PowerShell. Il motivo del blocco è un codice: il testo trovato non finisce mai nei log.
- La chiave API viaggia solo nell'intestazione `x-goog-api-key`; non compare in URL, log, contatori o messaggi d'errore.
- Tipi di domanda supportati: `choice` e `noul` (formati verificati). `score` NON è ancora supportato: il formato di richiesta non è
  stato verificato (vedi `app/tools/decision_probe.py`).
"""
from __future__ import annotations

import asyncio
import math
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from app.core.config import Settings
from app.core.logging_config import get_logger

logger = get_logger("decision")

# ------------------------------------------------------------------------------------------ motivi di fallback (codici stabili)
DISABLED = "disabled"              # DECISION_ENABLED=false
NO_KEY = "no_api_key"              # GEMINI_API_KEY assente
BREAKER_OPEN = "breaker_open"      # interruttore aperto dopo errori consecutivi
PRIVACY = "privacy_blocked"        # il messaggio contiene qualcosa che non deve lasciare la macchina
EMPTY = "empty_input"              # messaggio vuoto: niente da valutare
TIMEOUT = "timeout"
NETWORK = "network"                # DNS, connessione rifiutata, TLS…
RATE_LIMITED = "rate_limited"      # HTTP 429
AUTH = "auth"                      # HTTP 401/403, oppure 400 con API_KEY_INVALID (verificato)
NOT_FOUND = "not_found"            # HTTP 404 (es. nome del modello sbagliato)
BAD_REQUEST = "bad_request"        # altri HTTP 4xx
SAFETY = "safety_block"            # HTTP 400 con codice «safety»
SERVER_ERROR = "server_error"      # HTTP 5xx
HTTP_ERROR = "http_error"          # status inatteso (3xx, ecc.)
INVALID = "invalid_response"       # JSON illeggibile o forma della risposta diversa da quella attesa
INTERNAL = "internal_error"        # eccezione imprevista nel client
LOW_CONFIDENCE = "low_confidence"  # (usato dal router) confidenza sotto DECISION_MIN_CONFIDENCE

# Motivi per cui la chiamata non parte: non contano come errori dell'interruttore.
NOT_ATTEMPTED = frozenset({DISABLED, NO_KEY, BREAKER_OPEN, PRIVACY, EMPTY})

QUESTION_TYPES = ("choice", "noul")
LATENCY_WINDOW = 200
MAX_DETAIL_CHARS = 160


# ------------------------------------------------------------------------------------------------ privacy

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private_key"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"), "api_key"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}"), "api_key"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}|\bgithub_pat_[A-Za-z0-9_]{16,}"), "token"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), "token"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "api_key"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), "token"),
    (re.compile(r"\bbearer\s+[A-Za-z0-9._\-]{20,}", re.IGNORECASE), "token"),
    (re.compile(r"\b(?:api[_-]?key|secret|passw(?:or)?d|passphrase|token|private[_-]?key)\b\s*[:=]\s*\S{6,}", re.IGNORECASE), "credential"),
    (re.compile(r"^\s*[A-Z][A-Z0-9_]*(?:KEY|SECRET|TOKEN|PASSWORD|PASSPHRASE)\s*=\s*\S+", re.MULTILINE), "env_line"),
]
_SENSITIVE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?:^|[\s\"'`(\\/])\.env(?:\.[\w-]+)?(?=$|[\s\"'`),.:;\\/])", re.IGNORECASE), "env_file"),
    (re.compile(r"\bsecrets?[\\/]", re.IGNORECASE), "secrets_dir"),
    (re.compile(r"\bid_(?:ed25519|rsa|ecdsa|dsa)\b|\.ssh[\\/]|\bknown_hosts\b|\bauthorized_keys\b", re.IGNORECASE), "ssh_material"),
    (re.compile(r"\b[A-Za-z]:[\\/]"), "windows_path"),
    (re.compile(r"(?:^|[\s\"'`(=])(?:/workspace|/app|/run|/home|/mnt|/etc|/var|/root|/tmp|/proc)(?:/|\b)"), "internal_path"),
    (re.compile(r"\b(?:Get|Set|New|Remove|Invoke|Start|Stop|Restart|Add|Clear|Copy|Move|Out|Write|Read|Test|Install|Uninstall|Enable|Disable|Format|Import|Export)-[A-Z][A-Za-z]{2,}\b"), "powershell"),
]


# Categorie «morbide»: nomi di cartelle, percorsi e comandi. Mai segreti: chiavi, token, `.env`, cartelle segrete, materiale SSH.
SOFT_PRIVACY = frozenset({"windows_path", "internal_path", "powershell"})


def privacy_block_reason(text: str, allow: frozenset[str] = frozenset()) -> str | None:
    """Codice del primo motivo per cui `text` NON deve essere inviato a Google (None = si può inviare).
    `allow`: codici accettati per eccezione; i loro pattern vengono saltati e TUTTI gli altri controllati, quindi un testo con un percorso
    ammesso e una chiave resta bloccato. Restituisce solo il codice, mai il frammento trovato."""
    allow = allow & SOFT_PRIVACY                    # un segreto non si ammette mai, neanche per errore di chi chiama
    for pattern, code in _SECRET_PATTERNS:
        if code not in allow and pattern.search(text):
            return code
    for pattern, code in _SENSITIVE_PATTERNS:
        if code not in allow and pattern.search(text):
            return code
    return None


# ------------------------------------------------------------------------------------------------ risultato e validazione

@dataclass
class DecisionResult:
    ok: bool
    answers: dict[str, dict[str, Any]] | None = None   # normalizzate: vedi `parse_answers`
    reason: str | None = None                          # solo se ok=False: uno dei codici sopra
    latency_ms: int | None = None
    tokens: int | None = None
    http_status: int | None = None
    detail: str | None = None                          # breve, senza dati dell'utente né chiavi


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_unit(value: Any) -> bool:
    return _is_number(value) and 0.0 <= float(value) <= 1.0


def check_questions(questions: dict[str, dict[str, Any]]) -> None:
    """Errore di programmazione (non di runtime): una domanda mal descritta non deve mai partire."""
    if not questions:
        raise ValueError("serve almeno una domanda")
    for name, q in questions.items():
        kind = q.get("type")
        if kind not in QUESTION_TYPES:
            raise ValueError(f"domanda «{name}»: tipo «{kind}» non supportato (ammessi: {', '.join(QUESTION_TYPES)})")
        if not isinstance(q.get("instructions"), str) or not q["instructions"].strip():
            raise ValueError(f"domanda «{name}»: manca «instructions»")
        if kind == "choice":
            criteria = q.get("criteria")
            if not isinstance(criteria, dict) or not 2 <= len(criteria) <= 255 or not all(isinstance(k, str) and k for k in criteria):
                raise ValueError(f"domanda «{name}»: una «choice» vuole da 2 a 255 opzioni (le chiavi di «criteria»)")


def parse_answers(questions: dict[str, dict[str, Any]], payload: Any) -> dict[str, dict[str, Any]] | None:
    """Verifica la forma della risposta e la normalizza; None se qualcosa non torna (→ `invalid_response`).

    choice → {"type","choice","confidence","probabilities"}; noul → {"type","p","confidence"} (p = probabilità del SÌ)."""
    if not isinstance(payload, dict) or not isinstance(payload.get("answers"), dict):
        return None
    raw_answers = payload["answers"]
    out: dict[str, dict[str, Any]] = {}
    for name, spec in questions.items():
        ans = raw_answers.get(name)
        if not isinstance(ans, dict):
            return None
        kind = spec["type"]
        if ans.get("type", kind) != kind:
            return None
        if not _is_unit(ans.get("confidence")):
            return None
        confidence = float(ans["confidence"])
        if kind == "noul":
            if not _is_unit(ans.get("noul")):
                return None
            out[name] = {"type": "noul", "p": float(ans["noul"]), "confidence": confidence}
            continue
        options = spec["criteria"]
        chosen, probs = ans.get("choice"), ans.get("probabilities")
        if not isinstance(chosen, str) or chosen not in options or not isinstance(probs, dict):
            return None
        if set(probs) != set(options) or not all(_is_unit(v) for v in probs.values()):
            return None
        values = {k: float(v) for k, v in probs.items()}
        if abs(sum(values.values()) - 1.0) > 0.05 or values[chosen] < max(values.values()) - 1e-6:
            return None
        out[name] = {"type": "choice", "choice": chosen, "confidence": confidence, "probabilities": values}
    return out


# ------------------------------------------------------------------------------------------------ interruttore

class CircuitBreaker:
    """Chiuso → (N errori consecutivi) → aperto → (dopo il cooldown) → mezza apertura: UNA chiamata di prova."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self.failures = 0
        self.open_until = 0.0
        self.opened = False
        self.probing = False
        self.opens_total = 0

    def reset(self) -> None:
        with self._lock:
            self.failures, self.open_until, self.opened, self.probing, self.opens_total = 0, 0.0, False, False, 0

    def state(self) -> str:
        with self._lock:
            return self._state_unlocked()

    def _state_unlocked(self) -> str:
        if not self.opened:
            return "closed"
        return "open" if self._clock() < self.open_until or self.probing else "half_open"

    def allow(self) -> bool:
        """True se si può chiamare Google ora. In mezza apertura lascia passare UNA sola chiamata."""
        with self._lock:
            if not self.opened:
                return True
            if self._clock() < self.open_until or self.probing:
                return False
            self.probing = True
            return True

    def success(self) -> None:
        with self._lock:
            self.failures, self.opened, self.probing, self.open_until = 0, False, False, 0.0

    def failure(self, threshold: int, cooldown_s: float) -> None:
        with self._lock:
            was_probe = self.probing
            self.probing = False
            self.failures += 1
            if was_probe or self.failures >= threshold:
                if not self.opened or was_probe:
                    self.opens_total += 1
                self.opened = True
                self.open_until = self._clock() + cooldown_s

    def abort_probe(self) -> None:
        """La chiamata di prova è stata annullata (client andato via): non è un errore, ma la prova va liberata."""
        with self._lock:
            self.probing = False

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            retry = max(0.0, self.open_until - self._clock()) if self.opened else 0.0
            return {"state": self._state_unlocked(), "consecutive_failures": self.failures,
                    "opens": self.opens_total, "retry_in_s": round(retry, 1)}


# ------------------------------------------------------------------------------------------------ client

def _percentile(sorted_values: list[int], q: float) -> int | None:
    if not sorted_values:
        return None
    rank = max(1, math.ceil(q * len(sorted_values)))
    return sorted_values[min(rank, len(sorted_values)) - 1]


class DecisionClient:
    """Un'istanza per processo (vedi `get_decision_client`). Tiene l'interruttore, i contatori e la connessione HTTP riusata."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self._transport = transport
        self._http: httpx.AsyncClient | None = None
        self._http_loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        self.breaker = CircuitBreaker(clock)
        self._clear_stats()

    # -- contatori
    def _clear_stats(self) -> None:
        self.attempts = 0                               # chiamate HTTP partite
        self.successes = 0
        self.errors_by_reason: dict[str, int] = {}      # errori delle chiamate partite
        self.skipped_by_reason: dict[str, int] = {}     # chiamate non partite (disattivato, chiave, interruttore, privacy)
        self.latencies: deque[int] = deque(maxlen=LATENCY_WINDOW)
        self.input_tokens = 0
        self.last_error: dict[str, Any] | None = None   # {"reason", "detail", "ts"}

    def reset_stats(self) -> None:
        with self._lock:
            self._clear_stats()
        self.breaker.reset()

    def snapshot(self, settings: Settings) -> dict[str, Any]:
        with self._lock:
            lat = sorted(self.latencies)
            return {
                "enabled": bool(settings.DECISION_ENABLED),
                "configured": bool(settings.GEMINI_API_KEY),      # solo «c'è una chiave»: mai la chiave
                "model": settings.DECISION_MODEL,
                "attempts": self.attempts, "successes": self.successes,
                "errors_by_reason": dict(self.errors_by_reason), "skipped_by_reason": dict(self.skipped_by_reason),
                "latency_ms": {"p50": _percentile(lat, 0.5), "p95": _percentile(lat, 0.95), "samples": len(lat)},
                "input_tokens": self.input_tokens,
                "last_error": dict(self.last_error) if self.last_error else None,
                "breaker": self.breaker.snapshot(),
            }

    def _skip(self, reason: str) -> DecisionResult:
        with self._lock:
            self.skipped_by_reason[reason] = self.skipped_by_reason.get(reason, 0) + 1
        return DecisionResult(ok=False, reason=reason)

    def _fail(self, reason: str, settings: Settings, started: float, *, status: int | None = None, detail: str | None = None) -> DecisionResult:
        latency = int((time.perf_counter() - started) * 1000)
        with self._lock:
            self.errors_by_reason[reason] = self.errors_by_reason.get(reason, 0) + 1
            self.last_error = {"reason": reason, "detail": detail, "ts": time.time()}
        self.breaker.failure(settings.DECISION_BREAKER_FAILURES, settings.DECISION_BREAKER_COOLDOWN_S)
        # Solo codice e stato: mai il corpo della richiesta, mai la chiave.
        logger.warning("Decision 1: chiamata non riuscita (%s%s): si usa l'euristica", reason, f", HTTP {status}" if status else "")
        return DecisionResult(ok=False, reason=reason, latency_ms=latency, http_status=status, detail=detail)

    # -- connessione
    def _client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._http is None or self._http_loop is not loop:
            self._http = httpx.AsyncClient(
                transport=self._transport, limits=httpx.Limits(max_connections=10, max_keepalive_connections=4),
                timeout=httpx.Timeout(10.0),   # il tetto vero è `asyncio.wait_for(DECISION_TIMEOUT_S)` attorno a tutta la chiamata
            )
            self._http_loop = loop
        return self._http

    async def aclose(self) -> None:
        http, self._http = self._http, None
        if http is not None:
            try:
                await http.aclose()
            except Exception:  # noqa: BLE001 — chiusura best-effort
                pass

    # -- chiamata
    async def ask(self, settings: Settings, text: str, questions: dict[str, dict[str, Any]], *, bypass_breaker: bool = False,
                  context: str | None = None, allow_privacy: frozenset[str] = frozenset(), skip_privacy: bool = False) -> DecisionResult:
        """Pone `questions` su `text`. `context` è una riga generata dal server (solo sì/no, mai dati dell'utente), anteposta al testo e
        NON tagliata né filtrata: il filtro privacy e il taglio riguardano solo il messaggio. `allow_privacy`: codici privacy che questa chiamata
        accetta per eccezione (`powershell` per il NOME di un cmdlet nel blocco 10.5b; nel router, a richiesta, le categorie morbide `SOFT_PRIVACY`);
        segreti, chiavi, `.env`, cartelle segrete e materiale SSH restano sempre bloccati, anche se nello stesso testo c'è un codice ammesso. Non solleva (tranne `ValueError` per domande mal descritte, errore di programmazione)."""
        check_questions(questions)
        if not settings.DECISION_ENABLED:
            return self._skip(DISABLED)
        if not settings.GEMINI_API_KEY:
            return self._skip(NO_KEY)
        payload_text = text.strip()[: settings.DECISION_MAX_INPUT_CHARS]
        if not payload_text:
            return self._skip(EMPTY)   # niente da valutare: non è un errore del servizio
        if not skip_privacy and privacy_block_reason(payload_text, allow_privacy) is not None:
            return self._skip(PRIVACY)
        if context:
            payload_text = f"{context}\n{payload_text}"
        if not bypass_breaker and not self.breaker.allow():
            return self._skip(BREAKER_OPEN)

        with self._lock:
            self.attempts += 1
        started = time.perf_counter()
        try:
            return await self._call(settings, payload_text, questions, started)
        except asyncio.CancelledError:
            self.breaker.abort_probe()
            raise
        except Exception as exc:  # noqa: BLE001 — il client non deve mai far fallire la chat
            return self._fail(INTERNAL, settings, started, detail=type(exc).__name__)

    async def _call(self, settings: Settings, text: str, questions: dict[str, dict[str, Any]], started: float) -> DecisionResult:
        url = f"{settings.DECISION_BASE_URL}/decisions"
        headers = {"x-goog-api-key": settings.GEMINI_API_KEY, "Content-Type": "application/json"}
        body = {"model": settings.DECISION_MODEL, "input": text, "questions": questions}
        try:
            response = await asyncio.wait_for(self._client().post(url, headers=headers, json=body), timeout=settings.DECISION_TIMEOUT_S)
        except (asyncio.TimeoutError, httpx.TimeoutException):
            return self._fail(TIMEOUT, settings, started)
        except httpx.HTTPError as exc:
            return self._fail(NETWORK, settings, started, detail=type(exc).__name__)

        status = response.status_code
        if status != 200:
            return self._http_failure(response, settings, started)
        try:
            data = response.json()
        except ValueError:
            return self._fail(INVALID, settings, started, status=status, detail="JSON illeggibile")
        answers = parse_answers(questions, data)
        if answers is None:
            return self._fail(INVALID, settings, started, status=status, detail="forma della risposta inattesa")

        latency = int((time.perf_counter() - started) * 1000)
        usage = data.get("usage") if isinstance(data, dict) else None
        tokens = usage.get("total_tokens") if isinstance(usage, dict) and _is_number(usage.get("total_tokens")) else None
        with self._lock:
            self.successes += 1
            self.latencies.append(latency)
            if tokens is not None:
                self.input_tokens += int(tokens)
        self.breaker.success()
        return DecisionResult(ok=True, answers=answers, latency_ms=latency, tokens=int(tokens) if tokens is not None else None, http_status=status)

    def _http_failure(self, response: httpx.Response, settings: Settings, started: float) -> DecisionResult:
        status = response.status_code
        code, message, key_invalid = "", "", False
        try:
            err = response.json().get("error")
            if isinstance(err, dict):
                code, message = str(err.get("code") or ""), str(err.get("message") or "")
                details = err.get("details")
                if isinstance(details, list):
                    key_invalid = any(isinstance(d, dict) and d.get("reason") == "API_KEY_INVALID" for d in details)
        except (ValueError, AttributeError):
            pass
        # Verificato con la sonda: Google risponde a una chiave non valida con HTTP 400 + API_KEY_INVALID (non 401/403).
        if status == 400 and (key_invalid or "api key not valid" in message.lower()):
            reason = AUTH
        elif status == 429:
            reason = RATE_LIMITED
        elif status in (401, 403):
            reason = AUTH
        elif status == 404:
            reason = NOT_FOUND
        elif status == 400 and (code.lower() == "safety" or "safety" in message.lower()):
            reason = SAFETY
        elif 400 <= status < 500:
            reason = BAD_REQUEST
        elif status >= 500:
            reason = SERVER_ERROR
        else:
            reason = HTTP_ERROR
        detail = ": ".join(x for x in (code, message) if x)[:MAX_DETAIL_CHARS] or None
        if detail and settings.GEMINI_API_KEY:
            detail = detail.replace(settings.GEMINI_API_KEY, "***")
        return self._fail(reason, settings, started, status=status, detail=detail)


_client: DecisionClient | None = None


def get_decision_client() -> DecisionClient:
    """Il client del processo (sostituibile nei test con `app.dependency_overrides`)."""
    global _client
    if _client is None:
        _client = DecisionClient()
    return _client
