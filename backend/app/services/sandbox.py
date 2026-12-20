"""
Sandbox del terminale (Fase 5, Blocco 5.2): esegue uno script Bash o Python in un processo isolato.

Cosa garantisce (in un container Linux dove il backend è root, come nel `docker-compose.yml` del progetto):
  - **Utente non privilegiato** (`TERMINAL_UID/GID`): il processo non può leggere l'ambiente/i segreti del backend
    (`/proc/<pid>/environ`) né inviargli segnali, e i limiti RLIMIT_NPROC valgono davvero.
  - **Limiti di risorse**: memoria, CPU, processi, dimensione dei file, file aperti, niente core dump.
  - **Rete assente** (filtro seccomp: nessun socket di rete; restano solo i socket AF_UNIX locali), salvo
    approvazione umana per quella singola esecuzione.
  - **Ambiente pulito**: nessuna variabile del backend; HOME e cartella corrente sono la cartella di lavoro.
  - **Timeout reale** con uccisione dell'intero gruppo di processi e «reaper» che elimina anche i processi
    staccati (setsid/doppio fork) rimasti dopo l'esecuzione.
  - **Output limitato** (testa + coda: gli errori stanno in fondo) e interruzione se l'output dilaga.
  - **Cartella di lavoro per chat** con quota, sotto `TERMINAL_WORK_DIR`.

Cosa NON garantisce (da sapere): il processo vede lo stesso filesystem del container (è un utente senza
privilegi, non una prigione): può leggere ciò che i permessi del container rendono leggibile, `/workspace`
compreso per intero e non solo le radici in allowlist. Per un isolamento del filesystem serve un container
separato senza volumi sensibili. Per questo `terminal_risk` chiede conferma per i percorsi fuori dal sandbox.

Fail-closed: se non si riesce a cambiare utente o a installare il filtro di rete, e le impostazioni
`TERMINAL_REQUIRE_*` lo richiedono, NON si esegue nulla.
"""
from __future__ import annotations

import asyncio
import codecs
import contextvars
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import stat
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.core.config import Settings
from app.core.logging_config import get_logger
from app.services import sandbox_launcher

logger = get_logger("sandbox")

_SESSION_KEY_RX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_RUN_MARK = "JARVIS_SANDBOX_RUN"
_MAX_LISTED_FILES = 50
_DIR_SCAN_CAP = 100_000
_DRAIN_GRACE_S = 1.0


class SandboxError(Exception):
    """Errore del sandbox. `code` è stabile (audit/client); `message` è per l'utente."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------------------------- output

class HeadTailBuffer:
    """Tiene l'inizio e la fine dell'output (gli errori stanno in fondo), scartando il centro."""

    def __init__(self, limit: int) -> None:
        self._head_cap = max(1, limit // 4)
        self._tail_cap = max(1, limit - self._head_cap)
        self._head = bytearray()
        self._tail = bytearray()
        self.total = 0

    def add(self, chunk: bytes) -> None:
        self.total += len(chunk)
        room = self._head_cap - len(self._head)
        if room > 0:
            self._head += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            self._tail += chunk
            if len(self._tail) > self._tail_cap:
                del self._tail[: len(self._tail) - self._tail_cap]

    @property
    def truncated(self) -> bool:
        return self.total > len(self._head) + len(self._tail)

    def render(self) -> str:
        head = bytes(self._head).decode("utf-8", "replace")
        tail = bytes(self._tail).decode("utf-8", "replace")
        if not self.truncated:
            return head + tail
        omitted = self.total - len(self._head) - len(self._tail)
        return f"{head}\n[… {omitted} byte omessi …]\n{tail}"


# --------------------------------------------------------------------------------------------- tipi

# Canale opzionale per l'output «in diretta»: chi esegue il sandbox (l'agente) imposta qui una funzione
# `sink(flusso: "stdout"|"stderr", testo)`; il sandbox la chiama man mano che il processo scrive. Se non è impostata
# (chiamate API dirette, test) non cambia nulla. Un errore del sink non interrompe mai l'esecuzione.
OUTPUT_SINK: contextvars.ContextVar[Callable[[str, str], None] | None] = contextvars.ContextVar("jarvis_output_sink", default=None)


@dataclass(frozen=True)
class Capabilities:
    is_root: bool
    uid_drop: bool
    seccomp_net: bool
    arch: str
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_root": self.is_root, "uid_drop": self.uid_drop, "seccomp_net": self.seccomp_net,
            "arch": self.arch, "notes": list(self.notes),
        }


@dataclass
class RunResult:
    run_id: str
    session: str
    language: str
    exit_code: int | None
    signal: str | None
    stdout: str
    stderr: str
    stdout_truncated: bool
    stderr_truncated: bool
    timed_out: bool
    killed_reason: str | None  # timeout | output_limit | cancelled | None
    duration_ms: int
    network: str  # blocked | allowed | unprotected
    uid_dropped: bool
    stdout_bytes: int = 0
    stderr_bytes: int = 0
    files: list[dict[str, Any]] = field(default_factory=list)
    workdir_bytes: int = 0
    reaped: int = 0

    @property
    def succeeded(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and self.killed_reason is None


# ------------------------------------------------------------------------------------------- utilità

def session_key(chat_id: str | None) -> str:
    if not chat_id:
        return "default"
    if _SESSION_KEY_RX.match(chat_id):
        return chat_id
    return "x-" + hashlib.sha256(chat_id.encode("utf-8", "replace")).hexdigest()[:16]


def directory_size(path: Path, cap_entries: int = _DIR_SCAN_CAP) -> int:
    """Somma delle dimensioni dei file sotto `path`, senza seguire i collegamenti simbolici."""
    total, seen, stack = 0, 0, [str(path)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    seen += 1
                    if seen > cap_entries:
                        return total
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(entry.path)
                    elif stat.S_ISREG(st.st_mode):
                        total += st.st_size
        except OSError:
            continue
    return total


def _proc_uid(pid: str) -> int | None:
    try:
        with open(f"/proc/{pid}/status", "rb") as fh:
            for line in fh:
                if line.startswith(b"Uid:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def _is_zombie(pid: str) -> bool:
    """Un processo già terminato ma non ancora «raccolto» dal genitore: non si può uccidere due volte."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            data = fh.read()
        return data[data.rindex(b")") + 2:data.rindex(b")") + 3] == b"Z"
    except (OSError, ValueError):
        return False


def pid1_reaps_orphans() -> bool | None:
    """
    True se il processo 1 del container è un init che raccoglie gli orfani (tini, dumb-init...). Senza, i processi
    staccati e poi uccisi restano «zombie» e contano nel limite RLIMIT_NPROC. None se non determinabile.
    """
    try:
        with open("/proc/1/comm", "rb") as fh:
            comm = fh.read().strip().decode("utf-8", "replace")
    except OSError:
        return None
    return comm in {"tini", "dumb-init", "docker-init", "init", "systemd", "catatonit", "s6-svscan"}


def count_zombies(uid: int) -> int:
    """Processi defunct dell'utente indicato (non ancora raccolti dal loro genitore)."""
    n = 0
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return 0
    for pid in pids:
        if _proc_uid(pid) == uid and _is_zombie(pid):
            n += 1
    return n


def reap_processes(run_id: str, workdir: str, sandbox_uid: int | None, kill_all_of_uid: bool) -> int:
    """
    Elimina i processi rimasti di un'esecuzione: quelli con il suo marker nell'ambiente, quelli dell'utente
    sandbox con cartella corrente nella sua cartella di lavoro, e — se nessun'altra esecuzione è attiva —
    qualunque processo dell'utente sandbox. Restituisce quanti ne ha uccisi.
    """
    marker = f"{_RUN_MARK}={run_id}".encode()
    me = os.getpid()
    killed = 0
    for _ in range(5):  # un processo ucciso non può più generarne altri, ma uno nato nel frattempo va preso
        round_killed = 0
        try:
            pids = [p for p in os.listdir("/proc") if p.isdigit()]
        except OSError:
            return killed
        for pid in pids:
            if int(pid) == me or _is_zombie(pid):
                continue
            hit = False
            try:
                with open(f"/proc/{pid}/environ", "rb") as fh:
                    env = fh.read()
                hit = marker in env.split(b"\0")
            except OSError:
                pass
            if not hit and sandbox_uid is not None and _proc_uid(pid) == sandbox_uid:
                if kill_all_of_uid:
                    hit = True
                else:
                    try:
                        cwd = os.readlink(f"/proc/{pid}/cwd")
                        hit = cwd == workdir or cwd.startswith(workdir + "/")
                    except OSError:
                        pass
            if hit:
                try:
                    os.kill(int(pid), signal.SIGKILL)
                    round_killed += 1
                except (ProcessLookupError, PermissionError):
                    pass
        killed += round_killed
        if round_killed == 0:
            break
        time.sleep(0.05)
    return killed


# --------------------------------------------------------------------------------------------- sandbox

class Sandbox:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._base = Path(settings.TERMINAL_WORK_DIR)
        self._caps: Capabilities | None = None
        self._caps_lock = asyncio.Lock()
        self._active = 0
        self._launcher: Path | None = None
        self._bash = shutil.which("bash")

    # ----------------------------------------------------------------------------------- preparazione

    def _prepare_base(self) -> Path:
        """Crea (una volta) la cartella base e una copia dell'avviatore leggibile dall'utente sandbox."""
        if self._launcher is not None and self._launcher.exists():
            return self._launcher
        base = self._base
        try:
            base.parent.mkdir(parents=True, exist_ok=True)
            if not base.exists():
                os.mkdir(base, 0o711)
            st = os.lstat(base)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                raise SandboxError("workdir_unsafe", f"{base} non è una cartella normale: non la uso.")
            if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
                raise SandboxError(
                    "workdir_unsafe", f"{base} appartiene a un altro utente: non la uso (rimuovila o cambia TERMINAL_WORK_DIR)."
                )
            os.chmod(base, 0o711)  # attraversabile ma non elencabile dall'utente sandbox
            self._check_traversable(base)
            launcher = base / ".launcher.py"
            shutil.copyfile(sandbox_launcher.__file__, launcher)
            os.chmod(launcher, 0o644)  # di proprietà del backend: il sandbox può leggerlo, non modificarlo
        except OSError as exc:
            raise SandboxError("workdir_unavailable", f"Cartella di lavoro non utilizzabile: {exc.strerror or exc}") from exc
        self._launcher = launcher
        return launcher

    @staticmethod
    def _check_traversable(base: Path) -> None:
        """L'utente sandbox deve poter attraversare tutte le cartelle che portano alla cartella di lavoro."""
        current = base.resolve()
        for ancestor in (current, *current.parents):
            if not os.stat(ancestor).st_mode & stat.S_IXOTH:
                raise SandboxError(
                    "workdir_unavailable",
                    f"L'utente del sandbox non può attraversare {ancestor} (manca il permesso di esecuzione per "
                    "«altri»): scegli un TERMINAL_WORK_DIR sotto una cartella accessibile, ad esempio /tmp.",
                )

    def _session_dir(self, key: str, drop: bool) -> Path:
        path = self._base / key
        try:
            if not path.exists():
                os.mkdir(path, 0o700)
                if drop:
                    os.chown(path, self.settings.TERMINAL_UID, self.settings.TERMINAL_GID)
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                raise SandboxError("workdir_unsafe", "La cartella di lavoro della chat non è una cartella normale.")
        except OSError as exc:
            raise SandboxError("workdir_unavailable", f"Cartella di lavoro non utilizzabile: {exc.strerror or exc}") from exc
        return path

    def _env(self, workdir: Path, run_id: str) -> dict[str, str]:
        return {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(workdir),
            "TMPDIR": str(workdir),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "TERM": "dumb",
            _RUN_MARK: run_id,
        }

    def _rlimits(self, timeout_s: int) -> dict[str, int]:
        s = self.settings
        return {
            "AS": s.TERMINAL_MEMORY_MB * 1024 * 1024,
            "CPU": timeout_s + 5,
            "FSIZE": s.TERMINAL_MAX_FILE_MB * 1024 * 1024,
            "NOFILE": s.TERMINAL_MAX_OPEN_FILES,
            "NPROC": s.TERMINAL_MAX_PROCESSES,
            "CORE": 0,
        }

    def _identity(self, drop: bool) -> dict[str, int]:
        """Identità finale del processo, applicata DAL LAUNCHER (non da asyncio).

        Non si usano i parametri `user=`/`group=`/`extra_groups=` di asyncio: `uvloop` (l'event loop di uvicorn[standard])
        non li supporta. Né `preexec_fn`, che non è sicuro in presenza di thread. Il launcher parte come root, azzera i
        gruppi supplementari, cambia gid/uid (reale, effettivo e salvato), verifica di non poter tornare root e solo
        dopo applica limiti e filtro seccomp.
        """
        if not drop:
            return {}
        return {"uid": self.settings.TERMINAL_UID, "gid": self.settings.TERMINAL_GID}

    # ------------------------------------------------------------------------------------ capacità

    async def capabilities(self, refresh: bool = False) -> Capabilities:
        """Verifica (una volta) cosa può davvero fare questo ambiente: cambio utente e filtro di rete."""
        async with self._caps_lock:
            if self._caps is not None and not refresh:
                return self._caps
            self._caps = await self._probe()
            return self._caps

    async def _probe(self) -> Capabilities:
        notes: list[str] = []
        is_root = hasattr(os, "geteuid") and os.geteuid() == 0
        arch = platform.machine()
        try:
            launcher = self._prepare_base()
        except SandboxError as exc:
            return Capabilities(is_root, False, False, arch, (exc.message,))

        async def run_probe(cfg: dict, code: str, drop: bool) -> tuple[int, str, str]:
            cfg = {**cfg, **self._identity(drop)}
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-I", str(launcher), json.dumps(cfg), sys.executable, "-I", "-c", code,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                cwd=str(self._base), env={"PATH": "/usr/bin:/bin"}, start_new_session=True,
            )
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=15)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return -1, "", "timeout"
            return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")

        uid_drop = False
        if is_root:
            try:
                rc, out, err = await run_probe({"rlimits": {}, "net_block": False}, "import os;print(os.getuid())", True)
                uid_drop = rc == 0 and out.strip() == str(self.settings.TERMINAL_UID)
                if not uid_drop:
                    notes.append(f"Cambio utente non riuscito: {(err or out).strip()[:200]}")
            except OSError as exc:
                notes.append(f"Cambio utente non riuscito: {exc}")
        else:
            notes.append("Il backend non è root: non può eseguire i processi con un altro utente.")

        seccomp = False
        if arch not in sandbox_launcher._ARCHS:  # noqa: SLF001 — tabella interna dell'avviatore
            notes.append(f"Architettura {arch} non supportata dal filtro di rete.")
        else:
            probe_code = (
                "import socket,errno\n"
                "try:\n    socket.socket(socket.AF_INET, socket.SOCK_STREAM); print('INET-OK')\n"
                "except OSError as e:\n    print('INET-BLOCKED' if e.errno==errno.EPERM else 'INET-ERR')\n"
                "a,b=socket.socketpair(); print('UNIX-OK')\n"
            )
            try:
                rc, out, err = await run_probe({"rlimits": {}, "net_block": True}, probe_code, uid_drop)
                seccomp = rc == 0 and "INET-BLOCKED" in out and "UNIX-OK" in out
                if not seccomp:
                    notes.append(f"Filtro di rete non installabile: {(err or out).strip()[:200]}")
            except OSError as exc:
                notes.append(f"Filtro di rete non verificabile: {exc}")
        if pid1_reaps_orphans() is False:
            notes.append(
                "Il processo 1 del container non raccoglie i processi orfani: aggiungi «init: true» al servizio "
                "backend nel docker-compose.yml, altrimenti gli zombie si accumulano e riempiono il limite di processi."
            )
        caps = Capabilities(is_root, uid_drop, seccomp, arch, tuple(notes))
        logger.info("Capacità del sandbox: %s", caps.to_dict())
        return caps

    def _enforce(self, caps: Capabilities, allow_network: bool) -> None:
        s = self.settings
        if s.TERMINAL_REQUIRE_UID_DROP and not caps.uid_drop:
            raise SandboxError(
                "sandbox_unavailable",
                "Il terminale non può separare i processi dal backend (cambio utente non disponibile) e "
                "TERMINAL_REQUIRE_UID_DROP è attivo: non eseguo nulla. " + " ".join(caps.notes),
            )
        if not allow_network and s.TERMINAL_REQUIRE_NET_ISOLATION and not caps.seccomp_net:
            raise SandboxError(
                "sandbox_unavailable",
                "Il terminale non può togliere la rete ai processi (filtro seccomp non disponibile) e "
                "TERMINAL_REQUIRE_NET_ISOLATION è attivo: non eseguo nulla. " + " ".join(caps.notes),
            )

    # --------------------------------------------------------------------------------------- stato

    def status(self) -> dict[str, Any]:
        sessions = []
        try:
            for entry in sorted(os.scandir(self._base), key=lambda e: e.name):
                if entry.is_dir(follow_symlinks=False):
                    sessions.append({"session": entry.name, "bytes": directory_size(Path(entry.path))})
        except OSError:
            pass
        s = self.settings
        return {
            "work_dir": str(self._base),
            "active_runs": self._active,
            "zombies": count_zombies(s.TERMINAL_UID),
            "init_reaps_orphans": pid1_reaps_orphans(),
            "sessions": sessions,
            "limits": {
                "timeout_s": s.TERMINAL_TIMEOUT_S, "max_timeout_s": s.TERMINAL_MAX_TIMEOUT_S,
                "memory_mb": s.TERMINAL_MEMORY_MB, "max_processes": s.TERMINAL_MAX_PROCESSES,
                "max_file_mb": s.TERMINAL_MAX_FILE_MB, "max_output_bytes": s.TERMINAL_MAX_OUTPUT_BYTES,
                "workdir_max_mb": s.TERMINAL_WORKDIR_MAX_MB, "max_concurrent": s.TERMINAL_MAX_CONCURRENT,
                "approval_timeout_s": s.TERMINAL_APPROVAL_TIMEOUT_S,
            },
            "require_uid_drop": s.TERMINAL_REQUIRE_UID_DROP,
            "require_net_isolation": s.TERMINAL_REQUIRE_NET_ISOLATION,
        }

    def wipe(self, chat_id: str | None) -> bool:
        """Cancella la cartella di lavoro di una chat. True se esisteva."""
        path = self._base / session_key(chat_id)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise SandboxError("workdir_unsafe", "La cartella di lavoro non è una cartella normale.")
        shutil.rmtree(path)
        return True

    # ------------------------------------------------------------------------------------ esecuzione

    def prepare_session(self, chat_id: str | None) -> tuple[str, int | None, int | None]:
        """Crea (se serve) la cartella di lavoro della chat. Restituisce (percorso, uid, gid) a cui intestare i file
        che il backend ci scrive: il sandbox, utente senza privilegi, deve poterli leggere e modificare."""
        self._prepare_base()
        drop = hasattr(os, "geteuid") and os.geteuid() == 0
        path = self._session_dir(session_key(chat_id), drop)
        if drop:
            return str(path), self.settings.TERMINAL_UID, self.settings.TERMINAL_GID
        return str(path), None, None

    def session_path(self, chat_id: str | None) -> str:
        """Percorso (canonico) della cartella di lavoro di una chat, anche se non esiste ancora."""
        return str(self._base / session_key(chat_id))

    async def run(
        self,
        language: str,
        code: str,
        *,
        chat_id: str | None,
        timeout_s: int,
        allow_network: bool,
        run_id: str | None = None,
    ) -> RunResult:
        if language not in ("bash", "python"):
            raise SandboxError("invalid_language", f"Linguaggio non supportato: {language!r}.")
        if language == "bash" and not self._bash:
            raise SandboxError("sandbox_unavailable", "Bash non è installato nel container.")
        caps = await self.capabilities()
        self._enforce(caps, allow_network)
        if self._active >= self.settings.TERMINAL_MAX_CONCURRENT:
            raise SandboxError(
                "busy", f"Ci sono già {self._active} esecuzioni in corso (massimo {self.settings.TERMINAL_MAX_CONCURRENT})."
            )
        self._active += 1
        try:
            return await self._run(language, code, chat_id, timeout_s, allow_network, caps, run_id or uuid.uuid4().hex[:12])
        finally:
            self._active -= 1

    async def _run(
        self, language: str, code: str, chat_id: str | None, timeout_s: int, allow_network: bool,
        caps: Capabilities, run_id: str,
    ) -> RunResult:
        s = self.settings
        launcher = self._prepare_base()
        drop = caps.uid_drop
        key = session_key(chat_id)
        workdir = self._session_dir(key, drop)

        quota = s.TERMINAL_WORKDIR_MAX_MB * 1024 * 1024
        used = await asyncio.to_thread(directory_size, workdir)
        if used > quota:
            raise SandboxError(
                "workdir_full",
                f"La cartella di lavoro di questa chat è piena ({used // (1024 * 1024)} MB su "
                f"{s.TERMINAL_WORKDIR_MAX_MB} MB): svuotala prima di eseguire altro.",
            )

        # Lo script viene scritto con nome casuale, O_EXCL e O_NOFOLLOW: il sandbox non può far sovrascrivere
        # file arbitrari al backend (root) piazzando un collegamento simbolico.
        ext = "py" if language == "python" else "sh"
        script = workdir / f".jarvis-run-{run_id}.{ext}"
        try:
            fd = os.open(script, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
        except OSError as exc:
            raise SandboxError(
                "workdir_unsafe", f"Impossibile creare lo script nella cartella di lavoro: {exc.strerror or exc}"
            ) from exc
        try:
            os.write(fd, code.encode("utf-8"))
            if drop:
                os.fchown(fd, s.TERMINAL_UID, s.TERMINAL_GID)
        finally:
            os.close(fd)

        net_block = not allow_network and caps.seccomp_net
        network = "allowed" if allow_network else ("blocked" if net_block else "unprotected")
        if language == "python":
            target = [sys.executable, "-I", "-B", "-u", str(script)]  # -u: senza buffer, l'output arriva subito
        else:
            target = [str(self._bash), "--noprofile", "--norc", str(script)]
        config = {"rlimits": self._rlimits(timeout_s), "net_block": net_block, **self._identity(drop)}

        started = time.monotonic()
        out_buf = HeadTailBuffer(s.TERMINAL_MAX_OUTPUT_BYTES)
        err_buf = HeadTailBuffer(s.TERMINAL_MAX_OUTPUT_BYTES)
        hard_cap = max(s.TERMINAL_MAX_OUTPUT_BYTES * 32, 2 * 1024 * 1024)
        flood = asyncio.Event()
        killed_reason: str | None = None
        timed_out = False
        proc: asyncio.subprocess.Process | None = None
        tasks: list[asyncio.Task] = []

        sink = OUTPUT_SINK.get()

        def live(name: str, text: str) -> None:
            if sink is None or not text:
                return
            try:
                sink(name, text)
            except Exception:  # noqa: BLE001 — l'output in diretta è un extra: non deve mai rompere l'esecuzione
                logger.warning("Sink dell'output in diretta fallito", exc_info=True)

        async def pump(stream: asyncio.StreamReader, buf: HeadTailBuffer, name: str) -> None:
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            while True:
                chunk = await stream.read(65536)
                if not chunk:
                    live(name, decoder.decode(b"", final=True))
                    return
                buf.add(chunk)
                live(name, decoder.decode(chunk))
                if out_buf.total + err_buf.total > hard_cap:
                    flood.set()

        def kill_group() -> None:
            if proc is not None and proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass

        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-I", str(launcher), json.dumps(config), *target,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                cwd=str(workdir), env=self._env(workdir, run_id), start_new_session=True,
            )
            assert proc.stdout is not None and proc.stderr is not None
            readers = [
                asyncio.create_task(pump(proc.stdout, out_buf, "stdout")),
                asyncio.create_task(pump(proc.stderr, err_buf, "stderr")),
            ]
            wait_task = asyncio.create_task(proc.wait())
            flood_task = asyncio.create_task(flood.wait())
            tasks = [*readers, wait_task, flood_task]
            done, _ = await asyncio.wait({wait_task, flood_task}, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
            if wait_task not in done:
                if flood_task in done:
                    killed_reason = "output_limit"
                else:
                    killed_reason, timed_out = "timeout", True
                kill_group()
                await asyncio.wait_for(wait_task, timeout=5)
            await asyncio.wait(readers, timeout=_DRAIN_GRACE_S)
        except asyncio.CancelledError:
            killed_reason = "cancelled"
            kill_group()
            raise
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            kill_group()
            reaped = await asyncio.to_thread(
                reap_processes, run_id, str(workdir), s.TERMINAL_UID if drop else None, drop and self._active <= 1
            )
            try:
                script.unlink()
            except OSError:
                pass

        assert proc is not None
        returncode = proc.returncode
        stderr_text = err_buf.render()
        if returncode == sandbox_launcher.EXIT_SETUP_FAILED and stderr_text.startswith(sandbox_launcher.MARKER):
            raise SandboxError("sandbox_setup_failed", "Il sandbox non è riuscito a impostare i limiti: " + stderr_text.strip())

        sig = None
        exit_code: int | None = returncode
        if returncode is not None and returncode < 0:
            try:
                sig = signal.Signals(-returncode).name
            except ValueError:
                sig = f"SIG{-returncode}"
            exit_code = None

        files: list[dict[str, Any]] = []
        try:
            for entry in sorted(os.scandir(workdir), key=lambda e: e.name):
                if entry.name.startswith(".jarvis-run-"):
                    continue
                st = entry.stat(follow_symlinks=False)
                kind = "dir" if stat.S_ISDIR(st.st_mode) else "symlink" if stat.S_ISLNK(st.st_mode) else "file"
                files.append({"name": entry.name, "type": kind, "size": st.st_size if kind == "file" else None})
                if len(files) >= _MAX_LISTED_FILES:
                    break
        except OSError:
            pass

        return RunResult(
            run_id=run_id, session=key, language=language, exit_code=exit_code, signal=sig,
            stdout=out_buf.render(), stderr=stderr_text, stdout_truncated=out_buf.truncated,
            stderr_truncated=err_buf.truncated, timed_out=timed_out, killed_reason=killed_reason,
            duration_ms=int((time.monotonic() - started) * 1000), network=network, uid_dropped=drop,
            stdout_bytes=out_buf.total, stderr_bytes=err_buf.total, files=files,
            workdir_bytes=await asyncio.to_thread(directory_size, workdir), reaped=reaped,
        )
