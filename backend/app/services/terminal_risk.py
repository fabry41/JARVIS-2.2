"""
Valutazione del rischio di uno script per il terminale sandboxato (Fase 5, Blocco 5.2).

Esito:
- `low`       → parte subito nel sandbox (niente rete, utente non privilegiato, limiti di risorse);
- `elevated`  → serve l'approvazione umana (rete, installazioni, cancellazioni ricorsive, percorsi fuori dal
                sandbox, esecuzione dinamica, processi in background...);
- `forbidden` → non parte mai, nemmeno con approvazione (fork bomb, mkfs, rm della radice, spegnimento...).

ATTENZIONE: è un'euristica statica, aggirabile da codice offuscato. NON è il confine di sicurezza: serve a
decidere QUANDO CHIEDERE CONFERMA all'utente. Il confine reale è il sandbox (`sandbox.py`): utente non
privilegiato, limiti di risorse, rete bloccata da seccomp, ambiente pulito, timeout, uccisione dei processi.

Modulo puro: nessun I/O.
"""
from __future__ import annotations

import ast
import os
import re
import shlex
from collections.abc import Iterable
from dataclasses import dataclass

from app.services.tool_policy import is_within

LOW = "low"
ELEVATED = "elevated"
FORBIDDEN = "forbidden"

# Etichette dei motivi (stabili: le usano audit e frontend).
NETWORK = "network"
INSTALL = "install"
DESTRUCTIVE = "destructive"
PRIVILEGE = "privilege"
PROCESS_CONTROL = "process_control"
OUTSIDE_PATH = "outside_path"
DYNAMIC_CODE = "dynamic_code"
SUBPROCESS = "subprocess"

# Dopo l'approvazione, questi motivi tolgono il blocco di rete per quella sola esecuzione.
NETWORK_TAGS = frozenset({NETWORK, INSTALL})

_MAX_DEPTH = 3


@dataclass(frozen=True)
class Reason:
    tag: str
    message: str


@dataclass(frozen=True)
class Assessment:
    level: str
    reasons: tuple[Reason, ...]

    @property
    def needs_network(self) -> bool:
        return any(r.tag in NETWORK_TAGS for r in self.reasons)

    @property
    def tags(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(r.tag for r in self.reasons))


# ------------------------------------------------------------------------------------------- vietati

_FORBIDDEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rx, re.IGNORECASE | re.MULTILINE), msg)
    for rx, msg in (
        (r":\s*\(\s*\)\s*\{[^}]*:\s*\|\s*:", "fork bomb"),
        (r"(?:^|[;&|(]|\bsudo\s)\s*mkfs(\.\w+)?(?![\w-])", "formattazione di un disco (mkfs)"),
        (r"(?<![\w-])dd\b[^\n;|&]*\bof=\s*/dev/", "scrittura diretta su un dispositivo (dd of=/dev/...)"),
        (r">\s*/dev/(sd|nvme|hd|vd|xvd|mmcblk)", "scrittura diretta su un disco"),
        (r"--no-preserve-root", "rm --no-preserve-root"),
        (r"(?:^|[;&|(]|\bsudo\s)\s*(shutdown|reboot|halt|poweroff)(?![\w-])", "spegnimento o riavvio della macchina"),
        (r"(?:^|[;&|(]|\bsudo\s)\s*init\s+[06](?!\d)", "cambio di runlevel (spegnimento/riavvio)"),
        (r"systemctl\s+(poweroff|reboot|halt|kexec)", "spegnimento o riavvio della macchina"),
        (r"(?<![\w-])(?:chmod|chown|chgrp)\b[^\n;|&]*\s(?:-\w*R\w*|--recursive)\b[^\n;|&]*\s(?:/|/\*|~|\$HOME)(?=[\s\"';|&)]|$)",
         "cambio ricorsivo di permessi o proprietario della radice o della home"),
        (r"rm\s+(-\w+\s+)*-\w*[rR]\w*\s+(-\w+\s+)*(/|~|\$HOME|\$\{HOME\}|/\*|~/\*)(?=[\s\"';|&)]|$)",
         "cancellazione ricorsiva della radice o della home"),
    )
)
_FORBIDDEN_TARGETS = frozenset({
    "/", "/*", "~", "~/", "~/*", "$HOME", "${HOME}", "$HOME/", "/home", "/etc", "/usr", "/var", "/bin", "/lib",
    "/boot", "/root", "/mnt", "/dev", "/proc", "/sys",
})

# ------------------------------------------------------------------------------------------- comandi

_NETWORK_CMDS = frozenset({
    "curl", "wget", "nc", "ncat", "netcat", "telnet", "ssh", "scp", "sftp", "rsync", "ftp", "tftp", "ping",
    "ping6", "traceroute", "tracepath", "nslookup", "dig", "host", "nmap", "socat", "aria2c", "lynx", "links", "w3m",
})
_GIT_NETWORK_SUBCMDS = frozenset({"clone", "fetch", "pull", "push", "remote", "submodule", "ls-remote"})
_PY_INSTALLERS = frozenset({"pip", "pip3", "pipx", "uv", "poetry", "conda", "mamba", "pdm"})
_PKG_VERBS = frozenset({
    "install", "i", "add", "ci", "update", "upgrade", "download", "sync", "get", "dlx", "create", "exec", "x",
})
_JS_INSTALLERS = frozenset({"npm", "npx", "yarn", "pnpm", "bun", "bunx", "cargo", "go", "gem", "composer", "bundle"})
_SYSTEM_PKG_CMDS = frozenset({"apt", "apt-get", "aptitude", "dpkg", "yum", "dnf", "apk", "brew", "snap", "pacman", "zypper"})
_PRIVILEGE_CMDS = frozenset({
    "sudo", "su", "doas", "pkexec", "runuser", "chroot", "unshare", "nsenter", "mount", "umount", "setcap",
    "capsh", "docker", "podman", "kubectl", "ctr", "nerdctl",
})
_PROCESS_CMDS = frozenset({
    "kill", "pkill", "killall", "skill", "systemctl", "service", "crontab", "at", "batch", "nohup", "setsid",
    "disown", "launchctl",
})
_DESTRUCTIVE_CMDS = frozenset({"shred", "wipefs", "dd", "mkswap", "fdisk", "parted", "truncate"})
_RECURSIVE_ATTR_CMDS = frozenset({"chmod", "chown", "chgrp"})
_WRAPPERS = frozenset({"env", "nohup", "time", "command", "exec", "nice", "ionice", "stdbuf", "xargs", "timeout", "builtin"})
_SHELLS = frozenset({"bash", "sh", "dash", "zsh", "ksh"})
_PYTHONS = re.compile(r"^python(\d+(\.\d+)*)?$")
_SHELL_KEYWORDS = frozenset({"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "for", "in", "case", "esac", "!", "{", "}"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_DURATION = re.compile(r"^\d+(\.\d+)?[smhd]?$")
_SEPARATORS = re.compile(r"^[;&|()]+$")

# --------------------------------------------------------------------------------------------- python

_PY_NETWORK_MODULES = frozenset({
    "socket", "ssl", "requests", "urllib", "urllib3", "http", "httpx", "aiohttp", "ftplib", "smtplib", "poplib",
    "imaplib", "telnetlib", "xmlrpc", "websocket", "websockets", "paramiko", "asyncssh", "pycurl", "grpc", "zmq",
})
_PY_DYNAMIC_CALLS = frozenset({"eval", "exec", "compile", "__import__"})
_PY_PROCESS_ATTRS = frozenset({"kill", "killpg", "fork", "forkpty", "abort"})
_PY_SPAWN_ATTRS = frozenset({
    "system", "popen", "execv", "execve", "execvp", "execvpe", "execl", "execle", "execlp", "execlpe",
    "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe", "posix_spawn",
    "posix_spawnp",
})
_PY_SHELL_CALLS = frozenset({
    "os.system", "os.popen", "subprocess.run", "subprocess.call", "subprocess.check_call", "subprocess.check_output",
    "subprocess.Popen", "subprocess.getoutput", "subprocess.getstatusoutput",
})
_PY_PRIVILEGE_ATTRS = frozenset({"setuid", "setgid", "setresuid", "setresgid", "chroot", "setgroups"})
_PY_TEXT_NETWORK = re.compile(
    r"^\s*(?:import|from)\s+(?:%s)\b" % "|".join(sorted(_PY_NETWORK_MODULES)), re.MULTILINE
)

# ---------------------------------------------------------------------------------------------- percorsi

_SAFE_PREFIXES = (
    "/usr/", "/bin/", "/sbin/", "/lib/", "/lib64/", "/tmp/", "/dev/fd/", "/dev/null", "/dev/zero", "/dev/urandom",
    "/dev/random", "/dev/stdin", "/dev/stdout", "/dev/stderr", "/dev/tty",
)
_PATH_RX = re.compile(r"(?<![\w.~$:/\-)])/(?:[\w.@+\-]+/?)+")
_DOTDOT_RX = re.compile(r"(?:^|[\s\"'=:(<>|;&])\.\.(?:/|$|[\s\"'])")
_PIPE_TO_INTERPRETER = re.compile(r"\|\s*(?:sudo\s+)?(?:ba|z|k|da)?sh\b|\|\s*(?:sudo\s+)?python[\d.]*\b|\|\s*(?:sudo\s+)?perl\b")
_DEV_TCP = re.compile(r"/dev/(?:tcp|udp)/")


class _Collector:
    def __init__(self) -> None:
        self._seen: set[tuple[str, str]] = set()
        self.reasons: list[Reason] = []
        self.forbidden: list[str] = []

    def add(self, tag: str, message: str) -> None:
        key = (tag, message)
        if key not in self._seen:
            self._seen.add(key)
            self.reasons.append(Reason(tag, message))

    def forbid(self, message: str) -> None:
        if message not in self.forbidden:
            self.forbidden.append(message)


# ------------------------------------------------------------------------------------------- bash

def _tokenize_line(line: str) -> list[str] | None:
    try:
        lex = shlex.shlex(line, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = "#"
        return list(lex)
    except ValueError:
        return None


def _split_commands(tokens: list[str]) -> list[list[str]]:
    commands: list[list[str]] = []
    current: list[str] = []
    for tok in tokens:
        if _SEPARATORS.match(tok):
            if current:
                commands.append(current)
            current = []
        else:
            current.append(tok)
    if current:
        commands.append(current)
    return commands


def _base(token: str) -> str:
    return os.path.basename(token.lstrip("`$({"))


def _recursive_flag(args: Iterable[str]) -> bool:
    for a in args:
        if a in ("--recursive", "--force"):
            return True
        if a.startswith("-") and not a.startswith("--") and re.search(r"[rRf]", a[1:]):
            return True
    return False


def _analyse_command(words: list[str], col: _Collector, depth: int) -> None:
    # prefissi: parole chiave di shell, assegnazioni di variabili
    while words and (words[0] in _SHELL_KEYWORDS or _ASSIGNMENT.match(words[0])):
        words = words[1:]
    if not words:
        return
    words[0] = words[0].lstrip("`$({")
    cmd = _base(words[0])
    args = words[1:]

    if cmd in _PRIVILEGE_CMDS:
        col.add(PRIVILEGE, f"Comando privilegiato o di isolamento («{cmd}»)")
    if cmd in _PROCESS_CMDS:
        col.add(PROCESS_CONTROL, f"Controllo di processi o servizi («{cmd}»)")

    # comandi che ne eseguono un altro: si valuta anche quello avvolto
    if cmd in _WRAPPERS or cmd in {"sudo", "doas", "pkexec", "runuser", "setsid"}:
        rest = list(args)
        if cmd == "timeout":
            while rest and (rest[0].startswith("-") or _DURATION.match(rest[0])):
                takes_value = rest[0] in {"-s", "-k", "--signal", "--kill-after"}
                rest = rest[2:] if takes_value else rest[1:]
        else:
            while rest and (rest[0].startswith("-") or _ASSIGNMENT.match(rest[0])):
                rest = rest[1:]
        if rest:
            _analyse_command(rest, col, depth)
        return

    # Vietati anche a livello di comando (copre le stringhe passate da Python a os.system/subprocess)
    if cmd in {"shutdown", "reboot", "halt", "poweroff"}:
        col.forbid("spegnimento o riavvio della macchina")
    if cmd == "init" and args[:1] in (["0"], ["6"]):
        col.forbid("cambio di runlevel (spegnimento/riavvio)")
    if cmd == "mkfs" or cmd.startswith("mkfs."):
        col.forbid("formattazione di un disco (mkfs)")
    if cmd == "systemctl" and args[:1] and args[0] in {"poweroff", "reboot", "halt", "kexec"}:
        col.forbid("spegnimento o riavvio della macchina")
    if cmd == "dd" and any(a.startswith("of=/dev/") for a in args):
        col.forbid("scrittura diretta su un dispositivo (dd of=/dev/...)")
    if cmd in _NETWORK_CMDS:
        col.add(NETWORK, f"Accesso alla rete («{cmd}»)")
    if cmd in _SYSTEM_PKG_CMDS:
        col.add(INSTALL, f"Gestione di pacchetti di sistema («{cmd}»)")
        col.add(NETWORK, f"Accesso alla rete («{cmd}»)")
    if cmd == "git":
        sub = next((a for a in args if not a.startswith("-")), "")
        if sub in _GIT_NETWORK_SUBCMDS:
            col.add(NETWORK, f"Accesso alla rete («git {sub}»)")
        if sub == "reset" and "--hard" in args:
            col.add(DESTRUCTIVE, "Perdita di modifiche non salvate («git reset --hard»)")
        if sub == "clean" and any(a.startswith("-") and "f" in a for a in args):
            col.add(DESTRUCTIVE, "Cancellazione di file non tracciati («git clean -f»)")
    if cmd in _PY_INSTALLERS and any(a in _PKG_VERBS for a in args):
        col.add(INSTALL, f"Installazione di pacchetti («{cmd}»)")
        col.add(NETWORK, f"Accesso alla rete («{cmd}»)")
    if cmd in _JS_INSTALLERS and (cmd in {"npx", "bunx"} or any(a in _PKG_VERBS for a in args)):
        col.add(INSTALL, f"Installazione o scaricamento di pacchetti («{cmd}»)")
        col.add(NETWORK, f"Accesso alla rete («{cmd}»)")
    if cmd == "rm":
        if _recursive_flag(args):
            col.add(DESTRUCTIVE, "Cancellazione ricorsiva o forzata («rm»)")
        targets = [a for a in args if not a.startswith("-")]
        if any(t.rstrip("/") in _FORBIDDEN_TARGETS or t in _FORBIDDEN_TARGETS for t in targets) and _recursive_flag(args):
            col.forbid("cancellazione ricorsiva della radice, della home o di una cartella di sistema")
    if cmd == "find" and ("-delete" in args or ("-exec" in args and any(_base(a) == "rm" for a in args))):
        col.add(DESTRUCTIVE, "Cancellazione di file («find -delete / -exec rm»)")
    if cmd in _DESTRUCTIVE_CMDS:
        col.add(DESTRUCTIVE, f"Operazione potenzialmente distruttiva («{cmd}»)")
    if cmd in _RECURSIVE_ATTR_CMDS and any(a in ("-R", "-r", "--recursive") for a in args):
        col.add(DESTRUCTIVE, f"Modifica ricorsiva di permessi o proprietà («{cmd} -R»)")
    if cmd == "eval":
        col.add(DYNAMIC_CODE, "Esecuzione di codice costruito dinamicamente («eval»)")
        _analyse_shell_text(" ".join(args), col, depth + 1)
    if cmd in _SHELLS:
        if "-c" in args:
            idx = args.index("-c")
            if idx + 1 < len(args):
                _analyse_shell_text(args[idx + 1], col, depth + 1)
        elif args and not args[0].startswith("-"):
            pass  # esegue un file: lo ha scritto lo stesso agente in un'esecuzione già valutata
    if _PYTHONS.match(cmd):
        if "-c" in args:
            idx = args.index("-c")
            if idx + 1 < len(args):
                _analyse_python(args[idx + 1], col)
        for i, a in enumerate(args):
            if a == "-m" and i + 1 < len(args) and args[i + 1] in {"pip", "ensurepip", "pipx"}:
                col.add(INSTALL, "Installazione di pacchetti («python -m pip»)")
                col.add(NETWORK, "Accesso alla rete («python -m pip»)")


def _analyse_shell_text(code: str, col: _Collector, depth: int) -> None:
    if depth > _MAX_DEPTH:
        col.add(DYNAMIC_CODE, "Script annidato troppo in profondità per essere valutato")
        return
    for line in code.splitlines():
        tokens = _tokenize_line(line)
        if tokens is None:
            tokens = line.replace(";", " ; ").replace("|", " | ").replace("&", " & ").split()
        for words in _split_commands(tokens):
            _analyse_command(words, col, depth)


# -------------------------------------------------------------------------------------------- python

def _dotted(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _analyse_python(code: str, col: _Collector) -> None:
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        # Il codice non compila: verrà solo un errore di sintassi nel sandbox. Si usano comunque i segnali testuali.
        if re.search(r"\bsubprocess\b|os\.(system|popen|exec\w*|spawn\w*)\b", code):
            col.add(SUBPROCESS, "Può avviare altri programmi (subprocess / os.system)")
        if re.search(r"\b(eval|exec|__import__)\s*\(", code):
            col.add(DYNAMIC_CODE, "Esecuzione di codice costruito dinamicamente")
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _py_module(alias.name, col)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                _py_module(node.module, col)
        elif isinstance(node, ast.Call):
            name = _dotted(node.func)
            last = name.rsplit(".", 1)[-1] if name else ""
            if name in _PY_SHELL_CALLS and node.args:
                # Il comando passato come stringa/lista costante si valuta come shell (rete, vietati, ecc.)
                first = node.args[0]
                text = None
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    text = first.value
                elif isinstance(first, (ast.List, ast.Tuple)) and all(
                    isinstance(e, ast.Constant) and isinstance(e.value, str) for e in first.elts
                ):
                    text = " ".join(e.value for e in first.elts)  # type: ignore[attr-defined]
                if text:
                    _analyse_shell_text(text, col, 1)
            if isinstance(node.func, ast.Name) and node.func.id in _PY_DYNAMIC_CALLS:
                col.add(DYNAMIC_CODE, f"Esecuzione di codice costruito dinamicamente ({node.func.id})")
            elif name.startswith("os.") and last in _PY_SPAWN_ATTRS:
                col.add(SUBPROCESS, f"Può avviare altri programmi ({name})")
            elif name.startswith("os.") and last in _PY_PROCESS_ATTRS:
                col.add(PROCESS_CONTROL, f"Controllo di processi ({name})")
            elif name.startswith("os.") and last in _PY_PRIVILEGE_ATTRS:
                col.add(PRIVILEGE, f"Cambio di privilegi ({name})")
            elif last == "rmtree":
                col.add(DESTRUCTIVE, "Cancellazione ricorsiva di cartelle (shutil.rmtree)")
            elif name.endswith("importlib.import_module") or name == "import_module":
                col.add(DYNAMIC_CODE, "Importazione dinamica di moduli")


def _py_module(name: str, col: _Collector) -> None:
    root = name.split(".")[0]
    if root in _PY_NETWORK_MODULES:
        col.add(NETWORK, f"Accesso alla rete (modulo «{root}»)")
    elif root == "subprocess":
        col.add(SUBPROCESS, "Può avviare altri programmi (modulo «subprocess»)")
    elif root in {"ctypes", "cffi"}:
        col.add(DYNAMIC_CODE, f"Codice nativo (modulo «{root}»)")
    elif root in {"pty", "pexpect"}:
        col.add(SUBPROCESS, f"Può avviare altri programmi (modulo «{root}»)")


# ------------------------------------------------------------------------------------------- pubblico

def assess(
    language: str,
    code: str,
    *,
    workdir: str,
    allowed_roots: Iterable[str] = (),
) -> Assessment:
    """Valuta uno script. `workdir` e `allowed_roots` sono i percorsi che NON contano come «fuori dal sandbox»."""
    col = _Collector()

    for rx, message in _FORBIDDEN_PATTERNS:
        if rx.search(code):
            col.forbid(message)

    if language == "python":
        _analyse_python(code, col)
    else:
        _analyse_shell_text(code, col, 0)

    # Segnali validi per qualunque linguaggio (heredoc con codice dentro uno script bash, ecc.)
    if _PY_TEXT_NETWORK.search(code):
        col.add(NETWORK, "Accesso alla rete (importa un modulo di rete)")
    if _DEV_TCP.search(code):
        col.add(NETWORK, "Accesso alla rete (/dev/tcp)")
    if _PIPE_TO_INTERPRETER.search(code):
        col.add(DYNAMIC_CODE, "Passa del testo a un interprete (codice costruito dinamicamente)")

    roots = [workdir, *allowed_roots]
    outside: list[str] = []
    for match in _PATH_RX.finditer(code):
        path = match.group(0).rstrip("/")
        if not path or path.startswith(_SAFE_PREFIXES) or (path + "/") in _SAFE_PREFIXES:
            continue
        if any(is_within(path, r) for r in roots):
            continue
        if path not in outside:
            outside.append(path)
    for path in outside[:5]:
        col.add(OUTSIDE_PATH, f"Percorso fuori dal sandbox: {path}")
    if len(outside) > 5:
        col.add(OUTSIDE_PATH, f"…e altri {len(outside) - 5} percorsi fuori dal sandbox")
    if _DOTDOT_RX.search(code):
        col.add(OUTSIDE_PATH, "Risale le cartelle con «..» (può uscire dal sandbox)")

    if col.forbidden:
        return Assessment(FORBIDDEN, tuple(Reason("forbidden", m) for m in col.forbidden))
    return Assessment(ELEVATED if col.reasons else LOW, tuple(col.reasons))
