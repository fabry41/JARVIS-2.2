"""
Endpoint CRUD per le sessioni di chat di JARVIS 2.2.

GET    /chats              — lista sessioni (pinnate prima, poi per data)
GET    /chats/search?q=    — cerca nei titoli e nei messaggi (senza maiuscole/accenti)
GET    /chats/{chat_id}    — dettaglio sessione con messaggi
PUT    /chats/{chat_id}    — rinomina titolo e/o pin/unpin
DELETE /chats/{chat_id}    — elimina sessione e tutti i messaggi (cascade)

Tutti gli endpoint richiedono autenticazione JWT Bearer.
"""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response as FastAPIResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.services import chat_search
from app.database import get_session
from app.models.database_models import ChatMessage, ChatSession, User
from app.models.schemas import (
    ChatSearchHit,
    ChatDocumentItem,
    ChatDocumentsResponse,
    ChatDocumentsUpdate,
    ChatMessageResponse,
    ChatSessionDetailResponse,
    ChatSessionResponse,
    ChatSessionUpdate,
    CompactionInfo,
    MemoryCompactResponse,
    SessionMemoryResponse,
    SessionMemoryUpdate,
)
from app.api.documents import get_session_factory
from app.services import activity as activity_svc, chat_documents, memory_compactor, session_memory
from app.services.activity import load_activity
from app.services.chat_images import load_images
from app.services.context import load_sources

router = APIRouter(prefix="/chats", tags=["Chat"])
logger = get_logger("chats")


async def _get_user_or_401(username: str, session: AsyncSession) -> User:
    result = await session.execute(select(User).where(User.username == username))
    user = result.scalars().first()
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Utente non trovato.")
    return user


async def _get_chat_or_404(chat_id: str, user_id: str, session: AsyncSession) -> ChatSession:
    result = await session.execute(
        select(ChatSession).where(
            ChatSession.id == chat_id,
            ChatSession.user_id == user_id,
        )
    )
    chat = result.scalars().first()
    if chat is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Sessione chat '{chat_id}' non trovata.",
        )
    return chat


@router.get(
    "",
    response_model=list[ChatSessionResponse],
    summary="Lista di tutte le sessioni di chat (pinnate prima, poi per data decrescente)",
)
async def list_chats(
    username: str = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> list[ChatSessionResponse]:
    user = await _get_user_or_401(username, session)

    # Subquery scalare per contare i messaggi per ogni sessione
    msg_count_sub = (
        select(func.count(ChatMessage.id))
        .where(ChatMessage.chat_id == ChatSession.id)
        .correlate(ChatSession)
        .scalar_subquery()
    )

    result = await session.execute(
        select(ChatSession, msg_count_sub.label("message_count"))
        .where(ChatSession.user_id == user.id)
        .order_by(ChatSession.is_pinned.desc(), ChatSession.updated_at.desc())
    )
    rows = result.all()

    return [
        ChatSessionResponse(
            id=chat.id,
            title=chat.title,
            is_pinned=chat.is_pinned,
            created_at=chat.created_at,
            updated_at=chat.updated_at,
            message_count=count or 0,
        )
        for chat, count in rows
    ]


@router.get(
    "/search",
    response_model=list[ChatSearchHit],
    summary="Cerca nei titoli e nel testo dei messaggi delle tue chat",
)
async def search_chats(
    q: str = Query("", max_length=chat_search.MAX_QUERY_CHARS),
    limit: int = Query(30, ge=1, le=100),
    username: str = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> list[ChatSearchHit]:
    """Più parole = tutte nello stesso titolo o nello stesso messaggio. Ricerca troppo corta: elenco vuoto."""
    user = await _get_user_or_401(username, session)
    terms = chat_search.parse_query(q)
    if not terms:
        return []

    chats = {
        c.id: c
        for c in (await session.execute(select(ChatSession).where(ChatSession.user_id == user.id))).scalars().all()
    }
    hits: dict[str, ChatSearchHit] = {}
    for chat in chats.values():
        if chat_search.matches(chat.title, terms):
            hits[chat.id] = ChatSearchHit(
                id=chat.id, title=chat.title, is_pinned=chat.is_pinned, updated_at=chat.updated_at, title_match=True
            )

    # Messaggi dal più recente: il primo trovato di ogni chat fa da anteprima.
    rows = await session.stream(
        select(ChatMessage.id, ChatMessage.chat_id, ChatMessage.role, ChatMessage.content)
        .join(ChatSession, ChatSession.id == ChatMessage.chat_id)
        .where(ChatSession.user_id == user.id)
        .order_by(ChatMessage.created_at.desc())
        .execution_options(yield_per=500)
    )
    async for msg_id, chat_id, role, content in rows:
        if not content or not chat_search.matches(content, terms):
            continue
        chat = chats.get(chat_id)
        if chat is None:
            continue
        hit = hits.get(chat_id)
        if hit is None:
            hit = hits[chat_id] = ChatSearchHit(
                id=chat.id, title=chat.title, is_pinned=chat.is_pinned, updated_at=chat.updated_at, title_match=False
            )
        hit.match_count += 1
        if hit.snippet is None:
            hit.snippet = chat_search.snippet(content, terms)
            hit.snippet_role = role
            hit.message_id = msg_id

    ordered = sorted(hits.values(), key=lambda h: h.updated_at, reverse=True)
    return ordered[:limit]


@router.get(
    "/{chat_id}",
    response_model=ChatSessionDetailResponse,
    summary="Dettaglio di una sessione di chat con l'intera cronologia messaggi",
)
async def get_chat(
    chat_id: str,
    username: str = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> ChatSessionDetailResponse:
    user = await _get_user_or_401(username, session)

    result = await session.execute(
        select(ChatSession)
        .where(ChatSession.id == chat_id, ChatSession.user_id == user.id)
        .options(selectinload(ChatSession.messages))  # type: ignore[arg-type]
    )
    chat = result.scalars().first()
    if chat is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Sessione chat '{chat_id}' non trovata.",
        )

    messages = sorted(chat.messages, key=lambda m: m.created_at)
    return ChatSessionDetailResponse(
        id=chat.id,
        title=chat.title,
        is_pinned=chat.is_pinned,
        created_at=chat.created_at,
        updated_at=chat.updated_at,
        message_count=len(messages),
        doc_ids=chat_documents.load_selection(chat.selected_doc_ids) or [],
        messages=[
            ChatMessageResponse(
                id=m.id, role=m.role, content=m.content, created_at=m.created_at,
                sources=load_sources(m.sources),
                images=load_images(m.images),
                activity=load_activity(m.activity),
            )
            for m in messages
        ],
    )


@router.put(
    "/{chat_id}",
    response_model=ChatSessionResponse,
    summary="Rinomina il titolo e/o cambia lo stato pin di una sessione di chat",
)
async def update_chat(
    chat_id: str,
    body: ChatSessionUpdate,
    username: str = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> ChatSessionResponse:
    user = await _get_user_or_401(username, session)
    chat = await _get_chat_or_404(chat_id, user.id, session)

    if body.title is not None:
        chat.title = body.title.strip() or chat.title
    if body.is_pinned is not None:
        chat.is_pinned = body.is_pinned
    chat.updated_at = dt.datetime.now(dt.timezone.utc)

    session.add(chat)
    await session.commit()
    await session.refresh(chat)
    logger.info("Chat '%s' aggiornata: title='%s' pinned=%s", chat_id, chat.title, chat.is_pinned)

    count_result = await session.execute(
        select(func.count(ChatMessage.id)).where(ChatMessage.chat_id == chat.id)
    )
    message_count = count_result.scalar() or 0

    return ChatSessionResponse(
        id=chat.id,
        title=chat.title,
        is_pinned=chat.is_pinned,
        created_at=chat.created_at,
        updated_at=chat.updated_at,
        message_count=message_count,
    )


async def _memory_response(
    chat: ChatSession, memory: session_memory.SessionMemory, db: AsyncSession
) -> SessionMemoryResponse:
    settings = get_settings()
    failures = chat.memory_failures or 0
    return SessionMemoryResponse(
        chat_id=chat.id,
        memory=memory,
        size_chars=session_memory.size_chars(memory),
        max_chars=settings.MEMORY_MAX_CHARS,
        compaction=CompactionInfo(
            last_status=chat.memory_last_status,
            last_detail=chat.memory_last_detail,
            last_at=chat.memory_last_at,
            consecutive_failures=failures,
            pending_messages=await memory_compactor.pending_messages(db, chat),
            every=settings.MEMORY_COMPACT_EVERY,
            enabled=settings.MEMORY_COMPACT_ENABLED,
            healthy=failures < memory_compactor.ALERT_AFTER_FAILURES,
        ),
    )


async def _documents_response(
    chat: ChatSession, user_id: str, db: AsyncSession, *, prune: bool
) -> ChatDocumentsResponse:
    saved = chat_documents.load_selection(chat.selected_doc_ids) or []
    docs = await chat_documents.owned_documents(db, user_id, saved)
    kept = [d.id for d in docs]
    removed = [i for i in saved if i not in set(kept)]
    if prune and removed:
        # Documenti cancellati nel frattempo: si tolgono dalla scelta (che resta una lista, anche vuota).
        chat.selected_doc_ids = chat_documents.dump_selection(kept)
        db.add(chat)
        await db.commit()
    return ChatDocumentsResponse(
        chat_id=chat.id,
        doc_ids=kept,
        documents=[ChatDocumentItem(id=d.id, filename=d.filename, status=d.status) for d in docs],
        searching=bool(kept),
        removed_ids=removed,
    )


@router.get(
    "/{chat_id}/documents",
    response_model=ChatDocumentsResponse,
    summary="Documenti che questa chat può consultare (vuoto = nessuna ricerca nei documenti)",
)
async def get_chat_documents(
    chat_id: str,
    username: str = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> ChatDocumentsResponse:
    user = await _get_user_or_401(username, session)
    chat = await _get_chat_or_404(chat_id, user.id, session)
    return await _documents_response(chat, user.id, session, prune=True)


@router.put(
    "/{chat_id}/documents",
    response_model=ChatDocumentsResponse,
    summary="Sceglie i documenti della chat (lista vuota = la chat non cerca nei documenti)",
)
async def update_chat_documents(
    chat_id: str,
    body: ChatDocumentsUpdate,
    username: str = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> ChatDocumentsResponse:
    user = await _get_user_or_401(username, session)
    chat = await _get_chat_or_404(chat_id, user.id, session)
    wanted = list(dict.fromkeys(body.doc_ids))
    found = {d.id for d in await chat_documents.owned_documents(session, user.id, wanted)}
    unknown = [i for i in wanted if i not in found]
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Documenti non trovati: {', '.join(unknown)}.",
        )
    # Come per la memoria: cambiare i documenti non sposta la chat nella lista (niente updated_at).
    chat.selected_doc_ids = chat_documents.dump_selection(wanted)
    session.add(chat)
    await session.commit()
    logger.info("Chat '%s': %d documenti scelti.", chat_id, len(wanted))
    return await _documents_response(chat, user.id, session, prune=False)


@router.get(
    "/{chat_id}/memory",
    response_model=SessionMemoryResponse,
    summary="Legge lo scratchpad (memoria di sessione) di una chat",
)
async def get_chat_memory(
    chat_id: str,
    username: str = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> SessionMemoryResponse:
    user = await _get_user_or_401(username, session)
    chat = await _get_chat_or_404(chat_id, user.id, session)
    return await _memory_response(chat, session_memory.load_memory(chat.session_memory), session)


@router.put(
    "/{chat_id}/memory",
    response_model=SessionMemoryResponse,
    summary="Sostituisce lo scratchpad (memoria di sessione) di una chat",
)
async def update_chat_memory(
    chat_id: str,
    body: SessionMemoryUpdate,
    username: str = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> SessionMemoryResponse:
    user = await _get_user_or_401(username, session)
    chat = await _get_chat_or_404(chat_id, user.id, session)

    max_chars = get_settings().MEMORY_MAX_CHARS
    size = session_memory.size_chars(body.memory)
    if size > max_chars:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"La memoria occupa {size} caratteri, il massimo è {max_chars}: "
                "accorcia o elimina qualche voce."
            ),
        )
    # Non si tocca updated_at: correggere la memoria non deve spostare la chat nella lista.
    chat.session_memory = session_memory.dump_memory(body.memory)
    session.add(chat)
    await session.commit()
    logger.info("Memoria della chat '%s' aggiornata (%d caratteri).", chat_id, size)
    return await _memory_response(chat, body.memory, session)


@router.post(
    "/{chat_id}/memory/compact",
    response_model=MemoryCompactResponse,
    summary="Aggiorna subito lo scratchpad con i messaggi non ancora assorbiti (stesso lavoro del compattatore automatico)",
)
async def compact_chat_memory(
    chat_id: str,
    username: str = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
    session_factory=Depends(get_session_factory),
) -> MemoryCompactResponse:
    user = await _get_user_or_401(username, session)
    chat = await _get_chat_or_404(chat_id, user.id, session)
    result = await memory_compactor.compact_session(
        chat_id, settings=get_settings(), session_factory=session_factory, force=True
    )
    await session.refresh(chat)  # il compattatore ha scritto con un'altra sessione: si rilegge la riga
    memory = session_memory.load_memory(chat.session_memory)
    base = await _memory_response(chat, memory, session)
    return MemoryCompactResponse(**base.model_dump(), status=result.status, detail=result.detail)


class TruncateRequest(BaseModel):
    """Taglia la cronologia: restano solo i primi `keep` messaggi. `expect_role`/`expect_content` descrivono il messaggio che sta
    in posizione `keep` (quello che si sta modificando o rigenerando): se non coincide, la chat client è fuori sincronia."""

    keep: int = Field(ge=0, le=100_000)
    expect_role: str | None = Field(default=None, max_length=16)
    expect_content: str | None = Field(default=None, max_length=200_000)


class TruncateResponse(BaseModel):
    kept: int
    deleted: int


@router.post(
    "/{chat_id}/truncate",
    response_model=TruncateResponse,
    summary="Elimina i messaggi dalla posizione `keep` in poi (modifica/rigenera: si riparte da lì)",
)
async def truncate_chat(
    chat_id: str,
    body: TruncateRequest,
    username: str = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> TruncateResponse:
    user = await _get_user_or_401(username, session)
    chat = await _get_chat_or_404(chat_id, user.id, session)
    rows = (await session.execute(
        select(ChatMessage).where(ChatMessage.chat_id == chat.id).order_by(ChatMessage.created_at, literal_column("rowid"))
    )).scalars().all()
    if body.keep > len(rows):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="La cronologia è cambiata: ricarica la chat.")
    if body.keep < len(rows) and (body.expect_role is not None or body.expect_content is not None):
        target = rows[body.keep]
        if (body.expect_role is not None and target.role != body.expect_role) or (
            body.expect_content is not None and target.content != body.expect_content
        ):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="La cronologia è cambiata: ricarica la chat.")
    doomed = rows[body.keep:]
    for m in doomed:
        await session.delete(m)
    # Il contatore della memoria non può superare i messaggi rimasti (il riassunto già scritto resta: si aggiorna con «Aggiorna»).
    chat.memory_message_count = min(chat.memory_message_count or 0, body.keep)
    session.add(chat)
    await session.commit()
    logger.info("Chat '%s' tagliata a %d messaggi (%d eliminati).", chat.id, body.keep, len(doomed))
    return TruncateResponse(kept=body.keep, deleted=len(doomed))


@router.delete(
    "/{chat_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=FastAPIResponse,
    summary="Elimina definitivamente una sessione di chat e tutti i suoi messaggi",
)
async def delete_chat(
    chat_id: str,
    username: str = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> FastAPIResponse:
    user = await _get_user_or_401(username, session)
    chat = await _get_chat_or_404(chat_id, user.id, session)
    await session.delete(chat)
    await session.commit()
    logger.info("Chat '%s' eliminata (cascade messaggi).", chat_id)
    return FastAPIResponse(status_code=status.HTTP_204_NO_CONTENT)
