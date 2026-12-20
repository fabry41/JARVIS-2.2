"""
Endpoint dell'agente (Fase 5, Blocco 5.4).

POST /agent/run   — esegue il ciclo agentico e trasmette gli eventi AG-UI (vedi app.services.agui) via SSE
POST /agent/stop  — interrompe l'esecuzione in corso di una chat
GET  /agent/runs  — esecuzioni attive dell'utente

L'approvazione umana non passa da qui: quando serve, lo stream emette `human_approval_required` e l'esecuzione RESTA
IN ATTESA; il frontend risponde con `POST /tools/approvals/{id}` e lo stream riprende. Senza risposta entro
TERMINAL_APPROVAL_TIMEOUT_S l'azione è negata (AGENT_AWAY_APPROVAL_TIMEOUT_S se nessun client è collegato).

Esecuzione in background (Blocco 11.2, AGENT_BACKGROUND_ENABLED=true): se il client chiude lo stream (iPhone in background) l'esecuzione
CONTINUA; si può riattaccare con GET /agent/runs/{run_id}/events?after=<seq> e, se nessuno guarda, JARVIS avvisa con una notifica
(services/notifier.py). Solo POST /agent/stop annulla. Con AGENT_BACKGROUND_ENABLED=false vale il comportamento storico: stream chiuso =
esecuzione annullata (la richiesta di approvazione pendente si chiude, lo script in corso viene ucciso).
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any, AsyncGenerator

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.completions import _auto_name_chat, _get_or_create_session, _persist_messages, _without_failed_turns
from app.api.documents import get_session_factory
from app.core.config import Settings, get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.database import get_session
from app.models.database_models import ChatMessage, ChatSession, User
from app.services import activity as activity_svc, agui, notifier
from app.services.agent import AgentEngine, AgentError, LlmClient, OmniRouteLlm, RunOutcome
from app.services.fast_path import run_web_fast_path
from app.services.context import build_context
from app.services.local_tools import ToolRuntime, get_tool_runtime
from app.services import memory_context
from app.services.memory_compactor import schedule_compaction
from app.services.reflection import schedule_reflection
from app.services.reasoning import strip_reasoning

router = APIRouter(prefix="/agent", tags=["Agente"])
logger = get_logger("agent_api")


class AgentRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=20000, description="Compito o domanda per l'agente.")
    chat_id: str | None = Field(default=None, max_length=64)
    model: str = Field(default="auto", max_length=200)
    system_prompt: str | None = Field(default=None, max_length=20000)
    # Restringe gli strumenti utilizzabili (nomi del catalogo). None = tutti quelli non bloccati.
    allowed_tools: list[str] | None = Field(default=None, max_length=50)
    # Nomi dei documenti che l'utente ha selezionato nell'interfaccia: l'agente non li vede da solo.
    selected_documents: list[str] | None = Field(default=None, max_length=20)
    # Fonti del grafo (file/cartelle di progetto) scelte nell'interfaccia: titoli per l'avviso, id per la ricerca preventiva.
    selected_sources: list[str] | None = Field(default=None, max_length=20)
    source_ids: list[str] | None = Field(default=None, max_length=20)
    # «Cerca in tutti i grafi»: la ricerca preventiva non ha perimetro.
    search_all_graphs: bool = Field(default=False)
    # Ricerca preventiva sui documenti scelti (Retrieve-Then-Act). None = si fa se ci sono documenti scelti; False = mai.
    pre_retrieval: bool | None = Field(default=None)
    # Rotta decisa dal router (uso interno di /chat/auto): si salva con la risposta per rileggerla dopo.
    route_info: dict | None = Field(default=None)


class AgentStopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chat_id: str = Field(min_length=1, max_length=64)


@dataclass
class ActiveRun:
    run_id: str
    chat_id: str
    username: str
    task: "asyncio.Task[Any] | None" = None
    emitter: "agui.RunEmitter | None" = None


_runs: dict[str, ActiveRun] = {}  # chat_id -> esecuzione attiva (una per chat)

# Esecuzioni finite da poco, rileggibili (Blocco 11.2): run_id -> (emitter, username, istante di chiusura). In memoria, a tempo.
_RECENT_MAX = 30
_recent: dict[str, tuple[agui.RunEmitter, str, float]] = {}


def _retain(emitter: agui.RunEmitter, username: str, keep_s: float) -> None:
    now = time.monotonic()
    for run_id in [r for r, (_, _, t) in _recent.items() if now - t > keep_s]:
        _recent.pop(run_id, None)
    _recent[emitter.run_id] = (emitter, username, now)
    while len(_recent) > _RECENT_MAX:
        _recent.pop(next(iter(_recent)), None)


def _find_run(run_id: str, username: str) -> tuple[agui.RunEmitter, "ActiveRun | None"] | None:
    """Emitter di un'esecuzione attiva o finita da poco; solo se è dell'utente (altrimenti come se non esistesse)."""
    for active in _runs.values():
        if active.run_id == run_id and active.username == username and active.emitter is not None:
            return active.emitter, active
    found = _recent.get(run_id)
    if found is not None and found[1] == username:
        return found[0], None
    return None


def is_user_away(chat_id: str | None) -> bool:
    """True se l'esecuzione di quella chat è viva e nessun client la sta guardando (sonda del broker dei permessi)."""
    active = _runs.get(chat_id or "")
    return bool(active and active.emitter is not None and not active.emitter.closed and active.emitter.attached == 0)


def get_llm_factory():
    """Fabbrica del client LLM (sostituibile nei test)."""
    return lambda settings: OmniRouteLlm(settings)


def selected_sources_note(titles: list[str] | None, all_graphs: bool = False) -> str:
    """Avviso per l'agente sulle fonti del grafo scelte dall'utente (i titoli sono dati: puliti come i nomi dei documenti)."""
    clean = [" ".join(n.split())[:200].replace("«", "").replace("»", "") for n in (titles or []) if n and n.strip()]
    if clean:
        listed = ", ".join(f"«{n}»" for n in clean[:20])
        return (
            "\n\n## Fonti del grafo selezionate dall'utente\n"
            f"Nell'interfaccia l'utente ha scelto queste fonti del grafo: {listed}. Se hai knowledge_search, cerca con sources=[i titoli esatti] "
            "(insieme a documents se ci sono anche documenti scelti): è il perimetro che l'utente vuole, non allargarlo."
        )
    if all_graphs:
        return "\n\n## Ricerca in tutti i grafi\nL'utente ha chiesto di cercare in TUTTI i suoi grafi: se hai knowledge_search, usalo senza restringere a un documento o a una fonte."
    return ""


def selected_documents_note(names: list[str] | None) -> str:
    """Avviso per l'agente sui documenti scelti dall'utente (i nomi sono dati: niente a capo né virgolette che rompano l'elenco)."""
    clean = [" ".join(n.split())[:200].replace("«", "").replace("»", "") for n in (names or []) if n and n.strip()]
    if not clean:
        return ""
    listed = ", ".join(f"«{n}»" for n in clean[:20])
    return (
        "\n\n## Documenti selezionati dall'utente\n"
        f"Nell'interfaccia l'utente ha selezionato: {listed}. Quando parla «del documento», «del file» o «di questo handoff» "
        "si riferisce a questi (scelti nell'interfaccia o nominati nella richiesta). Non sono nel tuo contesto: se hai knowledge_search, "
        "cerca con documents=[il nome]; per leggerli per intero usa handoff_map / source_read (kind=\"auto\" e il NOME del "
        "file); non servono il grafo né una cartella autorizzata."
    )


async def _load_context(
    session_factory: async_sessionmaker[AsyncSession], chat_id: str, user_id: str, message: str,
    system_prompt: str | None, settings: Settings, *, owner: str | None = None,
) -> list[dict[str, Any]]:
    """Messaggi per il modello: prompt di sistema + memoria dell'utente + memoria di sessione + cronologia + nuovo messaggio
    (senza documenti). `owner` è lo username: serve a leggere la memoria operativa."""
    user_memory = await memory_context.load_block(owner, settings) if owner else ""
    async with session_factory() as db:
        chat = await db.get(ChatSession, chat_id)
        if chat is None:
            raise AgentError("chat_not_found", "Chat non trovata.")
        rows = (await db.execute(
            select(ChatMessage).where(ChatMessage.chat_id == chat_id).order_by(ChatMessage.created_at)
        )).scalars().all()
        history = [
            {"role": m.role, "content": strip_reasoning(m.content) if m.role == "assistant" else m.content, "sources": None}
            for m in _without_failed_turns(list(rows))
        ]
        built = await build_context(
            db=db, user_id=user_id, system_prompt=system_prompt, memory_raw=chat.session_memory, history=history,
            new_messages=[{"role": "user", "content": message}], settings=settings, store=None, embedder=None,
            use_documents=False, user_memory=user_memory,
        )
    return [dict(m) for m in built.messages]


async def _persist_result(
    session_factory: async_sessionmaker[AsyncSession], chat_id: str, user_message: str, answer: str, settings: Settings,
    activity_json: str | None = None,
) -> None:
    async with session_factory() as db:
        chat = await db.get(ChatSession, chat_id)
        if chat is None:
            return
        await _persist_messages(chat, user_message, answer, db, activity_json=activity_json)
        await _auto_name_chat(chat, user_message, db)
    schedule_compaction(chat_id, settings, session_factory)
    schedule_reflection(chat_id, settings, session_factory)


async def _run_task(
    *,
    emitter: agui.RunEmitter,
    runtime: ToolRuntime,
    settings: Settings,
    llm: LlmClient,
    session_factory: async_sessionmaker[AsyncSession],
    user_id: str,
    username: str,
    body: AgentRunRequest,
    chat_id: str,
    mode: str = "agent",
) -> RunOutcome | None:
    outcome: RunOutcome | None = None
    try:
        try:
            messages = await _load_context(
                session_factory, chat_id, user_id, body.message, body.system_prompt, settings, owner=username,
            )
        except AgentError as exc:
            emitter.emit(agui.RUN_ERROR, code=exc.code, message=exc.message)
            emitter.emit(agui.RUN_FINISHED, status="failed", steps=0, tool_calls=0, duration_ms=0)
            return None
        async def save(result: RunOutcome) -> None:
            try:
                await _persist_result(
                    session_factory, chat_id, body.message, result.final_text, settings,
                    activity_json=activity_svc.dump_activity(body.route_info, emitter.events),
                )
            except Exception as exc:  # noqa: BLE001 — la risposta è già stata mostrata: si avvisa, non si fallisce
                logger.error("Salvataggio della risposta dell'agente non riuscito: %s", exc, exc_info=True)
                emitter.emit(agui.WARNING, code="persist_failed", message="La risposta non è stata salvata nella cronologia.")

        if mode == "fast_web":  # percorso veloce del router: una lettura web + una chiamata al modello
            outcome = await run_web_fast_path(
                emitter=emitter, runtime=runtime, settings=settings, llm=llm, actor=username, model=body.model,
                messages=messages, question=body.message, on_complete=save,
            )
            return outcome
        note = selected_documents_note(body.selected_documents) + selected_sources_note(body.selected_sources, body.search_all_graphs)
        if note and messages and messages[0].get("role") == "system":
            messages[0]["content"] = f"{messages[0]['content']}{note}"
        elif note:
            messages.insert(0, {"role": "system", "content": note.strip()})
        has_scope = bool(body.selected_documents or body.source_ids)
        wants_pre = body.pre_retrieval if body.pre_retrieval is not None else has_scope
        pre_retrieval = None
        if wants_pre and (has_scope or body.pre_retrieval is True):
            pre_retrieval = {"query": " ".join(body.message.split())[:500], "documents": [d for d in (body.selected_documents or []) if d][:10]}
            if body.source_ids:
                pre_retrieval["sources"] = [i for i in body.source_ids if i][:10]
        engine = AgentEngine(runtime, settings, llm)
        outcome = await engine.run(
            emitter=emitter, actor=username, model=body.model, messages=messages, allowed_tools=body.allowed_tools,
            on_complete=save, pre_retrieval=pre_retrieval,
        )
        return outcome
    except asyncio.CancelledError:
        emitter.emit(agui.RUN_FINISHED, status="stopped", steps=0, tool_calls=0, duration_ms=0)  # no-op se già emesso
        return outcome
    except Exception as exc:  # noqa: BLE001 — l'utente non vede mai una traccia interna
        logger.error("Errore inatteso nell'esecuzione dell'agente: %s", exc, exc_info=True)
        emitter.emit(agui.RUN_ERROR, code="internal_error", message="Errore interno dell'agente. Controlla i log del backend.")
        emitter.emit(agui.RUN_FINISHED, status="failed", steps=0, tool_calls=0, duration_ms=0)
        return outcome
    finally:
        try:
            await llm.aclose()
        except Exception:  # noqa: BLE001
            pass
        _runs.pop(chat_id, None)
        emitter.close()
        _retain(emitter, username, settings.AGENT_RUN_RETAIN_S)


@router.post("/run", summary="Esegue l'agente e trasmette gli eventi AG-UI (SSE)", response_class=StreamingResponse)
async def agent_run(
    body: AgentRunRequest,
    request: Request,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    runtime: ToolRuntime = Depends(get_tool_runtime),
    llm_factory=Depends(get_llm_factory),
) -> StreamingResponse:
    return await start_run(body, request, username, db, session_factory, runtime, llm_factory, mode="agent")


async def start_run(
    body: AgentRunRequest,
    request: Request,
    username: str,
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    runtime: ToolRuntime,
    llm_factory,
    *,
    mode: str = "agent",
) -> StreamingResponse:
    """Avvia un'esecuzione (agente completo o percorso veloce web) e restituisce lo stream AG-UI.
    Usata da /agent/run e dal dispatcher /chat/auto."""
    settings = get_settings()
    user = (await db.execute(select(User).where(User.username == username))).scalars().first()
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Utente non trovato.")
    if len(_runs) >= settings.AGENT_MAX_CONCURRENT_RUNS:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Troppe esecuzioni dell'agente in corso.")
    chat = await _get_or_create_session(body.chat_id, user, db)
    if chat.id in _runs:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Un'esecuzione dell'agente è già in corso per questa chat.")

    run_id = uuid.uuid4().hex[:12]
    emitter = agui.RunEmitter(run_id, chat.id)
    active = ActiveRun(run_id=run_id, chat_id=chat.id, username=username, emitter=emitter)
    _runs[chat.id] = active
    try:
        llm = llm_factory(settings)
    except Exception:
        _runs.pop(chat.id, None)
        raise
    # Il lettore si registra SUBITO (prima che il task parta): nessun evento iniziale va perso.
    sub = emitter.subscribe()
    if settings.AGENT_BACKGROUND_ENABLED:
        # Permessi: se l'utente è via l'attesa si allunga; e se nessuno guarda, un avviso (se c'è un canale registrato).
        runtime.approvals.away_probe = is_user_away
        runtime.approvals.away_timeout_s = float(settings.AGENT_AWAY_APPROVAL_TIMEOUT_S)
        title = chat.title if chat.title and chat.title != "Nuova Chat" else None
        emitter.listeners.append(notifier.listener_for_run(username, chat.id, lambda: emitter.attached, lambda: title))
    active.task = asyncio.create_task(_run_task(
        emitter=emitter, runtime=runtime, settings=settings, llm=llm, session_factory=session_factory,
        user_id=user.id, username=username, body=body, chat_id=chat.id, mode=mode,
    ))

    async def stream() -> AsyncGenerator[str, None]:
        yield agui.encode_sse({"event": "session_ready", "chat_id": chat.id, "run_id": run_id})
        try:
            async for chunk in _pump(sub, request, settings):
                yield chunk
        finally:
            emitter.unsubscribe(sub)
            # Client andato via. In background l'esecuzione prosegue; altrimenti (comportamento storico) si annulla.
            if not settings.AGENT_BACKGROUND_ENABLED and active.task is not None and not active.task.done():
                active.task.cancel()

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Chat-Id": chat.id, "X-Run-Id": run_id},
    )


class RunRefused(Exception):
    """L'esecuzione non può partire adesso (troppe in corso, utente sconosciuto…)."""


async def launch_headless_run(
    *,
    message: str,
    username: str,
    model: str = "auto",
    title: str | None = None,
    allowed_tools: list[str] | None = None,
    selected_documents: list[str] | None = None,
    automation_name: str | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    runtime: ToolRuntime | None = None,
    llm_factory=None,
) -> ActiveRun:
    """Avvia l'agente SENZA pagina collegata (automazioni, Blocco 12.2): nuova chat, stesso motore, stessi permessi.
    Nessuno guarda, quindi un permesso richiesto aspetta (AGENT_AWAY_APPROVAL_TIMEOUT_S) e arriva una notifica."""
    from app.database import async_session_factory

    settings = get_settings()
    session_factory = session_factory or async_session_factory
    runtime = runtime or get_tool_runtime()
    llm_factory = llm_factory or get_llm_factory()
    if len(_runs) >= settings.AGENT_MAX_CONCURRENT_RUNS:
        raise RunRefused("Troppe esecuzioni dell'agente in corso.")
    async with session_factory() as db:
        user = (await db.execute(select(User).where(User.username == username))).scalars().first()
        if user is None:
            raise RunRefused("Utente non trovato.")
        chat = await _get_or_create_session(None, user, db)
        if title:
            chat.title = title[:120]
            db.add(chat)
            await db.commit()
        chat_id, user_id = chat.id, user.id
    body = AgentRunRequest(message=message, model=model, allowed_tools=allowed_tools, selected_documents=selected_documents)
    run_id = uuid.uuid4().hex[:12]
    emitter = agui.RunEmitter(run_id, chat_id)
    active = ActiveRun(run_id=run_id, chat_id=chat_id, username=username, emitter=emitter)
    _runs[chat_id] = active
    try:
        llm = llm_factory(settings)
    except Exception:
        _runs.pop(chat_id, None)
        raise
    runtime.approvals.away_probe = is_user_away
    runtime.approvals.away_timeout_s = float(settings.AGENT_AWAY_APPROVAL_TIMEOUT_S)

    def on_event(event: dict[str, Any]) -> None:
        if event.get("event") == "human_approval_required" and emitter.attached == 0:
            notifier.notify(notifier.Notification(
                username, notifier.KIND_APPROVAL, "JARVIS ha bisogno del tuo permesso",
                f"L'automazione «{automation_name or 'senza nome'}» aspetta una tua decisione. Apri JARVIS per approvare o rifiutare.",
                chat_id, tag=f"approval-{chat_id}",
            ))

    emitter.listeners.append(on_event)
    active.task = asyncio.create_task(_run_task(
        emitter=emitter, runtime=runtime, settings=settings, llm=llm, session_factory=session_factory,
        user_id=user_id, username=username, body=body, chat_id=chat_id, mode="agent",
    ))
    return active


async def _pump(sub: "asyncio.Queue[dict[str, Any] | None]", request: Request, settings: Settings) -> AsyncGenerator[str, None]:
    """Svuota la coda di un lettore verso SSE; ogni AGENT_KEEPALIVE_S senza eventi manda un commento (e controlla la disconnessione)."""
    while True:
        try:
            event = await asyncio.wait_for(sub.get(), timeout=settings.AGENT_KEEPALIVE_S)
        except asyncio.TimeoutError:
            if await request.is_disconnected():
                return
            yield agui.KEEPALIVE  # le attese di approvazione possono durare minuti
            continue
        if event is None:
            return
        yield agui.encode_sse(event)


@router.get("/runs/{run_id}/events", summary="Riattacca lo stream di un'esecuzione (dopo una disconnessione)", response_class=StreamingResponse)
async def agent_run_events(
    run_id: str,
    request: Request,
    after: int = Query(default=0, ge=0, description="Ultimo `seq` già ricevuto: si rigiocano solo gli eventi successivi."),
    username: str = Depends(require_auth),
) -> StreamingResponse:
    """Rilegge gli eventi persistenti di un'esecuzione (attiva o finita da poco) con `seq > after`, poi segue quelli nuovi.
    Gli eventi effimeri (token, output dal vivo) non si rigiocano: la risposta finale arriva comunque nel `message`."""
    found = _find_run(run_id, username)
    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Esecuzione non trovata o troppo vecchia.")
    emitter, active = found
    settings = get_settings()
    sub = emitter.subscribe(after)

    async def stream() -> AsyncGenerator[str, None]:
        yield agui.encode_sse({
            "event": "reattached", "run_id": run_id, "chat_id": emitter.chat_id, "after": after, "finished": emitter.closed,
        })
        try:
            async for chunk in _pump(sub, request, settings):
                yield chunk
        finally:
            emitter.unsubscribe(sub)   # riattaccarsi non annulla né ferma nulla: solo l'unico stop esplicito lo fa

    return StreamingResponse(
        stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Chat-Id": emitter.chat_id, "X-Run-Id": run_id},
    )


@router.post("/stop", summary="Interrompe l'esecuzione dell'agente di una chat")
async def agent_stop(body: AgentStopRequest, username: str = Depends(require_auth)) -> dict[str, Any]:
    active = _runs.get(body.chat_id)
    if active is None or active.username != username or active.task is None or active.task.done():
        return {"stopped": False, "chat_id": body.chat_id, "detail": "Nessuna esecuzione attiva."}
    active.task.cancel()
    logger.info("Stop dell'agente richiesto per la chat '%s'", body.chat_id)
    return {"stopped": True, "chat_id": body.chat_id, "run_id": active.run_id}


@router.get("/runs", summary="Esecuzioni dell'agente attive")
async def agent_runs(username: str = Depends(require_auth), runtime: ToolRuntime = Depends(get_tool_runtime)) -> dict[str, Any]:
    waiting = {a.get("chat_id") for a in runtime.approvals.pending()}
    return {"runs": [
        {
            "run_id": r.run_id, "chat_id": r.chat_id,
            "attached": r.emitter.attached if r.emitter is not None else 0,
            "last_seq": r.emitter.events[-1]["seq"] if r.emitter is not None and r.emitter.events else 0,
            "waiting_approval": r.chat_id in waiting,
        }
        for r in _runs.values() if r.username == username and r.task is not None and not r.task.done()
    ]}


async def shutdown_agent_runs() -> None:
    """Annulla le esecuzioni ancora in corso (arresto dell'applicazione) e ne attende la chiusura."""
    tasks = [r.task for r in list(_runs.values()) if r.task is not None and not r.task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
