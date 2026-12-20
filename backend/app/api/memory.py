"""
API della memoria operativa di JARVIS (Fase 6).

GET    /memory                  — voci dell'utente (filtri: category, status, q) + conteggi per scheda
POST   /memory                  — aggiunge una voce manuale (subito attiva). Doppioni → 409 `duplicate`; contraddizioni
                                  («uso X» / «non uso X») → 409 `conflict` + `conflicts_with`, salvo `on_conflict`
                                  = `replace` | `keep_both`; affina una voce generica → 200 `updated`
PUT    /memory/{id}             — modifica testo, categoria e/o argomento (stessa gestione di `on_conflict`)
DELETE /memory/{id}             — elimina definitivamente la voce
POST   /memory/{id}/approve     — approva una proposta in attesa (diventa attiva)
POST   /memory/{id}/reject      — ignora una proposta in attesa (non verrà riproposta)
GET    /memory/events           — registro delle modifiche (più recenti per prime)
GET    /memory/context          — anteprima del blocco di memoria che il modello riceve (solo voci attive, con tetto)
POST   /memory/reflect          — fa riflettere subito il Reflection Worker su una chat: crea proposte `pending`

Tutti gli endpoint richiedono autenticazione JWT Bearer. La memoria è per utente: le voci degli altri
utenti non esistono (404).
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response as FastAPIResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.api.documents import get_session_factory
from app.database import get_session
from app.memory_db import get_memory_session, get_memory_session_factory
from app.models.database_models import ChatSession, User
from app.models.memory_schemas import (
    Category,
    MemoryCategoryCounts,
    MemoryContextResponse,
    MemoryCreate,
    MemoryCreateResponse,
    MemoryEventResponse,
    MemoryItemResponse,
    MemoryListResponse,
    MemoryUpdate,
    ReflectRequest,
    ReflectResponse,
    Status,
)
from app.services import memory_context, memory_store, reflection
from app.services.memory_store import MemoryStoreError

router = APIRouter(prefix="/memory", tags=["Memoria"])
logger = get_logger("memory_api")

_HTTP_STATUS = {
    "not_found": status.HTTP_404_NOT_FOUND,
    "duplicate": status.HTTP_409_CONFLICT,
    "conflict": status.HTTP_409_CONFLICT,
    "not_pending": status.HTTP_409_CONFLICT,
    "not_editable": status.HTTP_409_CONFLICT,
    "limit_reached": status.HTTP_409_CONFLICT,
    "invalid": status.HTTP_422_UNPROCESSABLE_ENTITY,
    "secret": status.HTTP_422_UNPROCESSABLE_ENTITY,
}


def _error_response(exc: MemoryStoreError) -> JSONResponse:
    """Errore nel formato normalizzato di JARVIS (`error`, `status_code`, `message`) più `code` stabile; per `conflict`
    anche `conflicts_with` (la voce esistente), così il client può chiedere all'utente cosa fare."""
    http_status = _HTTP_STATUS.get(exc.code, status.HTTP_400_BAD_REQUEST)
    content: dict = {"error": True, "status_code": http_status, "message": exc.message, "code": exc.code}
    if exc.item is not None:
        content["conflicts_with"] = jsonable_encoder(MemoryItemResponse.model_validate(exc.item))
    logger.warning("Memoria: richiesta rifiutata (%s): %s", exc.code, exc.message)
    return JSONResponse(status_code=http_status, content=content)


async def _responses(db: AsyncSession, owner: str, items) -> list[MemoryItemResponse]:
    """Risposte per le voci; per le proposte sostitutive aggiunge il testo della voce che sostituirebbero."""
    items = list(items)
    targets = await memory_store.supersede_targets(db, owner, items)
    out = []
    for item in items:
        response = MemoryItemResponse.model_validate(item)
        if item.supersedes_id:
            response.supersedes_content = targets.get(item.supersedes_id)
        out.append(response)
    return out


@router.get("", response_model=MemoryListResponse, summary="Voci di memoria dell'utente")
async def list_memory(
    category: Category | None = Query(default=None),
    status_filter: Status | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None, max_length=200, description="Cerca nel testo e nell'argomento"),
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_memory_session),
) -> MemoryListResponse:
    settings = get_settings()
    items = await memory_store.list_items(db, username, category=category, status=status_filter, query=q)
    counts = await memory_store.counts(db, username)
    return MemoryListResponse(
        items=await _responses(db, username, items),
        counts={c: MemoryCategoryCounts(**v) for c, v in counts.items()},
        pending_total=sum(v["pending"] for v in counts.values()),
        max_items=settings.USER_MEMORY_MAX_ITEMS,
        max_item_chars=settings.USER_MEMORY_MAX_ITEM_CHARS,
    )


@router.get("/context", response_model=MemoryContextResponse, summary="Anteprima della memoria inviata al modello")
async def memory_context_preview(
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_memory_session),
) -> MemoryContextResponse:
    settings = get_settings()
    block = await memory_context.build_block(db, username, settings)
    return MemoryContextResponse(
        enabled=settings.USER_MEMORY_INJECT, shown=block.shown, omitted=block.omitted, chars=block.chars,
        max_chars=settings.USER_MEMORY_PROMPT_MAX_CHARS, text=block.text,
    )


@router.get("/events", response_model=list[MemoryEventResponse], summary="Registro delle modifiche alla memoria")
async def list_memory_events(
    limit: int = Query(default=memory_store.DEFAULT_EVENTS_LIMIT, ge=1, le=memory_store.MAX_EVENTS_LIMIT),
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_memory_session),
) -> list[MemoryEventResponse]:
    events = await memory_store.list_events(db, username, limit)
    return [MemoryEventResponse.model_validate(e, from_attributes=True) for e in events]


@router.post(
    "", response_model=MemoryCreateResponse, status_code=status.HTTP_201_CREATED,
    summary="Aggiunge una voce di memoria manuale (subito attiva); 200 se affina una voce generica già presente",
)
async def create_memory(
    body: MemoryCreate,
    response: Response,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_memory_session),
) -> MemoryCreateResponse | JSONResponse:
    settings = get_settings()
    try:
        result = await memory_store.create_manual(
            db, username, category=body.category, content=body.content, topic=body.topic,
            max_items=settings.USER_MEMORY_MAX_ITEMS, max_chars=settings.USER_MEMORY_MAX_ITEM_CHARS,
            on_conflict=body.on_conflict,
        )
    except MemoryStoreError as exc:
        return _error_response(exc)
    item = result.item
    if result.outcome == "updated":
        response.status_code = status.HTTP_200_OK
    logger.info("Memoria: voce manuale '%s' (%s): %s.", item.id, item.category, result.outcome)
    return MemoryCreateResponse(**MemoryItemResponse.model_validate(item).model_dump(), outcome=result.outcome)


@router.post("/reflect", response_model=ReflectResponse, summary="Fa riflettere subito il Reflection Worker su una chat")
async def reflect_now(
    body: ReflectRequest,
    username: str = Depends(require_auth),
    main_db: AsyncSession = Depends(get_session),
    db: AsyncSession = Depends(get_memory_session),
    session_factory=Depends(get_session_factory),
    memory_factory=Depends(get_memory_session_factory),
) -> ReflectResponse:
    """
    Analizza i messaggi non ancora analizzati della chat (anche uno solo, anche con REFLECTION_ENABLED spento) e crea
    proposte in attesa: nulla entra nel contesto del modello finché non le approvi. `status` dice com'è andata
    (`done`, `not_enough_messages` se non ci sono messaggi nuovi, `busy`, `failed`, `rejected`).
    """
    user = (await main_db.execute(select(User).where(User.username == username))).scalars().first()
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Utente non trovato.")
    chat = await main_db.get(ChatSession, body.chat_id)
    if chat is None or chat.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Sessione chat '{body.chat_id}' non trovata.")
    result = await reflection.run_reflection(
        chat.id, settings=get_settings(), session_factory=session_factory, memory_factory=memory_factory, force=True,
    )
    return ReflectResponse(
        status=result.status, detail=result.detail, proposed=result.proposed, skipped=result.skipped,
        items=await _responses(db, username, result.items),
    )


@router.put("/{item_id}", response_model=MemoryItemResponse, summary="Modifica una voce di memoria")
async def update_memory(
    item_id: str,
    body: MemoryUpdate,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_memory_session),
) -> MemoryItemResponse | JSONResponse:
    changes = body.changes()
    if not changes:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Nessun campo da modificare.")
    try:
        item = await memory_store.update_item(
            db, username, item_id, changes, max_chars=get_settings().USER_MEMORY_MAX_ITEM_CHARS,
            on_conflict=body.on_conflict,
        )
    except MemoryStoreError as exc:
        return _error_response(exc)
    return (await _responses(db, username, [item]))[0]


@router.post("/{item_id}/approve", response_model=MemoryItemResponse, summary="Approva una proposta in attesa")
async def approve_memory(
    item_id: str,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_memory_session),
) -> MemoryItemResponse | JSONResponse:
    try:
        item = await memory_store.approve(db, username, item_id)
    except MemoryStoreError as exc:
        return _error_response(exc)
    logger.info("Memoria: proposta '%s' approvata.", item_id)
    return (await _responses(db, username, [item]))[0]


@router.post("/{item_id}/reject", response_model=MemoryItemResponse, summary="Ignora una proposta in attesa")
async def reject_memory(
    item_id: str,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_memory_session),
) -> MemoryItemResponse | JSONResponse:
    try:
        item = await memory_store.reject(db, username, item_id)
    except MemoryStoreError as exc:
        return _error_response(exc)
    logger.info("Memoria: proposta '%s' ignorata.", item_id)
    return (await _responses(db, username, [item]))[0]


@router.delete(
    "/{item_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=FastAPIResponse,
    summary="Elimina definitivamente una voce di memoria",
)
async def delete_memory(
    item_id: str,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_memory_session),
) -> FastAPIResponse:
    try:
        await memory_store.delete_item(db, username, item_id)
    except MemoryStoreError as exc:
        return _error_response(exc)
    logger.info("Memoria: voce '%s' eliminata.", item_id)
    return FastAPIResponse(status_code=status.HTTP_204_NO_CONTENT)
