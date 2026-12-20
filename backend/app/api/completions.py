"""
Endpoint di completamento chat di JARVIS 2.2.

POST /chat/completions  — proxy SSE verso OmniRoute con salvataggio su SQLite
POST /chat/stop         — cancella un task SSE in corso

Il contesto inviato al modello è costruito da app.services.context (prompt di sistema, memoria
di sessione, passaggi dei documenti, ultimi N messaggi). Eventi SSE aggiuntivi (Fase 2):
- {"event": "sources", "sources": [...]}            prima dei token, se la risposta usa documenti;
- {"event": "no_relevant_documents", best_similarity, threshold, catalog_count}  nessun passaggio supera la soglia;
- {"event": "documents_unavailable", "detail": …}   la ricerca nei documenti è guasta: la chat prosegue.
- {"event": "reasoning", "content": "…"}             ragionamento del modello (modelli "reasoning"), separato dalla risposta:
                                                     non entra mai in `content` né nel database.
Se lo stream finisce senza risposta, si ritenta una volta senza streaming; se ancora vuoto, si mostra il ragionamento
(se il modello ha chiuso con `stop`) o una spiegazione. Questi avvisi non vengono rimandati al modello come cronologia.
"""
from __future__ import annotations

import asyncio
import json
import time
import datetime as dt
from collections import deque
from typing import AsyncGenerator

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.documents import get_session_factory
from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.database import get_session
from app.models.database_models import ChatMessage, ChatSession, User
from app.models.schemas import ChatCompletionRequest, ChatStopRequest
from app.services import activity as activity_svc, memory_context
from app.services.memory_compactor import schedule_compaction
from app.services.reflection import schedule_reflection
from app.services.omniroute_compat import explain_omniroute_error, inband_error, omniroute_headers, parse_sse_line
from app.services.reasoning import ReasoningSplitter, reasoning_from_delta, strip_reasoning, transform_chunk
from app.services import chat_documents, chat_images
from app.services.context import load_sources, sanitize_answer
from app.services.context import DOCS_NOTHING_RELEVANT, DOCS_UNAVAILABLE, build_context, dump_sources
from app.services.embeddings import LocalEmbedder, get_embedder
from app.services.qdrant_store import QdrantStore, get_qdrant_store
from app.services.reranker import LocalReranker, get_reranker
from app.services.search import SearchFilters
from app.services import local_tools, retrieval

router = APIRouter(prefix="/chat", tags=["Chat Completions"])
logger = get_logger("completions")

_active_tasks: dict[str, asyncio.Task] = {}


async def _get_or_create_session(
    chat_id: str | None,
    user: User,
    db: AsyncSession,
) -> ChatSession:
    if chat_id:
        result = await db.execute(
            select(ChatSession).where(
                ChatSession.id == chat_id,
                ChatSession.user_id == user.id,
            )
        )
        chat = result.scalars().first()
        if chat is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Sessione chat '{chat_id}' non trovata.",
            )
        return chat
    new_chat = ChatSession(user_id=user.id, title="Nuova Chat")
    db.add(new_chat)
    await db.commit()
    await db.refresh(new_chat)
    logger.info("Creata nuova sessione chat '%s'", new_chat.id)
    return new_chat


async def _persist_messages(
    chat: ChatSession,
    user_content: str,
    assistant_content: str,
    db: AsyncSession,
    sources_json: str | None = None,
    images: list[str] | None = None,
    image_model: str | None = None,
    activity_json: str | None = None,
) -> None:
    now = dt.datetime.now(dt.timezone.utc)
    db.add(ChatMessage(
        chat_id=chat.id, role="user", content=user_content, created_at=now,
        images=chat_images.dump_images(images), image_model=image_model if images else None,
    ))
    db.add(
        ChatMessage(
            chat_id=chat.id, role="assistant", content=assistant_content, created_at=now,
            sources=sources_json, activity=activity_json,
        )
    )
    chat.updated_at = now
    db.add(chat)
    await db.commit()


async def _auto_name_chat(
    chat: ChatSession,
    first_user_message: str,
    db: AsyncSession,
) -> None:
    """
    Genera un titolo via OmniRoute. Fallback locale solo se OmniRoute fallisce.
    """
    if chat.title != "Nuova Chat":
        return

    settings = get_settings()
    title: str | None = None

    prompt = (
        "Genera un titolo brevissimo (massimo 5 parole, senza punteggiatura finale, "
        "senza virgolette) per una conversazione che inizia con: "
        f'"{first_user_message[:200]}"'
    )
    try:
        async with httpx.AsyncClient(
            base_url=settings.OMNIROUTE_BASE_URL,
            timeout=8.0,
            follow_redirects=True,
            headers=omniroute_headers(settings.OMNIROUTE_API_KEY),
        ) as client:
            resp = await client.post(
                "/chat/completions",
                json={
                    "model": "jarvis-worker",
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 20,
                    "stream": False,
                },
            )
            if resp.status_code == 200:
                data = resp.json()
                logger.info(
                    "Auto-naming risposta grezza per chat '%s': %s",
                    chat.id,
                    str(data)[:500],
                )
                candidate = (
                    strip_reasoning(data["choices"][0]["message"]["content"])
                    .strip()
                    .strip('"')
                    .strip("'")
                )
                if candidate:
                    title = candidate[:255]
                    logger.info("Auto-naming via IA per chat '%s': '%s'", chat.id, title)
                else:
                    logger.warning("Auto-naming: candidate vuoto per chat '%s'", chat.id)
            else:
                body_text = resp.text[:300]
                logger.warning(
                    "Auto-naming OmniRoute status %s per chat '%s': %s",
                    resp.status_code, chat.id, body_text,
                )
    except Exception as exc:
        logger.warning("Auto-naming OmniRoute fallito per chat '%s': %s", chat.id, exc)

    # Fallback locale solo se OmniRoute non ha prodotto un titolo
    if not title:
        words = first_user_message.strip().split()
        title = " ".join(words[:6])
        if len(first_user_message.strip()) > len(title):
            title += "…"
        title = title[:255]
        logger.info("Auto-naming fallback locale per chat '%s': '%s'", chat.id, title)

    chat.title = title
    chat.updated_at = dt.datetime.now(dt.timezone.utc)
    db.add(chat)
    await db.commit()


def _empty_answer_message(saw_reasoning: bool, finish_reason: str | None, done_seen: bool) -> str:
    """Spiega all'utente PERCHÉ non è arrivata nessuna risposta, in base a come si è chiuso lo stream."""
    if finish_reason == "length":
        return (
            "⚠️ Il modello ha raggiunto il limite di token (`finish_reason: length`) mentre ragionava, prima di scrivere "
            "la risposta. Alza il limite di token (max_tokens) del modello o della combo in OmniRoute, oppure riprova "
            "con una richiesta più semplice."
        )
    if finish_reason is None and not done_seen:
        return (
            "⚠️ La connessione con OmniRoute si è chiusa a metà, senza segnale di fine"
            + (" (il modello stava ancora ragionando)" if saw_reasoning else "")
            + ". Di solito è un timeout o un errore del provider dietro la combo: controlla i log di OmniRoute e riprova."
        )
    if saw_reasoning:
        return (
            "⚠️ Il modello ha ragionato ma non ha prodotto una risposta"
            + (f" (`finish_reason: {finish_reason}`)" if finish_reason else "")
            + ". Può succedere se il provider dietro la combo taglia l'output a pochi token (su Cloudflare Workers AI "
            "il limite predefinito è 256): controlla `CHAT_MAX_TOKENS` nel `.env`, oppure riprova o scegli un altro modello."
        )
    return "⚠️ Il modello non ha prodotto nessuna risposta. Riprova o scegli un altro modello."


# Messaggi scritti da JARVIS (non dal modello): si mostrano in chat ma non si rimandano al modello come cronologia.
_REASONING_AS_ANSWER_NOTE = (
    "ℹ️ Il modello ha ragionato ma non ha restituito una risposta finale (succede con alcuni provider dietro la combo). "
    "Questo è il suo ragionamento:\n\n"
)
_NOTICE_PREFIXES = (
    "⚠️ Il modello ",
    "⚠️ La connessione con OmniRoute",
    "⚠️ OmniRoute ha risposto",
    "⚠️ **OmniRoute non raggiungibile",
    "⚠️ **Timeout OmniRoute",
    "⚠️ **Errore imprevisto",
    "ℹ️ Il modello ha ragionato ma non ha restituito",
)


def _is_system_notice(content: str) -> bool:
    return content.startswith(_NOTICE_PREFIXES)


def _without_failed_turns(rows: list[ChatMessage]) -> list[ChatMessage]:
    """Toglie dalla cronologia le risposte che sono avvisi di JARVIS e la domanda a cui rispondevano."""
    kept: list[ChatMessage] = []
    for m in rows:
        if m.role == "assistant" and _is_system_notice(m.content or ""):
            if kept and kept[-1].role == "user":
                kept.pop()
            continue
        kept.append(m)
    return kept


async def _fetch_without_streaming(client: httpx.AsyncClient, payload: dict) -> tuple[str, str, str | None, str]:
    """
    Secondo tentativo senza streaming, dopo una risposta vuota.
    Restituisce (risposta, ragionamento, finish_reason, risposta grezza troncata per il log). Non solleva mai eccezioni.
    """
    try:
        resp = await client.post("/chat/completions", json={**payload, "stream": False})
        if resp.status_code != 200:
            return "", "", None, f"status {resp.status_code}: {resp.text[:300]}"
        data = resp.json()
        raw = json.dumps(data, ensure_ascii=False)[:600]
        choice = ((data.get("choices") or [{}])[0]) if isinstance(data, dict) else {}
        message = choice.get("message") or {}
        content = message.get("content") or ""
        if isinstance(content, list):      # formato "a parti" (alcuni provider)
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        splitter = ReasoningSplitter()
        think_a, answer_a = splitter.feed(str(content))
        think_b, answer_b = splitter.flush()
        reasoning = reasoning_from_delta(message) + think_a + think_b
        finish = choice.get("finish_reason")
        return answer_a + answer_b, reasoning, str(finish) if finish else None, raw
    except Exception as exc:
        logger.warning("Secondo tentativo senza streaming fallito: %s: %s", type(exc).__name__, exc)
        return "", "", None, f"errore: {type(exc).__name__}: {exc}"


def _graph_provider(settings, username: str, doc_ids: list[str] | None):
    """Funzione `domanda -> grafo` per il contesto della chat (L2), o None se il grafo non va usato (Kill Switch «Conoscenza»,
    grafo spento, servizi non pronti). Stessi strati e stesse protezioni dell'agente (`retrieval.chat_graph`)."""
    if not (settings.KNOWLEDGE_ENABLED and settings.RETRIEVAL_UNIFIED and settings.RETRIEVAL_RAG_GRAPH):
        return None
    try:
        rt = local_tools.get_tool_runtime()
        if rt.policy.is_blocked("knowledge"):
            return None
        deps = local_tools._retrieval_deps(rt)
    except Exception as exc:  # noqa: BLE001 - il grafo è un di più
        logger.warning("Grafo non disponibile per la chat (%s): %s", type(exc).__name__, exc)
        return None

    async def provide(query: str):
        return await retrieval.chat_graph(owner=username, query=query, settings=settings, deps=deps, doc_ids=doc_ids)

    return provide


async def _stream_from_omniroute(
    chat: ChatSession,
    body: ChatCompletionRequest,
    db: AsyncSession,
    settings,
    user: User,
    store: QdrantStore,
    embedder: LocalEmbedder,
    session_factory: async_sessionmaker[AsyncSession],
    reranker: LocalReranker | None = None,
    images: list[str] | None = None,
) -> AsyncGenerator[str, None]:
    """
    Generatore SSE: proxy verso OmniRoute con gestione errori completa.
    Tutti gli errori di rete vengono trasformati in messaggi SSE leggibili
    invece di crashare l'ASGI con ExceptionGroup.
    """
    # Cronologia della chat (ordinata), nuovi messaggi della richiesta, contesto completo.
    result = await db.execute(
        select(ChatMessage).where(ChatMessage.chat_id == chat.id).order_by(ChatMessage.created_at)
    )
    rows = _without_failed_turns(list(result.scalars().all()))
    # Immagini delle domande passate: si rimandano solo se recenti e già inviate a QUESTO modello (vedi chat_images).
    visible_image_ids = chat_images.history_image_ids(rows, body.model, settings.CHAT_IMAGE_HISTORY)
    history = []
    for m in rows:
        content = strip_reasoning(m.content) if m.role == "assistant" else m.content   # al modello solo la risposta
        entry: dict = {"role": m.role, "content": content, "sources": load_sources(m.sources)}
        if m.role == "user" and m.images:
            if m.id in visible_image_ids:
                entry["images"] = chat_images.load_images(m.images) or []
            else:
                entry["content"] = f"{content}\n{chat_images.HIDDEN_IMAGE_NOTE}"
        history.append(entry)
    new_messages = [{"role": m.role, "content": m.content} for m in body.messages]
    if images:
        # Le immagini accompagnano l'ULTIMO messaggio dell'utente; senza testo si chiede una descrizione.
        last_user = next(m for m in reversed(new_messages) if m["role"] == "user")
        if not last_user["content"].strip():
            last_user["content"] = chat_images.IMAGE_ONLY_PROMPT
        last_user["images"] = images

    # Documenti da consultare. Regola severa: senza documenti scelti (e senza `search_all`) NON si cerca
    # nulla: niente embedding della domanda, niente Qdrant, niente token di contesto.
    request_ids = body.doc_filters.doc_ids if body.doc_filters else None
    if request_ids and chat.selected_doc_ids is None:
        # Prima scelta fatta alla prima domanda (la chat non esiste ancora prima di allora): si salva.
        owned = await chat_documents.owned_documents(db, user.id, request_ids)
        chat.selected_doc_ids = chat_documents.dump_selection([d.id for d in owned])
        db.add(chat)
        await db.commit()
    doc_ids = chat_documents.effective_doc_ids(
        request_ids=request_ids, chat_raw=chat.selected_doc_ids, search_all=body.search_all
    )
    searching = body.use_documents and (doc_ids is None or bool(doc_ids))
    filter_values = body.doc_filters.model_dump() if body.doc_filters else {}
    filter_values["doc_ids"] = doc_ids
    filters = SearchFilters(**filter_values) if any(v is not None for v in filter_values.values()) else None

    user_memory = await memory_context.load_block(user.username, settings)
    built = await build_context(
        db=db,
        user_id=user.id,
        system_prompt=body.system_prompt,
        memory_raw=chat.session_memory,
        history=history,
        new_messages=new_messages,
        settings=settings,
        store=store,
        embedder=embedder,
        use_documents=searching,
        filters=filters,
        min_similarity=body.min_similarity,
        reranker=reranker,
        chat_model=body.model,
        full_document_auto=body.full_document_auto,
        user_memory=user_memory,
        graph_fn=_graph_provider(settings, user.username, doc_ids) if searching else None,
    )
    if searching:
        logger.info("Grafo RAG: %s", (
            "entita=%d relazioni=%d brani=%d" % (len(built.graph["entities"]), len(built.graph["relations"]), len(built.graph["evidence"]))
            if built.graph else "non usato (spento, bloccato, nessuna fonte nel grafo o nulla di pertinente)"))
    if built.graph:
        yield "data: " + json.dumps({
            "event": "graph_context", "entities": len(built.graph["entities"]),
            "relations": len(built.graph["relations"]), "evidence": len(built.graph["evidence"]),
        }) + "\n\n"
    if built.search_queries:
        yield f"data: {json.dumps({'event': 'search_queries', 'queries': built.search_queries})}\n\n"
    if built.full_text is not None:
        ft = built.full_text
        yield "data: " + json.dumps({
            "event": "full_document", "mode": ft.purpose, "files": len({s.doc_id for s in built.sources}),
            "pages": len(built.sources), "last_page": ft.last_page, "total_pages": ft.total_pages,
            "truncated": ft.truncated, "next_page": ft.next_page,
        }) + "\n\n"
    if body.use_documents and not searching:
        yield f"data: {json.dumps({'event': 'documents_skipped', 'reason': 'no_documents_selected'})}\n\n"
    messages_payload = chat_images.to_model_messages(built.messages)
    if built.sources:
        yield f"data: {json.dumps({'event': 'sources', 'sources': [s.to_dict() for s in built.sources]})}\n\n"
    if built.documents_status == DOCS_NOTHING_RELEVANT:
        payload = {"event": "no_relevant_documents", "best_similarity": built.best_similarity, "threshold": built.threshold,
                   "catalog_count": built.catalog_count}
        if built.rerank_min_score is not None:
            payload.update(best_relevance=built.best_relevance, rerank_min_score=built.rerank_min_score)
        yield f"data: {json.dumps(payload)}\n\n"
    if built.documents_status == DOCS_UNAVAILABLE:
        yield f"data: {json.dumps({'event': 'documents_unavailable', 'detail': built.detail})}\n\n"

    last_user_content = next(
        (m.content for m in reversed(body.messages) if m.role == "user"), ""
    )
    if images and not last_user_content.strip():
        last_user_content = chat_images.IMAGE_ONLY_PROMPT   # lo stesso testo visto dal modello

    stream_payload: dict = {"model": body.model, "messages": messages_payload, "stream": True}
    if settings.CHAT_MAX_TOKENS > 0:
        # Senza limite esplicito certi provider tagliano a pochi token (256 su Cloudflare Workers AI).
        stream_payload["max_tokens"] = settings.CHAT_MAX_TOKENS

    collected_response: list[str] = []
    had_error = False
    splitter = ReasoningSplitter()
    saw_reasoning = False
    done_seen = False
    finish_reason: str | None = None
    reasoning_chars = 0
    reasoning_parts: list[str] = []
    chunk_count = 0
    started_at = time.monotonic()
    recent_lines: deque[str] = deque(maxlen=12)     # ultimi chunk grezzi, solo per la diagnosi di risposte vuote

    try:
        async with httpx.AsyncClient(
            base_url=settings.OMNIROUTE_BASE_URL,
            timeout=httpx.Timeout(connect=5.0, read=120.0, write=10.0, pool=5.0),
            follow_redirects=True,
            headers=omniroute_headers(settings.OMNIROUTE_API_KEY),
        ) as client:
            async with client.stream(
                "POST",
                "/chat/completions",
                json=stream_payload,
            ) as response:
                if response.status_code != 200:
                    error_body = await response.aread()
                    logger.error(
                        "OmniRoute ha risposto %s: %s",
                        response.status_code,
                        error_body.decode(errors="replace")[:500],
                    )
                    err = f"⚠️ OmniRoute ha risposto con status `{response.status_code}`."
                    if images:
                        err += (
                            f" Se il modello `{body.model}` non supporta le immagini, scegli un modello con visione "
                            "(ad esempio `jarvis-vision-router`) e riprova."
                        )
                    collected_response.append(err)
                    had_error = True
                    yield f"data: {json.dumps({'choices': [{'delta': {'content': err}}]})}\n\n"
                    yield "data: [DONE]\n\n"
                    return

                async for line in response.aiter_lines():
                    # I keepalive di OmniRoute (ogni ~1,5 s) azzerano il timeout di lettura di httpx: serve un tetto totale.
                    if time.monotonic() - started_at > settings.AGENT_LLM_TOTAL_TIMEOUT_S:
                        raise httpx.ReadTimeout("durata massima della risposta superata")
                    data_str = parse_sse_line(line)
                    if data_str is None:
                        continue
                    recent_lines.append(data_str[:300])
                    if data_str == "[DONE]":
                        done_seen = True
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        yield f"data: {data_str}\n\n"
                        continue
                    if not isinstance(chunk, dict):
                        yield f"data: {data_str}\n\n"
                        continue
                    inband = inband_error(chunk)
                    if inband:  # errore del provider/Scudo arrivato dentro lo stream dopo l'early keepalive
                        err = "⚠️ " + explain_omniroute_error(*inband)
                        collected_response.append(err)
                        had_error = True
                        yield f"data: {json.dumps({'choices': [{'delta': {'content': err}}]})}\n\n"
                        yield "data: [DONE]\n\n"
                        return
                    # Il ragionamento del modello (campo `reasoning_content` o tag <think>) viaggia come evento a parte:
                    # in `content` e nel database resta solo la risposta.
                    chunk_count += 1
                    choices = chunk.get("choices")
                    if isinstance(choices, list) and choices and isinstance(choices[0], dict) and choices[0].get("finish_reason"):
                        finish_reason = str(choices[0]["finish_reason"])
                    forward, answer, reasoning = transform_chunk(chunk, splitter)
                    if reasoning:
                        reasoning_chars += len(reasoning)
                        reasoning_parts.append(reasoning)
                        saw_reasoning = True
                        yield f"data: {json.dumps({'event': 'reasoning', 'content': reasoning})}\n\n"
                    if answer:
                        collected_response.append(answer)
                    if forward is chunk:
                        yield f"data: {data_str}\n\n"
                    elif forward is not None:
                        yield f"data: {json.dumps(forward)}\n\n"

            # Rilascia ciò che il separatore teneva in attesa di un tag completo.
            tail_reasoning, tail_answer = splitter.flush()
            if tail_reasoning:
                reasoning_chars += len(tail_reasoning)
                reasoning_parts.append(tail_reasoning)
                saw_reasoning = True
                yield f"data: {json.dumps({'event': 'reasoning', 'content': tail_reasoning})}\n\n"
            if tail_answer:
                collected_response.append(tail_answer)
                yield f"data: {json.dumps({'choices': [{'delta': {'content': tail_answer}}]})}\n\n"

            # Il modello ha chiuso senza una risposta. Prima si ritenta UNA volta senza streaming (alcune traduzioni
            # di OmniRoute perdono il testo finale solo in streaming); se non basta, si mostra comunque qualcosa di utile.
            if not "".join(collected_response).strip():
                logger.warning(
                    "Risposta vuota dal modello '%s': finish_reason=%s, [DONE] ricevuto=%s, chunk=%d, "
                    "caratteri di ragionamento=%d, durata=%.1fs. Ultimi chunk grezzi di OmniRoute: %s",
                    body.model, finish_reason, done_seen, chunk_count, reasoning_chars, time.monotonic() - started_at,
                    " | ".join(recent_lines),
                )
                recovered = False
                retry_finish: str | None = None
                reasoning_finished = finish_reason == "stop"     # il ragionamento visto è completo solo se lo stream si è chiuso con `stop`
                if finish_reason != "length":      # con "length" un secondo tentativo identico finirebbe allo stesso modo
                    r_answer, r_reasoning, retry_finish, r_raw = await _fetch_without_streaming(client, stream_payload)
                    logger.warning(
                        "Ritento senza streaming il modello '%s': risposta=%d caratteri, ragionamento=%d caratteri, "
                        "finish_reason=%s. Risposta grezza: %s",
                        body.model, len(r_answer.strip()), len(r_reasoning), retry_finish, r_raw,
                    )
                    if r_reasoning and not saw_reasoning:
                        saw_reasoning = True
                        reasoning_finished = retry_finish == "stop"
                        reasoning_parts.append(r_reasoning)
                        yield f"data: {json.dumps({'event': 'reasoning', 'content': r_reasoning})}\n\n"
                    if r_answer.strip():
                        recovered = True
                        done_seen = True
                        collected_response.append(r_answer)
                        yield f"data: {json.dumps({'choices': [{'delta': {'content': r_answer}}]})}\n\n"

                if not recovered:
                    reasoning_text = "".join(reasoning_parts).strip()
                    if reasoning_text and reasoning_finished:
                        # Il modello dichiara di aver finito ma ha scritto tutto come "ragionamento": meglio
                        # mostrare quel testo, con un avviso chiaro, che un messaggio d'errore.
                        err = _REASONING_AS_ANSWER_NOTE + reasoning_text
                    else:
                        err = _empty_answer_message(saw_reasoning, finish_reason, done_seen)
                    collected_response.append(err)
                    had_error = True
                    yield f"data: {json.dumps({'choices': [{'delta': {'content': err}}]})}\n\n"

            if done_seen:
                yield "data: [DONE]\n\n"

    except httpx.ConnectError:
        logger.error(
            "OmniRoute non raggiungibile su %s",
            settings.OMNIROUTE_BASE_URL,
        )
        err = (
            f"⚠️ **OmniRoute non raggiungibile** (`{settings.OMNIROUTE_BASE_URL}`).\n\n"
            "Possibili cause:\n"
            "- OmniRoute non è avviato\n"
            "- L'URL nelle Impostazioni non è corretto\n"
            "- Su Docker usa `host.docker.internal` invece di `localhost`\n\n"
            "Configura l'URL nella tab **Impostazioni** e riprova."
        )
        collected_response.append(err)
        had_error = True
        yield f"data: {json.dumps({'choices': [{'delta': {'content': err}}]})}\n\n"
        yield "data: [DONE]\n\n"

    except httpx.TimeoutException:
        logger.error("Timeout OmniRoute su %s", settings.OMNIROUTE_BASE_URL)
        err = "⚠️ **Timeout OmniRoute**: il modello ha impiegato troppo tempo. Riprova."
        collected_response.append(err)
        had_error = True
        yield f"data: {json.dumps({'choices': [{'delta': {'content': err}}]})}\n\n"
        yield "data: [DONE]\n\n"

    except Exception as exc:
        logger.error("Errore imprevisto streaming: %s", exc, exc_info=True)
        err = f"⚠️ **Errore imprevisto**: {type(exc).__name__}. Controlla i log del backend."
        collected_response.append(err)
        had_error = True
        yield f"data: {json.dumps({'choices': [{'delta': {'content': err}}]})}\n\n"
        yield "data: [DONE]\n\n"

    # Persistenza e auto-naming dopo la chiusura dello stream
    full_response = "".join(collected_response)
    if full_response and not had_error:
        # Nota di provenienza ricopiata o citazioni [N] senza passaggio: non devono finire in cronologia.
        cleaned = sanitize_answer(full_response, {s.n for s in built.sources})
        if cleaned != full_response.strip():
            logger.warning("Risposta ripulita da citazioni/note non valide (fonti=%d)", len(built.sources))
        full_response = cleaned or full_response
    if full_response and last_user_content:
        # Le fonti si salvano solo con una risposta vera, non con un messaggio d'errore.
        sources_json = None if had_error else dump_sources(built.sources)
        await _persist_messages(
            chat, last_user_content, full_response, db, sources_json, images=images, image_model=body.model,
            activity_json=None if had_error else activity_svc.dump_activity(body.route_info, None),
        )
        await _auto_name_chat(chat, last_user_content, db)
        if not had_error:
            # Memoria di sessione: ogni K messaggi nuovi, in background, senza far attendere la chat.
            schedule_compaction(chat.id, settings, session_factory)
            # Memoria a lungo termine: il Reflection Worker propone voci (mai in silenzio), in background.
            schedule_reflection(chat.id, settings, session_factory)


@router.post(
    "/completions",
    summary="Proxy SSE verso OmniRoute con persistenza su SQLite",
    response_class=StreamingResponse,
)
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store),
    embedder: LocalEmbedder = Depends(get_embedder),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    reranker: LocalReranker | None = Depends(get_reranker),
) -> StreamingResponse:
    settings = get_settings()

    result = await db.execute(select(User).where(User.username == username))
    user = result.scalars().first()
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Utente non trovato.")

    images: list[str] = []
    if body.images:
        # Prima di creare la sessione: un'immagine non valida è un errore HTTP chiaro, non un messaggio a metà stream.
        if not any(m.role == "user" for m in body.messages):
            raise HTTPException(status_code=422, detail="Le immagini vanno allegate a un messaggio dell'utente.")
        try:
            images = await asyncio.to_thread(chat_images.normalize_images, body.images, settings)
        except chat_images.ChatImageError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    chat = await _get_or_create_session(body.chat_id, user, db)

    async def event_stream():
        yield f"data: {json.dumps({'chat_id': chat.id, 'event': 'session_ready'})}\n\n"
        try:
            async for chunk in _stream_from_omniroute(
                chat, body, db, settings, user, store, embedder, session_factory, reranker, images=images,
            ):
                if await request.is_disconnected():
                    logger.info("Client disconnesso per chat '%s'", chat.id)
                    break
                yield chunk
        except asyncio.CancelledError:
            logger.info("Stream cancellato per chat '%s'", chat.id)
            yield f"data: {json.dumps({'event': 'stopped'})}\n\n"
        finally:
            _active_tasks.pop(chat.id, None)

    task = asyncio.ensure_future(asyncio.sleep(0))
    _active_tasks[chat.id] = task

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "X-Chat-Id": chat.id,
        },
    )


@router.post(
    "/stop",
    status_code=status.HTTP_200_OK,
    summary="Interrompe un task SSE in corso",
)
async def chat_stop(
    body: ChatStopRequest,
    username: str = Depends(require_auth),
) -> dict:
    task = _active_tasks.get(body.chat_id)
    if task and not task.done():
        task.cancel()
        logger.info("Stop ricevuto per chat '%s'", body.chat_id)
        return {"stopped": True, "chat_id": body.chat_id}
    return {"stopped": False, "chat_id": body.chat_id, "detail": "Nessun task attivo."}


@router.get(
    "/models",
    summary="Recupera la lista modelli disponibili da OmniRoute",
)
async def list_models(
    username: str = Depends(require_auth),
) -> dict:
    """
    Proxy verso GET /models di OmniRoute.
    Restituisce la lista completa di modelli/combo disponibili.
    In caso di errore restituisce una lista minima di fallback.
    """
    settings = get_settings()
    try:
        async with httpx.AsyncClient(
            base_url=settings.OMNIROUTE_BASE_URL,
            timeout=5.0,
            follow_redirects=True,
            headers=omniroute_headers(settings.OMNIROUTE_API_KEY),
        ) as client:
            resp = await client.get("/models")
            if resp.status_code == 200:
                return resp.json()
            logger.warning("OmniRoute /models ha risposto %s", resp.status_code)
    except Exception as exc:
        logger.warning("Impossibile recuperare modelli da OmniRoute: %s", exc)

    # Fallback con modelli minimi se OmniRoute non risponde
    return {
        "object": "list",
        "data": [
            {"id": "auto", "object": "model"},
            {"id": "jarvis-worker", "object": "model"},
        ],
    }
