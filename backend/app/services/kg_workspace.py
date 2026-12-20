"""
Fonti `workspace` del grafo della conoscenza (Fase 7.2): file di testo e codice dentro le cartelle AUTORIZZATE.

Sicurezza (stesse difese dei tool FileSystem dell'agente, mai una scorciatoia):
- ogni percorso passa da `ToolPolicy.resolve`: deve stare dentro una radice dell'allowlist, senza attraversare nomi
  sensibili (`.env`, `.ssh`, chiavi…); radici e cartelle interne di JARVIS sono già escluse dalla policy;
- la lettura usa `fs_tools.read_text_file` (O_NOFOLLOW, solo file regolari, percorso reale ricontrollato dopo
  l'apertura, rifiuto dei binari): niente symlink, niente device, niente file fuori dalla radice;
- la discesa nelle cartelle NON segue i collegamenti simbolici, salta `.git`, `node_modules`, ambienti virtuali e
  cartelle di build, accetta solo estensioni di testo/codice note, e ha tetti su file, dimensione e profondità;
- il Kill Switch «filesystem» è controllato dall'API prima di stimare/indicizzare e dal job prima di OGNI richiesta
  al modello (il contenuto dei file parte verso il cloud solo a FileSystem sbloccato).

Reindicizzazione guidata dall'hash: ogni file ha l'hash del suo testo (newline normalizzati). Un file con la stessa
hash di un'indicizzazione completa NON parte (costo zero); uno modificato paga solo i segmenti il cui testo è cambiato,
grazie alla cache per segmento.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging_config import get_logger
from app.models.knowledge_models import KIND_WORKSPACE
from app.services import fs_tools, kg_extract, kg_indexer, kg_store
from app.services.kg_indexer import SourceError, SourcePlan
from app.services.tool_policy import PathDenied, ToolPolicy, is_sensitive_name, is_within

logger = get_logger("kg_workspace")

EXTENSIONS = frozenset({
    ".md", ".markdown", ".txt", ".rst", ".tex", ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx",
    ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".sh", ".bat", ".ps1", ".html", ".css", ".scss", ".sql",
    ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs", ".go", ".rs", ".rb", ".php", ".swift", ".csv",
})
KNOWN_NAMES = frozenset({"dockerfile", "makefile", "readme", "license", ".env.example"})
SKIP_FILES = frozenset({"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "pipfile.lock", "composer.lock"})
SKIP_SUFFIXES = (".min.js", ".min.css", ".map")
SKIP_DIRS = frozenset({
    "node_modules", ".git", "__pycache__", ".next", ".venv", "venv", "env", "dist", "build", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "coverage", ".idea", ".vscode", "site-packages", "target",
})
MAX_LISTED = 20  # file troppo grandi elencati per nome nella risposta

# Reasons (chiavi stabili del riepilogo dei file saltati)
R_EXT = "estensione non supportata"
R_LARGE = "troppo grande"
R_EMPTY = "vuoto"
R_SENSITIVE = "nome sensibile"
R_SYMLINK = "collegamento simbolico"
R_DEEP = "cartella troppo profonda"
R_IGNORED = "cartella ignorata"
R_OTHER = "non è un file regolare"
R_UNREADABLE = "illeggibile"
R_SEGMENTS = "troppi segmenti"

_DENIED_STATUS = {"outside_allowlist": 403, "sensitive_path": 403, "path_invalid": 422}
_FS_STATUS = {"not_found": 404, "permission_denied": 403, "binary_file": 422, "symlink_refused": 403, "is_directory": 422}


@dataclass(frozen=True)
class FileEntry:
    path: str
    size: int


@dataclass
class ScanResult:
    root: str                       # radice autorizzata che contiene il percorso
    target: str                     # percorso reale richiesto (file o cartella)
    is_dir: bool
    files: list[FileEntry] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    too_large: list[str] = field(default_factory=list)
    truncated: bool = False


def _skip(result: ScanResult, reason: str, path: str | None = None) -> None:
    result.skipped[reason] = result.skipped.get(reason, 0) + 1
    if reason == R_LARGE and path and len(result.too_large) < MAX_LISTED:
        result.too_large.append(path)


def classify_name(name: str) -> str | None:
    """Motivo per cui un file NON si indicizza in base al solo nome (None = ammesso)."""
    low = name.lower()
    if is_sensitive_name(name):
        return R_SENSITIVE
    if low in SKIP_FILES or low.endswith(SKIP_SUFFIXES):
        return R_EXT
    if low in KNOWN_NAMES or os.path.splitext(low)[1] in EXTENSIONS:
        return None
    return R_EXT


def _denied(exc: PathDenied) -> SourceError:
    return SourceError(_DENIED_STATUS.get(exc.code, 403), exc.message)


def scan(policy: ToolPolicy, raw_path: str, settings) -> ScanResult:
    """File indicizzabili sotto `raw_path` (un file o una cartella) dentro l'allowlist. Solleva `SourceError`."""
    try:
        resolved = policy.resolve(raw_path)
    except PathDenied as exc:
        raise _denied(exc) from exc
    real = resolved.real
    if os.path.isfile(real):
        result = ScanResult(root=resolved.root, target=real, is_dir=False)
        name = os.path.basename(real)
        try:
            size = os.stat(real).st_size
        except OSError as exc:
            raise SourceError(404, f"«{name}» non è leggibile: {exc.strerror or exc}.") from exc
        reason = classify_name(name) or _size_reason(size, settings)
        if reason:
            hint = (" Estensioni ammesse: " + ", ".join(sorted(EXTENSIONS))) if reason == R_EXT else ""
            raise SourceError(422, f"«{name}» non si può indicizzare ({reason}).{hint}")
        result.files.append(FileEntry(real, size))
        return result
    if not os.path.isdir(real):
        raise SourceError(404, "Il percorso non esiste o non è raggiungibile dal backend (in Docker deve essere montato).")

    result = ScanResult(root=resolved.root, target=real, is_dir=True)
    stack: list[tuple[str, int]] = [(real, 0)]
    while stack and not result.truncated:
        directory, depth = stack.pop()
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            _skip(result, R_UNREADABLE)
            continue
        subdirs: list[str] = []
        for entry in entries:
            name = entry.name
            try:
                if entry.is_symlink():
                    _skip(result, R_SYMLINK)
                elif is_sensitive_name(name):
                    _skip(result, R_SENSITIVE)
                elif entry.is_dir(follow_symlinks=False):
                    if name.lower() in SKIP_DIRS:
                        _skip(result, R_IGNORED)
                    elif depth + 1 > settings.KG_WORKSPACE_MAX_DEPTH:
                        _skip(result, R_DEEP)
                    else:
                        subdirs.append(entry.path)
                elif not entry.is_file(follow_symlinks=False):
                    _skip(result, R_OTHER)
                else:
                    reason = classify_name(name)
                    size = entry.stat(follow_symlinks=False).st_size
                    reason = reason or _size_reason(size, settings)
                    if reason:
                        _skip(result, reason, entry.path)
                    elif len(result.files) >= settings.KG_WORKSPACE_MAX_FILES:
                        result.truncated = True
                        break
                    else:
                        result.files.append(FileEntry(entry.path, size))
            except OSError:
                _skip(result, R_UNREADABLE)
        stack.extend((d, depth + 1) for d in reversed(subdirs))
    return result


def _size_reason(size: int, settings) -> str | None:
    if size <= 0:
        return R_EMPTY
    if size > settings.KG_WORKSPACE_MAX_FILE_BYTES:
        return R_LARGE
    return None


def normalize_text(text: str) -> str:
    """Newline normalizzati e niente BOM: modificare solo i fine riga non cambia l'hash né i segmenti (zero costi)."""
    return text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_text(policy: ToolPolicy, path: str, settings) -> str:
    """Testo del file (con i controlli di policy e di fs_tools). Solleva `SourceError`. Funzione sincrona (to_thread)."""
    try:
        resolved = policy.resolve(path)
        data = fs_tools.read_text_file(
            resolved.real, offset=0, max_bytes=settings.KG_WORKSPACE_MAX_FILE_BYTES, verify=policy.verify_resolved,
        )
    except PathDenied as exc:
        raise _denied(exc) from exc
    except fs_tools.FsToolError as exc:
        raise SourceError(_FS_STATUS.get(exc.code, 422), exc.message) from exc
    if data["truncated"]:
        raise SourceError(413, f"«{os.path.basename(path)}» è troppo grande (massimo {settings.KG_WORKSPACE_MAX_FILE_BYTES} byte).")
    text = normalize_text(data["content"])
    if not text.strip():
        raise SourceError(422, f"«{os.path.basename(path)}» è vuoto.")
    return text


def title_for(path: str, root: str) -> str:
    """Titolo leggibile: nome della radice + percorso relativo (es. «Jarvis-2.2/backend/app/main.py»)."""
    return (os.path.basename(root.rstrip("/")) + "/" + os.path.relpath(path, root)).replace(os.sep, "/")[:255]


def build_plan(text: str, path: str, root: str, settings) -> SourcePlan:
    """Piano (senza cache) di un file già letto. Solleva `SourceError` se ha troppi segmenti."""
    segments = kg_extract.segment_lines(text, settings.KG_SEGMENT_CHARS)
    if not segments:
        raise SourceError(422, f"«{os.path.basename(path)}» non contiene testo da analizzare.")
    if len(segments) > settings.KG_MAX_SEGMENTS_PER_SOURCE:
        raise SourceError(413, f"«{os.path.basename(path)}» ha troppi segmenti ({len(segments)}, massimo {settings.KG_MAX_SEGMENTS_PER_SOURCE}).")
    return SourcePlan(
        kind=KIND_WORKSPACE, ref=path, title=title_for(path, root), content_hash=content_hash(text),
        segments=segments, pages=0, chars=len(text),
    )


async def prepare_file(
    policy: ToolPolicy, path: str, settings, factory: async_sessionmaker[AsyncSession],
) -> SourcePlan:
    """Rilegge il file e prepara il piano con la cache. Usato dal lotto al turno di ogni file."""
    import asyncio

    resolved = await asyncio.to_thread(policy.resolve, path)
    text = await asyncio.to_thread(read_text, policy, path, settings)
    plan = build_plan(text, resolved.real, resolved.root, settings)
    plan.cached = await kg_indexer._cached_extractions(factory, plan.segments, settings)
    return plan


# ------------------------------------------------------------------------------------------ analisi

STATE_NEW = "new"
STATE_CHANGED = "changed"
STATE_INCOMPLETE = "incomplete"   # indicizzato con segmenti saltati: si riprova (i riusciti sono in cache)
STATE_UNCHANGED = "unchanged"


@dataclass
class FileAnalysis:
    path: str
    title: str
    state: str
    segments: int
    cached_segments: int
    calls: int
    tokens_in: int
    tokens_out: int
    source_id: str | None


@dataclass
class FolderAnalysis:
    scan: ScanResult
    files: list[FileAnalysis]
    skipped: dict[str, int]
    too_large: list[str]
    missing: list[str]   # fonti workspace dentro la cartella il cui file non esiste più sul disco

    @property
    def to_index(self) -> list[FileAnalysis]:
        return [f for f in self.files if f.state != STATE_UNCHANGED]

    def totals(self, settings) -> dict:
        todo = self.to_index
        calls = sum(f.calls for f in todo)
        return {
            "segments": sum(f.segments for f in todo),
            "cached_segments": sum(f.cached_segments for f in todo),
            "calls_estimate": calls,
            "max_calls_suggested": calls + max(1, -(-calls // 5)) if calls else 0,
            "tokens_in_estimate": sum(f.tokens_in for f in todo),
            "tokens_out_estimate": sum(f.tokens_out for f in todo),
            "model": settings.KG_EXTRACT_MODEL,
        }


async def analyze(
    policy: ToolPolicy, raw_path: str, settings, factory: async_sessionmaker[AsyncSession], owner: str,
) -> FolderAnalysis:
    """Cosa succederebbe indicizzando `raw_path`: per ogni file stato (nuovo/modificato/invariato), segmenti e costo.
    Non chiama il modello. Legge ogni file una volta e ne tiene solo hash e conteggi."""
    import asyncio

    found = await asyncio.to_thread(scan, policy, raw_path, settings)
    files: list[FileAnalysis] = []
    skipped = dict(found.skipped)
    too_large = list(found.too_large)
    async with factory() as db:
        for entry in found.files:
            try:
                text = await asyncio.to_thread(read_text, policy, entry.path, settings)
                plan = build_plan(text, entry.path, found.root, settings)
            except SourceError as exc:
                if found.is_dir:
                    reason = R_SEGMENTS if exc.status == 413 and "segmenti" in exc.message else (
                        R_LARGE if exc.status == 413 else R_EMPTY if "vuoto" in exc.message or "non contiene" in exc.message else R_UNREADABLE
                    )
                    skipped[reason] = skipped.get(reason, 0) + 1
                    if reason == R_LARGE and len(too_large) < MAX_LISTED:
                        too_large.append(entry.path)
                    continue
                raise
            existing = await kg_store.get_source_by_ref(db, owner, KIND_WORKSPACE, entry.path)
            if existing is not None and existing.status == "ready" and existing.content_hash == plan.content_hash:
                state = STATE_INCOMPLETE if existing.segments_failed > 0 else STATE_UNCHANGED
            elif existing is not None and existing.content_hash is not None:
                state = STATE_CHANGED
            else:
                state = STATE_NEW
            cached = await kg_indexer._cached_extractions(factory, plan.segments, settings)
            cost = kg_extract.estimate_cost(plan.segments, set(cached), settings)
            unchanged = state == STATE_UNCHANGED
            files.append(FileAnalysis(
                path=entry.path, title=plan.title, state=state, segments=len(plan.segments),
                cached_segments=cost["cached_segments"], calls=0 if unchanged else cost["calls_estimate"],
                tokens_in=0 if unchanged else cost["tokens_in_estimate"],
                tokens_out=0 if unchanged else cost["tokens_out_estimate"],
                source_id=existing.id if existing is not None else None,
            ))
        missing: list[str] = []
        if found.is_dir:
            for source in await kg_store.list_sources(db, owner):
                if source.kind == KIND_WORKSPACE and is_within(source.ref, found.target) and not os.path.lexists(source.ref):
                    missing.append(source.ref)
    return FolderAnalysis(scan=found, files=files, skipped=skipped, too_large=too_large, missing=sorted(missing))
