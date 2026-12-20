"""
Operazioni di FileSystem in SOLA LETTURA per l'MCP locale (Fase 5, Blocco 5.1).

Funzioni sincrone e senza stato: ricevono un percorso GIÀ canonicalizzato e autorizzato da `ToolPolicy` ed
eseguono comunque difese proprie (difesa in profondità):
- apertura con O_NOFOLLOW (un symlink all'ultimo componente viene rifiutato);
- dopo l'apertura il percorso reale del descrittore viene ricontrollato (`verify`, solo Linux/`/proc`): chiude la
  finestra tra controllo e uso se un componente viene sostituito con un symlink;
- solo file regolari (niente FIFO, device, socket: O_NONBLOCK evita che l'apertura si blocchi);
- limiti di byte e di voci, file binari rifiutati, nomi sensibili nascosti negli elenchi.

Nessuna funzione qui modifica il filesystem.
"""
from __future__ import annotations

import codecs
import errno
import os
import stat
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

_BINARY_SNIFF_BYTES = 8192
_LIST_SCAN_CAP = 20_000  # voci esaminate al massimo in una cartella (oltre: elenco troncato)

Verify = Callable[[str], None]  # solleva PathDenied se il percorso reale non è ammesso
IsHidden = Callable[[str], bool]


class FsToolError(Exception):
    """Errore di un'operazione sul filesystem. `code` è stabile, `message` è per l'utente/modello."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _safe_text(value: str) -> str:
    """Nomi con byte non UTF-8 (surrogati) romperebbero la serializzazione JSON: li si sostituisce."""
    return value.encode("utf-8", "replace").decode("utf-8")


def _fd_path(fd: int) -> str | None:
    """Percorso reale di un descrittore aperto (Linux). None se /proc non è disponibile."""
    try:
        return os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        return None


def _map_open_error(exc: OSError, what: str) -> FsToolError:
    if isinstance(exc, FileNotFoundError):
        return FsToolError("not_found", f"{what} non trovato.")
    if isinstance(exc, PermissionError):
        return FsToolError("permission_denied", f"Permesso negato sul {what.lower()}.")
    if exc.errno == errno.ELOOP:
        return FsToolError("symlink_refused", "I collegamenti simbolici non vengono seguiti.")
    if exc.errno == errno.ENOTDIR:
        return FsToolError("not_a_directory", "Il percorso non è una cartella.") if what == "Cartella" else FsToolError(
            "not_found", f"{what} non trovato."
        )
    return FsToolError("io_error", f"Errore di lettura: {exc.strerror or exc}")


def read_text_file(
    real_path: str,
    *,
    offset: int,
    max_bytes: int,
    verify: Verify,
) -> dict[str, Any]:
    """
    Legge fino a `max_bytes` byte di testo UTF-8 a partire da `offset`.

    Il taglio non spezza mai un carattere multibyte: `next_offset` indica da dove proseguire.
    """
    if offset < 0 or max_bytes < 1:
        raise FsToolError("invalid_range", "offset deve essere >= 0 e max_bytes >= 1.")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(real_path, flags)
    except OSError as exc:
        raise _map_open_error(exc, "File") from exc
    try:
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            raise FsToolError("is_directory", "Il percorso è una cartella: usa fs_list_dir.")
        if not stat.S_ISREG(st.st_mode):
            raise FsToolError("not_regular_file", "Non è un file regolare (device, pipe o socket non si leggono).")
        actual = _fd_path(fd)
        if actual is not None:
            verify(actual)
        size = st.st_size
        if offset >= size:
            return {
                "path": real_path, "size": size, "offset": offset, "bytes_read": 0, "next_offset": offset,
                "eof": True, "truncated": False, "content": "",
            }
        os.lseek(fd, offset, os.SEEK_SET)
        want = min(max_bytes, size - offset)
        chunks: list[bytes] = []
        remaining = want
        while remaining > 0:
            part = os.read(fd, remaining)
            if not part:
                break
            chunks.append(part)
            remaining -= len(part)
        data = b"".join(chunks)
    except OSError as exc:
        raise FsToolError("io_error", f"Errore di lettura: {exc.strerror or exc}") from exc
    finally:
        os.close(fd)

    if b"\x00" in data[:_BINARY_SNIFF_BYTES]:
        raise FsToolError("binary_file", "Il file sembra binario: non è leggibile come testo.")

    eof = offset + len(data) >= size
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    text = decoder.decode(data, final=eof)
    pending = 0 if eof else len(decoder.getstate()[0])
    consumed = len(data) - pending
    if consumed == 0 and data:
        # max_bytes più piccolo di un carattere: si decodifica comunque per garantire l'avanzamento.
        text = codecs.getincrementaldecoder("utf-8")(errors="replace").decode(data, final=True)
        consumed = len(data)
    next_offset = offset + consumed
    return {
        "path": real_path,
        "size": size,
        "offset": offset,
        "bytes_read": consumed,
        "next_offset": next_offset,
        "eof": next_offset >= size,
        "truncated": next_offset < size,
        "content": text,
    }


def list_directory(
    real_path: str,
    *,
    max_entries: int,
    is_hidden: IsHidden,
    verify: Verify,
) -> dict[str, Any]:
    """Elenca una cartella (cartelle prima, poi ordine alfabetico). I symlink sono elencati ma non seguiti."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(real_path, flags)
    except OSError as exc:
        if exc.errno == errno.ENOTDIR:
            raise FsToolError("not_a_directory", "Il percorso non è una cartella: usa fs_read_file.") from exc
        raise _map_open_error(exc, "Cartella") from exc
    entries: list[dict[str, Any]] = []
    hidden = 0
    scanned = 0
    scan_truncated = False
    try:
        actual = _fd_path(fd)
        if actual is not None:
            verify(actual)
        with os.scandir(fd) as it:
            for entry in it:
                scanned += 1
                if scanned > _LIST_SCAN_CAP:
                    scan_truncated = True
                    break
                name = entry.name
                if is_hidden(name):
                    hidden += 1
                    continue
                try:
                    if entry.is_symlink():
                        kind, size, mtime = "symlink", None, None
                    else:
                        st = entry.stat(follow_symlinks=False)
                        mtime = st.st_mtime
                        if stat.S_ISDIR(st.st_mode):
                            kind, size = "dir", None
                        elif stat.S_ISREG(st.st_mode):
                            kind, size = "file", st.st_size
                        else:
                            kind, size = "other", None
                except OSError:
                    kind, size, mtime = "other", None, None
                entries.append({
                    "name": _safe_text(name),
                    "type": kind,
                    "size": size,
                    "modified": datetime.fromtimestamp(mtime, timezone.utc).isoformat(timespec="seconds")
                    if mtime is not None else None,
                })
    except OSError as exc:
        raise FsToolError("io_error", f"Errore di lettura della cartella: {exc.strerror or exc}") from exc
    finally:
        os.close(fd)

    entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower(), e["name"]))
    total = len(entries)
    truncated = scan_truncated or total > max_entries
    return {
        "path": real_path,
        "entries": entries[:max_entries],
        "total": total,
        "hidden": hidden,
        "truncated": truncated,
    }
