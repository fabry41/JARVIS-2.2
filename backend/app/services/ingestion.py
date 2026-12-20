"""
Pipeline di ingestione di un documento (PDF, Word, testo, Markdown):

    Analisi → Estrazione → Embedding → Indicizzazione (Qdrant)

`ingest_document` porta SEMPRE il documento a uno stato finale (indexed, ocr_error,
corrupted o failed): ogni errore è catturato, classificato e scritto nel DB, e i chunk
eventualmente già inseriti in Qdrant vengono rimossi. Emette eventi di avanzamento
tramite il callback `emit` (consumati dallo stream SSE dell'endpoint /upload).

Il file originale resta su disco anche in caso di errore: le Fasi 3 (OCR) e 4 (visione)
potranno rielaborarlo. Viene rimosso solo dalla cancellazione esplicita del documento.
"""
from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Callable
from typing import Protocol

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging_config import get_logger
from app.models.database_models import (
    DOC_STATUS_CORRUPTED,
    DOC_STATUS_FAILED,
    DOC_STATUS_INDEXED,
    DOC_STATUS_OCR_ERROR,
    DOC_STATUS_PROCESSING,
    DOC_STATUS_STALE,
    Document,
)
from app.models.schemas import DocumentResponse
from app.services import sparse
from app.services.chunker import Chunk, chunk_pages
from app.services.embedding_cache import get_cached, put_cached, text_key
from app.services.embeddings import EmbeddingError
from app.services.document_parser import extract_document_pages
from app.services.ingest_router import read_document
from app.services.pdf_parser import (
    PdfCorruptedError,
    PdfNoTextError,
)
from app.services.qdrant_store import IndexedChunk, QdrantStore

logger = get_logger("ingestion")

EmitFn = Callable[[dict], None]


class Embedder(Protocol):
    async def embed_texts(
        self, texts: list[str], progress: Callable[[int, int], None] | None = None
    ) -> list[list[float]]: ...


# Fasce di avanzamento (percentuale) per fase.
_PCT_ANALYZING = 5
_PCT_EXTRACTED = 25
_PCT_EMBED_START = 25
_PCT_EMBED_END = 85
_PCT_INDEXING = 90


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def _public_metadata(doc: Document) -> dict:
    """Metadati del documento copiati nel payload di ogni chunk (per filtri e citazioni)."""
    return {
        "user_id": doc.user_id,  # la ricerca filtra sempre per utente
        "filename": doc.filename,
        "doc_type": doc.doc_type,
        "corso": doc.corso,
        "professore": doc.professore,
        "anno": doc.anno,
        "argomento": doc.argomento,
    }


async def _finalize(
    session_factory: async_sessionmaker[AsyncSession],
    doc_id: str,
    *,
    status: str,
    detail: str | None = None,
    page_count: int | None = None,
    chunk_count: int | None = None,
    embedding_model: str | None = None,
) -> dict | None:
    """Scrive lo stato finale e restituisce il documento serializzato (None se cancellato)."""
    async with session_factory() as session:
        doc = await session.get(Document, doc_id)
        if doc is None:  # cancellato mentre era in elaborazione
            return None
        doc.status = status
        doc.status_detail = detail[:1000] if detail else None
        if page_count is not None:
            doc.page_count = page_count
        if chunk_count is not None:
            doc.chunk_count = chunk_count
        if embedding_model is not None:
            doc.embedding_model = embedding_model
        doc.updated_at = _utcnow()
        session.add(doc)
        await session.commit()
        await session.refresh(doc)
        return DocumentResponse.model_validate(doc).model_dump(mode="json")


INTERRUPTED_DETAIL = (
    "Elaborazione interrotta da un riavvio del server. Ricarica il file per riprovare."
)


async def fail_interrupted_documents(
    session_factory: async_sessionmaker[AsyncSession],
) -> int:
    """
    Da chiamare all'avvio: i task di ingestione vivono nel processo e muoiono con esso,
    quindi all'avvio ogni documento ancora in 'processing' è orfano. Li porta a 'failed'
    (così si possono ricaricare invece di restare bloccati dalla deduplica).
    Restituisce il numero di documenti recuperati.
    """
    async with session_factory() as session:
        result = await session.execute(
            update(Document)
            .where(Document.status == DOC_STATUS_PROCESSING)
            .values(
                status=DOC_STATUS_FAILED,
                status_detail=INTERRUPTED_DETAIL,
                updated_at=_utcnow(),
            )
        )
        await session.commit()
        return result.rowcount or 0


STALE_DETAIL = (
    "Indicizzato con un altro modello di embedding: serve la reindicizzazione "
    "(POST /documents/{id}/reindex oppure POST /documents/reindex per tutti)."
)


async def mark_stale_documents(
    session_factory: async_sessionmaker[AsyncSession], current_model: str
) -> int:
    """
    Da chiamare all'avvio: i documenti 'indexed' con un modello diverso da quello attivo (o
    indicizzati prima che il modello fosse registrato) non hanno chunk nella collection del
    modello attuale e non sarebbero trovati dalla ricerca. Li segna 'stale'.
    """
    async with session_factory() as session:
        result = await session.execute(
            update(Document)
            .where(
                Document.status == DOC_STATUS_INDEXED,
                (Document.embedding_model.is_(None)) | (Document.embedding_model != current_model),
            )
            .values(status=DOC_STATUS_STALE, status_detail=STALE_DETAIL, updated_at=_utcnow())
        )
        await session.commit()
        return result.rowcount or 0


async def _best_effort_cleanup(store: QdrantStore, doc_id: str) -> None:
    try:
        await store.delete_document(doc_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Pulizia chunk Qdrant fallita per %s: %s", doc_id, exc)


async def ingest_document(
    *,
    doc_id: str,
    session_factory: async_sessionmaker[AsyncSession],
    store: QdrantStore,
    embedder: Embedder,
    settings: Settings,
    emit: EmitFn,
    vision_scope: str = "auto",
) -> None:
    """
    Esegue l'intera pipeline per `doc_id`. Non solleva mai eccezioni verso il chiamante.

    I documenti caricati con POST /upload/vision (`ingest_mode == "vision"`) passano dal modello di visione;
    `vision_scope` ("auto" = solo pagine povere di testo, "all" = tutte) vale solo per il primo caricamento:
    le reindicizzazioni riusano le trascrizioni già salvate.
    """

    def progress(stage: str, message: str, percent: int) -> None:
        emit(
            {
                "event": "progress",
                "document_id": doc_id,
                "stage": stage,
                "message": message,
                "percent": percent,
            }
        )

    async def fail(status: str, detail: str, **counts: int) -> None:
        logger.warning("Ingestione %s terminata con stato %s: %s", doc_id, status, detail)
        document = await _finalize(
            session_factory, doc_id, status=status, detail=detail, **counts
        )
        emit(
            {
                "event": "error",
                "document_id": doc_id,
                "status": status,
                "message": detail,
                "document": document,
            }
        )

    try:
        async with session_factory() as session:
            doc = await session.get(Document, doc_id)
            if doc is None:
                logger.error("Ingestione richiesta per documento inesistente: %s", doc_id)
                return
            stored_path = doc.stored_path
            vision_mode = doc.ingest_mode == "vision"
            metadata = _public_metadata(doc)

        # 1) Analisi + 2) Estrazione -------------------------------------------------
        progress("analyzing", "Analisi del documento…", _PCT_ANALYZING)
        try:
            parsed = await read_document(
                extract_document_pages, stored_path, doc_id=doc_id, settings=settings, progress=progress,
                vision_mode=vision_mode, vision_scope=vision_scope,
            )
        except PdfNoTextError as exc:
            await fail(DOC_STATUS_OCR_ERROR, str(exc))
            return
        except PdfCorruptedError as exc:
            await fail(DOC_STATUS_CORRUPTED, str(exc))
            return
        except FileNotFoundError:
            await fail(DOC_STATUS_FAILED, "File originale non trovato su disco.")
            return

        chunks: list[Chunk] = chunk_pages(
            parsed.pages,
            size=settings.CHUNK_SIZE_CHARS,
            overlap=settings.CHUNK_OVERLAP_CHARS,
        )
        if not chunks:
            await fail(
                DOC_STATUS_OCR_ERROR,
                "Il testo estratto è troppo scarso per essere indicizzato.",
                page_count=parsed.page_count,
            )
            return
        progress(
            "extracting",
            f"Estrazione completata: {parsed.page_count} pagine, {len(chunks)} porzioni di testo.",
            _PCT_EXTRACTED,
        )

        # 3) Embedding locale (con cache persistente) ----------------------------------
        dim = settings.embedding_dim
        namespace = getattr(embedder, "cache_namespace", settings.EMBEDDING_MODEL)
        keys = [text_key(namespace, dim, c.text) for c in chunks]
        unique_texts: dict[str, str] = {}
        for key, chunk in zip(keys, chunks):
            unique_texts.setdefault(key, chunk.text)  # lo stesso testo si calcola una volta sola
        vectors_by_key = await get_cached(session_factory, list(unique_texts), dim=dim)
        already_cached = len(vectors_by_key)
        todo = [k for k in unique_texts if k not in vectors_by_key]
        total = len(unique_texts)

        def embed_progress(message: str) -> None:
            span = _PCT_EMBED_END - _PCT_EMBED_START
            percent = _PCT_EMBED_START + round(span * len(vectors_by_key) / total)
            progress("embedding", message, percent)

        if already_cached:
            embed_progress(
                f"Ripresa: {already_cached} embedding già calcolati in precedenza, "
                f"ne mancano {len(todo)}."
            )

        saved_hint = (
            " Gli embedding già calcolati restano salvati: ricarica lo stesso file "
            "e riprenderà da dove si è fermato."
        )
        batch_size = max(1, settings.EMBEDDING_BATCH_SIZE)
        for position in range(0, len(todo), batch_size):
            batch_keys = todo[position : position + batch_size]
            try:
                vectors = await embedder.embed_texts([unique_texts[k] for k in batch_keys])
            except EmbeddingError as exc:
                await fail(
                    DOC_STATUS_FAILED,
                    f"Embedding non riuscito: {exc}" + (saved_hint if vectors_by_key else ""),
                    page_count=parsed.page_count,
                )
                return
            done = dict(zip(batch_keys, vectors, strict=True))
            await put_cached(session_factory, done, model=namespace, dim=dim)
            vectors_by_key.update(done)
            embed_progress(f"Calcolo embedding… {len(vectors_by_key)}/{total}")

        dense_vectors = [vectors_by_key[k] for k in keys]

        # 4) Indicizzazione ----------------------------------------------------------
        progress("indexing", "Salvataggio su Qdrant…", _PCT_INDEXING)
        indexed = [
            IndexedChunk(
                doc_id=doc_id,
                chunk_index=c.index,
                pagina=c.pagina,
                text=c.text,
                dense=vector,
                sparse=sparse.encode_document(c.text),
                metadata=metadata,
            )
            for c, vector in zip(chunks, dense_vectors, strict=True)
        ]
        try:
            await store.delete_document(doc_id)  # idempotenza in caso di re-indicizzazione
            await store.upsert_chunks(indexed)
        except Exception as exc:  # noqa: BLE001
            await _best_effort_cleanup(store, doc_id)
            await fail(
                DOC_STATUS_FAILED,
                f"Salvataggio su Qdrant non riuscito: {type(exc).__name__}: {exc}",
                page_count=parsed.page_count,
            )
            return

        detail_parts: list[str] = []
        if parsed.failed_pages:
            detail_parts.append(f"{parsed.failed_pages} pagine non sono state lette e sono state saltate.")
        detail_parts.extend(parsed.notes)
        detail = " ".join(detail_parts) or None
        document = await _finalize(
            session_factory,
            doc_id,
            status=DOC_STATUS_INDEXED,
            detail=detail,
            page_count=parsed.page_count,
            chunk_count=len(chunks),
            embedding_model=settings.EMBEDDING_MODEL,
        )
        if document is None:  # cancellato durante l'elaborazione: niente chunk orfani
            await _best_effort_cleanup(store, doc_id)
            return
        emit({"event": "done", "document_id": doc_id, "document": document})

    except asyncio.CancelledError:
        await _best_effort_cleanup(store, doc_id)
        await _finalize(
            session_factory, doc_id, status=DOC_STATUS_FAILED, detail="Elaborazione interrotta."
        )
        raise
    except Exception as exc:  # noqa: BLE001 — l'ultima rete di sicurezza: mai lasciare "processing"
        logger.exception("Errore inatteso nell'ingestione di %s", doc_id)
        await _best_effort_cleanup(store, doc_id)
        await fail(DOC_STATUS_FAILED, f"Errore interno durante l'elaborazione: {type(exc).__name__}.")
