"""
L0 «Base» dei file del workspace (Studio con lo stesso sistema dei Documenti): il testo di ogni file ammesso è diviso in
pezzi e indicizzato in Qdrant con embedding LOCALE — nessun costo, nessun dato verso il cloud. Mappa/Digest (L1) e Grafo (L2)
restano a pagamento e con consenso, come per i documenti.

- Ogni file è un DOCUMENTO marcato `source_kind="workspace"` (nascosto da Documenti, visibile nello Studio): così Mappa, Digest,
  Grafo, consenso unico e livelli usano gli stessi endpoint dei documenti caricati. I pezzi stanno in Qdrant sotto `doc_id = Document.id`.
- Il file originale NON è nostro: `stored_path` punta al file reale e l'eliminazione del documento non lo tocca mai.
- Stesse difese di `kg_workspace` (allowlist, nomi sensibili, niente symlink, tetti) e Kill Switch FileSystem controllato dall'API.
- Cambiamenti: lo stato di un file si deduce da hash del testo (decide se reindicizzare) e da dimensione+mtime (avviso rapido
  «modificato» senza rileggere). Un file con lo stesso hash non si reindicizza; uno modificato sostituisce i suoi pezzi.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import os
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging_config import get_logger
from app.models.database_models import DOC_STATUS_FAILED, DOC_STATUS_INDEXED, DOC_STATUS_STALE, Document
from app.services import kg_workspace, sparse
from app.services.chunker import chunk_pages
from app.services.kg_indexer import SourceError
from app.services.qdrant_store import IndexedChunk, QdrantStore
from app.services.text_parser import paginate
from app.services.tool_policy import ToolPolicy

logger = get_logger("workspace_l0")

SOURCE_KIND = "workspace"
NEW, CHANGED, UNCHANGED, MISSING = "new", "changed", "unchanged", "missing"
FRESH, STALE, GONE, FAILED = "indexed", "stale", "missing", "failed"
STALE_DETAIL = "File modificato dopo l'indicizzazione."


def text_hash(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def _stat(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def file_state(doc: Document) -> str:
    """Stato rapido di un file indicizzato rispetto al disco (senza rileggerlo)."""
    if doc.status == DOC_STATUS_FAILED:
        return FAILED
    cur = _stat(doc.source_path or doc.stored_path)
    if cur is None:
        return GONE
    return FRESH if cur == (doc.file_size, doc.source_mtime_ns) else STALE


@dataclass
class Plan:
    root: str
    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    too_large: list[str] = field(default_factory=list)
    truncated: bool = False

    @property
    def to_do(self) -> int:
        return len(self.new) + len(self.changed)


def _under(target: str, path: str, is_dir: bool) -> bool:
    if path == target:
        return True
    return is_dir and (path.startswith(target.rstrip("/\\") + "/") or path.startswith(target.rstrip("/\\") + "\\"))


async def docs_of(db: AsyncSession, user_id: str) -> list[Document]:
    return list((await db.execute(select(Document).where(Document.user_id == user_id, Document.source_kind == SOURCE_KIND))).scalars().all())


async def plan(factory: async_sessionmaker[AsyncSession], user_id: str, policy: ToolPolicy, raw_path: str, settings) -> Plan:
    """Cosa farebbe un'indicizzazione di `raw_path`: nessuna scrittura. Un file è «invariato» se dimensione e mtime coincidono
    (il controllo dell'hash vero avviene all'indicizzazione). Solleva `SourceError`."""
    scan = await asyncio.to_thread(kg_workspace.scan, policy, raw_path, settings)
    out = Plan(root=scan.target, skipped=dict(scan.skipped), too_large=list(scan.too_large), truncated=scan.truncated)
    async with factory() as db:
        rows = {d.source_path: d for d in await docs_of(db, user_id) if d.source_path and _under(scan.target, d.source_path, scan.is_dir)}
    on_disk = set()
    for entry in scan.files:
        on_disk.add(entry.path)
        doc = rows.get(entry.path)
        if doc is None or doc.status not in (DOC_STATUS_INDEXED, DOC_STATUS_STALE):
            out.new.append(entry.path)
        elif file_state(doc) == FRESH and doc.status == DOC_STATUS_INDEXED:
            out.unchanged.append(entry.path)
        else:
            out.changed.append(entry.path)
    out.missing = sorted(p for p in rows if p not in on_disk)
    return out


@dataclass
class IndexResult:
    indexed: int = 0
    unchanged: int = 0
    removed: int = 0
    chunks: int = 0
    failed: list[dict[str, str]] = field(default_factory=list)


async def _drop(store: QdrantStore, db: AsyncSession, doc: Document) -> None:
    """Toglie un file dall'indice: pezzi, grafo, livelli e riga. Il file originale non si tocca."""
    from app.services import kg_indexer, layers

    await store.delete_document(doc.id)
    await kg_indexer.forget_document(doc.id)
    await layers.forget(db, doc.id)
    await db.delete(doc)


async def _by_path(db: AsyncSession, user_id: str, path: str) -> Document | None:
    return (await db.execute(select(Document).where(Document.user_id == user_id, Document.source_kind == SOURCE_KIND, Document.source_path == path))).scalars().first()


async def index_files(
    *, factory: async_sessionmaker[AsyncSession], store: QdrantStore, embedder, user_id: str,
    policy: ToolPolicy, raw_path: str, settings, remove_missing: bool = False, progress=None, is_cancelled=None,
) -> IndexResult:
    """Indicizza (L0) i file nuovi o cambiati sotto `raw_path`. `progress(done, total, path)` e `is_cancelled()` sono opzionali."""
    pl = await plan(factory, user_id, policy, raw_path, settings)
    result = IndexResult(unchanged=len(pl.unchanged))
    todo = pl.new + pl.changed
    total = len(todo)
    for n, path in enumerate(todo, start=1):
        if is_cancelled and is_cancelled():
            break
        if progress:
            progress(n - 1, total, path)
        try:
            text = await asyncio.to_thread(kg_workspace.read_text, policy, path, settings)
            stat = await asyncio.to_thread(_stat, path) or (0, 0)
            h = text_hash(text)
            async with factory() as db:
                doc = await _by_path(db, user_id, path)
                if doc is not None and doc.status in (DOC_STATUS_INDEXED, DOC_STATUS_STALE) and doc.content_hash == h and doc.embedding_model == settings.EMBEDDING_MODEL:
                    # Solo la data è cambiata, il testo no: nessun lavoro, si aggiorna la firma.
                    doc.file_size, doc.source_mtime_ns, doc.status, doc.status_detail = stat[0], stat[1], DOC_STATUS_INDEXED, None
                    await db.commit()
                    result.unchanged += 1
                    continue
                if doc is None:
                    doc = Document(user_id=user_id, filename=os.path.basename(path), stored_path=path, source_kind=SOURCE_KIND, source_path=path,
                                   mime_type="text/plain", doc_type="altro", status="processing", content_hash=h)
                    db.add(doc)
                    await db.commit()
                doc_id, filename = doc.id, doc.filename
            blocks = text.replace("\r\n", "\n").split("\n\n")
            chunks = chunk_pages(paginate(blocks), size=settings.CHUNK_SIZE_CHARS, overlap=settings.CHUNK_OVERLAP_CHARS)
            if not chunks:
                raise SourceError(422, "testo troppo scarso per essere indicizzato")
            vectors = await embedder.embed_texts([c.text for c in chunks])
            meta = {"user_id": user_id, "filename": filename, "doc_type": "altro", "corso": None, "professore": None, "anno": None, "argomento": None}
            await store.delete_document(doc_id)  # un file modificato sostituisce i suoi pezzi, non li accumula
            await store.upsert_chunks([
                IndexedChunk(doc_id=doc_id, chunk_index=c.index, pagina=c.pagina, text=c.text, dense=v, sparse=sparse.encode_document(c.text), metadata=meta)
                for c, v in zip(chunks, vectors)
            ])
            async with factory() as db:
                doc = await db.get(Document, doc_id)
                doc.file_size, doc.source_mtime_ns, doc.content_hash = stat[0], stat[1], h
                doc.chunk_count, doc.page_count, doc.embedding_model = len(chunks), max((c.pagina for c in chunks), default=1), settings.EMBEDDING_MODEL
                doc.status, doc.status_detail, doc.updated_at = DOC_STATUS_INDEXED, None, _now()
                await db.commit()
            result.indexed += 1
            result.chunks += len(chunks)
        except Exception as exc:  # noqa: BLE001 - un file che fallisce non ferma il lotto
            reason = exc.message if isinstance(exc, SourceError) else f"{type(exc).__name__}: {exc}"
            logger.warning("L0 workspace: %s non indicizzato (%s).", path, reason)
            result.failed.append({"path": path, "reason": reason[:200]})
            async with factory() as db:
                doc = await _by_path(db, user_id, path)
                if doc is not None:
                    if doc.status == "processing":  # mai riuscito: resta visibile come errore
                        doc.status = DOC_STATUS_FAILED
                    doc.status_detail = reason[:1000]
                    await db.commit()
    if remove_missing:
        async with factory() as db:
            rows = {d.source_path: d for d in await docs_of(db, user_id)}
            for path in pl.missing:
                if path in rows:
                    await _drop(store, db, rows[path])
                    result.removed += 1
            await db.commit()
    if progress:
        progress(total, total, "")
    return result


async def refresh_states(db: AsyncSession, docs: list[Document]) -> list[tuple[Document, str]]:
    """Stato di ogni file rispetto al disco; i modificati passano a «stale» anche in tabella (il badge L0 lo mostra ovunque)."""
    out, dirty = [], False
    for d in docs:
        st = file_state(d)
        if st == STALE and d.status == DOC_STATUS_INDEXED:
            d.status, d.status_detail, dirty = DOC_STATUS_STALE, STALE_DETAIL, True
        elif st == FRESH and d.status == DOC_STATUS_STALE and d.status_detail == STALE_DETAIL:
            d.status, d.status_detail, dirty = DOC_STATUS_INDEXED, None, True
        out.append((d, st))
    if dirty:
        await db.commit()
    return out


async def remove(factory: async_sessionmaker[AsyncSession], store: QdrantStore, user_id: str, path: str) -> bool:
    async with factory() as db:
        doc = await _by_path(db, user_id, path)
        if doc is None:
            return False
        await _drop(store, db, doc)
        await db.commit()
    return True


async def search(
    *, factory: async_sessionmaker[AsyncSession], store: QdrantStore, embedder, user_id: str, query: str,
    path_prefix: str | None = None, top_k: int = 8, min_similarity: float = 0.0,
) -> list[dict]:
    """Ricerca ibrida nei file indicizzati (opzionalmente solo sotto `path_prefix`). Ogni risultato dice file, posizione e testo."""
    from app.services.search import hybrid_search

    async with factory() as db:
        docs = [d for d in await docs_of(db, user_id) if d.status in (DOC_STATUS_INDEXED, DOC_STATUS_STALE)]
    if path_prefix:
        docs = [d for d in docs if d.source_path and _under(path_prefix, d.source_path, True)]
    by_doc = {d.id: d.source_path for d in docs}
    hits = await hybrid_search(store=store, embedder=embedder, query=query, user_id=user_id, allowed_doc_ids=list(by_doc),
                               top_k=top_k, min_similarity=min_similarity)
    return [{"path": by_doc.get(h.doc_id, h.filename), "filename": h.filename, "where": f"pezzo {h.chunk_index + 1}", "text": h.text,
             "score": round(float(h.relevance if h.relevance is not None else h.similarity), 3)} for h in hits]
