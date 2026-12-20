"""
Policy dei tool agentici (Fase 5, Blocco 5.1).

Responsabilità:
- **Kill switch globali** (`terminal`, `filesystem`, `external`): quando uno è attivo la categoria di tool è
  bloccata, subito e per tutte le origini.
- **Allowlist di directory**: i tool locali toccano solo file dentro le radici autorizzate dall'utente.
- **Canonicalizzazione dei percorsi**: `..`, symlink e percorsi relativi non possono uscire dalle radici; le
  radici stesse devono restare quelle autorizzate (un symlink ripuntato altrove le disattiva).
- **File sensibili** (chiavi, `.env`, `.ssh`, `.git`…) mai leggibili, nemmeno dentro una radice autorizzata.
- **Persistenza** in un file JSON scritto in modo atomico. Fail-closed: file corrotto → valori sicuri di default,
  il file danneggiato viene messo da parte (mai sovrascritto in silenzio).

Il modulo non esegue I/O sui contenuti dei file: restituisce solo percorsi già validati.
"""
from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.core.logging_config import get_logger

logger = get_logger("tool_policy")

KILL_SWITCH_NAMES: tuple[str, ...] = ("terminal", "filesystem", "external", "knowledge", "host_terminal")
# Default sicuro: il terminale (Blocco 5.2) parte bloccato; filesystem ed esterni sono inerti finché non c'è
# una radice autorizzata / un tool configurato.
# `knowledge` (Fase 7.3): ricerca nel grafo della conoscenza (documenti e file già indicizzati). Legge solo dati locali.
# `host_terminal` (Fase 8): terminale NATIVO di Windows via SSH, fuori da ogni sandbox. Parte SEMPRE bloccato e,
# se il file di stato non lo nomina (es. creato prima della Fase 8), resta bloccato: fail-closed.
DEFAULT_BLOCKED: dict[str, bool] = {
    "terminal": True, "filesystem": False, "external": False, "knowledge": False, "host_terminal": True,
}

MAX_ROOTS = 20
MAX_PATH_CHARS = 4096
STATE_VERSION = 1


class PolicyError(ValueError):
    """Operazione sulla policy non valida o non salvabile. Il messaggio è destinato all'utente."""


class PathDenied(Exception):
    """Percorso rifiutato dalla policy. `code` è stabile (usato da audit e client), `message` è per l'utente."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class AllowedRoot:
    path: str  # percorso canonico (realpath) al momento dell'autorizzazione
    added_at: str  # ISO 8601 UTC


@dataclass(frozen=True)
class ResolvedPath:
    real: str  # percorso canonico del file/cartella richiesto
    root: str  # radice autorizzata che lo contiene


# --------------------------------------------------------------------------------------- nomi sensibili

_SENSITIVE_DIRS = frozenset({".ssh", ".aws", ".gnupg", ".kube", ".docker", ".azure", ".git"})
_SENSITIVE_EXACT = frozenset({
    ".netrc", ".git-credentials", ".pgpass", ".npmrc", ".pypirc", "authorized_keys",
    "credentials", "credentials.json", "secrets.json", "service-account.json",
})
_SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".kdbx", ".keystore", ".jks", ".ppk", ".env")
_ENV_SAFE_SUFFIXES = (".example", ".sample", ".template")
_SSH_KEY_NAME = re.compile(r"^id_(rsa|dsa|ecdsa|ed25519)")


def is_sensitive_name(name: str) -> bool:
    """True se il nome (un singolo componente di percorso) indica un segreto o una cartella di credenziali."""
    n = name.lower()
    if n in _SENSITIVE_DIRS or n in _SENSITIVE_EXACT:
        return True
    if n == ".env" or n.startswith(".env."):
        return not n.endswith(_ENV_SAFE_SUFFIXES)  # .env.example resta leggibile: non contiene segreti
    if _SSH_KEY_NAME.match(n) and not n.endswith(".pub"):
        return True
    return n.endswith(_SENSITIVE_SUFFIXES)


# ---------------------------------------------------------------------------------------- radici vietate

_TOO_BROAD = frozenset({"/", "/home", "/mnt", "/media", "/tmp", "/users"})
_DRIVE_ROOT = re.compile(r"^/mnt/[a-z]$")
_SYSTEM_DIRS = (
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/libx32", "/proc", "/run", "/sbin", "/sys",
    "/usr", "/var", "/root",
    "/mnt/c/windows", "/mnt/c/program files", "/mnt/c/program files (x86)", "/mnt/c/programdata",
    "/mnt/c/$recycle.bin", "/mnt/c/system volume information",
)
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")


def is_within(child: str, parent: str) -> bool:
    """True se `child` coincide con `parent` o sta sotto di esso (confronto per componenti, non per prefisso)."""
    if parent == "/":
        return child.startswith("/")
    return child == parent or child.startswith(parent + "/")


def _check_raw_path(raw: object) -> str:
    """Validazione sintattica: stringa, non vuota, senza NUL, POSIX assoluto."""
    if not isinstance(raw, str):
        raise PathDenied("path_invalid", "Il percorso deve essere una stringa.")
    if not raw.strip():
        raise PathDenied("path_invalid", "Percorso vuoto.")
    if len(raw) > MAX_PATH_CHARS:
        raise PathDenied("path_invalid", f"Percorso troppo lungo (massimo {MAX_PATH_CHARS} caratteri).")
    if "\x00" in raw:
        raise PathDenied("path_invalid", "Percorso non valido (carattere nullo).")
    if "\\" in raw or _WINDOWS_DRIVE.match(raw):
        raise PathDenied(
            "path_invalid",
            "Usa il percorso come lo vede il backend (stile POSIX, es. /workspace/progetto), "
            "non un percorso Windows.",
        )
    if not raw.startswith("/"):
        raise PathDenied("path_invalid", "Il percorso deve essere assoluto (iniziare con «/»).")
    return raw


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ToolPolicy:
    """Stato di policy condiviso (kill switch + allowlist). Thread-safe; ogni modifica è persistita."""

    def __init__(self, state_file: str | os.PathLike[str], protected_paths: Iterable[str | os.PathLike[str]] = ()) -> None:
        self._file = Path(state_file)
        # Cartelle di JARVIS stesso (codice, database, log): nessuna radice può contenerle o starci dentro.
        self._protected: tuple[str, ...] = tuple(os.path.realpath(p) for p in protected_paths)
        self._lock = threading.RLock()
        self._blocked: dict[str, bool] = dict(DEFAULT_BLOCKED)
        self._roots: list[AllowedRoot] = []
        self._load()

    # ------------------------------------------------------------------------------------ persistenza

    def _load(self) -> None:
        if not self._file.exists():
            return
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
                raise ValueError("struttura o versione non riconosciuta")
            switches = data.get("kill_switches", {})
            roots = data.get("allowlist", [])
            if not isinstance(switches, dict) or not isinstance(roots, list):
                raise ValueError("campi 'kill_switches'/'allowlist' non validi")
        except (ValueError, TypeError) as exc:
            logger.error("File di policy dei tool illeggibile (%s): uso i valori sicuri di default.", exc)
            self._quarantine()
            return
        except OSError as exc:
            logger.error("File di policy dei tool non leggibile (%s): uso i valori sicuri di default.", exc)
            return

        for name in KILL_SWITCH_NAMES:
            if name not in switches:
                continue
            value = switches[name]
            # Un valore non booleano è un file manomesso: si sceglie l'opzione sicura (bloccato).
            self._blocked[name] = value if isinstance(value, bool) else True

        seen: set[str] = set()
        for entry in roots:
            try:
                if not isinstance(entry, dict):
                    raise PolicyError("voce non valida")
                path = entry.get("path")
                added_at = entry.get("added_at")
                _check_raw_path(path)
                assert isinstance(path, str)
                self._check_root_safety(path)
                if path in seen:
                    continue
                seen.add(path)
                self._roots.append(AllowedRoot(path=path, added_at=added_at if isinstance(added_at, str) else ""))
            except (PolicyError, PathDenied) as exc:
                msg = exc.message if isinstance(exc, PathDenied) else str(exc)
                logger.warning("Radice in allowlist scartata al caricamento: %s", msg)
        if len(self._roots) > MAX_ROOTS:
            logger.warning("Allowlist oltre %d radici: le eccedenti sono ignorate.", MAX_ROOTS)
            self._roots = self._roots[:MAX_ROOTS]

    def _quarantine(self) -> None:
        """Mette da parte un file di policy corrotto, senza mai sovrascriverlo."""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target = self._file.with_name(f"{self._file.name}.corrupt-{stamp}")
        try:
            os.replace(self._file, target)
            logger.error("File di policy corrotto spostato in %s", target)
        except OSError as exc:
            logger.error("Impossibile mettere da parte il file di policy corrotto: %s", exc)

    def _save_locked(self) -> None:
        payload = {
            "version": STATE_VERSION,
            "kill_switches": dict(self._blocked),
            "allowlist": [{"path": r.path, "added_at": r.added_at} for r in self._roots],
        }
        tmp = self._file.with_name(self._file.name + ".tmp")
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self._file)
        except OSError as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise PolicyError(f"Impossibile salvare la policy dei tool: {exc.strerror or exc}") from exc

    def _commit(self, new_blocked: dict[str, bool], new_roots: list[AllowedRoot]) -> None:
        """Applica un nuovo stato solo se il salvataggio riesce (memoria e disco restano coerenti)."""
        old_blocked, old_roots = self._blocked, self._roots
        self._blocked, self._roots = new_blocked, new_roots
        try:
            self._save_locked()
        except PolicyError:
            self._blocked, self._roots = old_blocked, old_roots
            raise

    # ------------------------------------------------------------------------------------ kill switch

    def is_blocked(self, category: str) -> bool:
        """True se la categoria è bloccata. Una categoria sconosciuta è considerata bloccata (fail-closed)."""
        with self._lock:
            return self._blocked.get(category, True)

    def set_blocked(self, category: str, blocked: bool) -> None:
        if category not in KILL_SWITCH_NAMES:
            raise PolicyError(f"Categoria di tool sconosciuta: {category!r}.")
        with self._lock:
            new_blocked = dict(self._blocked)
            new_blocked[category] = bool(blocked)
            self._commit(new_blocked, list(self._roots))

    # ---------------------------------------------------------------------------------------- allowlist

    def _check_root_safety(self, path: str) -> None:
        """Regole sulle radici (solo sul testo del percorso canonico: nessun I/O)."""
        low = path.lower()
        if low in _TOO_BROAD or _DRIVE_ROOT.match(low):
            raise PolicyError(f"«{path}» è troppo ampia: autorizza la cartella di un progetto, non una radice.")
        for system_dir in _SYSTEM_DIRS:
            if is_within(low, system_dir):
                raise PolicyError(f"«{path}» è una cartella di sistema e non può essere autorizzata.")
        for protected in self._protected:
            if is_within(path, protected) or is_within(protected, path):
                raise PolicyError(
                    f"«{path}» contiene o coincide con le cartelle interne di JARVIS (codice, database, log): "
                    "scegli una cartella di lavoro separata."
                )
        for part in path.split("/"):
            if part and is_sensitive_name(part):
                raise PolicyError(f"«{path}» passa da una cartella sensibile («{part}»).")

    def add_root(self, raw: str) -> tuple[AllowedRoot, bool]:
        """
        Autorizza una cartella. Restituisce (radice, creata): `creata` è False se era già autorizzata.
        Solleva PolicyError con un messaggio per l'utente se la cartella non è ammessa.
        """
        try:
            cleaned = _check_raw_path(raw.strip() if isinstance(raw, str) else raw)
        except PathDenied as exc:
            raise PolicyError(exc.message) from exc
        real = os.path.realpath(cleaned)
        if not os.path.isdir(real):
            raise PolicyError(
                f"La cartella «{cleaned}» non esiste o non è raggiungibile dal backend "
                "(in Docker deve essere montata come volume)."
            )
        self._check_root_safety(real)
        with self._lock:
            for existing in self._roots:
                if existing.path == real:
                    return existing, False
            if len(self._roots) >= MAX_ROOTS:
                raise PolicyError(f"Hai già {MAX_ROOTS} cartelle autorizzate: rimuovine una prima di aggiungerne altre.")
            root = AllowedRoot(path=real, added_at=_utc_now_iso())
            self._commit(dict(self._blocked), [*self._roots, root])
            logger.info("Cartella autorizzata per i tool: %s", real)
            return root, True

    def remove_root(self, raw: str) -> bool:
        """Revoca una radice (percorso come salvato o come digitato). True se esisteva."""
        if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
            return False
        candidates = {raw.strip()}
        if raw.strip().startswith("/"):
            candidates.add(os.path.realpath(raw.strip()))
        with self._lock:
            remaining = [r for r in self._roots if r.path not in candidates]
            if len(remaining) == len(self._roots):
                return False
            self._commit(dict(self._blocked), remaining)
            logger.info("Cartella rimossa dall'allowlist dei tool: %s", raw.strip())
            return True

    @staticmethod
    def _root_status(root: AllowedRoot) -> str:
        real = os.path.realpath(root.path)
        if real != root.path:
            return "changed"  # un componente è diventato un symlink: la radice non è più quella autorizzata
        return "ok" if os.path.isdir(root.path) else "missing"

    def snapshot(self) -> dict:
        """Stato corrente per l'API: kill switch (true = bloccato) e allowlist con lo stato di ogni radice."""
        with self._lock:
            return {
                "kill_switches": {name: self._blocked.get(name, True) for name in KILL_SWITCH_NAMES},
                "allowlist": [
                    {"path": r.path, "added_at": r.added_at, "status": self._root_status(r)} for r in self._roots
                ],
            }

    def active_roots(self) -> list[str]:
        """Radici attualmente utilizzabili (esistono e non sono state ripuntate altrove)."""
        with self._lock:
            return [r.path for r in self._roots if self._root_status(r) == "ok"]

    # --------------------------------------------------------------------------------- risoluzione percorsi

    def _match(self, real: str) -> str:
        roots = self.active_roots()
        if not roots:
            raise PathDenied(
                "outside_allowlist",
                "Nessuna cartella è autorizzata: aggiungine una dalla vista Progetti.",
            )
        for root in roots:
            if is_within(real, root):
                if real != root:
                    for part in real[len(root):].split("/"):
                        if part and is_sensitive_name(part):
                            raise PathDenied(
                                "sensitive_path",
                                f"«{part}» è un file o una cartella sensibile e non è accessibile.",
                            )
                return root
        raise PathDenied("outside_allowlist", "Il percorso è fuori dalle cartelle autorizzate.")

    def resolve(self, raw: object) -> ResolvedPath:
        """
        Canonicalizza `raw` (risolve `..` e symlink) e verifica che stia dentro una radice autorizzata
        senza attraversare nomi sensibili. Solleva PathDenied altrimenti.
        """
        cleaned = _check_raw_path(raw)
        real = os.path.realpath(cleaned)
        return ResolvedPath(real=real, root=self._match(real))

    def verify_resolved(self, real: str) -> None:
        """Ricontrolla un percorso già canonico (usato dopo l'apertura, contro le race con symlink)."""
        self._match(real)


def protected_paths_for(extra: Sequence[str | os.PathLike[str]] = ()) -> list[str]:
    """Cartelle interne da proteggere: la cartella di lavoro del backend (codice, data, logs) più eventuali extra."""
    return [os.getcwd(), *map(str, extra)]
