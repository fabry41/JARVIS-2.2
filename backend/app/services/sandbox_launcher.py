"""
Avviatore del sandbox (Fase 5, Blocco 5.2). NON importare dall'applicazione: lo esegue `sandbox.py` come
processo separato (`python -I sandbox_launcher.py <config-json> <programma> [argomenti...]`).

Applica nel processo figlio, PRIMA di sostituirsi col programma richiesto:
  0. cambio di identità (se la configurazione contiene uid/gid): gruppi supplementari azzerati, gid e uid cambiati
     (reale, effettivo, salvato) e verifica che non si possa tornare root. Si fa qui e non con i parametri di
     asyncio (`user=`, `group=`) perché `uvloop` non li supporta, né con `preexec_fn` (non sicuro con i thread);
  1. limiti di risorse (RLIMIT_*);
  2. `no_new_privs` + filtro seccomp che impedisce di creare socket di rete e usare io_uring
     (restano ammessi i socket AF_UNIX locali);
  3. segnali ripristinati al comportamento predefinito.
Se uno di questi passaggi fallisce NON esegue il programma: esce con codice 125 e un messaggio che inizia con
`JARVIS_SANDBOX_SETUP_FAILED:` (così il sandbox non parte «a metà»).

È un file a sé, senza dipendenze dal resto dell'applicazione, perché viene copiato in una cartella accessibile
all'utente non privilegiato e deve restare piccolo e verificabile.
"""
import ctypes
import json
import os
import platform
import resource
import signal
import sys

MARKER = "JARVIS_SANDBOX_SETUP_FAILED:"
EXIT_SETUP_FAILED = 125

# architettura -> (AUDIT_ARCH, nr socket, nr socketpair)
_ARCHS = {
    "x86_64": (0xC000003E, 41, 53),
    "aarch64": (0xC00000B7, 198, 199),
}
_NR_IO_URING = (425, 426, 427)  # io_uring_setup/enter/register: uguali su x86_64 e aarch64

_BPF_LD_W_ABS = 0x20
_BPF_JEQ_K = 0x15
_BPF_RET_K = 0x06
_RET_ALLOW = 0x7FFF0000
_RET_KILL_PROCESS = 0x80000000
_RET_ERRNO_EPERM = 0x00050000 | 1
_AF_UNIX = 1
_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_SECCOMP = 22
_SECCOMP_MODE_FILTER = 2


def fail(message: str) -> None:
    sys.stderr.write(f"{MARKER} {message}\n")
    sys.stderr.flush()
    os._exit(EXIT_SETUP_FAILED)


class _SockFilter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte), ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint)]


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(_SockFilter))]


def build_net_filter(machine: str) -> list:
    """Programma BPF: consente tutto tranne socket() non-AF_UNIX, socketpair() non-AF_UNIX e io_uring."""
    if machine not in _ARCHS:
        raise RuntimeError(f"architettura non supportata dal filtro di rete: {machine}")
    audit_arch, nr_socket, nr_socketpair = _ARCHS[machine]
    return [
        (_BPF_LD_W_ABS, 0, 0, 4),                      # 0  carica seccomp_data.arch
        (_BPF_JEQ_K, 1, 0, audit_arch),                # 1  architettura attesa? salta il kill
        (_BPF_RET_K, 0, 0, _RET_KILL_PROCESS),         # 2  altra ABI (es. 32 bit): uccidi
        (_BPF_LD_W_ABS, 0, 0, 0),                      # 3  carica il numero di syscall
        (_BPF_JEQ_K, 6, 0, nr_socket),                 # 4  socket      -> 11
        (_BPF_JEQ_K, 5, 0, nr_socketpair),             # 5  socketpair  -> 11
        (_BPF_JEQ_K, 3, 0, _NR_IO_URING[0]),           # 6  io_uring_*  -> 10
        (_BPF_JEQ_K, 2, 0, _NR_IO_URING[1]),           # 7
        (_BPF_JEQ_K, 1, 0, _NR_IO_URING[2]),           # 8
        (_BPF_RET_K, 0, 0, _RET_ALLOW),                # 9  tutto il resto è consentito
        (_BPF_RET_K, 0, 0, _RET_ERRNO_EPERM),          # 10 negato (EPERM)
        (_BPF_LD_W_ABS, 0, 0, 16),                     # 11 primo argomento: il dominio del socket
        (_BPF_JEQ_K, 1, 0, _AF_UNIX),                  # 12 AF_UNIX? salta il rifiuto
        (_BPF_RET_K, 0, 0, _RET_ERRNO_EPERM),          # 13 AF_INET, AF_INET6, AF_NETLINK, AF_PACKET...: negato
        (_BPF_RET_K, 0, 0, _RET_ALLOW),                # 14 AF_UNIX: consentito
    ]


def install_net_filter() -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        fail(f"prctl(NO_NEW_PRIVS) non riuscita (errno {ctypes.get_errno()})")
    try:
        program = build_net_filter(platform.machine())
    except RuntimeError as exc:
        fail(str(exc))
        return
    array = (_SockFilter * len(program))(*[_SockFilter(*ins) for ins in program])
    fprog = _SockFprog(len(program), array)
    if libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.byref(fprog), 0, 0) != 0:
        fail(f"installazione del filtro seccomp non riuscita (errno {ctypes.get_errno()})")


def drop_privileges(uid: int, gid: int) -> None:
    """Passa a uid/gid non privilegiati in modo irreversibile. Qualunque anomalia = setup fallito (fail-closed)."""
    if uid < 1 or gid < 1:
        fail(f"identità non valida per il sandbox: uid={uid} gid={gid} (root non ammesso)")
    try:
        os.setgroups([])
        os.setresgid(gid, gid, gid)
        os.setresuid(uid, uid, uid)
    except OSError as exc:
        fail(f"cambio utente non riuscito (serve root nel container): {exc}")
        return
    if (os.getresuid() != (uid, uid, uid) or os.getresgid() != (gid, gid, gid) or os.getgroups() != []):
        fail("cambio utente non verificato: identità diversa da quella richiesta")
    try:
        os.setresuid(0, 0, 0)
    except OSError:
        return  # atteso: non si può tornare root
    fail("il processo può ancora tornare root dopo il cambio utente")


def apply_rlimits(limits: dict) -> None:
    for name, value in limits.items():
        try:
            resource.setrlimit(getattr(resource, "RLIMIT_" + name), (int(value), int(value)))
        except (AttributeError, ValueError, OSError) as exc:
            fail(f"limite {name}={value} non applicabile: {exc}")


def main(argv: list) -> None:
    if len(argv) < 3:
        fail("uso: sandbox_launcher.py <config-json> <programma> [argomenti...]")
    try:
        config = json.loads(argv[1])
    except ValueError as exc:
        fail(f"configurazione non valida: {exc}")
        return
    target = argv[2:]
    if "uid" in config or "gid" in config:
        try:
            uid, gid = int(config["uid"]), int(config["gid"])
        except (KeyError, TypeError, ValueError):
            fail("configurazione uid/gid incompleta o non valida")
            return
        drop_privileges(uid, gid)
    apply_rlimits(config.get("rlimits", {}))
    if config.get("net_block"):
        install_net_filter()
    for sig in (signal.SIGPIPE, signal.SIGXFSZ):
        signal.signal(sig, signal.SIG_DFL)
    os.umask(0o077)
    try:
        os.execv(target[0], target)
    except OSError as exc:
        fail(f"avvio di {target[0]} non riuscito: {exc}")


if __name__ == "__main__":
    main(sys.argv)
