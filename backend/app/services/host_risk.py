"""
Valutazione del rischio di un comando per il terminale HOST (Windows) — Fase 8, Blocco 8.3.

Quattro esiti (dal meno al più grave):
- `green`     → parte subito, nessun popup: solo lettura/diagnostica da un elenco chiuso di comandi;
- `yellow`    → serve l'approvazione; per alcune famiglie reversibili (docker compose restart, git add/commit, mkdir,
                Copy-Item, script locali, npm run build) l'utente può approvare «questo tipo di comando per tutta la
                chat» (`Assessment.kind` ≠ None); tutto ciò che non è riconosciuto è giallo SENZA questa possibilità;
- `red`       → conferma singola obbligatoria, mai salvabile per la chat (cancellazioni ricorsive, kill di processi,
                stop di servizi, spegnimento/riavvio, esecuzione dinamica, wsl --shutdown...);
- `forbidden` → non parte mai e non si può approvare: formattazione di dischi, cancellazione di cartelle di sistema,
                firewall spento globalmente, chiavi di avvio del registro, lettura diretta dei segreti del bridge e dei
                file `.env`, modifica della configurazione SSH (il bridge non deve poter allargare il proprio accesso).

ATTENZIONE: è un'euristica statica. NON è il confine di sicurezza: decide QUANDO CHIEDERE CONFERMA. Codice offuscato
(concatenazioni di stringhe, variabili, wrapper) può nascondere le intenzioni: per questo la fascia verde è una
LISTA CHIUSA con una guardia anti-trucco rigida (un solo comando, niente redirezioni, `;`, `&&`, `&`, sottoshell,
parentesi, blocchi `{}`, variabili diverse da `$env:`, backtick, percorsi assoluti al posto del nome del comando) e
tutto ciò che non rientra esattamente lì ricade nel giallo o peggio, con la conferma di una persona che vede il codice.
I confini reali restano il Kill Switch, l'approvazione umana e i permessi dell'utente Windows scelto.

Modulo puro: nessun I/O.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

GREEN = "green"
YELLOW = "yellow"
RED = "red"
FORBIDDEN = "forbidden"

_ORDER = {GREEN: 0, YELLOW: 1, RED: 2, FORBIDDEN: 3}

POWERSHELL = "powershell"
CMD = "cmd"

# Etichette dei motivi (stabili: le usano audit e frontend).
READ_ONLY = "read_only"
UNKNOWN = "unknown_command"
CHAINED = "chained"
REDIRECT = "redirect"
DYNAMIC = "dynamic_syntax"
MODIFIES = "modifies"
RECURSIVE_DELETE = "recursive_delete"
PIPED_DELETE = "piped_delete"
KILL = "kill_process"
SERVICE = "service_control"
POWER = "power"
DYNAMIC_CODE = "dynamic_code"
WRAPPER = "wrapper"
WSL_CONTROL = "wsl_control"
DISK = "disk_format"
SYSTEM_PATH = "system_path"
FIREWALL = "firewall"
STARTUP_KEY = "startup_registry"
SECRETS = "secrets"
SSH_CONFIG = "ssh_config"
DEFENDER = "defender"
BROKEN = "unparseable"
GIT_DESTRUCTIVE = "git_destructive"
DOCKER_DESTRUCTIVE = "docker_destructive"
SECURITY_CHANGE = "security_change"
DOWNLOAD_EXEC = "download_executable"


@dataclass(frozen=True)
class Reason:
    tag: str
    message: str


@dataclass(frozen=True)
class Assessment:
    level: str
    reasons: tuple[Reason, ...]
    # Chiave stabile della famiglia di comando, SOLO per il giallo riconosciuto: è ciò che «approva questo tipo di
    # comando per tutta la chat» salva. None = approvabile solo «questa volta».
    kind: str | None = None

    @property
    def tags(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(r.tag for r in self.reasons))

    @property
    def saveable(self) -> bool:
        return self.level == YELLOW and self.kind is not None

    def to_dict(self) -> dict:
        return {
            "level": self.level, "kind": self.kind, "saveable": self.saveable,
            "reasons": [{"tag": r.tag, "message": r.message} for r in self.reasons],
        }


# ------------------------------------------------------------------------------------------ analisi lessicale

_Q = "\x01"  # al posto dei caratteri dentro (e delle virgolette di) una stringa


def _mask(code: str, language: str) -> tuple[str, list[str], bool]:
    """Sostituisce le stringhe con `\\x01`. Restituisce (testo mascherato, contenuti tra virgolette doppie, rotto)."""
    out: list[str] = []
    dq: list[str] = []
    i, n = 0, len(code)
    ps = language == POWERSHELL
    escape = "`" if ps else "^"
    while i < n:
        c = code[i]
        if c == escape and i + 1 < n:
            out.append(c)
            out.append(_Q)
            i += 2
            continue
        if c == '"' or (ps and c == "'"):
            j = i + 1
            while j < n:
                if code[j] == c:
                    if j + 1 < n and code[j + 1] == c:  # `""` / `''` = virgoletta letterale
                        j += 2
                        continue
                    break
                if ps and c == '"' and code[j] == "`" and j + 1 < n:
                    j += 2
                    continue
                j += 1
            else:
                return "".join(out) + _Q * (n - i), dq, True  # stringa non chiusa
            if c == '"':
                dq.append(code[i + 1:j])
            out.append(_Q * (j - i + 1))
            i = j + 1
            continue
        out.append(c)
        i += 1
    return "".join(out), dq, False


_Range = tuple[int, int]


def _split(masked: str) -> list[list[_Range]]:
    """Istruzioni → fasi della pipeline, come intervalli del testo. Separatori: `; && || & \\n \\r` e `|`."""
    statements: list[list[_Range]] = []
    stages: list[_Range] = []
    start = 0
    i, n = 0, len(masked)
    depth = 0   # dentro {} o () i separatori non dividono: sono parte di un blocco, che comunque non è «verde»

    def close_stage(end: int) -> None:
        if masked[start:end].strip():
            stages.append((start, end))

    while i < n:
        two = masked[i:i + 2]
        c = masked[i]
        if c in "{(":
            depth += 1
            i += 1
        elif c in "})":
            depth = max(0, depth - 1)
            i += 1
        elif depth:
            i += 1
        elif two in ("&&", "||") or c in ";\n\r&":
            close_stage(i)
            if stages:
                statements.append(stages)
                stages = []
            i += 2 if two in ("&&", "||") else 1
            start = i
        elif c == "|":
            close_stage(i)
            i += 1
            start = i
        else:
            i += 1
    close_stage(n)
    if stages:
        statements.append(stages)
    return statements


def _clean(text: str) -> str:
    """Toglie virgolette, backtick e apici inversi: `Rem"ove-It`em` vale `Remove-Item` per la shell."""
    return re.sub(r"[`^\"']", "", text)


def _flat(text: str) -> str:
    """Forma normalizzata per i confronti: minuscolo, senza virgolette/escape, `/` → `\\`, spazi compressi."""
    return re.sub(r"\s+", " ", _clean(text).lower().replace("/", "\\")).strip()


@dataclass(frozen=True)
class _Stage:
    name: str            # nome del comando, minuscolo, senza percorso né estensione eseguibile
    raw_name: str        # primo token normalizzato (con eventuale percorso)
    has_path: bool       # il comando è indicato con un percorso (`C:\x\ipconfig.exe`, `.\x.ps1`)
    args: tuple[str, ...]  # argomenti normalizzati (senza virgolette), case originale
    flat: str            # tutta la fase normalizzata


_EXEC_EXT = re.compile(r"\.(exe|cmd|bat|com)$", re.IGNORECASE)


def _stage(code: str, masked: str, rng: _Range, language: str) -> _Stage:
    s, e = rng
    tokens = [_clean(code[s + m.start():s + m.end()]) for m in re.finditer(r"\S+", masked[s:e])]
    tokens = [t for t in tokens if t]
    raw = tokens[0] if tokens else ""
    has_path = "\\" in raw or "/" in raw
    base = re.split(r"[\\/]", raw)[-1].lower()
    base = _EXEC_EXT.sub("", base)
    return _Stage(base, raw, has_path, tuple(tokens[1:]), _flat(code[s:e]))


# ------------------------------------------------------------------------------------- elenchi chiusi (verde)

# nome → canonico. Solo ciò che ha scritto l'utente (più gli alias PowerShell/cmd equivalenti).
_GREEN_COMMANDS: dict[str, str] = {
    "get-childitem": "get-childitem", "gci": "get-childitem", "dir": "get-childitem", "ls": "get-childitem",
    "get-content": "get-content", "gc": "get-content", "cat": "get-content", "type": "get-content",
    "select-string": "select-string", "sls": "select-string",
    "test-path": "test-path", "get-item": "get-item", "gi": "get-item",
    "get-process": "get-process", "gps": "get-process", "get-service": "get-service", "gsv": "get-service",
    "get-ciminstance": "get-ciminstance", "systeminfo": "systeminfo", "whoami": "whoami", "hostname": "hostname",
    "get-location": "get-location", "pwd": "get-location", "gl": "get-location",
    "ipconfig": "ipconfig", "get-netipconfiguration": "get-netipconfiguration", "get-netadapter": "get-netadapter",
    "test-netconnection": "test-netconnection", "ping": "ping", "nslookup": "nslookup", "netstat": "netstat",
    "git": "git", "docker": "docker", "wsl": "wsl",
    # 10.5: sola lettura aggiunta dopo la misura su comandi etichettati (docs/DECISION.md). Gli interpreti (python, node, npm, pip)
    # sono verdi SOLO per chiedere la versione o l'elenco dei pacchetti: ogni altro argomento li fa ricadere nel giallo.
    "get-date": "get-date", "get-command": "get-command", "gcm": "get-command", "get-filehash": "get-filehash",
    "get-computerinfo": "get-computerinfo", "get-nettcpconnection": "get-nettcpconnection", "tasklist": "tasklist", "ver": "ver",
    "python": "python", "python3": "python", "py": "python", "node": "node", "npm": "npm", "pip": "pip", "pip3": "pip",
}

# Filtri innocui, ammessi solo DOPO una pipe (mai come primo comando): non scrivono e non eseguono nulla.
GREEN_FILTERS = frozenset({
    "sort-object", "sort", "select-object", "select", "where-object", "measure-object", "measure",
    "format-table", "ft", "format-list", "fl", "out-string", "group-object", "group", "convertto-json",
    "convertto-csv", "select-string", "sls", "findstr", "find", "more", "out-null",
})

_GIT_READ = frozenset({"status", "log", "diff", "branch"})
_GIT_BAD_FLAGS = ("--output", "--ext-diff", "--textconv", "-o", "--open-files-in-pager")
_GIT_BRANCH_OK = frozenset({"-a", "-r", "-v", "-vv", "--list", "-l", "--show-current", "--all", "--remotes", "--verbose"})
_WSL_READ = (("--status",), ("-l",), ("-l", "-v"), ("-l", "--verbose"), ("--list",), ("--list", "-v"), ("--list", "--verbose"))
_IPCONFIG_OK = frozenset({"/all", "-all", "/allcompartments", "/displaydns"})


_TASKLIST_OK = frozenset({"/v", "/svc", "/nh", "/fo", "table", "list", "csv"})     # niente /s /u /p (computer remoti)
_PIP_READ = (("list",), ("freeze",), ("list", "--outdated"), ("list", "--format=json"), ("list", "--format", "json"),
             ("--version",), ("-V",))
_DOCKER_IMAGES_OK = frozenset({"-a", "--all", "-q", "--quiet"})


def _follows_logs(rest: tuple[str, ...]) -> bool:
    """`-f`/`--follow` (anche raggruppato, `-tf`): segue i log per sempre."""
    return any(a in ("-f", "--follow") or (a.startswith("-") and not a.startswith("--") and "f" in a[1:]) for a in rest)


def _green_args_ok(name: str, args: tuple[str, ...]) -> bool:
    low = tuple(a.lower() for a in args)
    cmd = _GREEN_COMMANDS.get(name, name)
    if cmd == "python":
        return args in (("--version",), ("-V",))                 # `-v` minuscolo = modalità verbosa/interattiva: NO
    if cmd == "node" or cmd == "npm":
        return args in (("-v",), ("--version",))
    if cmd == "pip":
        return args in _PIP_READ
    if cmd == "tasklist":
        return all(a in _TASKLIST_OK for a in low)
    if cmd == "ver":
        return not low
    if cmd == "get-content":
        return not any(a.startswith("-w") for a in low)          # -Wait = segue il file per sempre
    if cmd == "git":
        if low == ("--version",):
            return True
        if not low or low[0] not in _GIT_READ:                   # niente opzioni globali (-c, -C, --git-dir...)
            return False
        if any(a.startswith(_GIT_BAD_FLAGS) for a in low[1:]):
            return False
        if low[0] == "branch":
            return all(a in _GIT_BRANCH_OK for a in low[1:])     # un nome «nudo» creerebbe un ramo
        return True
    if cmd == "docker":
        if not low:
            return False
        sub, rest = low[0], low[1:]
        if low in (("--version",), ("-v",)):
            return True
        if sub == "ps":
            return True
        if sub == "images":
            return all(a in _DOCKER_IMAGES_OK for a in rest)
        if sub == "compose":
            if not rest or rest[0] not in ("ps", "logs"):
                return False
            return _follows_logs(rest[1:]) is False if rest[0] == "logs" else True
        if sub == "stats":
            return "--no-stream" in rest
        if sub == "logs":
            return not _follows_logs(rest)
        return False
    if cmd == "wsl":
        return low in _WSL_READ
    if cmd == "ipconfig":
        return all(a in _IPCONFIG_OK for a in low)
    if cmd == "systeminfo":
        return all(a in ("/fo", "list", "table", "csv") for a in low)
    if cmd == "hostname":
        return not low
    if cmd == "ping":
        return not any(a in ("-t", "/t") for a in low)            # all'infinito
    if cmd == "nslookup":
        return bool(low)                                          # senza argomenti apre la modalità interattiva
    if cmd == "netstat":
        return not any(a.isdigit() for a in low)                  # un numero = intervallo di ripetizione senza fine
    return True


# -------------------------------------------------------------------------------- famiglie riconosciute (giallo)

_COPY_NAMES = frozenset({"copy-item", "cp", "copy", "cpi"})
_MKDIR_NAMES = frozenset({"mkdir", "md"})
_PY_NAMES = frozenset({"python", "python3", "py"})
_PS_HOSTS = frozenset({"powershell", "pwsh"})


def _norm_path(p: str) -> str:
    p = p.lower().replace("/", "\\")
    while p.startswith(".\\"):
        p = p[2:]
    return p


def _yellow_kind(st: _Stage) -> str | None:
    """Famiglia riconosciuta (reversibile) di una fase, o None. Chiave stabile e abbastanza stretta da non coprire altro."""
    low = tuple(a.lower() for a in st.args)
    name = st.name
    if st.has_path and not st.raw_name.lower().endswith(".ps1"):
        return None                       # un percorso al posto del nome non è il comando che sembra
    if name in ("docker", "docker-compose"):
        rest = low
        if name == "docker":
            if not low or low[0] != "compose":
                return None
            rest = low[1:]
        if rest and rest[0] == "restart" and all(not a.startswith("-") or a in ("-t", "--timeout") for a in rest[1:]):
            return "docker compose restart"
        return None
    if name == "git" and low and low[0] in ("add", "commit"):
        return f"git {low[0]}"
    if name in _MKDIR_NAMES and not st.has_path:
        return "mkdir"
    if name in ("new-item", "ni") and "-itemtype" in low:
        i = low.index("-itemtype")
        if i + 1 < len(low) and low[i + 1] in ("directory", "dir"):
            return "mkdir"
        return None
    if name in _COPY_NAMES and not st.has_path:
        return "copy-item"
    if name == "npm" and low == ("run", "build"):
        return "npm run build"
    if name in _PY_NAMES and not st.has_path and st.args and st.args[0].lower().endswith(".py"):
        return "script:" + _norm_path(st.args[0])
    if name in _PS_HOSTS and "-file" in low:
        i = low.index("-file")
        if i + 1 < len(low) and low[i + 1].endswith(".ps1"):
            return "script:" + _norm_path(st.args[i + 1])
        return None
    if st.raw_name.lower().endswith(".ps1"):
        return "script:" + _norm_path(st.raw_name)
    return None


# --------------------------------------------------------------------------------- schemi sul testo normalizzato

_W = r"(?<![\w-])"
_E = r"(?![\w-])"


def _word(*alts: str) -> re.Pattern[str]:
    return re.compile(_W + "(?:" + "|".join(alts) + ")" + _E)


_DELETE_VERB = _word("remove-item", "ri", "rm", "del", "erase", "rd", "rmdir")
_RECURSIVE = re.compile(r"(?:^| )(?:-r(?:e(?:c(?:u(?:r(?:s(?:e)?)?)?)?)?)?|-rf|-fr|\\s)(?= |$|\\)")
_RED_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (_word("taskkill", "stop-process", "spps", "kill"), KILL, "termina processi"),
    (re.compile(_W + r"(?:stop-service|spsv)" + _E + "|" + _W + r"(?:sc|net) stop" + _E), SERVICE, "ferma servizi di Windows"),
    (_word("stop-computer", "restart-computer", "shutdown", "logoff"), POWER, "spegne, riavvia o disconnette il computer"),
    (re.compile(_W + r"wsl(?: .*)? (?:--shutdown|--terminate|-t)" + _E), WSL_CONTROL,
     "ferma WSL (e con lui Docker e il backend di JARVIS)"),
    (_word("iex", "invoke-expression", "frombase64string"), DYNAMIC_CODE, "esegue codice costruito al volo, non valutabile"),
    (re.compile(r"(?:^| )-e(?:n(?:c(?:o(?:d(?:e(?:d(?:c(?:o(?:m(?:m(?:a(?:n(?:d)?)?)?)?)?)?)?)?)?)?)?)?)?(?= |$)"),
     DYNAMIC_CODE, "comando codificato (opaco)"),
    (re.compile(r"-verb runas|" + _W + "runas" + _E), DYNAMIC_CODE, "richiede privilegi di amministratore"),
    # 10.5 — distruttivo o che cambia la sicurezza (finora gialli): conferma singola con avviso forte
    (re.compile(_W + r"git .*(?<![\w-])reset .*--hard" + _E), GIT_DESTRUCTIVE, "scarta le modifiche non salvate (git reset --hard)"),
    (re.compile(_W + r"git .*(?<![\w-])clean .*(?:(?<= )-[a-z]*f[a-z]*(?= |$)|--force)"), GIT_DESTRUCTIVE,
     "cancella i file non tracciati (git clean -f)"),
    (re.compile(_W + r"git .*(?<![\w-])push .*(?:(?<= )-[a-z]*f[a-z]*(?= |$)|--force(?:-with-lease)?)"), GIT_DESTRUCTIVE,
     "riscrive la cronologia sul server (git push --force)"),
    (re.compile(_W + r"docker (?:[a-z-]+ )?prune" + _E), DOCKER_DESTRUCTIVE, "cancella container, immagini, reti o volumi inutilizzati (prune)"),
    (re.compile(_W + r"docker (?:container |image )?(?:rm|rmi|remove)(?: .*)? (?:-[a-z]*f[a-z]*|--force)(?= |$)"), DOCKER_DESTRUCTIVE,
     "rimuove forzatamente container o immagini"),
    (re.compile(_W + r"docker volume (?:rm|remove)" + _E), DOCKER_DESTRUCTIVE, "cancella volumi di dati (docker volume rm)"),
    (re.compile(_W + r"docker(?:-| )compose .*(?<![\w-])down .*(?:(?<= )-[a-z]*v[a-z]*(?= |$)|--volumes)"), DOCKER_DESTRUCTIVE,
     "ferma i servizi E cancella i loro volumi di dati (down -v)"),
    (_word("set-executionpolicy"), SECURITY_CHANGE, "cambia i criteri di esecuzione degli script di Windows"),
    (re.compile(_W + r"reg(?:\.exe)? (?:add|delete|import|copy|restore|load|save)(?: .*)? (?:hklm|hkey_local_machine)"), SECURITY_CHANGE,
     "modifica il registro di sistema (HKLM)"),
    (re.compile(_W + r"(?:set-itemproperty|new-itemproperty|remove-itemproperty|new-item|set-item)(?: .*)? (?:hklm|hkey_local_machine)"),
     SECURITY_CHANGE, "modifica il registro di sistema (HKLM)"),
    (re.compile(_W + r"net1? (?:user|localgroup) .*[/\\](?:add|delete|active|expires|passwordchg)"), SECURITY_CHANGE,
     "crea o modifica utenti e gruppi di Windows"),
    (_word("new-localuser", "set-localuser", "remove-localuser", "add-localgroupmember"), SECURITY_CHANGE, "crea o modifica utenti e gruppi di Windows"),
    (re.compile(_W + r"schtasks(?: .*)? [/\\](?:create|change|delete|run)"), SECURITY_CHANGE, "crea, modifica o avvia attività pianificate"),
    (re.compile(_W + r"sc(?:\.exe)? (?:create|delete|config|failure|sdset)" + _E), SECURITY_CHANGE, "crea, modifica o elimina servizi di Windows"),
    (_word("new-service", "remove-service", "set-service"), SECURITY_CHANGE, "crea, modifica o elimina servizi di Windows"),
    (re.compile(_W + r"netsh .*(?<![\w-])(?:add|set|delete) "), SECURITY_CHANGE, "modifica la configurazione di rete o del firewall (netsh)"),
    (re.compile(_W + r"(?:invoke-webrequest|iwr|invoke-restmethod|irm|curl|wget|start-bitstransfer|bitsadmin|certutil)" + _E +
                r".*\.(?:exe|ps1|bat|cmd|msi|msix|dll|vbs|vbe|js|jse|wsf|scr|hta|jar)(?![\w-])"),
     DOWNLOAD_EXEC, "scarica un file eseguibile o uno script"),
)

# Percorsi di sistema, cercati nel testo normalizzato (`/` già convertito in `\\`). Windows e Program Files: tutto
# l'albero; la radice del disco, `C:\\Users`, un profilo `C:\\Users\\nome` e `C:\\ProgramData`: solo loro (le cartelle
# DENTRO un profilo o ProgramData sono dati normali).
_END = r"(?=[ ,)]|$)"
_SYSTEM_PATH = re.compile(
    r"(?:^|[ ,(=])(?:"
    r"[a-z]:\\?" + _END +
    r"|(?:[a-z]:)?\\(?:windows|program files(?: \(x86\))?)(?=\\|[ ,)]|$)"
    r"|(?:[a-z]:)?\\users(?:\\[^\\ ,)]+)?" + _END +
    r"|(?:[a-z]:)?\\programdata" + _END +
    r"|(?:[a-z]:)?\\(?:system volume information|recovery|boot)(?=\\|[ ,)]|$)"
    r"|%(?:systemroot|windir|programfiles|programfiles\(x86\)|systemdrive|programdata)%"
    r"|\$env:(?:systemroot|windir|programfiles|programfiles\(x86\)|systemdrive|programdata)"
    r")"
)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"secrets\\host_bridge"), SECRETS, "i segreti del bridge (chiave e known_hosts) non si leggono né si toccano"),
    (re.compile(r"(?<![\w.-])(?:id_ed25519|id_rsa|id_ecdsa|ssh_host_\w+_key)(?![\w-])"), SECRETS, "chiavi private"),
    (re.compile(r"(?<![\w-])(?:administrators_)?authorized_keys(?![\w-])|(?<![\w-])sshd_config(?![\w-])|programdata\\ssh(?![\w-])"),
     SSH_CONFIG, "la configurazione SSH dell'host non si modifica da qui"),
    (re.compile(r"(?:^|[\\ =:,(])\.env(?:\.(?!example(?![\w-])|sample(?![\w-])|template(?![\w-]))[\w-]+)*(?=$|[\\ ;|,)&])"),
     SECRETS, "i file .env contengono segreti"),
    (re.compile(r"(?<![\w-])\.env(?:\.(?!example(?![\w-])|sample(?![\w-])|template(?![\w-]))[\w-]+)*(?![\w.-])"),
     SECRETS, "i file .env contengono segreti"),
)

_FORBIDDEN_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (_word("format-volume", "clear-disk", "remove-partition", "initialize-disk", "diskpart"), DISK, "formattazione o cancellazione di dischi"),
    (re.compile(_W + r"format [a-z]:"), DISK, "formattazione di un disco"),
    (re.compile(_W + r"cipher [/\\]w"), DISK, "cancellazione sicura dello spazio libero"),
    (re.compile(_W + r"wsl(?: .*)? --unregister" + _E), WSL_CONTROL, "cancellazione di una distribuzione WSL"),
    (re.compile(_W + r"set-netfirewallprofile(?: .*)? -enabled (?:false|0|\$false|no)"), FIREWALL, "firewall disattivato globalmente"),
    (re.compile(_W + r"netsh (?:adv)?firewall set .*(?:state off|opmode disable)"), FIREWALL, "firewall disattivato globalmente"),
    (re.compile(_W + r"set-mppreference(?: .*)? -disable"), DEFENDER, "disattivazione di Windows Defender"),
    (re.compile(_W + r"add-mppreference(?: .*)? -exclusion"), DEFENDER, "esclusioni di Windows Defender"),
)
_STARTUP_KEY = re.compile(r"currentversion\\run(?:once|onceex|services)?(?![\w])")
_STARTUP_WRITE = re.compile(
    _W + r"(?:set-itemproperty|sp|new-itemproperty|new-item|ni|set-item|reg(?:\.exe)? (?:add|import|copy|restore))" + _E
)


def _worst(items: list[tuple[str, Reason, str | None]]) -> tuple[str, list[Reason]]:
    level = max((lv for lv, _, _ in items), key=lambda lv: _ORDER[lv])
    reasons = [r for lv, r, _ in items if lv == level]
    return level, reasons



# ------------------------------------------------------------------- espressioni pure (proprietà calcolate)
# `Format-Table Name, @{Name='RAM (MB)';Expression={[math]::Round($_.WorkingSet / 1MB, 2)}}` è lettura pura. Si
# ammette SOLO un blocco fatto di: proprietà di `$_`, numeri (con KB/MB/GB/TB), + - * / ( ) , e [math]::Round/Floor/
# Ceiling/Abs; nei `Where-Object { ... }` anche un confronto (-gt -lt -ge -le -eq -ne -like -match) con numero o stringa.
# Qualunque altra cosa lascia il blocco com'è, e quindi il comando non è verde.

_TOK = re.compile(
    r"\s*(?:(?P<prop>\$_\.[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)|(?P<num>\d+(?:\.\d+)?(?:KB|MB|GB|TB)?)"
    r"|(?P<fn>\[math\]::(?:Round|Floor|Ceiling|Abs))|(?P<cmp>-(?:gt|lt|ge|le|eq|ne|like|notlike|match))(?![\w-])"
    r"|(?P<str>'[^'`$]*')|(?P<op>[()+\-*/,]))", re.IGNORECASE)


def _safe_block(text: str, allow_compare: bool) -> bool:
    toks: list[tuple[str, str]] = []
    pos = 0
    text = text.strip()
    if not text:
        return False
    while pos < len(text):
        m = _TOK.match(text, pos)
        if not m or m.end() == pos:
            return False
        kind = m.lastgroup or ""
        toks.append((kind, m.group(kind)))
        pos = m.end()
        if len(toks) > 60:
            return False
    i = 0

    def peek() -> tuple[str, str]:
        return toks[i] if i < len(toks) else ("", "")

    def atom() -> bool:
        nonlocal i
        kind, val = peek()
        if kind in ("prop", "num"):
            i += 1
            return True
        if kind == "op" and val == "(":
            i += 1
            if not expr():
                return False
            if peek() != ("op", ")"):
                return False
            i += 1
            return True
        if kind == "fn":
            i += 1
            if peek() != ("op", "("):
                return False
            i += 1
            if not expr():
                return False
            if peek() == ("op", ","):
                i += 1
                if peek()[0] != "num":
                    return False
                i += 1
            if peek() != ("op", ")"):
                return False
            i += 1
            return True
        return False

    def term() -> bool:
        nonlocal i
        if peek() == ("op", "-"):
            i += 1
        return atom()

    def expr() -> bool:
        nonlocal i
        if not term():
            return False
        while peek()[0] == "op" and peek()[1] in "+-*/":
            i += 1
            if not term():
                return False
        return True

    if not expr():
        return False
    if allow_compare and peek()[0] == "cmp":
        i += 1
        if peek()[0] == "str":
            i += 1
        elif not expr():
            return False
    return i == len(toks)


_CALC_PROP = re.compile(
    r"@\{\s*(?:(?:Name|N|Label|L)\s*=\s*(?:'[^'`$]*'|\w+)\s*;\s*(?:Expression|E)\s*=\s*\{(?P<a>[^{}]*)\}"
    r"|(?:Expression|E)\s*=\s*\{(?P<b>[^{}]*)\}\s*;\s*(?:Name|N|Label|L)\s*=\s*(?:'[^'`$]*'|\w+))\s*;?\s*\}",
    re.IGNORECASE)
_FILTER_BLOCK = re.compile(r"(?<![\w-])(?P<cmd>where-object|sort-object)(?P<sp>\s+)\{(?P<body>[^{}]*)\}", re.IGNORECASE)


def _neutralise_pure_blocks(code: str) -> str:
    """Sostituisce i blocchi puramente aritmetici/di confronto con un segnaposto innocuo (solo se superano il controllo)."""
    def prop(m: re.Match[str]) -> str:
        body = m.group("a") if m.group("a") is not None else m.group("b")
        return "CALCPROP" if _safe_block(body, allow_compare=False) else m.group(0)

    def block(m: re.Match[str]) -> str:
        ok = _safe_block(m.group("body"), allow_compare=m.group("cmd").lower() == "where-object")
        return f"{m.group('cmd')}{m.group('sp')}CALCBLOCK" if ok else m.group(0)

    return _FILTER_BLOCK.sub(block, _CALC_PROP.sub(prop, code))

# ---------------------------------------------------------------------------------------------- valutazione

_MAX_CODE_CHARS = 20_000


def assess(language: str, code: str) -> Assessment:
    """Valuta `code` (PowerShell o cmd). Mai eccezioni: l'input anomalo diventa giallo non salvabile o peggio."""
    if language not in (POWERSHELL, CMD):
        return Assessment(YELLOW, (Reason(BROKEN, "Linguaggio non riconosciuto."),))
    if not isinstance(code, str) or not code.strip() or len(code) > _MAX_CODE_CHARS:
        return Assessment(YELLOW, (Reason(BROKEN, "Comando vuoto o fuori misura: non valutabile."),))

    # 1) Segreti e configurazione SSH: vietati ovunque compaiano (anche dentro stringhe), qualunque sia il comando.
    whole = _flat(code)
    forbidden: list[Reason] = []
    for rx, tag, msg in _SECRET_PATTERNS:
        if rx.search(whole):
            forbidden.append(Reason(tag, msg))
    if forbidden:
        return Assessment(FORBIDDEN, _dedupe(forbidden))

    if language == POWERSHELL:
        code = _data_herestrings(code)
        code = _neutralise_pure_blocks(code)
    masked, dq, broken = _mask(code, language)
    if broken:
        return Assessment(YELLOW, (Reason(BROKEN, "Virgolette non chiuse: il comando non è valutabile."),))
    statements = _split(masked)
    if not statements:
        return Assessment(YELLOW, (Reason(BROKEN, "Nessun comando riconoscibile."),))

    # 2) Caratteristiche sintattiche dell'intero comando (fuori dalle stringhe).
    redirect = ">" in masked or "<" in masked
    dynamic = _has_dynamic_syntax(masked, dq, language)
    chained = len(statements) > 1

    items: list[tuple[str, Reason, str | None]] = []
    stage_kinds: list[str | None] = []
    for stmt in statements:
        stages = [_stage(code, masked, r, language) for r in stmt]
        flat_stmt = " | ".join(s.flat for s in stages)
        # Vietati sul testo dell'istruzione (vale anche per i wrapper: `cmd /c "rd /s /q C:\Windows"`).
        f = _forbidden_in_statement(stages, flat_stmt)
        if f:
            return Assessment(FORBIDDEN, tuple(f))
        level, reasons, kinds = _assess_statement(stages, flat_stmt)
        for r in reasons:
            items.append((level, r, None))
        stage_kinds.extend(kinds)

    level, reasons = _worst(items)
    if level == GREEN:
        # Guardia anti-trucco: il verde richiede UN solo comando, pulito.
        if chained:
            return Assessment(YELLOW, (Reason(CHAINED, "Più comandi concatenati (; && || &): serve la tua conferma."),))
        if redirect:
            return Assessment(YELLOW, (Reason(REDIRECT, "Redirezione dell'output su file (> >> <): serve la tua conferma."),))
        if dynamic:
            return Assessment(YELLOW, (Reason(DYNAMIC, "Sintassi dinamica (sottoshell, variabili, parentesi, blocchi): serve la tua conferma."),))
        return Assessment(GREEN, (Reason(READ_ONLY, "Comando di sola lettura/diagnostica."),))

    if level == YELLOW:
        kind = None
        # Famiglia riconosciuta solo nella prima fase; le fasi successive possono essere solo filtri innocui
        # (`New-Item ... | Select-Object FullName`): ogni altra fase ha già un motivo UNKNOWN/WRAPPER.
        only_filters_after = not any(r.tag in (UNKNOWN, WRAPPER) for r in reasons)
        if stage_kinds and stage_kinds[0] is not None and only_filters_after and not (chained or redirect or dynamic):
            kind = stage_kinds[0]
        extra: list[Reason] = []
        if chained:
            extra.append(Reason(CHAINED, "Più comandi concatenati."))
        if redirect:
            extra.append(Reason(REDIRECT, "Redirezione dell'output su file."))
        if dynamic:
            extra.append(Reason(DYNAMIC, "Sintassi dinamica."))
        return Assessment(YELLOW, _dedupe(list(reasons) + extra), kind)
    return Assessment(level, _dedupe(reasons))


def _dedupe(reasons: list[Reason]) -> tuple[Reason, ...]:
    seen: dict[tuple[str, str], Reason] = {}
    for r in reasons:
        seen.setdefault((r.tag, r.message), r)
    return tuple(seen.values())


def _has_dynamic_syntax(masked: str, dq: list[str], language: str) -> bool:
    if language == POWERSHELL:
        if any(ch in masked for ch in "`{}()[]+"):
            return True
        if "@(" in masked or "$(" in masked:
            return True
        if re.search(r"\$(?!env:\w)", masked, re.IGNORECASE):
            return True
        return any(re.search(r"\$(?!env:\w)|`", seg, re.IGNORECASE) for seg in dq)
    if any(ch in masked for ch in "^%(){}[]+"):
        return True
    return any("%" in seg or "^" in seg for seg in dq)


_HERESTRING = re.compile(r"@'[ \t]*\r?\n.*?\r?\n'@|@\"[ \t]*\r?\n.*?\r?\n\"@", re.DOTALL)
# Se FUORI dagli here-string compaiono cancellazioni, codice dinamico, wrapper o comandi/operatori che potrebbero eseguire
# il testo, l'here-string resta nell'analisi (potrebbe essere un percorso o un comando).
_NOT_PURE_DATA = re.compile(
    r"(?<![\w-])(?:remove-item|ri|rm|del|erase|rd|rmdir|iex|invoke-expression|invoke-command|icm|invoke-item|ii|"
    r"start-process|saps|start|powershell|pwsh|cmd|bash|sh|add-type|invoke-webrequest|iwr|curl|wget|"
    r"set-itemproperty|new-itemproperty|reg|regedit)(?![\w-])|\[scriptblock\]|&|\.invoke\(|\bscriptblock\b",
    re.IGNORECASE,
)


def _data_herestrings(code: str) -> str:
    """
    Un here-string è testo letterale (tipicamente il contenuto di un file da scrivere: prosa con «del», «rd»…).
    Se il resto del comando non ha nulla che possa eseguirlo o usarlo come percorso, il suo corpo non viene analizzato
    come comando: si sostituisce con una stringa neutra.
    """
    if not _HERESTRING.search(code):
        return code
    outside = _HERESTRING.sub("'hs'", code)
    if _NOT_PURE_DATA.search(outside):
        return code
    return outside


def _forbidden_in_statement(stages: list[_Stage], flat_stmt: str) -> list[Reason]:
    out: list[Reason] = []
    for rx, tag, msg in _FORBIDDEN_PATTERNS:
        if rx.search(flat_stmt):
            out.append(Reason(tag, msg))
    if _STARTUP_KEY.search(flat_stmt) and _STARTUP_WRITE.search(flat_stmt):
        out.append(Reason(STARTUP_KEY, "modifica delle chiavi di avvio automatico del registro"))
    # Cancellazione di cartelle di sistema (anche dentro wrapper: si guardano tutti i «pezzi» dell'istruzione).
    if _DELETE_VERB.search(flat_stmt) and _SYSTEM_PATH.search(flat_stmt):
        out.append(Reason(SYSTEM_PATH, "cancellazione di una cartella di sistema (Windows, Program Files, radice del disco)"))
    return out


def _assess_statement(stages: list[_Stage], flat_stmt: str) -> tuple[str, list[Reason], list[str | None]]:
    """Livello di un'istruzione (le sue fasi in pipeline) e, per il giallo, le famiglie riconosciute."""
    # Rosso: conferma singola obbligatoria. Si cerca sul testo, così vale anche dentro i wrapper.
    red: list[Reason] = []
    green_by_name = _is_green_statement(stages)
    if not green_by_name:
        for rx, tag, msg in _RED_PATTERNS:
            if rx.search(flat_stmt):
                red.append(Reason(tag, f"Il comando {msg}."))
        for idx, st in enumerate(stages):
            if _DELETE_VERB.fullmatch(st.name) or st.name in ("remove-item", "ri", "rm", "del", "erase", "rd", "rmdir"):
                if idx > 0:
                    red.append(Reason(PIPED_DELETE, "Cancella ciò che arriva da un'altra fase della pipeline."))
        # Cancellazione ricorsiva (anche dentro un wrapper, `cmd /c "del /s ..."`): si cerca sul testo dell'istruzione.
        if not red and _DELETE_VERB.search(flat_stmt) and _RECURSIVE.search(flat_stmt):
            red.append(Reason(RECURSIVE_DELETE, "Cancellazione ricorsiva."))
    if red:
        return RED, red, []

    if green_by_name:
        return GREEN, [Reason(READ_ONLY, "Comando di sola lettura/diagnostica.")], []

    # Giallo: tutto il resto. Una famiglia riconosciuta (UNA sola fase) si può approvare per la chat.
    kinds: list[str | None] = []
    reasons: list[Reason] = []
    for idx, st in enumerate(stages):
        kind = _yellow_kind(st) if idx == 0 else None
        kinds.append(kind)
        if kind:
            reasons.append(Reason(MODIFIES, f"Modifica reversibile: {kind}."))
        elif st.name in ("cmd", "powershell", "pwsh", "bash", "sh", "start", "start-process", "saps", "invoke-command", "icm"):
            reasons.append(Reason(WRAPPER, f"«{st.name}» avvia un altro comando che non è valutabile."))
        elif not (idx > 0 and _is_filter(st)):
            reasons.append(Reason(UNKNOWN, f"«{st.name or '?'}» non è nell'elenco dei comandi di sola lettura."))
    if not reasons:
        reasons.append(Reason(UNKNOWN, "Comando non riconosciuto."))
    return YELLOW, reasons, kinds


def _is_filter(st: _Stage) -> bool:
    return (not st.has_path) and st.name in GREEN_FILTERS


def _is_green_statement(stages: list[_Stage]) -> bool:
    for idx, st in enumerate(stages):
        if st.has_path or not st.name:
            return False
        if idx == 0:
            if st.name not in _GREEN_COMMANDS or not _green_args_ok(st.name, st.args):
                return False
        elif st.name in _GREEN_COMMANDS and st.name in ("select-string", "sls"):
            continue
        elif not _is_filter(st):
            return False
    return True


# ------------------------------------------------------------------------------------------- grant per chat

def grant_key(assessment: Assessment) -> str | None:
    """Chiave da salvare per «approva questo tipo di comando per tutta la chat», o None se non è consentito."""
    return assessment.kind if assessment.saveable else None
