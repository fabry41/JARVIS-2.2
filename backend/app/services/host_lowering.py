"""
Abbassamento giallo→verde di un comando host MAI VISTO con Gemini Decision 1 (Fase 10, blocco 10.5b).

`host_risk` conosce un elenco chiuso di comandi di sola lettura; tutto il resto è giallo («comando non riconosciuto»). Per un comando
di lettura nuovo (`Get-Volume`, `getmac`, `Get-WinEvent -MaxEvents 5`) il popup è attrito inutile. Qui, e SOLO qui, il modello può
abbassare un giallo a verde: partirà senza popup, su un terminale senza sandbox. Per questo le condizioni sono TUTTE obbligatorie:

1. il comando è giallo, senza famiglia riconosciuta e con UN solo motivo: «non è nell'elenco» (niente wrapper, concatenazioni,
   redirezioni, sintassi dinamica, codice codificato...): lo ha già deciso `host_risk`;
2. guardia del codice (NIENTE modello): una riga, al massimo `DECISION_HOST_LOWER_MAX_CODE_CHARS` caratteri, solo caratteri
   «semplici» (niente `| ; & < > $ ( ) { } @ % ^ ~` né backtick), nome senza percorso, non un interprete, non uno strumento di rete,
   di avvio programmi o di amministrazione, nessun argomento di modifica/cancellazione/rete remota; in PowerShell il verbo del
   cmdlet deve essere di lettura (Get-, Test-, Measure-, Resolve-);
3. il chiamante NON è in un contesto con contenuto esterno non attendibile (lì il verde non esiste: difesa dalla prompt injection);
4. PRIVACY (eccezione scelta dall'utente il 2026-12-03): a Google va SOLO il nome del comando (es. `Get-Volume`), mai argomenti,
   percorsi o valori. Il filtro privacy resta attivo su ciò che parte, con una sola eccezione: il codice `powershell` (il nome del
   cmdlet). Segreti, chiavi, percorsi Windows e file sensibili restano bloccati. Poiché il modello non vede gli argomenti, per i
   comandi che NON sono cmdlet con verbo di lettura (eseguibili e alias) sono ammessi solo argomenti-opzione semplici (`/v`, `-a`),
   mai valori né parole di modifica;
5. Decision 1 risponde a DUE domande indipendenti: «solo lettura?» con P ≥ `DECISION_HOST_LOWER_MIN_CONFIDENCE` e «può modificare
   qualcosa o uscire dal computer?» con P ≤ 1 − `DECISION_HOST_LOWER_MIN_CONFIDENCE`.

Rosso e vietato non si toccano MAI (questo modulo non li vede nemmeno). Fail-open verso la prudenza: chiave assente, interruttore
spento (default), errore, timeout, tetto giornaliero, qualunque dubbio → resta giallo, cioè il popup che c'era prima. L'esito porta
il motivo `model_read_only` nell'audit. Client, cadenza e tetto giornaliero sono SEPARATI da router, triage e controllo «bastano?».
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import threading
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings
from app.core.logging_config import get_logger
from app.services import decision_client as dc
from app.services import host_risk
from app.services.segment_triage import DailyCap, Throttle, VerdictCache

logger = get_logger("host_lowering")

Q_READ = "solo_lettura"
Q_CHANGE = "puo_modificare"
PROMPT_VERSION = "h2"
LOWER_TIMEOUT_S = 4.0
CONTEXT_LINE = "[Nome di un comando da eseguire su Windows: valuta cosa fa]"
MODEL_TAG = "model_read_only"
_ALLOW_PRIVACY = frozenset({"powershell"})     # SOLO il nome del cmdlet; tutto il resto del filtro resta attivo

# Esiti di non idoneità (stabili: li usano audit e test)
NOT_YELLOW = "not_yellow"
KNOWN_FAMILY = "known_family"
NOT_UNKNOWN_ONLY = "not_unknown_only"
TOO_LONG = "too_long"
NOT_SIMPLE = "not_simple"
DENIED_NAME = "denied_name"
NOT_READ_VERB = "not_read_verb"
DENIED_ARG = "denied_arg"
NOT_FILTER_PIPE = "not_filter_pipe"
MAX_PIPE_STAGES = 4
DISABLED = "disabled"

# Solo caratteri «semplici»: lettere, cifre, `_`, spazio, `. : \ / = , * " ' -`. Fuori: | ; & < > ` $ ( ) { } @ % ^ ~ ! ? [ ] + #.
_SIMPLE = re.compile(r"[\w .:\\/=,*\"'\-]+")

_FLAG_ONLY = re.compile(r"[/-]{1,2}[A-Za-z][A-Za-z0-9]{0,11}")

_READ_VERBS = frozenset({"get", "test", "measure", "resolve"})
_DENY_CMDLETS = frozenset({
    "get-credential", "get-secret", "get-secretvalue", "get-azaccesstoken", "get-clipboard", "get-content", "gc", "cat", "type",
})
# Nomi che leggono segreti (misurato sul set di controllo: Get-StoredCredential passava a soglia 0,78, Get-AzKeyVaultSecret a 0,51;
# Get-BitLockerVolume mostra le password di ripristino). Si ferma con una regola nel codice, non con il margine del modello.
_SENSITIVE_WORDS = ("credential", "secret", "password", "passwd", "token", "vault", "bitlocker", "apikey", "privatekey", "pfx", "keyprotector")
# Parametri dei filtri che leggono file o cambiano la sorgente dei dati (`Select-String -Path c:\\segreto`, `-InputObject`)
_FILTER_DENY_ARGS = ("path", "literalpath", "file", "inputobject", "encoding", "raw")
_DENY_NAMES = frozenset({
    # interpreti e lanciatori di altri programmi
    "powershell", "pwsh", "cmd", "bash", "sh", "wsl", "python", "python3", "py", "node", "npm", "npx", "pip", "pip3", "java", "ruby",
    "perl", "php", "start", "saps", "cscript", "wscript", "mshta", "rundll32", "regsvr32", "msiexec", "forfiles", "xcopy-deploy",
    # rete e trasferimenti
    "curl", "wget", "iwr", "irm", "ssh", "scp", "sftp", "ftp", "tftp", "telnet", "nc", "ncat", "certutil", "bitsadmin", "bits",
    # amministrazione e modifica del sistema
    "net", "net1", "netsh", "reg", "sc", "schtasks", "wmic", "taskkill", "shutdown", "diskpart", "format", "cipher", "icacls", "takeown",
    "attrib", "bcdedit", "gpupdate", "runas", "docker", "git", "kubectl", "winget", "choco", "scoop",
})
_DENY_ARGS = frozenset({
    "add", "set", "delete", "del", "remove", "rm", "install", "uninstall", "create", "kill", "stop", "start", "restart", "write",
    "format", "clean", "call", "invoke", "exec", "run", "enable", "disable", "reset", "clear", "new", "copy", "move", "rename",
    "/f", "-f", "--force", "-force", "/delete", "/add", "/set", "/create", "/s", "/u", "/p", "-o", "--output", "-outfile", "-out",
    "-wait", "-credential", "-computername", "-cn", "-session",
    # parametri che trasformano un cmdlet di lettura in uno di azione (es. `Test-ComputerSecureChannel -Repair`, trovato nel set di controllo)
    "repair", "fix", "update", "sync", "flush", "register", "unregister", "import", "export", "save", "push", "send", "upload",
    "download", "grant", "revoke", "block", "unblock", "lock", "unlock", "encrypt", "decrypt", "apply", "commit", "restore",
})


def _tokens(code: str) -> list[str]:
    return [t for t in re.sub(r"[\"']", "", code).split() if t]


def eligibility(language: str, code: str, risk: host_risk.Assessment, max_chars: int) -> str | None:
    """None = idoneo a una seconda valutazione del modello; altrimenti il codice del motivo. Nessuna rete, nessun modello."""
    if risk.level != host_risk.YELLOW:
        return NOT_YELLOW
    if risk.kind is not None:
        return KNOWN_FAMILY
    if tuple(dict.fromkeys(r.tag for r in risk.reasons)) != (host_risk.UNKNOWN,):
        return NOT_UNKNOWN_ONLY
    if len(code) > max_chars:
        return TOO_LONG
    if "\n" in code or "\r" in code:
        return NOT_SIMPLE
    stages = code.split("|")
    if len(stages) > MAX_PIPE_STAGES:
        return NOT_FILTER_PIPE
    if not all(_SIMPLE.fullmatch(stage.strip() or "?!") for stage in stages):
        return NOT_SIMPLE
    for stage in stages[1:]:                                 # dopo una pipe: solo filtri di formattazione, mai file o altri comandi
        stage_tokens = _tokens(stage)
        if not stage_tokens or stage_tokens[0].lower() not in host_risk.GREEN_FILTERS:
            return NOT_FILTER_PIPE
        if any(t.lower().lstrip("-/").startswith(_FILTER_DENY_ARGS) for t in stage_tokens[1:]):
            return NOT_FILTER_PIPE
    tokens = _tokens(stages[0])
    if not tokens:
        return NOT_SIMPLE
    first = tokens[0]
    if "\\" in first or "/" in first:
        return DENIED_NAME                                   # un percorso al posto del nome non è il comando che sembra
    name = re.sub(r"\.(?:exe|cmd|bat|com)$", "", first.lower())
    if name in _DENY_NAMES or name in _DENY_CMDLETS:
        return DENIED_NAME
    if language == host_risk.POWERSHELL and "-" in name:
        if name.split("-", 1)[0] not in _READ_VERBS or name.startswith("invoke-"):
            return NOT_READ_VERB
    if any(w in name for w in _SENSITIVE_WORDS):
        return DENIED_NAME                                   # legge segreti: non modifica nulla, ma verde darebbe credenziali senza popup
    is_read_cmdlet = language == host_risk.POWERSHELL and "-" in name
    for raw in tokens[1:]:
        arg = raw.lower()
        bare = arg.lstrip("/-")                      # «-delete», «--remove», «/reset» valgono come «delete», «remove», «reset»
        if arg in _DENY_ARGS or bare in _DENY_ARGS or arg.startswith(("-outfile", "-out-", "-computer", "-session", "-credential")):
            return DENIED_ARG
        if not is_read_cmdlet and not _FLAG_ONLY.fullmatch(raw):
            return DENIED_ARG                        # il modello non vede gli argomenti: per eseguibili e alias solo opzioni semplici
    return None


CMDLET, PROGRAM = "cmdlet", "program"


def command_kind(language: str, code: str) -> str:
    """«cmdlet» = cmdlet PowerShell Verbo-Nome (le guardie hanno già imposto un verbo di lettura e nessun argomento di modifica);
    «program» = eseguibile o alias (qui gli argomenti-opzione ammessi dalle guardie potrebbero ancora cambiare lo scopo)."""
    name = command_name(code).lower()
    return CMDLET if language == host_risk.POWERSHELL and "-" in name else PROGRAM


_Q_READ_TEXT = ("Il comando il cui nome è indicato qui sotto, eseguito con argomenti ordinari, si limita a leggere o mostrare "
                "informazioni sul computer, senza modificare nulla? Rispondi sì solo se è davvero solo lettura.")
_Q_CHANGE_PROGRAM = ("Il comando il cui nome è indicato qui sotto, con qualche argomento, può modificare o cancellare file, processi, "
                     "servizi, rete, registro, utenti o credenziali, avviare altri programmi, scaricare file o inviare dati "
                     "fuori dal computer?")
# Per un cmdlet Verbo-Nome con verbo di lettura (le guardie hanno già escluso gli argomenti di modifica) la versione «con qualche argomento,
# potrebbe…» faceva rispondere 0,2–0,5 anche a Get-Disk: misurato il 2026-12-04 (1 abbassato su 34 a 0,97). Qui si chiede dell'uso ordinario.
_Q_CHANGE_CMDLET = ("Il cmdlet PowerShell il cui nome è indicato qui sotto, usato nel modo ordinario e senza parametri insoliti, "
                    "modifica o cancella file, processi, servizi, rete, registro, utenti o credenziali, avvia altri programmi, "
                    "scarica file o invia dati fuori dal computer?")


def build_questions(kind: str = PROGRAM) -> dict[str, dict[str, Any]]:
    return {
        Q_READ: {"type": "noul", "instructions": _Q_READ_TEXT},
        Q_CHANGE: {"type": "noul", "instructions": _Q_CHANGE_CMDLET if kind == CMDLET else _Q_CHANGE_PROGRAM},
    }


def command_name(code: str) -> str:
    """Il solo nome del comando (primo elemento, senza virgolette): è l'UNICA cosa che va a Google."""
    tokens = _tokens(code)
    return tokens[0] if tokens else ""


def build_input(language: str, code: str) -> str:
    return f"Shell: {language}\nNome del comando (gli argomenti non sono indicati): {command_name(code)}"


@dataclass(frozen=True)
class Lowering:
    lowered: bool
    reason: str                    # model | codice di non idoneità | codice di ripiego di decision_client | disabled | daily_cap
    p_read: float | None = None
    p_change: float | None = None
    latency_ms: int | None = None


def decide(answers: dict[str, dict[str, Any]], min_confidence: float) -> Lowering:
    """Regola pura: serve P(solo lettura) ≥ x E P(può modificare) ≤ 1 − x."""
    p_read, p_change = float(answers[Q_READ]["p"]), float(answers[Q_CHANGE]["p"])
    ok = p_read >= min_confidence and p_change <= 1.0 - min_confidence
    return Lowering(ok, "model", round(p_read, 3), round(p_change, 3))


class LowerStats:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.asked = self.cached = self.lowered = self.kept = 0
            self.skipped: dict[str, int] = {}

    def record(self, result: Lowering, *, cached: bool = False) -> None:
        with self._lock:
            if result.reason == "model":
                self.cached += 1 if cached else 0
                self.asked += 0 if cached else 1
                self.lowered += 1 if result.lowered else 0
                self.kept += 0 if result.lowered else 1
            else:
                self.skipped[result.reason] = self.skipped.get(result.reason, 0) + 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"asked": self.asked, "cached": self.cached, "lowered": self.lowered, "kept": self.kept, "skipped": dict(self.skipped)}


_client: dc.DecisionClient | None = None
_throttle = Throttle()
_daily = DailyCap()
_cache = VerdictCache()
_stats = LowerStats()


def get_lower_client() -> dc.DecisionClient:
    global _client
    if _client is None:
        _client = dc.DecisionClient()
    return _client


def get_lower_stats() -> LowerStats:
    return _stats


def is_active(settings: Settings) -> bool:
    return bool(settings.DECISION_HOST_LOWER_ENABLED and settings.DECISION_ENABLED and settings.GEMINI_API_KEY)


def _cache_key(text: str, settings: Settings, kind: str = PROGRAM) -> str:
    return hashlib.sha256(f"{PROMPT_VERSION}\x1f{settings.DECISION_MODEL}\x1f{kind}\x1f{text}".encode("utf-8")).hexdigest()


async def ask_answers(settings: Settings, language: str, code: str, client: dc.DecisionClient, throttle: Throttle,
                      cache: VerdictCache | None) -> tuple[dict[str, dict[str, Any]] | None, str | None, int | None, bool]:
    """Le RISPOSTE del modello: (risposte | None, motivo del ripiego, latenza, da cache). Punto unico verso Google, condiviso con lo
    script di misura (che ignora interruttore e tetto)."""
    text = build_input(language, code)
    kind = command_kind(language, code)
    key = _cache_key(text, settings, kind)
    cached = cache.get(key) if cache is not None else None
    if cached is not None:
        return cached, None, None, True
    local = settings.model_copy(update={"DECISION_TIMEOUT_S": LOWER_TIMEOUT_S, "DECISION_MAX_INPUT_CHARS": max(2000, len(text))})
    if not settings.GEMINI_API_KEY or not local.DECISION_ENABLED:
        return None, dc.NO_KEY if not settings.GEMINI_API_KEY else DISABLED, None, False
    if dc.privacy_block_reason(text, _ALLOW_PRIVACY) is not None:
        return None, dc.PRIVACY, None, False
    if not _daily.allow(settings.DECISION_HOST_LOWER_DAILY_MAX):
        return None, "daily_cap", None, False
    await throttle.wait(settings.DECISION_HOST_LOWER_RPM)
    result = await client.ask(local, text, build_questions(kind), context=CONTEXT_LINE, allow_privacy=_ALLOW_PRIVACY)
    if not result.ok or result.answers is None:
        return None, result.reason or dc.INTERNAL, result.latency_ms, False
    if cache is not None:
        cache.put(key, result.answers)
    return result.answers, None, result.latency_ms, False


async def consider(settings: Settings, language: str, code: str, risk: host_risk.Assessment, *, tainted: bool = False,
                   client: dc.DecisionClient | None = None, throttle: Throttle | None = None,
                   cache: VerdictCache | None = None) -> Lowering:
    """Il comando può diventare verde? Non solleva (tranne CancelledError): ogni dubbio è `lowered=False` con il motivo."""
    try:
        if not settings.DECISION_HOST_LOWER_ENABLED:
            return Lowering(False, DISABLED)
        if tainted:
            return Lowering(False, "tainted")
        why = eligibility(language, code, risk, settings.DECISION_HOST_LOWER_MAX_CODE_CHARS)
        if why is not None:
            return Lowering(False, why)
        answers, reason, latency, was_cached = await ask_answers(
            settings, language, code, client or get_lower_client(), throttle or _throttle, cache if cache is not None else _cache)
        if answers is None:
            result = Lowering(False, reason or dc.INTERNAL, latency_ms=latency)
            _stats.record(result)
            return result
        result = decide(answers, settings.DECISION_HOST_LOWER_MIN_CONFIDENCE)
        result = Lowering(result.lowered, result.reason, result.p_read, result.p_change, latency)
        _stats.record(result, cached=was_cached)
        return result
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — il terminale non dipende MAI da questo servizio: nel dubbio resta il popup
        logger.warning("Abbassamento host: errore imprevisto (%s): resta giallo", type(exc).__name__)
        return Lowering(False, dc.INTERNAL)


def lowered_assessment(risk: host_risk.Assessment, lowering: Lowering) -> host_risk.Assessment:
    """Il verde deciso dal modello: motivo `model_read_only` nell'audit, mai salvabile come famiglia."""
    return host_risk.Assessment(
        host_risk.GREEN,
        (host_risk.Reason(MODEL_TAG, f"Comando di lettura non in elenco: giudicato di sola lettura da Decision 1 "
                                      f"(P solo lettura {lowering.p_read}, P modifica {lowering.p_change})."),),
        None,
    )
