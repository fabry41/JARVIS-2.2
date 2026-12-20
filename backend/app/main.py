"""
Entry point dell'applicazione FastAPI di JARVIS 2.2.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import agent, audio, auth, auto_chat, chats, completions, documents, files as files_api, generate, health, knowledge, layers as layers_api, push as push_api, saved_tools as saved_tools_api, automations as automations_api, studio_digest, workspace_l0, memory, search, tools
from app.core.config import get_settings
from app.core.logging_config import configure_logging, get_logger
from app.core.ws_log_broadcaster import broadcaster
from app.database import async_session_factory, close_db, init_db
from app.knowledge_db import close_knowledge_db, init_knowledge_db, knowledge_session_factory
from app.memory_db import close_memory_db, init_memory_db
from app.services import kg_indexer, kg_vectors, notifier as notifier_svc, push as push_svc
from app.services import layers as layers_service
from app.services.embeddings import get_embedder
from app.services.reranker import get_reranker
from app.services.ingestion import fail_interrupted_documents, mark_stale_documents
from app.services.decision_client import get_decision_client
from app.services.local_tools import get_tool_runtime, shutdown_tool_runtime
from app.services.qdrant_store import (
    bootstrap_qdrant,
    get_qdrant_store,
    shutdown_qdrant_store,
)

settings = get_settings()
logger = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Gestisce inizializzazione (log, DB, broadcast loop) e shutdown pulito."""
    configure_logging()
    logger.info("Avvio JARVIS 2.2 backend | ambiente=%s", settings.ENVIRONMENT)
    await init_db()
    try:  # file generati scaduti (Fase 9.12): pulizia all'avvio, poi a ogni nuovo file
        from app.services import generated_files as _gf
        _gf.store_for(settings).cleanup()
    except Exception as exc:  # noqa: BLE001 — non deve mai impedire l'avvio
        logger.warning("Pulizia dei file generati non riuscita: %s", exc)
    # Memoria operativa (Fase 6): database separato. Se fallisce, gli endpoint /memory rispondono 500 ma JARVIS parte.
    try:
        await init_memory_db()
    except Exception as exc:  # noqa: BLE001 — non deve mai impedire l'avvio
        logger.error("Inizializzazione del database della memoria non riuscita: %s", exc)
    # Grafo della conoscenza (Fase 7): database separato. Se fallisce, gli endpoint /knowledge rispondono 500 ma JARVIS parte.
    if settings.KNOWLEDGE_ENABLED:
        try:
            await init_knowledge_db()
            interrupted = await kg_indexer.recover_interrupted(knowledge_session_factory)
            if interrupted:
                logger.warning("%d indicizzazioni del grafo interrotte dal riavvio: segnate 'failed' (rilanciale).", interrupted)
        except Exception as exc:  # noqa: BLE001 — non deve mai impedire l'avvio
            logger.error("Inizializzazione del database del grafo non riuscita: %s", exc)
    # I task di ingestione non sopravvivono al processo: i documenti rimasti in
    # 'processing' da un avvio precedente sono orfani e vanno sbloccati.
    try:
        recovered = await fail_interrupted_documents(async_session_factory)
        if recovered:
            logger.warning(
                "Recuperati %d documenti rimasti in elaborazione da un avvio precedente "
                "(ora in stato 'failed': vanno ricaricati).",
                recovered,
            )
    except Exception as exc:  # noqa: BLE001 — non deve mai impedire l'avvio
        logger.warning("Recupero dei documenti interrotti non riuscito: %s", exc)
    # Documenti indicizzati con un altro modello di embedding: la ricerca non li troverebbe.
    try:
        stale = await mark_stale_documents(async_session_factory, settings.EMBEDDING_MODEL)
        if stale:
            logger.warning(
                "%d documenti sono indicizzati con un altro modello di embedding e sono stati "
                "segnati 'stale': esegui POST /documents/reindex per reindicizzarli.",
                stale,
            )
    except Exception as exc:  # noqa: BLE001 — non deve mai impedire l'avvio
        logger.warning("Controllo dei documenti 'stale' non riuscito: %s", exc)
    # Livelli dei documenti: riallinea la tabella `document_layers` ai dati esistenti (idempotente, scrive solo quella tabella).
    if settings.LAYERS_BACKFILL_ON_START:
        try:
            summary = await layers_service.backfill(async_session_factory, knowledge_session_factory if settings.KNOWLEDGE_ENABLED else None)
            logger.info("Livelli dei documenti riallineati: %s", summary)
        except Exception as exc:  # noqa: BLE001 — non deve mai impedire l'avvio
            logger.warning("Riallineamento dei livelli dei documenti non riuscito: %s", exc)
    # Tool agentici (Fase 5): carica policy e apre tool_audit.log. Se fallisce, gli endpoint /tools rispondono 500
    # (fail-closed) ma il resto di JARVIS parte comunque.
    try:
        get_tool_runtime()
    except Exception as exc:  # noqa: BLE001 — non deve mai impedire l'avvio
        logger.error("Inizializzazione dei tool locali non riuscita: %s", exc)
    # Avvia il loop di broadcast log in background
    broadcast_task = asyncio.create_task(broadcaster.broadcast_loop())
    # Bootstrap Qdrant in background: non blocca l'avvio se il servizio è in ritardo
    qdrant_task = asyncio.create_task(bootstrap_qdrant(get_qdrant_store()))

    async def _warmup_embedder() -> None:
        # Al primo avvio scarica ~1 GB: in background, senza bloccare il server.
        try:
            await get_embedder().warmup()
        except Exception as exc:  # noqa: BLE001
            logger.error("Preriscaldamento del modello di embedding non riuscito: %s", exc)

    warmup_task = asyncio.create_task(_warmup_embedder())

    async def _warmup_reranker() -> None:
        # Opt-in (RERANKER_MODEL): al primo avvio scarica ~1 GB, quindi in background e non in una richiesta di chat.
        try:
            reranker = get_reranker()
            if reranker is not None:
                await reranker.warmup()
        except Exception as exc:  # noqa: BLE001
            logger.error("Preriscaldamento del reranker non riuscito: %s", exc)

    rerank_warmup_task = asyncio.create_task(_warmup_reranker())
    # Notifiche (Blocco 11.3): Web Push come canale del notificatore. Fail-open: senza pywebpush o chiave l'agente funziona uguale.
    notifier_svc.clear_channels()
    if settings.PUSH_ENABLED:
        notifier_svc.register_channel(push_svc.make_channel(settings, async_session_factory))
    # Automazioni (Blocco 12.2): ciclo a orario; fail-open, senza non cambia nulla per il resto di JARVIS.
    try:
        automations_api.get_service().start()
    except Exception as exc:  # noqa: BLE001 — non deve mai impedire l'avvio
        logger.error("Avvio delle automazioni non riuscito: %s", exc)
    yield
    try:
        await automations_api.get_service().stop()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Arresto delle automazioni non pulito: %s", exc)
    for task in (rerank_warmup_task, warmup_task, qdrant_task, broadcast_task):
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    logger.info("Arresto JARVIS 2.2 backend in corso...")
    await shutdown_qdrant_store()
    await agent.shutdown_agent_runs()
    await shutdown_tool_runtime()
    await get_decision_client().aclose()
    await kg_indexer.shutdown_jobs()
    await kg_vectors.shutdown_knowledge_vectors()
    await close_knowledge_db()
    await close_memory_db()
    await close_db()


app = FastAPI(
    title="JARVIS 2.2 API",
    description="Assistente IA personale — Orchestratore FastAPI (Livello 7)",
    version="2.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_origin_regex=settings.CORS_ORIGIN_REGEX or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Exception handlers — formato di errore normalizzato per il frontend
# ---------------------------------------------------------------------------

@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    logger.warning("HTTPException %s su %s: %s", exc.status_code, request.url.path, exc.detail)
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": True, "status_code": exc.status_code, "message": exc.detail},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    logger.warning("Errore di validazione su %s: %s", request.url.path, exc.errors())
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "error": True,
            "status_code": 422,
            "message": "Errore di validazione dei dati inviati.",
            # Un validatore che solleva ValueError mette l'eccezione in `ctx`: non è serializzabile
            # in JSON e, senza questa conversione, la risposta diventerebbe un 500.
            "details": jsonable_encoder(exc.errors(), custom_encoder={BaseException: str}),
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Eccezione non gestita su %s: %s", request.url.path, exc, exc_info=True)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"error": True, "status_code": 500, "message": "Errore interno del server."},
    )


# ---------------------------------------------------------------------------
# Router HTTP
# ---------------------------------------------------------------------------

app.include_router(health.router)
app.include_router(auth.router)
app.include_router(chats.router)
app.include_router(completions.router)
app.include_router(documents.router)
app.include_router(search.router)
app.include_router(tools.router)
app.include_router(agent.router)
app.include_router(auto_chat.router)
app.include_router(audio.router)
app.include_router(memory.router)
app.include_router(knowledge.router)
app.include_router(studio_digest.router)
app.include_router(workspace_l0.router)
app.include_router(layers_api.router)
app.include_router(generate.router)
app.include_router(files_api.router)
app.include_router(push_api.router)
app.include_router(saved_tools_api.router)
app.include_router(automations_api.router)


# ---------------------------------------------------------------------------
# WebSocket: streaming log in real-time verso la Tab Diagnostica
# ---------------------------------------------------------------------------

@app.websocket("/ws/logs")
async def ws_logs(websocket: WebSocket) -> None:
    """
    Accetta la connessione WebSocket e trasmette tutti i log WARNING+ in real-time.
    Nessuna autenticazione a livello WebSocket: il frontend si connette solo dopo
    il login (il token JWT viene passato come query param 'token' e validato qui).
    """
    from app.core.dependencies import require_auth  # noqa: PLC0415 — import lazy
    from fastapi import HTTPException  # noqa: PLC0415

    token = websocket.query_params.get("token", "")
    try:
        from app.core.security import decode_access_token  # noqa: PLC0415

        decode_access_token(token)
    except Exception:
        await websocket.close(code=4001)
        return

    await websocket.accept()
    broadcaster.add_client(websocket)
    logger.info("Client WebSocket /ws/logs connesso (%s)", websocket.client)
    try:
        while True:
            # Resta in ascolto di messaggi dal client (es. ping/pong o chiusura)
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        broadcaster.remove_client(websocket)
        logger.info("Client WebSocket /ws/logs disconnesso (%s)", websocket.client)


# ---------------------------------------------------------------------------
# Root
# ---------------------------------------------------------------------------

@app.get("/", tags=["Sistema"], summary="Informazioni di base sull'API")
async def root() -> dict:
    return {
        "name": "JARVIS 2.2",
        "status": "running",
        "docs_url": "/docs",
    }
