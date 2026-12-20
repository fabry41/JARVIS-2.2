"""
Router Fast-Track — endpoint (Fase 5, Blocco 5.5).

POST /router/classify  — decisione del router per un messaggio, senza eseguire nulla (con ROUTER_LLM_ENABLED fa la stessa
                          chiamata di spareggio di /chat/auto: è l'unica che costa; `tiebreak_used` lo dice)
GET  /router/stats     — contatori: quanti percorsi, quante degradazioni, quante esecuzioni dell'agente evitate
POST /chat/auto        — classifica e smista la richiesta sul percorso più economico che la risolve

Formato dello stream di /chat/auto: il PRIMO evento è sempre
    {"event": "route_decided", "route": …, "confidence": …, "reasons": […], "stream": "completions" | "agui", …}
poi segue il flusso del percorso scelto, invariato:
    direct, rag → stream di /chat/completions   (`choices` + eventi `sources`, `reasoning`, …)
    web, agent  → stream AG-UI di /agent/run    (`session_ready`, `run_started`, …, `run_finished`)
Il percorso scelto passa SEMPRE dai controlli di sempre (kill switch, allowlist, approvazioni): il router non concede nulla.
"""
from __future__ import annotations

import os
import json
from typing import Any, AsyncGenerator, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api import agent as agent_api
from app.api import completions as completions_api
from app.api.documents import get_session_factory
from app.core.config import Settings, get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.database import get_session
from app.knowledge_db import get_knowledge_session_factory
from app.models.knowledge_models import KIND_DOCUMENT, STATUS_READY
from app.services import kg_store
from app.services import retrieval as retrieval_svc
from app.models.database_models import DOC_STATUS_INDEXED, ChatSession, Document, User
from app.models.schemas import ChatCompletionMessage, ChatCompletionRequest, SearchFiltersIn
from app.services import chat_documents
from app.services import decision_router
from app.services import router as route_logic
from app.services.decision_client import DecisionClient, get_decision_client
from app.services.embeddings import LocalEmbedder, get_embedder
from app.services.local_tools import ToolRuntime, get_tool_runtime
from app.services.qdrant_store import QdrantStore, get_qdrant_store
from app.services.reranker import LocalReranker, get_reranker

router = APIRouter(tags=["Router"])
logger = get_logger("auto_chat")

RouteName = Literal["direct", "rag", "web", "agent"]


class ClassifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=20000)
    chat_id: str | None = Field(default=None, max_length=64)
    use_documents: bool = True
    search_all: bool = False
    doc_ids: list[str] | None = Field(default=None, max_length=200)
    graph_sources: list[str] | None = Field(default=None, max_length=20)     # id di fonti del grafo scelte (file/cartelle di progetto)
    search_all_graphs: bool = False
    force_route: RouteName | None = None


class AutoChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=20000)
    chat_id: str | None = Field(default=None, max_length=64)
    model: str = Field(default="auto", max_length=200)
    system_prompt: str | None = Field(default=None, max_length=20000)
    images: list[str] | None = None
    use_documents: bool = True
    search_all: bool = False
    doc_filters: SearchFiltersIn | None = None
    graph_sources: list[str] | None = Field(default=None, max_length=20)     # id di fonti del grafo scelte (file/cartelle di progetto)
    search_all_graphs: bool = False                                          # «cerca in tutti i grafi»
    min_similarity: float | None = Field(default=None, ge=0.0, le=1.0)
    full_document_auto: bool = True
    force_route: RouteName | None = None  # scelta esplicita: salta le soglie, non i controlli di sicurezza


# ------------------------------------------------------------------------------------------------ contesto

async def _has_documents(
    db: AsyncSession, user: User, chat_id: str | None, *, use_documents: bool, search_all: bool, request_ids: list[str] | None,
) -> bool:
    """Stessa regola di /chat/completions: si cerca solo con documenti scelti (o con ricerca globale esplicita)."""
    if not use_documents:
        return False
    chat_raw: str | None = None
    if chat_id:
        chat = (await db.execute(
            select(ChatSession).where(ChatSession.id == chat_id, ChatSession.user_id == user.id)
        )).scalars().first()
        chat_raw = chat.selected_doc_ids if chat is not None else None
    doc_ids = chat_documents.effective_doc_ids(request_ids=request_ids, chat_raw=chat_raw, search_all=search_all)
    return doc_ids is None or bool(doc_ids)


async def _graph_source_titles(kfactory, owner: str, ids: list[str] | None) -> tuple[list[str], list[str]]:
    """(id, titoli) delle fonti del grafo scelte che esistono davvero e sono dell'utente: gli id altrui o sconosciuti si scartano."""
    if not ids:
        return [], []
    try:
        async with kfactory() as kdb:
            rows = [r for r in await kg_store.list_sources(kdb, owner) if r.id in set(ids)]
    except Exception as exc:  # noqa: BLE001 - l'archivio del grafo non è raggiungibile: nessun perimetro, non un errore
        logger.warning("Fonti del grafo scelte non leggibili (%s).", type(exc).__name__)
        return [], []
    by_id = {r.id: r for r in rows}
    ordered = [by_id[i] for i in dict.fromkeys(ids) if i in by_id]
    return [r.id for r in ordered], [r.title for r in ordered]


async def _project_graph_sources(kfactory, owner: str) -> tuple[list[str], list[str]]:
    """(id, titoli) dei grafi dei PROGETTI dell'utente pronti (file/cartelle indicizzati da Esplora file), i più recenti per primi.
    «Cerca in tutti i grafi» significa questo: i grafi dei documenti si raggiungono scegliendo i documenti."""
    try:
        async with kfactory() as kdb:
            rows = [r for r in await kg_store.list_sources(kdb, owner) if r.kind != KIND_DOCUMENT and r.status == STATUS_READY]
    except Exception as exc:  # noqa: BLE001 - archivio del grafo non raggiungibile: nessun perimetro, non un errore
        logger.warning("Grafi dei progetti non leggibili (%s).", type(exc).__name__)
        return [], []
    rows = rows[:retrieval_svc.MAX_SCOPE_SOURCES]
    return [r.id for r in rows], [r.title for r in rows]


async def _selected_document_names(
    db: AsyncSession, user: User, chat_id: str | None, *, use_documents: bool, request_ids: list[str] | None,
) -> list[str]:
    """Nomi dei documenti scelti (solo dell'utente, mai di altri). Con la ricerca globale non c'è una scelta: lista vuota."""
    if not use_documents:
        return []
    chat_raw: str | None = None
    if chat_id:
        chat = (await db.execute(
            select(ChatSession).where(ChatSession.id == chat_id, ChatSession.user_id == user.id)
        )).scalars().first()
        chat_raw = chat.selected_doc_ids if chat is not None else None
    ids = chat_documents.effective_doc_ids(request_ids=request_ids, chat_raw=chat_raw, search_all=False)
    if not ids:
        return []
    rows = (await db.execute(select(Document).where(Document.user_id == user.id, Document.id.in_(ids[:50])))).scalars().all()
    return [d.filename for d in rows][:20]


async def _named_documents(db: AsyncSession, user: User, message: str) -> list[tuple[str, str]]:
    """Documenti dell'utente NOMINATI nel messaggio (id, nome): perimetro dell'asse dati anche senza selezione nell'interfaccia.
    Stessa regola del retriever: nome intero, oppure senza estensione se lungo almeno 8 caratteri."""
    qcf = message.casefold()
    rows = (await db.execute(
        select(Document).where(Document.user_id == user.id, Document.status == DOC_STATUS_INDEXED, Document.source_kind.is_(None)).order_by(Document.filename)
    )).scalars().all()
    out: list[tuple[str, str]] = []
    for d in rows:
        stem = d.filename.rsplit(".", 1)[0]
        if len(d.filename) >= 4 and (d.filename.casefold() in qcf or (len(stem) >= 8 and stem.casefold() in qcf)):
            out.append((d.id, d.filename))
    return out[:10]


def _workdir_active(runtime: ToolRuntime, chat_id: str | None) -> bool:
    """La chat ha già file nella cartella di lavoro (estratti o creati dall'agente)?"""
    if not chat_id:
        return False
    if runtime.recently_used(chat_id):
        return True
    try:
        root = runtime.sandbox.session_path(chat_id)
        return os.path.isdir(root) and any(True for _ in os.scandir(root))
    except OSError:
        return False


def _context(
    runtime: ToolRuntime, has_documents: bool, chat_id: str | None = None, named: tuple[str, ...] = (), graph_scope: bool = False,
) -> route_logic.RouteContext:
    policy = runtime.policy
    return route_logic.RouteContext(
        has_documents=has_documents,
        terminal_blocked=policy.is_blocked("terminal"),
        host_terminal_blocked=policy.is_blocked("host_terminal"),
        filesystem_blocked=policy.is_blocked("filesystem"),
        knowledge_blocked=policy.is_blocked("knowledge"),
        external_blocked=policy.is_blocked("external"),
        external_available=runtime.external.configured,
        workdir_active=_workdir_active(runtime, chat_id),
        unified_retrieval=bool(runtime.settings.RETRIEVAL_UNIFIED),
        named_documents=named if runtime.settings.RETRIEVAL_UNIFIED else (),
        graph_scope=graph_scope and bool(runtime.settings.RETRIEVAL_UNIFIED),
    )


async def _user(db: AsyncSession, username: str) -> User:
    user = (await db.execute(select(User).where(User.username == username))).scalars().first()
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Utente non trovato.")
    return user


def _decide(message: str, ctx: route_logic.RouteContext, settings: Settings, force: str | None) -> route_logic.RouteDecision:
    if force is not None:
        scores, _ = route_logic.heuristic_scores(message, ctx)
        return route_logic.force(force, ctx, settings, scores)
    return route_logic.decide(message, ctx, settings)


async def _decide_primary(
    message: str, ctx: route_logic.RouteContext, settings: Settings, force: str | None, client: DecisionClient, *, record: bool,
) -> route_logic.RouteDecision:
    """Decision 1 decide per prima; l'euristica (già calcolata qui) è il fallback tracciato. Una scelta forzata dell'utente e il
    router spento non passano dal modello. Non solleva: ogni problema lascia la decisione euristica."""
    decision = _decide(message, ctx, settings, force)
    if force is not None or not settings.ROUTER_ENABLED:
        return decision
    return await decision_router.decide_with_model(message, ctx, settings, client, decision, record=record)


# ------------------------------------------------------------------------------------------------ endpoint

@router.post("/router/classify", summary="Decisione del router per un messaggio (non esegue nulla)")
async def classify(
    body: ClassifyRequest,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
    runtime: ToolRuntime = Depends(get_tool_runtime),
    llm_factory=Depends(agent_api.get_llm_factory),
    kfactory=Depends(get_knowledge_session_factory),
    decision_client: DecisionClient = Depends(get_decision_client),
) -> dict[str, Any]:
    settings = get_settings()
    user = await _user(db, username)
    src_ids, _ = await _graph_source_titles(kfactory, username, body.graph_sources)
    if body.search_all_graphs and not src_ids:
        src_ids, _ = await _project_graph_sources(kfactory, username)
    has_docs = await _has_documents(
        db, user, body.chat_id, use_documents=body.use_documents, search_all=body.search_all, request_ids=body.doc_ids,
    )
    named = [] if has_docs or not settings.RETRIEVAL_UNIFIED else await _named_documents(db, user, body.message)
    ctx = _context(runtime, has_docs, body.chat_id, tuple(n for _, n in named), graph_scope=bool(src_ids))
    decision = await _decide_primary(body.message, ctx, settings, body.force_route, decision_client, record=False)   # classify non sporca i contatori
    tiebreak_used = False
    if route_logic.needs_tiebreak(decision, settings, ctx):
        # Come /chat/auto: una sola chiamata a un modello leggero (solo se ROUTER_LLM_ENABLED), nessuna esecuzione.
        llm = llm_factory(settings)
        try:
            decision = await route_logic.tiebreak(decision, body.message, ctx, settings, llm)
            tiebreak_used = True
        finally:
            await llm.aclose()
    return {**decision.to_dict(), "tiebreak_used": tiebreak_used, "stream": "agui" if decision.route in {"web", "agent"} else "completions",
            "context": {"has_documents": has_docs, "terminal_blocked": ctx.terminal_blocked,
                        "host_terminal_blocked": ctx.host_terminal_blocked,
                        "filesystem_blocked": ctx.filesystem_blocked, "external_blocked": ctx.external_blocked,
                        "external_available": ctx.external_available},
            # Impostazioni del router realmente caricate dal backend (per capire perché lo spareggio non scatta).
            "settings": {"router_enabled": settings.ROUTER_ENABLED, "llm_enabled": settings.ROUTER_LLM_ENABLED,
                         "llm_below": settings.ROUTER_LLM_BELOW, "llm_model": settings.ROUTER_LLM_MODEL,
                         "min_confidence_agent": settings.ROUTER_MIN_CONFIDENCE_AGENT,
                         "min_confidence_web": settings.ROUTER_MIN_CONFIDENCE_WEB}}


@router.get("/router/stats", summary="Contatori del router (dal riavvio)")
async def stats(username: str = Depends(require_auth)) -> dict[str, Any]:
    return route_logic.get_router_stats().snapshot()


@router.get("/router/decision", summary="Gemini Decision 1: stato, interruttore, latenze, fallback e correzioni (dal riavvio)")
async def decision_stats(username: str = Depends(require_auth), decision_client: DecisionClient = Depends(get_decision_client)) -> dict[str, Any]:
    return decision_router.snapshot(get_settings(), decision_client)


@router.post("/router/decision/test", summary="Prova di connessione a Decision 1 con una frase fissa (nessun dato dell'utente)")
async def decision_test(username: str = Depends(require_auth), decision_client: DecisionClient = Depends(get_decision_client)) -> dict[str, Any]:
    """Una sola chiamata vera, anche con l'interruttore aperto: se riesce lo richiude, se fallisce conta come un errore."""
    settings = get_settings()
    result = await decision_client.ask(settings, "crea un pdf con il riassunto del capitolo 3", decision_router.build_questions(), bypass_breaker=True)
    route = result.answers[decision_router.Q_ROUTE] if result.ok and result.answers else None
    return {"ok": result.ok, "reason": result.reason, "detail": result.detail, "http_status": result.http_status,
            "latency_ms": result.latency_ms, "tokens": result.tokens,
            "route": route["choice"] if route else None, "confidence": route["confidence"] if route else None}


class CorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_route: RouteName
    manual_route: RouteName
    engine_source: Literal["decision", "heuristic-fallback"] | None = None
    message: str | None = Field(default=None, max_length=20000)
    chat_id: str | None = Field(default=None, max_length=64)


@router.post("/router/corrections", summary="Registra che l'utente ha cambiato a mano la rotta dopo una decisione automatica", status_code=202)
async def register_correction(body: CorrectionRequest, username: str = Depends(require_auth)) -> dict[str, Any]:
    if body.auto_route == body.manual_route:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="La rotta scelta a mano coincide con quella automatica: non è una correzione.")
    decision_router.record_correction(
        get_settings(), auto_route=body.auto_route, manual_route=body.manual_route,
        engine_source=body.engine_source, message=body.message, chat_id=body.chat_id,
    )
    return {"recorded": True}


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/chat/auto", summary="Classifica la richiesta e la smista sul percorso più economico", response_class=StreamingResponse)
async def chat_auto(
    body: AutoChatRequest,
    request: Request,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store),
    embedder: LocalEmbedder = Depends(get_embedder),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    reranker: LocalReranker | None = Depends(get_reranker),
    runtime: ToolRuntime = Depends(get_tool_runtime),
    llm_factory=Depends(agent_api.get_llm_factory),
    kfactory=Depends(get_knowledge_session_factory),
    decision_client: DecisionClient = Depends(get_decision_client),
) -> StreamingResponse:
    settings = get_settings()
    user = await _user(db, username)
    src_ids, src_titles = await _graph_source_titles(kfactory, username, body.graph_sources)
    all_graphs = False
    if body.search_all_graphs and not src_ids:
        src_ids, src_titles = await _project_graph_sources(kfactory, username)    # «tutti i grafi» = tutti i grafi dei progetti
        all_graphs = bool(src_ids)
    request_ids = body.doc_filters.doc_ids if body.doc_filters else None
    has_docs = await _has_documents(
        db, user, body.chat_id, use_documents=body.use_documents, search_all=body.search_all, request_ids=request_ids,
    )
    named = [] if has_docs or not settings.RETRIEVAL_UNIFIED else await _named_documents(db, user, body.message)
    ctx = _context(runtime, has_docs, body.chat_id, tuple(n for _, n in named), graph_scope=bool(src_ids))
    decision = await _decide_primary(body.message, ctx, settings, body.force_route, decision_client, record=True)

    if route_logic.needs_tiebreak(decision, settings, ctx) and not body.images:
        llm = llm_factory(settings)
        try:
            decision = await route_logic.tiebreak(decision, body.message, ctx, settings, llm)
        finally:
            await llm.aclose()

    if body.images and decision.route in {"web", "agent"}:
        # Le immagini si analizzano solo nel percorso della chat normale (visione): niente web/agente con allegati.
        decision.route = "rag" if has_docs else "direct"
        decision.degraded_reason = "images_attached"
        decision.allowed_tools = None
        decision.reasons = [*decision.reasons, "immagini allegate: percorso della chat normale"]
    named_filters = SearchFiltersIn(doc_ids=[i for i, _ in named]) if named else None
    if decision.route == "rag" and named_filters is not None and not has_docs:
        body = body.model_copy(update={"doc_filters": named_filters, "use_documents": True})   # il perimetro viene dal nome nel messaggio
    corpus_rag = decision.route == "rag" and not has_docs and not named and (decision.data or {}).get("origin") == "corpus"
    if corpus_rag and not body.use_documents:
        decision.route, corpus_rag = "direct", False       # documenti disattivati dall'utente: nessuna ricerca, nemmeno come ripiego
        decision.reasons = [*decision.reasons, "documenti disattivati: risposta diretta"]
    selected_hint = [n for _, n in named]
    route_logic.get_router_stats().record(decision)
    logger.info("Router: route=%s confidence=%.2f source=%s degraded=%s", decision.route, decision.confidence,
                decision.source, decision.degraded_reason)

    if decision.route in {"direct", "rag"}:
        inner = await completions_api.chat_completions(
            ChatCompletionRequest(
                chat_id=body.chat_id, model=body.model, messages=[ChatCompletionMessage(role="user", content=body.message)],
                images=body.images, stream=True, system_prompt=body.system_prompt,
                use_documents=decision.route == "rag", search_all=body.search_all or corpus_rag, doc_filters=body.doc_filters,
                min_similarity=body.min_similarity, full_document_auto=body.full_document_auto,
                route_info={"stream": "completions", **decision.to_dict()},
            ),
            request, username, db, store, embedder, session_factory, reranker,
        )
        stream_kind = "completions"
    else:
        selected = []
        origin = "none"
        if decision.route == "agent":
            selected = await _selected_document_names(
                db, user, body.chat_id, use_documents=body.use_documents, request_ids=request_ids,
            )
            origin = "selected" if selected else "none"
            if not selected and selected_hint:
                selected, origin = selected_hint, "named"
            # Chi cita i PROPRI documenti senza sceglierne (o chiede il confronto col web) ha un'intenzione esplicita sulla
            # conoscenza: la ricerca su tutta la raccolta si fa prima, senza affidarla alla scelta del modello.
            corpus = not selected and any(rr in decision.reasons for rr in (route_logic.OWN_DATA_REASON, route_logic.COMPOSITE_REASON))
            if corpus:
                origin = "corpus"
            if src_ids and not selected and origin == "none":
                origin = "all_graphs" if all_graphs else "graph_sources"
            decision.data = {"documents": selected, "origin": origin,
                             "pre_retrieval": bool((selected or corpus or src_ids) and settings.RETRIEVAL_UNIFIED and settings.RETRIEVAL_PRE_ENABLED)}
            if src_titles:
                decision.data["sources"] = src_titles
        inner = await agent_api.start_run(
            agent_api.AgentRunRequest(
                message=body.message, chat_id=body.chat_id, model=body.model, system_prompt=body.system_prompt,
                allowed_tools=decision.allowed_tools if decision.route == "agent" else None,
                selected_documents=selected or None,
                selected_sources=src_titles or None, source_ids=src_ids or None,
                pre_retrieval=True if ((decision.data or {}).get("origin") in {"corpus", "all_graphs"}) else None,
                route_info={"stream": "agui", **decision.to_dict()},
            ),
            request, username, db, session_factory, runtime, llm_factory,
            mode="agent" if decision.route == "agent" else "fast_web",
        )
        stream_kind = "agui"

    async def stream() -> AsyncGenerator[str, None]:
        yield _sse({"event": "route_decided", "stream": stream_kind, **decision.to_dict()})
        iterator = inner.body_iterator
        try:
            async for chunk in iterator:
                yield chunk
        finally:
            aclose = getattr(iterator, "aclose", None)
            if aclose is not None:
                await aclose()  # propaga la chiusura (client andato via → l'esecuzione/lo stream interno si fermano)

    headers = {k: v for k, v in inner.headers.items() if k.lower().startswith("x-")}
    headers.update({"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Route": decision.route})
    return StreamingResponse(stream(), media_type="text/event-stream", headers=headers)
