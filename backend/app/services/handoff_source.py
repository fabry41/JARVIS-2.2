"""
Testo ORIGINALE di una fonte e scrittura sicura dei file estratti (Blocco 8.1). Nessun modello coinvolto.

Perché non si usano i segmenti del grafo: sono pensati per l'estrazione (spazi finali tolti, fine riga normalizzati,
righe lunghe spezzate) e quindi NON sono letterali. Qui si legge sempre l'originale:
  - file del workspace: dal disco, dentro le cartelle autorizzate (stessi controlli di `fs_read_file`);
  - documento caricato .txt/.md: il file originale salvato in UPLOAD_DIR;
  - documento caricato PDF/Word/immagine: NON esiste un originale testuale; solo le pagine ricomposte dai chunk
    (`literal=False`): vanno bene per leggere, non per estrarre codice.

Scrittura nella cartella di lavoro della chat: il sandbox è un utente senza privilegi che può piazzare collegamenti
simbolici nella sua cartella; il backend (root) scrive quindi percorso per percorso con `dir_fd` e O_NOFOLLOW, così
nessun collegamento può deviare la scrittura fuori dalla cartella.
"""
from __future__ import annotations

import errno
import hashlib
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.core.config import Settings
from app.services import handoff_blocks
from app.services.tool_policy import PathDenied, ToolPolicy

TEXT_DOC_EXTENSIONS = {".md", ".txt", ".markdown"}
_SNIFF = 4096


class SourceTextError(Exception):
    """Errore leggibile: `code` stabile, `message` per l'utente/agente."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class LoadedText:
    title: str
    kind: str
    literal: bool
    text: str | None = None                       # testo originale (literal=True)
    pages: list[tuple[int, str]] | None = None    # pagine ricomposte (literal=False)
    notes: list[str] = field(default_factory=list)


def _decode_strict(data: bytes, label: str) -> str:
    if b"\x00" in data[:_SNIFF]:
        raise SourceTextError("binary_file", f"«{label}» sembra un file binario: non è testo.")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SourceTextError(
            "not_utf8", f"«{label}» non è UTF-8 valido (byte {exc.start}): non posso garantire un'estrazione identica."
        ) from exc
    return text[1:] if text.startswith("﻿") else text


def read_file_exact(path: str, max_bytes: int, verify: Callable[[str], None] | None = None) -> str:
    """Testo UTF-8 di un file regolare, SENZA alcuna normalizzazione. Sincrona (to_thread)."""
    label = os.path.basename(path)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            raise SourceTextError("not_found", f"«{label}» non trovato.") from exc
        raise SourceTextError("io_error", f"Impossibile aprire «{label}»: {exc.strerror or exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SourceTextError("not_regular_file", f"«{label}» non è un file regolare.")
        if verify is not None:
            real = os.path.realpath(f"/proc/self/fd/{fd}") if os.path.exists("/proc/self/fd") else path
            verify(real)
        if st.st_size > max_bytes:
            raise SourceTextError("too_large", f"«{label}» è troppo grande ({st.st_size} byte, massimo {max_bytes}).")
        chunks: list[bytes] = []
        remaining = st.st_size
        while remaining > 0:
            part = os.read(fd, min(remaining, 1 << 20))
            if not part:
                break
            chunks.append(part)
            remaining -= len(part)
        data = b"".join(chunks)
    except OSError as exc:
        raise SourceTextError("io_error", f"Errore di lettura: {exc.strerror or exc}") from exc
    finally:
        os.close(fd)
    return _decode_strict(data, label)


def load_workspace(policy: ToolPolicy, raw_path: str, settings: Settings) -> LoadedText:
    try:
        resolved = policy.resolve(raw_path)
    except PathDenied as exc:
        raise SourceTextError("path_denied", str(exc)) from exc
    except ValueError as exc:
        raise SourceTextError("invalid_path", str(exc)) from exc
    try:
        text = read_file_exact(resolved.real, settings.HANDOFF_MAX_BYTES, policy.verify_resolved)
    except PathDenied as exc:
        raise SourceTextError("path_denied", str(exc)) from exc
    return LoadedText(title=os.path.basename(resolved.real), kind="workspace", literal=True, text=text)


def load_stored_document(doc: Any, upload_dir: str, settings: Settings) -> LoadedText | None:
    """Per .txt/.md l'originale salvato; per gli altri formati None (si useranno le pagine dei chunk)."""
    ext = Path(doc.stored_path).suffix.lower()
    if ext not in TEXT_DOC_EXTENSIONS:
        return None
    real = os.path.realpath(doc.stored_path)
    base = os.path.realpath(upload_dir)
    if os.path.commonpath([real, base]) != base:
        raise SourceTextError("path_denied", "Il file del documento non si trova nella cartella dei caricamenti.")
    text = read_file_exact(real, settings.HANDOFF_MAX_BYTES)
    return LoadedText(title=doc.filename, kind="document", literal=True, text=text)


_SKIP_DIRS = {"node_modules", "__pycache__", ".git", ".venv", "venv", "dist", "build", ".next"}


def find_in_roots(roots: list[str], ref: str, *, max_depth: int = 6, max_entries: int = 20000) -> list[str]:
    """File dentro le cartelle autorizzate il cui percorso finisce con `ref` (solo nome o parte finale del percorso).
    Non segue collegamenti simbolici e salta cartelle pesanti o nascoste. Sincrona (to_thread)."""
    tail = ref.replace("\\", "/").strip("/")
    if not tail:
        return []
    name = tail.rsplit("/", 1)[-1].casefold()
    found: list[str] = []
    seen = 0
    for root in roots:
        base_depth = root.rstrip("/").count("/")
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            depth = dirpath.rstrip("/").count("/") - base_depth
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")] if depth < max_depth else []
            for fn in filenames:
                seen += 1
                if seen > max_entries:
                    return sorted(found)
                if fn.casefold() == name:
                    full = os.path.join(dirpath, fn).replace("\\", "/")
                    if full.casefold().endswith("/" + tail.casefold()) and not os.path.islink(full):
                        found.append(full)
    return sorted(set(found))


# ------------------------------------------------------------------------------------------ lettura a intervalli

def slice_lines(text: str, start: int, end: int | None, max_chars: int) -> dict[str, Any]:
    """Righe [start, end] (1-based, inclusive) del testo ORIGINALE, fermandosi a `max_chars` senza spezzare una riga."""
    lines = text.splitlines(keepends=True)
    total = len(lines)
    if total == 0:
        return {"unit": "righe", "total": 0, "start": 1, "end": 0, "content": "", "next_start": None, "truncated": False}
    start = max(1, start)
    if start > total:
        raise SourceTextError("out_of_range", f"Il testo ha {total} righe: «{start}» è oltre la fine.")
    last = total if end is None else min(total, max(start, end))
    out: list[str] = []
    size = 0
    i = start
    while i <= last:
        ln = lines[i - 1]
        if out and size + len(ln) > max_chars:
            break
        if not out and len(ln) > max_chars:       # una sola riga enorme: si taglia (e si dice)
            out.append(ln[:max_chars])
            i += 1
            return {"unit": "righe", "total": total, "start": start, "end": start, "content": "".join(out),
                    "next_start": i if i <= total else None, "truncated": True, "line_cut": True}
        out.append(ln)
        size += len(ln)
        i += 1
    returned_end = start + len(out) - 1
    return {
        "unit": "righe", "total": total, "start": start, "end": returned_end, "content": "".join(out),
        "next_start": returned_end + 1 if returned_end < total else None, "truncated": returned_end < last,
    }


def slice_pages(pages: list[tuple[int, str]], start: int, end: int | None, max_chars: int) -> dict[str, Any]:
    """Pagine [start, end] (numeri di pagina del documento), fermandosi a `max_chars` senza spezzare una pagina."""
    numbers = [n for n, _ in pages]
    if not numbers:
        return {"unit": "pagine", "total": 0, "start": start, "end": start - 1, "content": "", "next_start": None, "truncated": False}
    first, last_page = numbers[0], numbers[-1]
    start = max(first, start)
    if start > last_page:
        raise SourceTextError("out_of_range", f"Il documento arriva a pagina {last_page}: «{start}» è oltre la fine.")
    stop = last_page if end is None else min(last_page, max(start, end))
    chosen = [(n, t) for n, t in pages if start <= n <= stop]
    out: list[str] = []
    size = 0
    done = start - 1
    for n, t in chosen:
        block = f"[pagina {n}]\n{t}"
        if out and size + len(block) > max_chars:
            break
        if not out and len(block) > max_chars:
            out.append(block[:max_chars])
            return {"unit": "pagine", "total": last_page, "start": n, "end": n, "content": "".join(out),
                    "next_start": n + 1 if n < last_page else None, "truncated": True, "page_cut": True}
        out.append(block)
        size += len(block) + 2
        done = n
    nxt = next((n for n in numbers if n > done), None)
    return {"unit": "pagine", "total": last_page, "start": chosen[0][0] if chosen else start, "end": done,
            "content": "\n\n".join(out), "next_start": nxt, "truncated": done < stop and nxt is not None}


# ------------------------------------------------------------------------------------------ scrittura sicura

@dataclass
class WriteResult:
    path: str
    status: str            # written | unchanged | exists | error
    bytes: int = 0
    sha256: str = ""
    verified: bool = False
    error: str | None = None


def _open_dir(parent_fd: int, name: str, uid: int | None, gid: int | None, create: bool) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        if not create:
            raise
    os.mkdir(name, 0o755, dir_fd=parent_fd)
    if uid is not None:
        os.chown(name, uid, gid if gid is not None else -1, dir_fd=parent_fd, follow_symlinks=False)
    return os.open(name, flags, dir_fd=parent_fd)


def write_exact(
    root: str, rel_path: str, content: str, *, overwrite: bool = False, uid: int | None = None, gid: int | None = None,
) -> WriteResult:
    """Scrive `content` (UTF-8, byte per byte) in `root/rel_path` senza mai attraversare un collegamento simbolico."""
    data = content.encode("utf-8")
    sha = hashlib.sha256(data).hexdigest()
    parts = rel_path.split("/")
    fds: list[int] = []
    try:
        cur = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
        fds.append(cur)
        for part in parts[:-1]:
            cur = _open_dir(cur, part, uid, gid, create=True)
            fds.append(cur)
        name = parts[-1]
        existing: bytes | None = None
        try:
            rfd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), dir_fd=cur)
        except FileNotFoundError:
            rfd = -1
        if rfd >= 0:
            try:
                if not stat.S_ISREG(os.fstat(rfd).st_mode):
                    return WriteResult(rel_path, "error", error="esiste già e non è un file normale")
                existing = b""
                while True:
                    part = os.read(rfd, 1 << 20)
                    if not part:
                        break
                    existing += part
            finally:
                os.close(rfd)
            if existing == data:
                return WriteResult(rel_path, "unchanged", len(data), sha, True)
            if not overwrite:
                return WriteResult(rel_path, "exists", len(existing), hashlib.sha256(existing).hexdigest(),
                                   error="esiste già con contenuto diverso: non lo sovrascrivo (overwrite=true per forzare)")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        wfd = os.open(name, flags, 0o644, dir_fd=cur)
        try:
            view = memoryview(data)
            while view:
                written = os.write(wfd, view)
                view = view[written:]
            if uid is not None:
                os.fchown(wfd, uid, gid if gid is not None else -1)
        finally:
            os.close(wfd)
        vfd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), dir_fd=cur)
        try:
            back = b""
            while True:
                part = os.read(vfd, 1 << 20)
                if not part:
                    break
                back += part
        finally:
            os.close(vfd)
        ok = hashlib.sha256(back).hexdigest() == sha
        return WriteResult(rel_path, "written", len(data), sha, ok, None if ok else "verifica fallita dopo la scrittura")
    except OSError as exc:
        why = "attraversa un collegamento simbolico o non è una cartella" if exc.errno in (errno.ELOOP, errno.ENOTDIR) else (exc.strerror or str(exc))
        return WriteResult(rel_path, "error", error=why)
    finally:
        for fd in reversed(fds):
            try:
                os.close(fd)
            except OSError:
                pass


def read_workdir(root: str, rel: str, max_bytes: int, max_entries: int = 300) -> dict[str, Any]:
    """Legge un file o elenca una cartella DENTRO la cartella di lavoro, senza seguire link simbolici (il sandbox potrebbe
    averne creati). `rel` vuoto = la radice. Ritorna {"type": "file", "text": ...} oppure {"type": "dir", "entries": [...]}."""
    parts: list[str] = []
    if rel.strip():
        norm, why = handoff_blocks.safe_relative_path(rel)
        if not norm:
            raise SourceTextError("invalid_path", f"Percorso non utilizzabile: {why}.")
        parts = norm.split("/")
    flags_dir = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0))
    except OSError as exc:
        raise SourceTextError("not_found", "La cartella di lavoro non esiste ancora: nessun file prelevato in questa chat.") from exc
    try:
        for i, name in enumerate(parts):
            last = i == len(parts) - 1
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except OSError as exc:
                raise SourceTextError("not_found", f"«{'/'.join(parts[: i + 1])}» non esiste nella cartella di lavoro.") from exc
            if stat.S_ISREG(st.st_mode) and last:
                if st.st_size > max_bytes:
                    raise SourceTextError("too_large", f"«{name}» è troppo grande ({st.st_size} byte, massimo {max_bytes}).")
                try:
                    ffd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0), dir_fd=fd)
                except OSError as exc:
                    raise SourceTextError("io_error", f"Impossibile aprire «{name}»: {exc.strerror or exc}") from exc
                try:
                    with os.fdopen(ffd, "rb", closefd=True) as fh:
                        data = fh.read(max_bytes + 1)
                except OSError as exc:
                    raise SourceTextError("io_error", f"Errore di lettura: {exc.strerror or exc}") from exc
                return {"type": "file", "text": _decode_strict(data, name), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            if not stat.S_ISDIR(st.st_mode):
                raise SourceTextError("not_regular_file", f"«{'/'.join(parts[: i + 1])}» non è un file regolare né una cartella.")
            try:
                nfd = os.open(name, flags_dir, dir_fd=fd)
            except OSError as exc:
                raise SourceTextError("io_error", f"Impossibile aprire la cartella «{name}»: {exc.strerror or exc}") from exc
            os.close(fd)
            fd = nfd
        entries: list[dict[str, Any]] = []
        names = sorted(os.listdir(fd))
        for name in names[:max_entries]:
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except OSError:
                continue
            kind = "dir" if stat.S_ISDIR(st.st_mode) else "file" if stat.S_ISREG(st.st_mode) else "other"
            entries.append({"name": name, "type": kind, **({"bytes": st.st_size} if kind == "file" else {})})
        return {"type": "dir", "entries": entries, "total": len(names), "truncated": len(names) > max_entries}
    finally:
        os.close(fd)
