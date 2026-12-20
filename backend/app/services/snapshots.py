"""
Istantanee (snapshot) della cartella di lavoro di una chat, differenze e diario delle applicazioni sugli originali
(Blocco 8.2).

Perché non git: l'immagine del backend non lo garantisce e qui basta poco. Ogni snapshot è un piccolo JSON (percorso → hash)
più i contenuti in un archivio indirizzato per hash (un file uguale in dieci snapshot si salva una volta sola).
Tutto sta FUORI dalla cartella di lavoro: l'utente di sistema che esegue gli script non può toccare né i contenuti né i
diari. La lettura della cartella di lavoro non segue mai collegamenti simbolici (il sandbox potrebbe averne creati).
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import stat
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any

SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".next", ".mypy_cache", ".pytest_cache", ".cache"})
_MAX_DEPTH = 20
_ID_RE = re.compile(r"^[sa]\d{4,}$")


class SnapshotError(Exception):
    """Errore gestibile: `code` è stabile, `message` è per l'utente."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _flags_dir() -> int:
    return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


def _flags_file() -> int:
    return os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)


def _read_fd(fd: int, limit: int) -> bytes | None:
    """Legge un descrittore intero; None se supera `limit` byte."""
    chunks: list[bytes] = []
    total = 0
    while True:
        part = os.read(fd, 1 << 20)
        if not part:
            return b"".join(chunks)
        total += len(part)
        if total > limit:
            return None
        chunks.append(part)


def read_rel(root: str, rel: str, max_bytes: int) -> bytes | None:
    """Contenuto di `root/rel` (file regolare) o None se non esiste. Mai attraverso un collegamento simbolico."""
    parts = [p for p in rel.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise SnapshotError("invalid_path", f"Percorso non valido: «{rel}».")
    try:
        cur = os.open(root, _flags_dir())
    except OSError:
        return None
    try:
        for part in parts[:-1]:
            try:
                nxt = os.open(part, _flags_dir(), dir_fd=cur)
            except OSError:
                return None
            os.close(cur)
            cur = nxt
        try:
            fd = os.open(parts[-1], _flags_file(), dir_fd=cur)
        except OSError:
            return None
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            data = _read_fd(fd, max_bytes)
        finally:
            os.close(fd)
        if data is None:
            raise SnapshotError("too_large", f"«{rel}» supera {max_bytes} byte.")
        return data
    finally:
        os.close(cur)


def _walk(dir_fd: int, prefix: str, depth: int) -> Iterator[tuple[str, int, str]]:
    """(percorso relativo, fd della cartella, nome) per ogni file regolare, in ordine, senza seguire link."""
    if depth > _MAX_DEPTH:
        return
    try:
        entries = sorted(os.scandir(dir_fd), key=lambda e: e.name)
    except OSError:
        return
    for entry in entries:
        try:
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                if entry.name in SKIP_DIRS:
                    continue
                try:
                    sub = os.open(entry.name, _flags_dir(), dir_fd=dir_fd)
                except OSError:
                    continue
                try:
                    yield from _walk(sub, f"{prefix}{entry.name}/", depth + 1)
                finally:
                    os.close(sub)
            elif entry.is_file(follow_symlinks=False):
                yield f"{prefix}{entry.name}", dir_fd, entry.name
        except OSError:
            continue


def scan_tree(
    root: str, *, max_files: int, max_file_bytes: int, only: set[str] | None = None,
) -> tuple[dict[str, bytes], list[dict[str, str]]]:
    """Tutti i file regolari sotto `root` (o solo `only`), con i contenuti. I troppo grandi o oltre il tetto si segnalano."""
    files: dict[str, bytes] = {}
    skipped: list[dict[str, str]] = []
    try:
        top = os.open(root, _flags_dir())
    except OSError:
        return files, skipped
    try:
        for rel, dfd, name in _walk(top, "", 0):
            if only is not None and rel not in only:
                continue
            if len(files) >= max_files:
                skipped.append({"path": rel, "reason": f"oltre il tetto di {max_files} file"})
                continue
            try:
                fd = os.open(name, _flags_file(), dir_fd=dfd)
            except OSError as exc:
                skipped.append({"path": rel, "reason": exc.strerror or "non leggibile"})
                continue
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    continue
                data = _read_fd(fd, max_file_bytes)
            except OSError as exc:
                skipped.append({"path": rel, "reason": exc.strerror or "non leggibile"})
                continue
            finally:
                os.close(fd)
            if data is None:
                skipped.append({"path": rel, "reason": f"più grande di {max_file_bytes} byte"})
                continue
            files[rel] = data
    finally:
        os.close(top)
    return files, skipped


# ------------------------------------------------------------------------------------------------ differenze

def unified_diff(old: bytes | None, new: bytes | None, rel: str, *, context: int = 3, max_chars: int = 20000) -> dict[str, Any]:
    """Differenze in formato unificato tra due versioni (None = il file non esiste)."""
    if old == new:
        return {"path": rel, "changed": False, "added": 0, "removed": 0, "text": "", "truncated": False, "binary": False}
    for blob in (old, new):
        if blob is not None and b"\x00" in blob[:8000]:
            return {"path": rel, "changed": True, "added": 0, "removed": 0, "text": "(file binario: differenze non mostrabili)",
                    "truncated": False, "binary": True}
    a = (old or b"").decode("utf-8", "replace").splitlines(keepends=True)
    b = (new or b"").decode("utf-8", "replace").splitlines(keepends=True)
    lines = list(difflib.unified_diff(
        a, b, fromfile="/dev/null" if old is None else f"a/{rel}", tofile="/dev/null" if new is None else f"b/{rel}", n=context,
    ))
    added = sum(1 for ln in lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in lines if ln.startswith("-") and not ln.startswith("---"))
    text = "".join(ln if ln.endswith("\n") else ln + "\n\\ Nessun a capo alla fine del file\n" for ln in lines)
    truncated = len(text) > max_chars
    if truncated:
        text = text[:max_chars] + "\n… (differenze troncate)\n"
    return {"path": rel, "changed": True, "added": added, "removed": removed, "text": text, "truncated": truncated, "binary": False}


# ------------------------------------------------------------------------------------------------ archivio

class SnapshotStore:
    """Snapshot e diario delle applicazioni, per chat (la chiave è quella della cartella di lavoro)."""

    def __init__(self, base: str, *, keep: int = 30) -> None:
        self._base = os.path.abspath(base)
        self._keep = max(2, keep)
        self._lock = threading.Lock()

    # -- percorsi
    def _chat(self, key: str) -> str:
        if not re.match(r"^[A-Za-z0-9_.-]{1,80}$", key) or key in (".", ".."):
            raise SnapshotError("invalid_key", "Identificativo di chat non valido.")
        return os.path.join(self._base, key)

    def _write_atomic(self, path: str, data: bytes) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp{os.getpid()}{threading.get_ident()}"
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)

    # -- contenuti
    def put_blob(self, key: str, data: bytes) -> str:
        sha = sha256_bytes(data)
        path = os.path.join(self._chat(key), "blobs", sha[:2], sha)
        if not os.path.exists(path):
            self._write_atomic(path, data)
        return sha

    def get_blob(self, key: str, sha: str) -> bytes:
        if not re.match(r"^[0-9a-f]{64}$", sha):
            raise SnapshotError("invalid_hash", "Hash non valido.")
        try:
            with open(os.path.join(self._chat(key), "blobs", sha[:2], sha), "rb") as fh:
                data = fh.read()
        except OSError as exc:
            raise SnapshotError("blob_missing", "Il contenuto salvato non c'è più (archivio ripulito?).") from exc
        if sha256_bytes(data) != sha:
            raise SnapshotError("blob_corrupt", "Il contenuto salvato è alterato: non lo uso.")
        return data

    # -- elenco ordinato
    def _entries(self, key: str, kind: str) -> list[dict[str, Any]]:
        folder = os.path.join(self._chat(key), kind)
        out: list[dict[str, Any]] = []
        try:
            names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
        except OSError:
            return out
        for name in names:
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    out.append(json.load(fh))
            except (OSError, ValueError):
                continue
        out.sort(key=lambda e: e.get("seq", 0))
        return out

    def _next_seq(self, key: str, kind: str) -> int:
        entries = self._entries(key, kind)
        return (entries[-1]["seq"] + 1) if entries else 1

    # -- snapshot
    def take(
        self, key: str, root: str, label: str = "", *, max_files: int = 2000, max_file_bytes: int = 2_000_000,
        only: set[str] | None = None,
    ) -> dict[str, Any]:
        files, skipped = scan_tree(root, max_files=max_files, max_file_bytes=max_file_bytes, only=only)
        with self._lock:
            seq = self._next_seq(key, "snaps")
            meta = {
                "id": f"s{seq:04d}", "seq": seq, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "label": label[:80], "files": {}, "skipped": skipped[:50],
            }
            for rel, data in files.items():
                meta["files"][rel] = {"sha256": self.put_blob(key, data), "bytes": len(data)}
            self._write_atomic(os.path.join(self._chat(key), "snaps", f"{meta['id']}.json"), json.dumps(meta, ensure_ascii=False).encode())
            self._prune(key)
        return meta

    def list_snapshots(self, key: str) -> list[dict[str, Any]]:
        return [{"id": m["id"], "ts": m["ts"], "label": m.get("label", ""), "files": len(m.get("files", {}))} for m in self._entries(key, "snaps")]

    def snapshot(self, key: str, snap_id: str) -> dict[str, Any]:
        if not _ID_RE.match(snap_id or "") or not snap_id.startswith("s"):
            raise SnapshotError("invalid_snapshot", f"«{snap_id}» non è un identificativo di snapshot (es. s0003).")
        for meta in self._entries(key, "snaps"):
            if meta["id"] == snap_id:
                return meta
        raise SnapshotError("snapshot_not_found", f"Lo snapshot {snap_id} non esiste (o è stato ripulito).")

    def resolve_since(self, key: str, since: str, rel: str | None) -> dict[str, Any]:
        """'latest' = l'ultimo snapshot; 'baseline' = il più vecchio che contiene `rel` (o il primo in assoluto); altrimenti un id."""
        metas = self._entries(key, "snaps")
        if not metas:
            raise SnapshotError("no_snapshot", "Non c'è ancora nessuno snapshot in questa chat (si crea con l'estrazione o con workdir_snapshot).")
        if since == "latest":
            return metas[-1]
        if since == "baseline":
            for meta in metas:
                if rel is None or rel in meta.get("files", {}):
                    return meta
            return metas[0]
        return self.snapshot(key, since)

    def _prune(self, key: str) -> None:
        metas = self._entries(key, "snaps")
        for meta in metas[: max(0, len(metas) - self._keep)]:
            try:
                os.remove(os.path.join(self._chat(key), "snaps", f"{meta['id']}.json"))
            except OSError:
                pass
        keep_hashes: set[str] = set()
        for meta in self._entries(key, "snaps"):
            keep_hashes.update(f["sha256"] for f in meta.get("files", {}).values())
        for rec in self._entries(key, "applies"):
            if rec.get("before_sha"):
                keep_hashes.add(rec["before_sha"])
            if rec.get("after_sha"):
                keep_hashes.add(rec["after_sha"])
        blobs = os.path.join(self._chat(key), "blobs")
        try:
            for sub in os.listdir(blobs):
                for name in os.listdir(os.path.join(blobs, sub)):
                    if name not in keep_hashes and ".tmp" not in name:
                        try:
                            os.remove(os.path.join(blobs, sub, name))
                        except OSError:
                            pass
        except OSError:
            pass

    # -- diario delle applicazioni sugli originali
    def record_apply(self, key: str, record: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            seq = self._next_seq(key, "applies")
            rec = {**record, "id": f"a{seq:04d}", "seq": seq, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "undone_ts": None}
            self._write_atomic(os.path.join(self._chat(key), "applies", f"{rec['id']}.json"), json.dumps(rec, ensure_ascii=False).encode())
        return rec

    def get_apply(self, key: str, apply_id: str) -> dict[str, Any]:
        if not _ID_RE.match(apply_id or "") or not apply_id.startswith("a"):
            raise SnapshotError("invalid_apply", f"«{apply_id}» non è un identificativo di applicazione (es. a0002).")
        for rec in self._entries(key, "applies"):
            if rec["id"] == apply_id:
                return rec
        raise SnapshotError("apply_not_found", f"L'applicazione {apply_id} non esiste in questa chat.")

    def list_applies(self, key: str) -> list[dict[str, Any]]:
        return [
            {k: r.get(k) for k in ("id", "ts", "target", "status", "before_sha", "after_sha", "undone_ts")}
            for r in self._entries(key, "applies")
        ]

    def mark_undone(self, key: str, apply_id: str) -> None:
        with self._lock:
            rec = self.get_apply(key, apply_id)
            rec["undone_ts"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self._write_atomic(os.path.join(self._chat(key), "applies", f"{apply_id}.json"), json.dumps(rec, ensure_ascii=False).encode())


def now_ms() -> int:
    return int(time.time() * 1000)
