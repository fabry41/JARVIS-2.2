"""
Endpoint documentali di JARVIS 2.2 (Fase 2):

    POST   /upload              carica un file (PDF, .docx, .txt, .md, immagini) e ne segue l'ingestione via SSE
    POST   /upload/vision       come /upload ma legge immagini e PDF-scansione con il modello di visione (cloud, con consenso)
    GET    /documents           lista (con ricerca e filtri)
    GET    /documents/{id}      dettaglio
    DELETE /documents/{id}      elimina file, chunk Qdrant e riga DB

La Mappa (analisi) di un documento si genera, si legge e si elimina dai livelli: vedi `api/layers.py`
(`/documents/{id}/enrich`, `/documents/{id}/layers/L1`).

L'ingestione gira in un task indipendente dalla richiesta: se il client chiude lo stream
a metà, il documento arriva comunque a uno stato finale (mai bloccato su "processing").
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import os
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.database import async_session_factory, get_session
from app.models.database_models import (
    DOC_STATUS_INDEXED,
    DOC_STATUS_PROCESSING,
    DOC_STATUS_STALE,
    DOC_STATUSES,
    DOC_TYPES,
    Document,
    User,
)
from app.models.schemas import DocumentResponse
from app.services import kg_indexer, layers, ocr, vision
from app.services.document_parser import IMAGE_EXTENSIONS, MIME_BY_EXTENSION, SUPPORTED_EXTENSIONS, extension_of
from app.services.embeddings import LocalEmbedder, get_embedder
from app.services.ingest_router import VISION_SCOPES
from app.services.ingestion import ingest_document
from app.services.qdrant_store import QdrantStore, get_qdrant_store

logger = get_logger("documents")

router = APIRouter(tags=["documents"])

_READ_CHUNK_BYTES = 1024 * 1024
_PDF_MAGIC = b"%PDF-"
_ZIP_MAGIC = b"PK\x03\x04"                       # .docx
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # .docx protetto da password: l'ingestione lo segnala con il suo errore
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
UNSUPPORTED_FORMAT = "Formati supportati: PDF, Word (.docx), testo (.txt), Markdown (.md) e immagini (.png, .jpg, .webp)."


def _content_matches(ext: str, head: bytes) -> str | None:
    """None se l'inizio del file è coerente con l'estensione, altrimenti il messaggio d'errore (415)."""
    if ext == ".pdf":
        return None if _PDF_MAGIC in head[:1024] else "Il file non è un PDF valido."
    if ext == ".docx":
        return None if head.startswith((_ZIP_MAGIC, _OLE_MAGIC)) else "Il file non è un documento Word (.docx) valido."
    if ext == ".png":
        return None if head.startswith(_PNG_MAGIC) else "Il file non è un'immagine PNG valida."
    if ext in (".jpg", ".jpeg"):
        return None if head.startswith(_JPEG_MAGIC) else "Il file non è un'immagine JPEG valida."
    if ext == ".webp":
        return None if head[:4] == b"RIFF" and head[8:12] == b"WEBP" else "Il file non è un'immagine WebP valida."
    return "Il file non è un file di testo." if b"\x00" in head[:8192] else None
_MAX_FILENAME_LEN = 255

# Riferimenti forti ai task di ingestione: senza, l'event loop potrebbe garbage-collectarli.
_background_tasks: set[asyncio.Task] = set()


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Factory di sessioni per i task in background (sostituibile nei test)."""
    return async_session_factory


async def _get_user(db: AsyncSession, username: str) -> User:
    user = (await db.execute(select(User).where(User.username == username))).scalars().first()
    if user is None:
        raise HTTPException(status_code=401, detail="Utente non trovato.")
    return user


async def _get_owned_document(db: AsyncSession, user: User, doc_id: str) -> Document:
    doc = await db.get(Document, doc_id)
    if doc is None or doc.user_id != user.id:
        raise HTTPException(status_code=404, detail="Documento non trovato.")
    return doc


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _clean_optional(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


def _safe_filename(name: str | None) -> str:
    """Solo il nome del file (niente percorsi), lunghezza limitata."""
    base = os.path.basename((name or "").replace("\\", "/")).strip()
    return (base or "documento.pdf")[:_MAX_FILENAME_LEN]


def _remove_file(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("Impossibile rimuovere il file %s: %s", path, exc)


async def _save_upload(file: UploadFile, dest: str, max_bytes: int, ext: str = ".pdf") -> tuple[str, int]:
    """
    Salva l'upload su disco a blocchi calcolando SHA-256 e dimensione.
    Solleva 415 se il contenuto non corrisponde all'estensione e 413 se supera il limite (rimuovendo il file parziale).
    """
    sha = hashlib.sha256()
    size = 0
    first = True
    try:
        with open(dest, "wb") as out:
            while chunk := await file.read(_READ_CHUNK_BYTES):
                if first:
                    first = False
                    problem = _content_matches(ext, chunk)
                    if problem:
                        raise HTTPException(status_code=415, detail=problem)
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File troppo grande: il limite è {max_bytes // (1024 * 1024)} MB.",
                    )
                sha.update(chunk)
                await asyncio.to_thread(out.write, chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="Il file è vuoto.")
    except BaseException:
        _remove_file(dest)
        raise
    return sha.hexdigest(), size


async def _purge(doc: Document, db: AsyncSession, store: QdrantStore, *, strict: bool) -> None:
    """Rimuove chunk Qdrant, file e riga DB. Con strict=True un errore Qdrant interrompe tutto."""
    try:
        await store.delete_document(doc.id)
    except Exception as exc:  # noqa: BLE001
        if strict:
            logger.error("Cancellazione chunk Qdrant fallita per %s: %s", doc.id, exc)
            raise HTTPException(
                status_code=503,
                detail="Qdrant non raggiungibile: il documento non è stato eliminato. Riprova.",
            ) from exc
        logger.warning("Pulizia chunk Qdrant non riuscita per %s: %s", doc.id, exc)
    await kg_indexer.forget_document(doc.id, get_settings())  # Fase 7: toglie il documento dal grafo (mai solleva)
    if doc.source_kind is None:  # un file del workspace è dell'utente, non nostro: non si tocca mai
        _remove_file(doc.stored_path)
    ocr.remove_pages(get_settings().UPLOAD_DIR, doc.id)
    vision.remove_cache(get_settings().UPLOAD_DIR, doc.id)
    await layers.forget(db, doc.id)                      # riepilogo dei livelli (mai solleva)
    await db.delete(doc)
    await db.commit()


async def _create_document_from_upload(
    *,
    file: UploadFile,
    doc_type: str,
    corso: str | None,
    professore: str | None,
    anno: str | None,
    argomento: str | None,
    username: str,
    db: AsyncSession,
    store: QdrantStore,
    settings,
    ingest_mode: str = "standard",
    allowed_extensions: tuple[str, ...] = SUPPORTED_EXTENSIONS,
    unsupported_message: str = UNSUPPORTED_FORMAT,
) -> Document:
    """Valida e salva l'upload, scarta i duplicati e crea la riga DB in stato 'processing'."""
    user = await _get_user(db, username)

    doc_type = doc_type.strip().lower()
    if doc_type not in DOC_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"Tipo documento non valido. Valori ammessi: {', '.join(DOC_TYPES)}.",
        )

    filename = _safe_filename(file.filename)
    ext = extension_of(filename)
    if ext not in allowed_extensions:
        raise HTTPException(status_code=415, detail=unsupported_message)

    doc = Document(
        user_id=user.id,
        filename=filename,
        mime_type=MIME_BY_EXTENSION[ext],
        stored_path="",
        content_hash="",
        doc_type=doc_type,
        corso=_clean_optional(corso),
        professore=_clean_optional(professore),
        anno=_clean_optional(anno),
        argomento=_clean_optional(argomento),
        ingest_mode=ingest_mode,
    )
    os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
    stored_path = os.path.join(settings.UPLOAD_DIR, f"{doc.id}{ext}")
    content_hash, size = await _save_upload(file, stored_path, settings.MAX_UPLOAD_MB * 1024 * 1024, ext)

    # Deduplicazione per contenuto: un documento identico già presente (o in corso) si rifiuta;
    # un tentativo precedente fallito viene sostituito dal nuovo.
    existing = (
        (
            await db.execute(
                select(Document).where(
                    Document.user_id == user.id, Document.content_hash == content_hash, Document.source_kind.is_(None)
                )
            )
        )
        .scalars()
        .all()
    )
    for old in existing:
        if old.status in (DOC_STATUS_INDEXED, DOC_STATUS_PROCESSING):
            _remove_file(stored_path)
            state = (
                "è ancora in elaborazione"
                if old.status == DOC_STATUS_PROCESSING
                else "è già stato caricato"
            )
            hint = (
                " Per rileggerlo con la visione eliminalo e ricaricalo."
                if ingest_mode == "vision" and old.ingest_mode != "vision" and old.status == DOC_STATUS_INDEXED
                else ""
            )
            raise HTTPException(
                status_code=409,
                detail=f"'{old.filename}' {state} (documento {old.id}).{hint}",
            )
    for old in existing:
        await _purge(old, db, store, strict=False)

    # Stesso nome ma contenuto diverso: si numera («nome (1).pdf») per poterli distinguere nell'elenco.
    doc.filename = await _unique_filename(db, user.id, filename)
    doc.stored_path = stored_path
    doc.content_hash = content_hash
    doc.file_size = size
    db.add(doc)
    await db.commit()
    await db.refresh(doc)
    return doc


def _numbered(filename: str, n: int) -> str:
    stem, dot, ext = filename.rpartition(".")
    if not dot or not stem:
        suffix = f" ({n})"
        return (filename[: 255 - len(suffix)]) + suffix
    suffix = f" ({n})"
    return stem[: 255 - len(ext) - 1 - len(suffix)] + suffix + "." + ext


async def _unique_filename(db: AsyncSession, user_id: str, filename: str) -> str:
    """`filename` se libero tra i documenti dell'utente, altrimenti `nome (1).ext`, `nome (2).ext`…"""
    taken = set(
        (await db.execute(select(Document.filename).where(Document.user_id == user_id, Document.source_kind.is_(None)))).scalars().all()
    )
    if filename not in taken:
        return filename
    n = 1
    while _numbered(filename, n) in taken:
        n += 1
    return _numbered(filename, n)


@router.post("/upload")
async def upload_document(
    file: UploadFile = File(...),
    doc_type: str = Form("altro"),
    corso: str | None = Form(None, max_length=255),
    professore: str | None = Form(None, max_length=255),
    anno: str | None = Form(None, max_length=32),
    argomento: str | None = Form(None, max_length=255),
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store),
    embedder: LocalEmbedder = Depends(get_embedder),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> StreamingResponse:
    settings = get_settings()
    doc = await _create_document_from_upload(
        file=file, doc_type=doc_type, corso=corso, professore=professore, anno=anno, argomento=argomento,
        username=username, db=db, store=store, settings=settings,
    )
    return _stream_ingestion(
        doc,
        first_event_type="document_created",
        store=store,
        embedder=embedder,
        session_factory=session_factory,
        settings=settings,
    )


VISION_UNSUPPORTED_FORMAT = "La lettura con visione accetta immagini (.png, .jpg, .webp) e PDF."


@router.post("/upload/vision")
async def upload_document_vision(
    file: UploadFile = File(...),
    consent: bool = Form(False),
    scope: str = Form("auto"),
    doc_type: str = Form("appunti"),
    corso: str | None = Form(None, max_length=255),
    professore: str | None = Form(None, max_length=255),
    anno: str | None = Form(None, max_length=32),
    argomento: str | None = Form(None, max_length=255),
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store),
    embedder: LocalEmbedder = Depends(get_embedder),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> StreamingResponse:
    """
    Come /upload, ma le pagine-immagine (manoscritti, formule, lavagne, scansioni pessime) vengono trascritte dal
    modello di visione di OmniRoute (Markdown + LaTeX) invece che dall'OCR locale. Le immagini delle pagine
    lasciano il computer: serve `consent=true`. `scope`: "auto" invia solo le pagine povere di testo, "all" tutte
    (fino a VISION_MAX_PAGES). Stessi eventi SSE di /upload, con la fase aggiuntiva "vision".
    """
    settings = get_settings()
    if not consent:
        raise HTTPException(
            status_code=400,
            detail="Serve il consenso esplicito: le pagine vengono inviate al modello di visione nel cloud (consent=true).",
        )
    if scope not in VISION_SCOPES:
        raise HTTPException(status_code=422, detail=f"scope non valido. Valori ammessi: {', '.join(VISION_SCOPES)}.")
    if not settings.VISION_ENABLED:
        raise HTTPException(status_code=503, detail="La visione cloud è disattivata (VISION_ENABLED=false nel .env).")
    doc = await _create_document_from_upload(
        file=file, doc_type=doc_type, corso=corso, professore=professore, anno=anno, argomento=argomento,
        username=username, db=db, store=store, settings=settings,
        ingest_mode="vision",
        allowed_extensions=(".pdf",) + IMAGE_EXTENSIONS,
        unsupported_message=VISION_UNSUPPORTED_FORMAT,
    )
    return _stream_ingestion(
        doc,
        first_event_type="document_created",
        store=store,
        embedder=embedder,
        session_factory=session_factory,
        settings=settings,
        vision_scope=scope,
    )


def _spawn(coro) -> asyncio.Task:
    """Avvia un task tenendone un riferimento forte (altrimenti il loop potrebbe raccoglierlo)."""
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


async def _fire_document_uploaded(session_factory: async_sessionmaker[AsyncSession], doc_id: str) -> None:
    """Automazioni «quando carico un documento» (Blocco 12.2): solo per i caricamenti nuovi andati a buon fine. Fail-open."""
    try:
        from app.api.automations import get_service
        from app.models.database_models import DOC_STATUS_INDEXED, User
        from app.services.automations import EVENT_DOCUMENT

        async with session_factory() as s:
            d = await s.get(Document, doc_id)
            if d is None or d.status != DOC_STATUS_INDEXED:
                return
            user = await s.get(User, d.user_id)
            username, filename = (user.username if user else None), d.filename
        if username:
            await get_service().fire_event(username, EVENT_DOCUMENT, document=filename)
    except Exception as exc:  # noqa: BLE001 — il caricamento è già riuscito: un'automazione non deve disturbarlo
        logger.warning("Automazioni a evento non avviate: %s", exc)


def _stream_ingestion(
    doc: Document,
    *,
    first_event_type: str,
    store: QdrantStore,
    embedder: LocalEmbedder,
    session_factory: async_sessionmaker[AsyncSession],
    settings,
    vision_scope: str = "auto",
) -> StreamingResponse:
    """
    Avvia l'ingestione di `doc` in un task indipendente dalla richiesta e ne restituisce
    l'avanzamento come stream SSE. Se il client chiude lo stream, l'ingestione prosegue.
    """
    queue: asyncio.Queue[dict | None] = asyncio.Queue()

    async def run() -> None:
        try:
            await ingest_document(
                doc_id=doc.id,
                session_factory=session_factory,
                store=store,
                embedder=embedder,
                settings=settings,
                emit=queue.put_nowait,
                vision_scope=vision_scope,
            )
            if first_event_type == "document_created":
                await _fire_document_uploaded(session_factory, doc.id)
        finally:
            queue.put_nowait(None)  # sentinella: chiude lo stream

    _spawn(run())

    first_event = {
        "event": first_event_type,
        "document": DocumentResponse.model_validate(doc).model_dump(mode="json"),
    }

    async def stream() -> AsyncIterator[str]:
        yield _sse(first_event)
        while (event := await queue.get()) is not None:
            yield _sse(event)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/documents", response_model=list[DocumentResponse])
async def list_documents(
    q: str | None = Query(None, max_length=100, description="Cerca in nome, corso, professore, argomento"),
    doc_status: str | None = Query(None, alias="status"),
    doc_type: str | None = Query(None),
    source: str | None = Query(None, pattern="^workspace$", description="«workspace»: i file del workspace dello Studio, al posto dei documenti caricati"),
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
) -> list[Document]:
    user = await _get_user(db, username)
    if doc_status is not None and doc_status not in DOC_STATUSES:
        raise HTTPException(status_code=422, detail=f"Stato non valido. Ammessi: {', '.join(DOC_STATUSES)}.")
    if doc_type is not None and doc_type not in DOC_TYPES:
        raise HTTPException(status_code=422, detail=f"Tipo non valido. Ammessi: {', '.join(DOC_TYPES)}.")

    # I file del workspace (Studio) non sono «documenti caricati»: qui non compaiono.
    stmt = select(Document).where(Document.user_id == user.id, Document.source_kind == "workspace" if source else Document.source_kind.is_(None))
    if doc_status:
        stmt = stmt.where(Document.status == doc_status)
    if doc_type:
        stmt = stmt.where(Document.doc_type == doc_type)
    if q and q.strip():
        escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{escaped}%"
        stmt = stmt.where(
            or_(
                Document.filename.ilike(like, escape="\\"),
                Document.corso.ilike(like, escape="\\"),
                Document.professore.ilike(like, escape="\\"),
                Document.argomento.ilike(like, escape="\\"),
            )
        )
    stmt = stmt.order_by(Document.created_at.desc())
    return list((await db.execute(stmt)).scalars().all())


@router.get("/documents/{doc_id}", response_model=DocumentResponse)
async def get_document(
    doc_id: str,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
) -> Document:
    user = await _get_user(db, username)
    return await _get_owned_document(db, user, doc_id)


@router.get("/documents/{doc_id}/pages/{page_number}")
async def get_page_image(
    doc_id: str,
    page_number: int = PathParam(..., ge=1),
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
) -> FileResponse:
    """Immagine (PNG) di una pagina del documento, salvata durante l'ingestione."""
    user = await _get_user(db, username)
    doc = await _get_owned_document(db, user, doc_id)
    path = ocr.page_image_path(get_settings().UPLOAD_DIR, doc.id, page_number)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Immagine della pagina non disponibile.")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.delete("/documents/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    doc_id: str,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store),
) -> Response:
    user = await _get_user(db, username)
    doc = await _get_owned_document(db, user, doc_id)
    await _purge(doc, db, store, strict=True)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _mark_processing(db: AsyncSession, doc: Document) -> None:
    doc.status = DOC_STATUS_PROCESSING
    doc.status_detail = None
    doc.updated_at = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    db.add(doc)
    await db.commit()
    await db.refresh(doc)


@router.post("/documents/reindex", status_code=status.HTTP_202_ACCEPTED)
async def reindex_stale_documents(
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store),
    embedder: LocalEmbedder = Depends(get_embedder),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> dict:
    """
    Reindicizza in background, uno alla volta, tutti i documenti 'stale' (indicizzati con un
    altro modello di embedding). L'avanzamento si segue con GET /documents (status).
    """
    settings = get_settings()
    user = await _get_user(db, username)
    stale = (
        (
            await db.execute(
                select(Document)
                .where(Document.user_id == user.id, Document.status == DOC_STATUS_STALE, Document.source_kind.is_(None))
                .order_by(Document.created_at)
            )
        )
        .scalars()
        .all()
    )
    ids = [d.id for d in stale]
    for doc in stale:
        await _mark_processing(db, doc)

    async def run_all() -> None:
        for doc_id in ids:  # sequenziale: la CPU è una sola
            await ingest_document(
                doc_id=doc_id,
                session_factory=session_factory,
                store=store,
                embedder=embedder,
                settings=settings,
                emit=lambda event: None,
            )

    if ids:
        _spawn(run_all())
    return {"queued": len(ids), "document_ids": ids}


@router.post("/documents/{doc_id}/reindex")
async def reindex_document(
    doc_id: str,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store),
    embedder: LocalEmbedder = Depends(get_embedder),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> StreamingResponse:
    """Rielabora un documento dal PDF originale (stessi eventi SSE dell'upload)."""
    user = await _get_user(db, username)
    doc = await _get_owned_document(db, user, doc_id)
    if doc.source_kind is not None:
        raise HTTPException(status_code=409, detail="I file del workspace si aggiornano dallo Studio (Base L0 → Aggiorna).")
    if doc.status == DOC_STATUS_PROCESSING:
        raise HTTPException(status_code=409, detail=f"'{doc.filename}' è già in elaborazione.")
    await _mark_processing(db, doc)
    return _stream_ingestion(
        doc,
        first_event_type="reindex_started",
        store=store,
        embedder=embedder,
        session_factory=session_factory,
        settings=get_settings(),
    )
