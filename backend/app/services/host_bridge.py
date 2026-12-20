"""
Host-Bridge: collegamento SSH dal container JARVIS all'host Windows (Fase 8, Blocco 8.1).

Questo modulo contiene il collegamento, la diagnostica (Blocco 8.1) e il livello di ESECUZIONE dei comandi
(Blocco 8.2: `run`). Il tool `host_terminal_run` dell'agente, con valutazione del rischio, approvazione e audit,
arriva nel Blocco 8.3: finché non c'è, `run` non è raggiungibile dall'agente (solo dal `selftest` con comandi fissi).

Principi di sicurezza (fail-closed):
- **Nessuna fiducia al primo contatto**: la chiave dell'host va verificata contro un file `known_hosts` fornito
  dall'utente. Non si passa MAI `known_hosts=None` ad asyncssh (disattiverebbe il controllo): se il file manca o è
  vuoto la connessione non parte.
- **Solo chiave Ed25519**: niente password, niente tastiera interattiva, niente ssh-agent, niente `~/.ssh/config`.
- **Passphrase opzionale ma consigliata**: sta nell'ambiente del backend (non leggibile dal sandbox del terminale).
- La chiave privata non viene mai scritta altrove, né mostrata, né registrata nei log: gli endpoint espongono solo
  l'impronta pubblica (SHA256) e problemi in linguaggio semplice.
- Configurato = `HOST_BRIDGE_USER` non vuoto. Altrimenti nessun tentativo di connessione, mai.

Il kill switch `host_terminal` NON è controllato qui: lo applica chi chiama (endpoint, `ToolRuntime.call`). Qui c'è
la sola eccezione voluta: `status()` esegue DNS e un `connect` TCP senza scambiare dati (serve a diagnosticare
PRIMA di sbloccare); la connessione SSH vera passa solo da `check()`/`connect()`.
"""
from __future__ import annotations

import asyncio
import base64
import codecs
import os
import re
import secrets
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import asyncssh

from app.core.config import Settings
from app.core.logging_config import get_logger

logger = get_logger("host_bridge")

ED25519 = "ssh-ed25519"
_MAX_KEY_BYTES = 64 * 1024        # una chiave Ed25519 sta in poche centinaia di byte: oltre è un file sbagliato
_OPENSSH_MAGIC = b"openssh-key-v1\x00"

# Codici stabili (li usano API, audit e frontend).
NOT_CONFIGURED = "not_configured"
KEY_MISSING = "key_missing"
KEY_UNREADABLE = "key_unreadable"
KEY_INVALID = "key_invalid"
KEY_NOT_ED25519 = "key_not_ed25519"
KEY_NEEDS_PASSPHRASE = "key_needs_passphrase"
KEY_WRONG_PASSPHRASE = "key_wrong_passphrase"
KEY_WORLD_READABLE = "key_world_readable"
KNOWN_HOSTS_MISSING = "known_hosts_missing"
KNOWN_HOSTS_EMPTY = "known_hosts_empty"
DNS_FAILED = "dns_failed"
TCP_UNREACHABLE = "tcp_unreachable"
HOST_KEY_MISMATCH = "host_key_mismatch"
AUTH_FAILED = "auth_failed"
CONNECTION_FAILED = "connection_failed"
TIMEOUT = "timeout"
BAD_LANGUAGE = "bad_language"
BAD_CODE = "bad_code"
CODE_TOO_LONG = "code_too_long"
COMMAND_TOO_LONG = "command_too_long"
BUSY = "busy"

# Errori di richiesta (il comando non è accettabile): l'API li dà come 422/409, mai come guasto dell'host.
REQUEST_ERRORS = frozenset({BAD_LANGUAGE, BAD_CODE, CODE_TOO_LONG, COMMAND_TOO_LONG, BUSY})

# Errori di configurazione locale (si risolvono sul computer dell'utente, non sull'host): l'API li dà come 409.
CONFIG_ERRORS = frozenset({
    NOT_CONFIGURED, KEY_MISSING, KEY_UNREADABLE, KEY_INVALID, KEY_NOT_ED25519, KEY_NEEDS_PASSPHRASE,
    KEY_WRONG_PASSPHRASE, KNOWN_HOSTS_MISSING, KNOWN_HOSTS_EMPTY,
})


class HostBridgeError(Exception):
    """Collegamento non riuscito. `code` è stabile, `message` è per l'utente (mai dati segreti)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class KeyInfo:
    """Esito dell'ispezione della chiave privata. Mai il contenuto: solo ciò che è pubblico o diagnostico."""

    exists: bool = False
    readable: bool = False
    encrypted: bool | None = None       # None = non determinabile
    algorithm: str | None = None
    fingerprint: str | None = None      # SHA256 della chiave PUBBLICA (quella da mettere in authorized_keys)
    world_readable: bool | None = None  # None = non applicabile (permessi non significativi)
    problem: str | None = None          # codice del problema, se c'è


def _is_encrypted(data: bytes) -> bool | None:
    """True se il file della chiave è cifrato. Riconosce il formato OpenSSH e il PEM classico; altrimenti None."""
    text = data.strip()
    if text.startswith(b"-----BEGIN OPENSSH PRIVATE KEY-----"):
        try:
            body = b"".join(text.splitlines()[1:-1])
            raw = base64.b64decode(body, validate=False)
        except (ValueError, TypeError):
            return None
        if not raw.startswith(_OPENSSH_MAGIC):
            return None
        pos = len(_OPENSSH_MAGIC)
        if len(raw) < pos + 4:
            return None
        size = int.from_bytes(raw[pos:pos + 4], "big")
        cipher = raw[pos + 4:pos + 4 + size]
        if len(cipher) != size or size == 0:
            return None
        return cipher != b"none"
    if text.startswith(b"-----BEGIN"):
        return b"ENCRYPTED" in text.splitlines()[0] or b"Proc-Type: 4,ENCRYPTED" in text
    return None


def _world_readable(path: str) -> bool | None:
    """True se «altri» possono leggere il file (il sandbox del terminale gira come utente «altro»)."""
    try:
        mode = os.stat(path).st_mode
    except OSError:
        return None
    return bool(mode & 0o004)


def inspect_key(path: str, passphrase: str) -> tuple[KeyInfo, asyncssh.SSHKey | None]:
    """
    Legge e valida la chiave. Restituisce (info, chiave): la chiave decifrata è restituita SOLO perché chi connette
    possa usarla subito e scartarla; `status()` la butta via. Bloccante (la derivazione della passphrase costa
    qualche centinaio di ms): da chiamare con `asyncio.to_thread`.
    """
    if not os.path.isfile(path):
        return KeyInfo(problem=KEY_MISSING), None
    try:
        with open(path, "rb") as fh:
            data = fh.read(_MAX_KEY_BYTES + 1)
    except OSError:
        return KeyInfo(exists=True, problem=KEY_UNREADABLE), None
    world = _world_readable(path)
    if len(data) > _MAX_KEY_BYTES:
        return KeyInfo(exists=True, readable=True, world_readable=world, problem=KEY_INVALID), None
    encrypted = _is_encrypted(data)
    if encrypted and not passphrase:
        return KeyInfo(exists=True, readable=True, encrypted=True, world_readable=world, problem=KEY_NEEDS_PASSPHRASE), None
    try:
        key = asyncssh.import_private_key(data, passphrase or None)
    except asyncssh.KeyEncryptionError:
        return KeyInfo(exists=True, readable=True, encrypted=True, world_readable=world, problem=KEY_WRONG_PASSPHRASE), None
    except asyncssh.KeyImportError as exc:
        # Una chiave cifrata di formato non riconosciuto ricade qui: si distingue dal testo dell'errore di asyncssh.
        needs = "passphrase" in str(exc).lower() and not passphrase
        return (
            KeyInfo(exists=True, readable=True, encrypted=True if needs else encrypted, world_readable=world,
                    problem=KEY_NEEDS_PASSPHRASE if needs else KEY_INVALID),
            None,
        )
    except (ValueError, TypeError):
        return KeyInfo(exists=True, readable=True, encrypted=encrypted, world_readable=world, problem=KEY_INVALID), None
    algorithm = key.get_algorithm()
    fingerprint = key.get_fingerprint()
    if algorithm != ED25519:
        return (
            KeyInfo(exists=True, readable=True, encrypted=encrypted, algorithm=algorithm, world_readable=world,
                    problem=KEY_NOT_ED25519),
            None,
        )
    info = KeyInfo(
        exists=True, readable=True, encrypted=bool(encrypted), algorithm=algorithm, fingerprint=fingerprint,
        world_readable=world,
    )
    return info, key


def inspect_known_hosts(path: str) -> dict[str, Any]:
    """Il file `known_hosts` esiste e contiene almeno una voce valida (non vuota, non solo commenti)?"""
    if not os.path.isfile(path):
        return {"exists": False, "entries": 0, "problem": KNOWN_HOSTS_MISSING}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = [ln.strip() for ln in fh.read(_MAX_KEY_BYTES).splitlines()]
    except OSError:
        return {"exists": True, "entries": 0, "problem": KNOWN_HOSTS_MISSING}
    entries = sum(1 for ln in lines if ln and not ln.startswith("#"))
    return {"exists": True, "entries": entries, "problem": None if entries else KNOWN_HOSTS_EMPTY}


_PROBLEM_TEXT: dict[str, tuple[str, str]] = {
    NOT_CONFIGURED: ("error", "Il bridge non è configurato: imposta HOST_BRIDGE_USER nel file .env e riavvia il backend."),
    KEY_MISSING: ("error", "La chiave privata non c'è: esegui lo script setup-host-bridge.ps1 sull'host Windows e controlla il volume secrets nel docker-compose."),
    KEY_UNREADABLE: ("error", "La chiave privata esiste ma il backend non può leggerla."),
    KEY_INVALID: ("error", "Il file della chiave privata non è valido."),
    KEY_NOT_ED25519: ("error", "La chiave non è Ed25519: il bridge accetta solo chiavi Ed25519."),
    KEY_NEEDS_PASSPHRASE: ("error", "La chiave è protetta da passphrase ma HOST_BRIDGE_KEY_PASSPHRASE è vuota nel file .env."),
    KEY_WRONG_PASSPHRASE: ("error", "La passphrase in HOST_BRIDGE_KEY_PASSPHRASE non è quella della chiave."),
    KEY_WORLD_READABLE: (
        "warning",
        "Il file della chiave è leggibile da tutti gli utenti del container (succede con le cartelle Windows montate): "
        "senza passphrase, il terminale sandbox potrebbe leggerlo. Rigenera la chiave con passphrase (è l'opzione di base dello script).",
    ),
    KNOWN_HOSTS_MISSING: ("error", "Manca il file known_hosts con l'impronta dell'host: senza, la connessione non parte (nessuna fiducia al primo contatto)."),
    KNOWN_HOSTS_EMPTY: ("error", "Il file known_hosts è vuoto."),
    DNS_FAILED: ("error", "Il nome dell'host non si risolve dal container: con Docker Desktop host.docker.internal funziona da solo; su altri motori serve extra_hosts nel docker-compose."),
    TCP_UNREACHABLE: ("error", "Nessuna risposta sulla porta SSH dell'host: il servizio «OpenSSH SSH Server» di Windows è avviato e il firewall consente la porta?"),
}


def _problem(code: str) -> dict[str, str]:
    severity, message = _PROBLEM_TEXT[code]
    return {"code": code, "severity": severity, "message": message}


# ---------------------------------------------------------------------------------- esecuzione (Blocco 8.2)

LANG_POWERSHELL = "powershell"
LANG_CMD = "cmd"
LANGUAGES = (LANG_POWERSHELL, LANG_CMD)
MAX_COMMAND_LINE = 8000          # Windows: ~8191 caratteri per la riga di comando di cmd.exe, che sshd usa di base
MAX_CONCURRENT_RUNS = 2
OVERFLOW_FACTOR = 8              # oltre limite×8 di output il comando è «fuori controllo» e la connessione si chiude

# PowerShell: niente barra di avanzamento (sporcherebbe stderr), output in UTF-8 SENZA BOM (la console italiana userebbe
# la codepage 850 e storpierebbe gli accenti). Il try/catch evita l'errore «handle non valido» senza console.
_PS_PREFIX = (
    "$ProgressPreference='SilentlyContinue';$ErrorActionPreference='Continue';"
    "try{$__u=New-Object System.Text.UTF8Encoding($false);[Console]::OutputEncoding=$__u;$OutputEncoding=$__u}catch{}\n"
)
# Codice di uscita fedele: l'ultimo comando nativo se ne ha uno diverso da 0, altrimenti 1 se l'ultima istruzione è fallita.
_PS_SUFFIX = "\n$__ok=$?;$__rc=$LASTEXITCODE;if($__rc){exit $__rc};if(-not $__ok){exit 1}"
_POWERSHELL_HEAD = "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -OutputFormat Text -EncodedCommand "
_BASE64_ONLY = re.compile(r"^[A-Za-z0-9+/=]+$")


RUN_MARKER = "JARVIS_RUN="
_RUN_ID = re.compile(r"[0-9a-f]{16}")
KILL_TIMEOUT_S = 15

# Script (eseguito in una SECONDA connessione) che ferma l'albero di processi marcato con l'id: la shell di sshd ha
# l'id in chiaro nella riga di comando; i figli (ping, docker, python...) si fermano con `taskkill /T`. Lo script è in
# `-EncodedCommand`: la sua riga di comando NON contiene l'id in chiaro e quindi non può fermare sé stesso.
_KILL_SCRIPT = (
    "$ErrorActionPreference='SilentlyContinue';$ProgressPreference='SilentlyContinue';"
    "$m='" + RUN_MARKER + "{run_id}';$n=0;"
    "foreach($p in @(Get-CimInstance Win32_Process)){"
    "if($p.ProcessId -ne $PID -and $p.CommandLine -and $p.CommandLine.Contains($m)){"
    "& taskkill.exe /F /T /PID $p.ProcessId | Out-Null;$n++}};"
    "Write-Output \"killed=$n\""
)


def build_kill_command(run_id: str) -> str:
    if not _RUN_ID.fullmatch(run_id):
        raise HostBridgeError(BAD_CODE, "Identificativo di esecuzione non valido.")
    payload = base64.b64encode(_KILL_SCRIPT.replace("{run_id}", run_id).encode("utf-16-le")).decode("ascii")
    return _POWERSHELL_HEAD + payload


def build_remote_command(language: str, code: str, max_chars: int, run_id: str | None = None) -> str:
    """
    Trasforma il testo del comando nella riga da inviare a sshd. Il codice dell'utente/agente non compare MAI in chiaro
    nella riga di comando di PowerShell: viaggia in `-EncodedCommand` (UTF-16LE + base64), quindi virgolette, `&`,
    `;`, backtick e a capo non possono sfuggire al livello della shell di Windows (nessuna injection di quoting).
    Per cmd.exe, che non ha un equivalente, il testo deve stare su UNA riga e senza caratteri di controllo.
    Con `run_id` la riga comincia con `set JARVIS_RUN=<id>&`: l'identificativo resta in CHIARO nella riga di comando
    della shell di sshd, così `_kill_remote` può ritrovare e fermare l'albero di processi di QUESTA esecuzione
    (chiudere la connessione SSH, su Windows, NON ferma i processi figli).
    """
    if language not in LANGUAGES:
        raise HostBridgeError(BAD_LANGUAGE, f"Linguaggio non supportato: {language!r}. Usa «powershell» o «cmd».")
    if not isinstance(code, str) or not code.strip():
        raise HostBridgeError(BAD_CODE, "Il comando è vuoto.")
    if len(code) > max_chars:
        raise HostBridgeError(
            CODE_TOO_LONG,
            f"Comando troppo lungo ({len(code)} caratteri, massimo {max_chars}): dividi il lavoro in più comandi.",
        )
    if "\x00" in code:
        raise HostBridgeError(BAD_CODE, "Il comando contiene un carattere nullo.")
    if language == LANG_CMD:
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in code):
            raise HostBridgeError(BAD_CODE, "Un comando cmd deve stare su una sola riga, senza caratteri di controllo.")
        command = 'cmd.exe /d /s /c "chcp 65001>nul & ' + code + '"'
    else:
        script = _PS_PREFIX + code.replace("\r\n", "\n").replace("\r", "\n") + _PS_SUFFIX
        try:
            payload = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        except UnicodeEncodeError as exc:
            raise HostBridgeError(BAD_CODE, "Il comando contiene caratteri non codificabili (surrogati isolati).") from exc
        command = _POWERSHELL_HEAD + payload
    if run_id is not None:
        if not _RUN_ID.fullmatch(run_id):
            raise HostBridgeError(BAD_CODE, "Identificativo di esecuzione non valido.")
        command = f"set {RUN_MARKER}{run_id}& " + command
    if len(command) > MAX_COMMAND_LINE:
        raise HostBridgeError(
            COMMAND_TOO_LONG,
            "Dopo la codifica il comando supera il limite di Windows per la riga di comando: accorcialo "
            "(i caratteri non ASCII, come gli emoji, occupano più spazio).",
        )
    if language == LANG_POWERSHELL:
        assert _BASE64_ONLY.match(command[command.index(_POWERSHELL_HEAD) + len(_POWERSHELL_HEAD):])   # solo base64 dopo l'opzione
    return command


# Comandi lunghi: la riga di comando di Windows non basta (~8000 caratteri, il testo codificato è ~2,7 volte più lungo),
# quindi sulla riga resta un piccolo programma fisso che legge lo script da stdin (UTF-8) e lo esegue. Il testo
# dell'agente non compare mai sulla riga di comando.
_PS_STDIN_BOOTSTRAP = (
    "$ProgressPreference='SilentlyContinue';"
    "$__r=New-Object System.IO.StreamReader([Console]::OpenStandardInput(),(New-Object System.Text.UTF8Encoding($false)));"
    "$__c=$__r.ReadToEnd();. ([scriptblock]::Create($__c))"
)


@dataclass(frozen=True)
class RemoteInvocation:
    command: str
    stdin: bytes | None = None


def build_remote_invocation(language: str, code: str, max_chars: int, run_id: str | None = None) -> RemoteInvocation:
    """Come `build_remote_command`, ma i comandi PowerShell troppo lunghi per la riga di comando passano da stdin."""
    try:
        return RemoteInvocation(build_remote_command(language, code, max_chars, run_id))
    except HostBridgeError as exc:
        if exc.code != COMMAND_TOO_LONG or language != LANG_POWERSHELL:
            raise
    script = _PS_PREFIX + code.replace("\r\n", "\n").replace("\r", "\n") + _PS_SUFFIX
    try:
        data = script.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise HostBridgeError(BAD_CODE, "Il comando contiene caratteri non codificabili (surrogati isolati).") from exc
    payload = base64.b64encode(_PS_STDIN_BOOTSTRAP.encode("utf-16-le")).decode("ascii")
    command = _POWERSHELL_HEAD + payload
    if run_id is not None:
        if not _RUN_ID.fullmatch(run_id):
            raise HostBridgeError(BAD_CODE, "Identificativo di esecuzione non valido.")
        command = f"set {RUN_MARKER}{run_id}& " + command
    return RemoteInvocation(command, data)


@dataclass(frozen=True)
class HostRunResult:
    """Esito di un comando sull'host. Il testo è già decodificato (UTF-8) e, se troppo lungo, troncato con un avviso."""

    language: str
    exit_code: int | None        # None = nessun codice (timeout, interruzione, connessione caduta)
    stdout: str
    stderr: str
    timed_out: bool
    truncated: bool
    overflow: bool               # troppo output: il comando è stato interrotto
    aborted: bool                # interrotto dal Kill Switch (o dall'annullamento della richiesta)
    duration_ms: int
    stdout_bytes: int            # byte ricevuti in totale (anche quelli oltre il tetto, non conservati)
    stderr_bytes: int
    orphan_risk: bool = False    # interrotto, ma non è stato possibile confermare che i processi remoti siano stati fermati

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not (self.timed_out or self.overflow or self.aborted)


class _Capture:
    """Raccoglie un flusso fino a un tetto, decodificandolo in UTF-8 a pezzi (un carattere può spezzarsi tra due letture)."""

    def __init__(self, limit: int, stream: str, sink: Callable[[str, str], None] | None) -> None:
        self.limit = limit
        self.stream = stream
        self.sink = sink
        self.buffer = bytearray()
        self.total = 0
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._first = True

    def feed(self, chunk: bytes) -> None:
        self.total += len(chunk)
        room = self.limit - len(self.buffer)
        if room <= 0:
            return
        kept = chunk[:room]
        self.buffer += kept
        if self.sink is None:
            return
        text = self._decoder.decode(kept)
        if self._first and text:
            text = text.lstrip("\ufeff")
            self._first = False
        if text:
            try:
                self.sink(self.stream, text)
            except Exception:  # noqa: BLE001 - un ascoltatore difettoso non deve far fallire il comando
                logger.warning("Ascoltatore dell'output host fallito (ignorato).")
                self.sink = None

    @property
    def truncated(self) -> bool:
        return self.total > self.limit

    def text(self) -> str:
        body = bytes(self.buffer).decode("utf-8", errors="replace").lstrip("\ufeff")
        if self.truncated:
            body += f"\n[... output troncato: {self.total} byte ricevuti, mostrati i primi {self.limit} ...]"
        return body


class _Run:
    """Una esecuzione in corso: serve a `abort_all` per sapere cosa chiudere e perché."""

    def __init__(self, conn: asyncssh.SSHClientConnection) -> None:
        self.conn = conn
        self.aborted = False
        self.overflow = False
        self.id = secrets.token_hex(8)       # compare in chiaro nella riga di comando remota (vedi RUN_MARKER)
        self.started = False                 # la riga di comando è stata inviata: l'host può avere processi vivi
        self.completed = False               # il comando è finito da solo (nessun processo da fermare)
        self.kill_requested = False
        self.orphan_risk = False


class HostBridge:
    """Configurazione, diagnostica e connessione SSH verso l'host. Un'istanza per `ToolRuntime`."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # La derivazione della passphrase è lenta: si ricorda l'esito (mai la chiave) finché il file non cambia.
        self._key_cache: tuple[tuple[int, int], KeyInfo] | None = None
        self._active: set[_Run] = set()
        self._background: set[asyncio.Task[Any]] = set()   # pulizie lanciate senza attesa (Kill Switch, annullamenti)
        self._slots = asyncio.Semaphore(MAX_CONCURRENT_RUNS)

    # ------------------------------------------------------------------------------------- configurazione

    @property
    def configured(self) -> bool:
        return bool(self.settings.HOST_BRIDGE_USER.strip())

    @property
    def known_hosts_name(self) -> str:
        """Nome con cui l'host va registrato in known_hosts (la porta non standard richiede la forma `[host]:porta`)."""
        s = self.settings
        return s.HOST_BRIDGE_HOST if s.HOST_BRIDGE_PORT == 22 else f"[{s.HOST_BRIDGE_HOST}]:{s.HOST_BRIDGE_PORT}"

    # ------------------------------------------------------------------------------------------- chiave

    def _key_signature(self) -> tuple[int, int] | None:
        try:
            st = os.stat(self.settings.HOST_BRIDGE_KEY_FILE)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def key_info(self) -> KeyInfo:
        """Ispezione della chiave (con cache per file invariato). Bloccante: usare `asyncio.to_thread`."""
        signature = self._key_signature()
        if signature is not None and self._key_cache is not None and self._key_cache[0] == signature:
            return self._key_cache[1]
        info, _ = inspect_key(self.settings.HOST_BRIDGE_KEY_FILE, self.settings.HOST_BRIDGE_KEY_PASSPHRASE)
        self._key_cache = (signature, info) if signature is not None else None
        return info

    # ------------------------------------------------------------------------------------------- rete

    async def _dns(self) -> dict[str, Any]:
        s = self.settings
        loop = asyncio.get_running_loop()
        try:
            infos = await asyncio.wait_for(
                loop.getaddrinfo(s.HOST_BRIDGE_HOST, s.HOST_BRIDGE_PORT, type=socket.SOCK_STREAM),
                timeout=s.HOST_BRIDGE_CONNECT_TIMEOUT_S,
            )
        except (OSError, asyncio.TimeoutError):
            return {"ok": False, "addresses": [], "problem": DNS_FAILED}
        addresses = sorted({str(info[4][0]) for info in infos})
        return {"ok": bool(addresses), "addresses": addresses, "problem": None if addresses else DNS_FAILED}

    async def _tcp(self, addresses: list[str]) -> dict[str, Any]:
        """Apre e chiude una connessione TCP verso la porta SSH, senza inviare nulla."""
        s = self.settings
        started = time.perf_counter()
        for address in addresses:
            try:
                _, writer = await asyncio.wait_for(
                    asyncio.open_connection(address, s.HOST_BRIDGE_PORT), timeout=s.HOST_BRIDGE_CONNECT_TIMEOUT_S
                )
            except (OSError, asyncio.TimeoutError):
                continue
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            return {"ok": True, "latency_ms": int((time.perf_counter() - started) * 1000), "problem": None}
        return {"ok": False, "latency_ms": None, "problem": TCP_UNREACHABLE}

    async def status(self, *, network: bool = True) -> dict[str, Any]:
        """
        Fotografia del collegamento SENZA autenticarsi: file, DNS, porta raggiungibile. Non lancia comandi e non
        apre sessioni SSH. `ready` = nessun errore (gli avvisi non lo impediscono).
        """
        s = self.settings
        problems: list[dict[str, str]] = []
        if not self.configured:
            problems.append(_problem(NOT_CONFIGURED))

        key = await asyncio.to_thread(self.key_info)
        if key.problem:
            problems.append(_problem(key.problem))
        elif key.world_readable and not s.HOST_BRIDGE_KEY_PASSPHRASE:
            problems.append(_problem(KEY_WORLD_READABLE))

        known = await asyncio.to_thread(inspect_known_hosts, s.HOST_BRIDGE_KNOWN_HOSTS_FILE)
        if known["problem"]:
            problems.append(_problem(known["problem"]))

        dns: dict[str, Any] = {"checked": False, "ok": None, "addresses": []}
        tcp: dict[str, Any] = {"checked": False, "ok": None, "latency_ms": None}
        if network and self.configured:
            result = await self._dns()
            dns = {"checked": True, "ok": result["ok"], "addresses": result["addresses"]}
            if result["problem"]:
                problems.append(_problem(result["problem"]))
            else:
                probe = await self._tcp(result["addresses"])
                tcp = {"checked": True, "ok": probe["ok"], "latency_ms": probe["latency_ms"]}
                if probe["problem"]:
                    problems.append(_problem(probe["problem"]))

        return {
            "configured": self.configured,
            "host": s.HOST_BRIDGE_HOST,
            "port": s.HOST_BRIDGE_PORT,
            "user": s.HOST_BRIDGE_USER or None,
            "known_hosts_name": self.known_hosts_name,
            "key": {
                "path": s.HOST_BRIDGE_KEY_FILE,
                "exists": key.exists, "readable": key.readable, "encrypted": key.encrypted,
                "algorithm": key.algorithm, "fingerprint": key.fingerprint, "world_readable": key.world_readable,
                "passphrase_configured": bool(s.HOST_BRIDGE_KEY_PASSPHRASE),
            },
            "known_hosts": {"path": s.HOST_BRIDGE_KNOWN_HOSTS_FILE, "exists": known["exists"], "entries": known["entries"]},
            "dns": dns,
            "tcp": tcp,
            "problems": problems,
            "ready": self.configured and not any(p["severity"] == "error" for p in problems),
        }

    # --------------------------------------------------------------------------------------- connessione

    async def connect(self) -> asyncssh.SSHClientConnection:
        """
        Apre una connessione SSH autenticata a chiave, con verifica STRETTA dell'host. Il chiamante la chiude.
        Solleva HostBridgeError (messaggi per l'utente, senza dettagli interni né segreti).
        Il kill switch va verificato PRIMA da chi chiama.
        """
        s = self.settings
        if not self.configured:
            raise HostBridgeError(NOT_CONFIGURED, _PROBLEM_TEXT[NOT_CONFIGURED][1])
        known = await asyncio.to_thread(inspect_known_hosts, s.HOST_BRIDGE_KNOWN_HOSTS_FILE)
        if known["problem"]:
            raise HostBridgeError(known["problem"], _PROBLEM_TEXT[known["problem"]][1])
        info, key = await asyncio.to_thread(inspect_key, s.HOST_BRIDGE_KEY_FILE, s.HOST_BRIDGE_KEY_PASSPHRASE)
        if info.problem or key is None:
            code = info.problem or KEY_INVALID
            raise HostBridgeError(code, _PROBLEM_TEXT[code][1])
        timeout = float(s.HOST_BRIDGE_CONNECT_TIMEOUT_S)
        try:
            return await asyncio.wait_for(
                asyncssh.connect(
                    s.HOST_BRIDGE_HOST,
                    s.HOST_BRIDGE_PORT,
                    username=s.HOST_BRIDGE_USER,
                    client_keys=[key],
                    known_hosts=s.HOST_BRIDGE_KNOWN_HOSTS_FILE,      # mai None: sarebbe «fidati di chiunque»
                    server_host_key_algs=[ED25519],
                    password=None,
                    passphrase=None,
                    agent_path="",                                  # niente ssh-agent
                    config=[],                                      # niente ~/.ssh/config
                    public_key_auth=True,
                    password_auth=False,
                    kbdint_auth=False,
                    host_based_auth=False,
                    gss_auth=False,
                    connect_timeout=timeout,
                    login_timeout=timeout,
                    keepalive_interval=15,
                    keepalive_count_max=2,
                ),
                timeout=timeout + 5,
            )
        except asyncssh.HostKeyNotVerifiable as exc:
            raise HostBridgeError(
                HOST_KEY_MISMATCH,
                "L'impronta dell'host non corrisponde a quella registrata in known_hosts: connessione rifiutata. "
                "Se hai reinstallato OpenSSH su Windows, rigenera known_hosts con lo script di setup.",
            ) from exc
        except asyncssh.PermissionDenied as exc:
            raise HostBridgeError(
                AUTH_FAILED,
                "L'host ha rifiutato la chiave: controlla che la chiave pubblica sia in authorized_keys "
                "(per gli amministratori Windows: administrators_authorized_keys) e che HOST_BRIDGE_USER sia corretto.",
            ) from exc
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise HostBridgeError(TIMEOUT, "L'host non ha risposto in tempo.") from exc
        except (asyncssh.Error, OSError) as exc:
            logger.warning("Connessione al bridge non riuscita: %s", type(exc).__name__)
            raise HostBridgeError(
                CONNECTION_FAILED,
                "Connessione SSH non riuscita: il servizio OpenSSH di Windows è attivo e raggiungibile?",
            ) from exc

    async def check(self) -> dict[str, Any]:
        """Prova completa: connessione + autenticazione, SENZA eseguire alcun comando. Chiude subito."""
        started = time.perf_counter()
        conn = await self.connect()
        try:
            server_key = conn.get_server_host_key()
            result = {
                "ok": True,
                "server_version": _clean_banner(conn.get_extra_info("server_version")),
                "host_key_fingerprint": server_key.get_fingerprint() if server_key is not None else None,
                "latency_ms": int((time.perf_counter() - started) * 1000),
            }
        finally:
            conn.close()
            try:
                await asyncio.wait_for(conn.wait_closed(), timeout=5)
            except (asyncio.TimeoutError, OSError, asyncssh.Error):
                pass
        return result

    # ------------------------------------------------------------------------------------- esecuzione

    def clamp_timeout(self, timeout_s: float | None) -> float:
        """Timeout richiesto → timeout effettivo: predefinito se assente, mai sotto 1 s né sopra il massimo configurato."""
        s = self.settings
        if timeout_s is None:
            return float(s.HOST_TERMINAL_TIMEOUT_S)
        return float(min(max(timeout_s, 1.0), s.HOST_TERMINAL_MAX_TIMEOUT_S))

    @property
    def running(self) -> int:
        return len(self._active)

    def _spawn(self, coro: Any) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _kill_remote(self, run: _Run) -> bool:
        """
        Ferma sull'host l'albero di processi dell'esecuzione `run` (seconda connessione, mai bloccata dai limiti di
        parallelismo). True solo se lo script ha risposto «killed=N». Qualunque problema → False: chi chiama lo segnala.
        """
        try:
            conn = await asyncio.wait_for(self.connect(), timeout=KILL_TIMEOUT_S)
        except (HostBridgeError, asyncio.TimeoutError, asyncssh.Error, OSError):
            return False
        try:
            result = await asyncio.wait_for(
                conn.run(build_kill_command(run.id), check=False, stdin=asyncssh.DEVNULL, encoding=None),
                timeout=KILL_TIMEOUT_S,
            )
            out = result.stdout if isinstance(result.stdout, bytes) else b""
            return result.exit_status == 0 and b"killed=" in out
        except (asyncio.TimeoutError, asyncssh.Error, OSError):
            return False
        finally:
            conn.abort()

    async def _stop(self, run: _Run) -> None:
        """Ferma i processi remoti PRIMA di chiudere la connessione, poi la chiude. Una sola volta per esecuzione."""
        if run.kill_requested:
            return
        run.kill_requested = True
        try:
            if run.started and not run.completed:
                killed = await self._kill_remote(run)
                if not killed:
                    run.orphan_risk = True
                    logger.warning("Impossibile confermare l'arresto dei processi remoti (esecuzione %s).", run.id)
        finally:
            run.conn.abort()

    def abort_all(self) -> int:
        """
        Interrompe SUBITO ogni comando in corso (Kill Switch): marca l'esecuzione come interrotta e avvia l'arresto dei
        processi remoti in background; la connessione si chiude comunque. Restituisce quante esecuzioni ha interrotto.
        """
        runs = list(self._active)
        for run in runs:
            run.aborted = True
            self._spawn(self._stop(run))
        return len(runs)

    async def run(
        self,
        language: str,
        code: str,
        *,
        timeout_s: float | None = None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> HostRunResult:
        """
        Esegue UN comando sull'host: una connessione per comando, nessuna sessione persistente, stdin vuoto.
        Il Kill Switch e la valutazione del rischio vanno applicati PRIMA da chi chiama (Blocco 8.3).
        `on_output(stream, testo)` riceve l'output man mano che arriva (stream = "stdout" | "stderr").
        Solleva HostBridgeError per richieste non accettabili, collegamento non riuscito o troppe esecuzioni insieme.
        """
        s = self.settings
        run_id = secrets.token_hex(8)
        invocation = build_remote_invocation(language, code, s.HOST_TERMINAL_MAX_CODE_CHARS, run_id)
        timeout = self.clamp_timeout(timeout_s)
        if self._slots.locked():
            raise HostBridgeError(BUSY, f"Ci sono già {MAX_CONCURRENT_RUNS} comandi in esecuzione sull'host: attendi che finiscano.")
        await self._slots.acquire()           # nessun await tra il controllo e l'acquisizione: non può bloccarsi
        started = time.perf_counter()
        run: _Run | None = None
        try:
            conn = await self.connect()
            run = _Run(conn)
            run.id = run_id
            self._active.add(run)
            limit = s.HOST_TERMINAL_MAX_OUTPUT_BYTES
            out = _Capture(limit, "stdout", on_output)
            err = _Capture(limit, "stderr", on_output)
            exit_code: int | None = None
            timed_out = False

            async def pump(reader: Any, capture: _Capture) -> None:
                while True:
                    chunk = await reader.read(16384)
                    if not chunk:
                        return
                    capture.feed(chunk)
                    if capture.total > limit * OVERFLOW_FACTOR:
                        run.overflow = True
                        await self._stop(run)  # flusso senza fine: si fermano i processi remoti e si taglia la connessione
                        return

            try:
                run.started = True            # da qui l'host può avere processi vivi
                if invocation.stdin is None:
                    proc = await conn.create_process(invocation.command, stdin=asyncssh.DEVNULL, encoding=None)
                else:
                    proc = await conn.create_process(invocation.command, input=invocation.stdin, encoding=None)
                try:
                    outcomes = await asyncio.wait_for(
                        asyncio.gather(pump(proc.stdout, out), pump(proc.stderr, err), proc.wait(check=False),
                                       return_exceptions=True),
                        timeout=timeout,
                    )
                    for outcome in outcomes:      # nessun compito resta orfano: gli errori si rilanciano qui
                        if isinstance(outcome, BaseException):
                            raise outcome
                    exit_code = proc.exit_status
                    run.completed = exit_code is not None
                except asyncio.TimeoutError:
                    timed_out = True
                    await self._stop(run)
            except (asyncssh.Error, OSError) as exc:
                if not (run.aborted or run.overflow):
                    logger.warning("Esecuzione sull'host interrotta dal collegamento: %s", type(exc).__name__)
                    raise HostBridgeError(
                        CONNECTION_FAILED, "Il collegamento con l'host è caduto durante l'esecuzione."
                    ) from exc
            return HostRunResult(
                language=language,
                exit_code=None if (timed_out or run.aborted or run.overflow) else exit_code,
                stdout=out.text(), stderr=err.text(),
                timed_out=timed_out, truncated=out.truncated or err.truncated, overflow=run.overflow, aborted=run.aborted,
                duration_ms=int((time.perf_counter() - started) * 1000),
                stdout_bytes=out.total, stderr_bytes=err.total, orphan_risk=run.orphan_risk,
            )
        finally:
            # Anche se la richiesta viene annullata o la connessione cade: se il comando può essere ancora vivo sull'host
            # si fermano i suoi processi (in background: qui non si può aspettare) e poi si chiude la connessione.
            if run is not None:
                self._active.discard(run)
                if run.started and not run.completed and not run.kill_requested:
                    self._spawn(self._stop(run))
                else:
                    run.conn.abort()
            self._slots.release()

    async def selftest(self) -> dict[str, Any]:
        """
        Collaudo del livello di esecuzione con comandi FISSI e innocui (nulla di scelto dall'utente): accenti,
        separazione stdout/stderr, codici di uscita di PowerShell e di cmd. Un controllo fallito non ferma gli altri.
        """
        probes: list[tuple[str, str, str, Callable[[HostRunResult], tuple[bool, str]]]] = [
            ("powershell_utf8", LANG_POWERSHELL, "Write-Output 'perché è già così €'",
             lambda r: (r.exit_code == 0 and r.stdout.strip() == "perché è già così €", r.stdout.strip())),
            ("powershell_stderr_e_codice", LANG_POWERSHELL, "[Console]::Error.WriteLine('errore-di-prova'); exit 7",
             lambda r: (r.exit_code == 7 and "errore-di-prova" in r.stderr and not r.stdout.strip(),
                        f"exit={r.exit_code} stderr={r.stderr.strip()[:60]!r}")),
            ("powershell_errore_di_cmdlet", LANG_POWERSHELL, "Get-Item 'C:\\jarvis-non-esiste-xyz'",
             lambda r: (r.exit_code == 1 and bool(r.stderr.strip()), f"exit={r.exit_code}")),
            ("powershell_comando_lungo", LANG_POWERSHELL, _LONG_PROBE_CODE,
             lambda r: (r.exit_code == 0 and r.stdout.strip() == _LONG_PROBE_OUT, f"exit={r.exit_code} out={r.stdout.strip()[:40]!r}")),
            ("cmd_stdout_e_codice", LANG_CMD, "echo ciao-cmd & exit /b 5",
             lambda r: (r.exit_code == 5 and r.stdout.strip() == "ciao-cmd", f"exit={r.exit_code} out={r.stdout.strip()[:40]!r}")),
        ]
        checks: list[dict[str, Any]] = []
        for name, language, code, verdict in probes:
            result = await self.run(language, code, timeout_s=20)
            ok, detail = verdict(result)
            checks.append({"name": name, "ok": bool(ok), "detail": detail, "duration_ms": result.duration_ms})
        checks.append(await self._selftest_timeout_kill())
        return {"ok": all(c["ok"] for c in checks), "checks": checks}

    async def _selftest_timeout_kill(self) -> dict[str, Any]:
        """
        Prova che un comando andato in timeout NON lascia processi vivi su Windows: lancia un `ping` lungo con una
        lunghezza pacchetto insolita (`-l 17`), lo interrompe dopo 3 s e controlla che non ne resti nessuno.
        """
        started = time.perf_counter()
        first = await self.run(LANG_CMD, "ping -n 29 -l 17 127.0.0.1", timeout_s=3)
        await asyncio.sleep(1.0)       # il tempo che Windows chiuda i processi appena fermati
        probe = await self.run(
            LANG_POWERSHELL,
            "@(Get-CimInstance Win32_Process -Filter \"Name='PING.EXE'\" | Where-Object { $_.CommandLine -like '*-l 17*' }).Count",
            timeout_s=20,
        )
        left = probe.stdout.strip()
        ok = first.timed_out and not first.orphan_risk and probe.exit_code == 0 and left == "0"
        detail = f"timeout={first.timed_out} orfani_non_confermati={first.orphan_risk} ping_rimasti={left or '?'}"
        return {"name": "timeout_ferma_i_processi", "ok": bool(ok), "detail": detail,
                "duration_ms": int((time.perf_counter() - started) * 1000)}


# Autotest del percorso lungo (stdin): ~3300 caratteri di commenti + un'istruzione con accenti.
_LONG_PROBE_OUT = "lungo-ok-è"
_LONG_PROBE_CODE = "# " + ("riempitivo perché è già così " * 120) + "\nWrite-Output 'lungo-ok-è'"


def _clean_banner(value: Any) -> str | None:
    """Versione del server SSH (es. «SSH-2.0-OpenSSH_for_Windows_9.5»): solo caratteri stampabili, max 80."""
    if isinstance(value, bytes):
        value = value.decode("ascii", errors="replace")
    if not isinstance(value, str):
        return None
    cleaned = "".join(ch for ch in value if 32 <= ord(ch) < 127).strip()
    return cleaned[:80] or None
