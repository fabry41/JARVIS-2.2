"""
POST /search — ricerca ibrida (densa + BM25) sui documenti indicizzati dell'utente.

Non calcola nulla se l'utente non ha documenti indicizzati (nessun embedding sprecato).
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.documents import _get_user
from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.database import get_session
from app.models.database_models import DOC_STATUS_INDEXED, Document
from app.models.schemas import SearchRequest, SearchResponse, SearchResult
from app.services.embeddings import EmbeddingError, LocalEmbedder, get_embedder
from app.services.qdrant_store import QdrantStore, get_qdrant_store
from app.services.search import SearchFilters, hybrid_search

logger = get_logger("search")

router = APIRouter(tags=["search"])


@router.post("/search", response_model=SearchResponse)
async def search_documents(
    request: SearchRequest,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store),
    embedder: LocalEmbedder = Depends(get_embedder),
) -> SearchResponse:
    started = time.perf_counter()
    settings = get_settings()
    user = await _get_user(db, username)

    # Solo documenti dell'utente e già indicizzati (un documento in rielaborazione ha chunk parziali).
    stmt = select(Document.id).where(Document.user_id == user.id, Document.status == DOC_STATUS_INDEXED)
    requested = request.filters.doc_ids if request.filters and request.filters.doc_ids else None
    if requested:
        stmt = stmt.where(Document.id.in_(requested))  # scelti a mano: anche i file del workspace
    else:
        stmt = stmt.where(Document.source_kind.is_(None))
    allowed = list((await db.execute(stmt)).scalars().all())

    filters = SearchFilters(**request.filters.model_dump()) if request.filters else SearchFilters()
    min_similarity = (
        request.min_similarity if request.min_similarity is not None else settings.SEARCH_MIN_SIMILARITY
    )
    try:
        hits = await hybrid_search(
            store=store,
            embedder=embedder,
            query=request.query,
            user_id=user.id,
            allowed_doc_ids=allowed,
            filters=filters,
            top_k=request.top_k,
            candidates=request.candidates,
            min_similarity=min_similarity,
        )
    except EmbeddingError as exc:
        logger.error("Ricerca fallita: modello di embedding non disponibile: %s", exc)
        raise HTTPException(status_code=503, detail=f"Modello di embedding non disponibile: {exc}") from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — Qdrant spento o irraggiungibile
        logger.error("Ricerca fallita: %s: %s", type(exc).__name__, exc)
        raise HTTPException(
            status_code=503, detail="Qdrant non raggiungibile: riprova tra qualche istante."
        ) from exc

    results = [
        SearchResult(
            doc_id=h.doc_id,
            filename=h.filename,
            pagina=h.pagina,
            chunk_index=h.chunk_index,
            text=h.text,
            similarity=round(h.similarity, 6),
            score=round(h.score, 6),
            sources=h.sources,
            corso=h.corso,
            professore=h.professore,
            anno=h.anno,
            argomento=h.argomento,
            doc_type=h.doc_type,
        )
        for h in hits
    ]
    return SearchResponse(
        query=request.query,
        results=results,
        total=len(results),
        took_ms=round((time.perf_counter() - started) * 1000),
        embedding_model=settings.EMBEDDING_MODEL,
        min_similarity=min_similarity,
    )
