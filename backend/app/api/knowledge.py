"""
API del grafo della conoscenza (Fase 7.1).

GET    /knowledge/status                 — stato generale: abilitato, modello, contatori, job in corso, limiti
POST   /knowledge/estimate               — STIMA del costo di indicizzare una fonte (nessuna richiesta al modello)
POST   /knowledge/index                  — avvia l'indicizzazione in background: richiede `consent=true` e `max_calls`
                                           (il tetto di richieste approvato, almeno la stima) → 202 con la fonte
GET    /knowledge/sources                — fonti indicizzate dell'utente con stato, avanzamento e costi reali
GET    /knowledge/sources/{id}           — dettaglio + entità più citate
POST   /knowledge/sources/{id}/cancel    — annulla l'indicizzazione in corso (il grafo esistente resta com'è)
DELETE /knowledge/sources/{id}           — elimina la fonte e il suo contributo al grafo
GET    /knowledge/entities               — entità dell'utente (filtro `q` sul nome), le più citate per prime
GET    /knowledge/graph                  — sottografo da disegnare (nodi + archi), di tutto il grafo o di una fonte (Blocco 7.5)
GET    /knowledge/browse                 — esplora le cartelle autorizzate (senza `path`: l'elenco delle radici); per scegliere file/cartelle
POST   /knowledge/search                 — ricerca semantica + multi-hop nel grafo (Blocco 7.3; Kill Switch «knowledge» → 423)
GET    /knowledge/vectors                — stato dell'indice vettoriale (Qdrant) rispetto al grafo
POST   /knowledge/vectors/sync           — (ri)costruisce l'indice vettoriale in background (embedding locale, nessun costo)

Il costo si dichiara sempre prima: nessuna indicizzazione parte senza consenso esplicito e senza un tetto di richieste
(blueprint: costi API sotto controllo). Tutti gli endpoint richiedono JWT; il grafo è per utente (altrui = 404).
Fonti: `document` (id di un documento caricato, Blocco 7.1) e `workspace` (Blocco 7.2: percorso di un file o di una
cartella DENTRO l'allowlist dei tool, con il Kill Switch FileSystem sbloccato → altrimenti 423). Una cartella è un LOTTO:
un solo consenso e un solo tetto di richieste, file in sequenza, quelli con lo stesso hash dell'ultima indicizzazione
completa non partono (costo zero); `remove_missing=true` toglie dal grafo i file spariti dal disco.
Nota privacy: il testo dei file va al modello di OmniRoute (cloud) — è ciò che il consenso autorizza.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.database import get_session
from app.knowledge_db import get_knowledge_session, get_knowledge_session_factory
from app.models.database_models import DOC_STATUS_INDEXED, Document, User
from app.models.knowledge_models import KIND_DOCUMENT, KIND_WORKSPACE, STATUS_INDEXING, KgSource
from app.services import kg_indexer, kg_retrieve, kg_store, kg_vectors, kg_workspace, path_map
from app.services.kg_indexer import SourceError
from app.services.local_tools import get_tool_runtime
from app.services.qdrant_store import QdrantStore, get_qdrant_store
from app.services.tool_policy import ToolPolicy

router = APIRouter(prefix="/knowledge", tags=["Grafo della conoscenza"])
logger = get_logger("knowledge_api")

# Riferimenti forti ai task: senza, l'event loop potrebbe garbage-collectarli a metà lavoro.
_BACKGROUND: set[asyncio.Task] = set()


# ------------------------------------------------------------------------------------------- schemi

class SourceRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["document", "workspace"]
    ref: str = Field(min_length=1, max_length=1024, description="id del documento, oppure percorso POSIX di un file/cartella del workspace")

    @field_validator("ref")
    @classmethod
    def _pc_path(cls, v: str) -> str:
        return path_map.to_container(v, get_settings().WORKSPACE_PATH_MAP)


class IndexRequest(SourceRef):
    consent: bool = Field(default=False, description="Consenso esplicito alla spesa di richieste al modello.")
    max_calls: int = Field(ge=1, le=100000, description="Tetto di richieste approvato (almeno la stima).")
    remove_missing: bool = Field(default=False, description="Solo workspace: toglie dal grafo i file non più presenti sul disco.")


class SourceOut(BaseModel):
    id: str
    kind: str
    ref: str
    title: str
    status: str
    detail: str | None
    model: str | None
    segments_total: int
    segments_done: int
    segments_failed: int
    llm_calls: int
    cached_segments: int
    tokens_in: int
    tokens_out: int
    consent_max_calls: int
    entity_count: int
    relation_count: int
    has_graph: bool
    created_at: str
    updated_at: str
    started_at: str | None
    finished_at: str | None


class EntityOut(BaseModel):
    id: str
    name: str
    type: str
    mentions: int
    description: str


class SourceDetailOut(SourceOut):
    top_entities: list[EntityOut]


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _source_out(source: KgSource) -> dict:
    return {
        "id": source.id, "kind": source.kind, "ref": source.ref, "title": source.title, "status": source.status,
        "detail": source.detail, "model": source.model, "segments_total": source.segments_total,
        "segments_done": source.segments_done, "segments_failed": source.segments_failed,
        "llm_calls": source.llm_calls, "cached_segments": source.cached_segments, "tokens_in": source.tokens_in,
        "tokens_out": source.tokens_out, "consent_max_calls": source.consent_max_calls,
        "entity_count": source.entity_count, "relation_count": source.relation_count,
        "has_graph": source.content_hash is not None and source.entity_count > 0,
        "created_at": _iso(source.created_at), "updated_at": _iso(source.updated_at),
        "started_at": _iso(source.started_at), "finished_at": _iso(source.finished_at),
    }


FS_BLOCKED_MESSAGE = (
    "Il Kill Switch FileSystem è attivo: sbloccalo dalla vista Progetti per indicizzare file locali "
    "(il contenuto dei file non lascia la macchina finché è bloccato)."
)


def get_policy() -> ToolPolicy:
    """Policy dei tool (allowlist + Kill Switch) condivisa con l'agente. Sostituibile nei test."""
    return get_tool_runtime().policy


def get_vectors() -> kg_vectors.KnowledgeVectors:
    """Qdrant + embedder del grafo (Blocco 7.3). Sostituibile nei test."""
    return kg_vectors.get_knowledge_vectors()


KNOWLEDGE_BLOCKED_MESSAGE = "Il Kill Switch «Conoscenza» è attivo: la ricerca nel grafo è bloccata. Sbloccalo da Progetti → Kill Switch."


def _require_knowledge(policy: ToolPolicy) -> None:
    if policy.is_blocked("knowledge"):
        raise HTTPException(status_code=423, detail=KNOWLEDGE_BLOCKED_MESSAGE)


def _require_filesystem(policy: ToolPolicy) -> None:
    if policy.is_blocked("filesystem"):
        raise HTTPException(status_code=423, detail=FS_BLOCKED_MESSAGE)


def _fs_guard(policy: ToolPolicy):
    return lambda: FS_BLOCKED_MESSAGE if policy.is_blocked("filesystem") else None


async def _analyze_workspace(body: SourceRef, username: str, policy: ToolPolicy, kfactory) -> kg_workspace.FolderAnalysis:
    _require_filesystem(policy)
    try:
        return await kg_workspace.analyze(policy, body.ref, get_settings(), kfactory, username)
    except SourceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


def _file_out(f: kg_workspace.FileAnalysis) -> dict:
    return {
        "path": f.path, "title": f.title, "state": f.state, "segments": f.segments, "cached_segments": f.cached_segments,
        "calls": f.calls, "tokens_in": f.tokens_in, "tokens_out": f.tokens_out, "source_id": f.source_id,
    }


def _workspace_report(analysis: kg_workspace.FolderAnalysis, username: str) -> dict:
    settings = get_settings()
    to_index = analysis.to_index
    return {
        "kind": KIND_WORKSPACE, "path": analysis.scan.target, "is_dir": analysis.scan.is_dir,
        "title": os.path.basename(analysis.scan.target.rstrip("/")) or analysis.scan.target,
        "files": [_file_out(f) for f in analysis.files], "to_index": len(to_index),
        "unchanged": len(analysis.files) - len(to_index), "skipped": analysis.skipped,
        "too_large": analysis.too_large, "truncated": analysis.scan.truncated, "missing": analysis.missing,
        "running": any(kg_indexer.is_running(kg_indexer.job_key(username, KIND_WORKSPACE, f.path)) for f in analysis.files),
        **analysis.totals(settings),
    }


def _require_enabled() -> None:
    if not get_settings().KNOWLEDGE_ENABLED:
        raise HTTPException(status_code=503, detail="Il grafo della conoscenza è disattivato (KNOWLEDGE_ENABLED=false).")


async def _owned_document(db: AsyncSession, username: str, doc_id: str) -> Document:
    user = (await db.execute(select(User).where(User.username == username))).scalars().first()
    if user is None:
        raise HTTPException(status_code=401, detail="Utente non trovato.")
    doc = await db.get(Document, doc_id)
    if doc is None or doc.user_id != user.id:
        raise HTTPException(status_code=404, detail="Documento non trovato.")
    if doc.status != DOC_STATUS_INDEXED:
        raise HTTPException(status_code=409, detail=f"«{doc.filename}» non è ancora consultabile: attendi l'indicizzazione.")
    return doc


async def _plan(body: SourceRef, username: str, db: AsyncSession, store: QdrantStore, factory) -> kg_indexer.SourcePlan:
    doc = await _owned_document(db, username, body.ref)
    try:
        return await kg_indexer.prepare_document(doc, store, get_settings(), factory)
    except SourceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


# ------------------------------------------------------------------------------------------ endpoint

@router.get("/status")
async def knowledge_status(
    username: str = Depends(require_auth), kdb: AsyncSession = Depends(get_knowledge_session),
) -> dict:
    settings = get_settings()
    data = await kg_store.stats(kdb, username) if settings.KNOWLEDGE_ENABLED else {}
    return {
        "enabled": settings.KNOWLEDGE_ENABLED, "model": settings.KG_EXTRACT_MODEL,
        "running_jobs": kg_indexer.running_count(), "max_concurrent_jobs": settings.KG_MAX_CONCURRENT_JOBS,
        "segment_chars": settings.KG_SEGMENT_CHARS, "max_segments_per_source": settings.KG_MAX_SEGMENTS_PER_SOURCE,
        "vectors_enabled": settings.KG_VECTORS_ENABLED,
        **data,
    }


@router.post("/estimate")
async def estimate(
    body: SourceRef,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store),
    kfactory: async_sessionmaker[AsyncSession] = Depends(get_knowledge_session_factory),
    kdb: AsyncSession = Depends(get_knowledge_session),
    policy: ToolPolicy = Depends(get_policy),
) -> dict:
    """Costo dell'indicizzazione PRIMA di farla: richieste, token stimati, segmenti già in cache (gratis).
    Per `workspace` elenca anche i file (nuovo / modificato / invariato) e ciò che si salta."""
    _require_enabled()
    if body.kind == "workspace":
        return _workspace_report(await _analyze_workspace(body, username, policy, kfactory), username)
    plan = await _plan(body, username, db, store, kfactory)
    existing = await kg_store.get_source_by_ref(kdb, username, plan.kind, plan.ref)
    data = plan.estimate(get_settings())
    data["already_indexed"] = bool(existing and existing.status != STATUS_INDEXING and existing.content_hash is not None)
    data["up_to_date"] = bool(existing and existing.status == "ready" and existing.content_hash == plan.content_hash)
    data["running"] = kg_indexer.is_running(kg_indexer.job_key(username, plan.kind, plan.ref))
    data.pop("content_hash", None)
    return data


@router.post("/index", status_code=status.HTTP_202_ACCEPTED, response_model=None)
async def index_source(
    body: IndexRequest,
    username: str = Depends(require_auth),
    db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store),
    kfactory: async_sessionmaker[AsyncSession] = Depends(get_knowledge_session_factory),
    policy: ToolPolicy = Depends(get_policy),
) -> dict | JSONResponse:
    """Avvia l'indicizzazione in background. Senza `consent=true` → 400; `max_calls` sotto la stima → 409."""
    _require_enabled()
    settings = get_settings()
    if not body.consent:
        raise HTTPException(
            status_code=400,
            detail="Serve il consenso esplicito (consent=true): l'estrazione del grafo usa richieste al modello "
                   "(vedi POST /knowledge/estimate per il costo).",
        )
    if body.kind == "workspace":
        return await _index_workspace(body, username, policy, kfactory, settings)
    if body.remove_missing:
        raise HTTPException(status_code=422, detail="remove_missing vale solo per le fonti workspace.")
    plan = await _plan(body, username, db, store, kfactory)
    needed = plan.estimate(settings)["calls_estimate"]
    if body.max_calls < needed:
        raise HTTPException(
            status_code=409,
            detail=f"Il tetto approvato ({body.max_calls} richieste) è sotto la stima attuale ({needed}). "
                   "Rifai la stima e conferma di nuovo.",
        )
    key = kg_indexer.job_key(username, plan.kind, plan.ref)
    refusal = kg_indexer.claim(key, settings)
    if refusal:
        raise HTTPException(status_code=409, detail=refusal)
    try:
        async with kfactory() as kdb:
            source = await kg_store.begin_indexing(
                kdb, owner=username, kind=plan.kind, ref=plan.ref, title=plan.title, model=settings.KG_EXTRACT_MODEL,
                segments_total=len(plan.segments), consent_max_calls=body.max_calls,
            )
    except BaseException:
        kg_indexer.release(key)
        raise
    task = asyncio.ensure_future(kg_indexer.run_job(
        source_id=source.id, key=key, plan=plan, settings=settings, factory=kfactory, max_calls=body.max_calls,
    ))
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    kg_indexer.register_task(key, task)
    return _source_out(source)


async def _index_workspace(body: IndexRequest, username: str, policy: ToolPolicy, kfactory, settings) -> dict | JSONResponse:
    analysis = await _analyze_workspace(body, username, policy, kfactory)
    report = _workspace_report(analysis, username)
    todo = analysis.to_index
    if body.max_calls < report["calls_estimate"]:
        raise HTTPException(
            status_code=409,
            detail=f"Il tetto approvato ({body.max_calls} richieste) è sotto la stima attuale ({report['calls_estimate']}). "
                   "Rifai la stima e conferma di nuovo.",
        )
    members = [kg_indexer.job_key(username, KIND_WORKSPACE, f.path) for f in todo]
    stale = [m for m in analysis.missing if body.remove_missing]
    if any(kg_indexer.is_running(kg_indexer.job_key(username, KIND_WORKSPACE, ref)) for ref in stale):
        raise HTTPException(status_code=409, detail="Un file da rimuovere è in indicizzazione: annulla prima il lavoro.")
    batch_key = kg_indexer.job_key(username, "batch", str(uuid.uuid4()))
    if todo:
        refusal = kg_indexer.claim(batch_key, settings, members)
        if refusal:
            raise HTTPException(status_code=409, detail=refusal)
    removed = 0
    sources: list[dict] = []
    try:
        async with kfactory() as kdb:
            for ref in stale:
                source = await kg_store.get_source_by_ref(kdb, username, KIND_WORKSPACE, ref)
                if source is not None and await kg_store.delete_source(kdb, source.id):
                    removed += 1
            items = []
            for f in todo:
                source = await kg_store.begin_indexing(
                    kdb, owner=username, kind=KIND_WORKSPACE, ref=f.path, title=f.title, model=settings.KG_EXTRACT_MODEL,
                    segments_total=f.segments, consent_max_calls=body.max_calls, status="pending",
                )
                sources.append(_source_out(source))
                items.append(kg_indexer.BatchItem(
                    source_id=source.id, key=kg_indexer.job_key(username, KIND_WORKSPACE, f.path), title=f.title,
                    load=lambda path=f.path: kg_workspace.prepare_file(policy, path, settings, kfactory),
                ))
    except BaseException:
        if todo:
            kg_indexer.release(batch_key)
        raise
    if removed:
        await kg_vectors.sync_best_effort(username, settings, kfactory)
    summary = {"started": bool(todo), "to_index": len(todo), "unchanged": report["unchanged"], "removed": removed, "sources": sources}
    if not todo:
        return JSONResponse(status_code=200, content=summary)
    task = asyncio.ensure_future(kg_indexer.run_batch(
        batch_key=batch_key, items=items, settings=settings, factory=kfactory, max_calls=body.max_calls, guard=_fs_guard(policy),
    ))
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    kg_indexer.register_task(batch_key, task)
    return JSONResponse(status_code=202, content=summary)


@router.get("/sources", response_model=list[SourceOut])
async def list_sources(
    username: str = Depends(require_auth), kdb: AsyncSession = Depends(get_knowledge_session),
) -> list[dict]:
    return [_source_out(s) for s in await kg_store.list_sources(kdb, username)]


@router.get("/sources/{source_id}", response_model=SourceDetailOut)
async def get_source(
    source_id: str, username: str = Depends(require_auth), kdb: AsyncSession = Depends(get_knowledge_session),
) -> dict:
    source = await kg_store.get_source(kdb, username, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Fonte non trovata.")
    top = await kg_store.top_entities_for_source(kdb, username, source.id)
    return {**_source_out(source), "top_entities": [vars(e) for e in top]}


@router.post("/sources/{source_id}/cancel", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_source(
    source_id: str, username: str = Depends(require_auth), kdb: AsyncSession = Depends(get_knowledge_session),
) -> Response:
    source = await kg_store.get_source(kdb, username, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Fonte non trovata.")
    if not kg_indexer.cancel(kg_indexer.job_key(source.owner, source.kind, source.ref)):
        raise HTTPException(status_code=409, detail="Nessuna indicizzazione in corso per questa fonte.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_source(
    source_id: str, username: str = Depends(require_auth), kdb: AsyncSession = Depends(get_knowledge_session),
) -> Response:
    source = await kg_store.get_source(kdb, username, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Fonte non trovata.")
    if kg_indexer.is_running(kg_indexer.job_key(source.owner, source.kind, source.ref)):
        raise HTTPException(status_code=409, detail="L'indicizzazione è in corso: annullala prima di eliminare la fonte.")
    await kg_store.delete_source(kdb, source.id)
    await kg_vectors.sync_best_effort(username, get_settings(), get_knowledge_session_factory())
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/entities", response_model=list[EntityOut])
async def list_entities(
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    username: str = Depends(require_auth),
    kdb: AsyncSession = Depends(get_knowledge_session),
) -> list[dict]:
    return [vars(e) for e in await kg_store.search_entities(kdb, username, q, limit)]


# ------------------------------------------------------------------------- ricerca e vettori (7.3)

class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=2, max_length=500)
    mode: Literal["hybrid", "local", "global"] = "hybrid"
    hops: int | None = Field(default=None, ge=0, le=3)
    source_id: str | None = Field(default=None, min_length=1, max_length=200, description="Limita la ricerca a UNA fonte (id o titolo).")


@router.get("/graph")
async def graph(
    source_id: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=60, ge=1, le=300),
    username: str = Depends(require_auth),
    kdb: AsyncSession = Depends(get_knowledge_session),
) -> dict:
    """Le entità più citate e le relazioni fra loro, per il disegno del grafo. Non passa dal Kill Switch «Conoscenza»:
    è la vista dell'utente sui propri dati (come l'elenco delle entità), non una lettura dell'agente."""
    if source_id and await kg_store.get_source(kdb, username, source_id) is None:
        raise HTTPException(status_code=404, detail="Fonte non trovata.")
    return await kg_store.graph_snapshot(kdb, username, source_id=source_id, limit=limit)


@router.post("/search")
async def search_graph(
    body: SearchRequest,
    username: str = Depends(require_auth),
    policy: ToolPolicy = Depends(get_policy),
    vectors: kg_vectors.KnowledgeVectors = Depends(get_vectors),
    kfactory=Depends(get_knowledge_session_factory),
) -> dict:
    """Lo stesso retrieval dello strumento `lightrag_search` (stesse regole di taint), senza il tetto dell'agente."""
    _require_enabled()
    _require_knowledge(policy)
    settings = get_settings()
    try:
        source = await kg_retrieve.resolve_source(username, body.source_id, kfactory) if body.source_id else None
        result = await kg_retrieve.search(
            username, body.query, mode=body.mode, hops=body.hops, settings=settings, factory=kfactory,
            vectors=vectors if settings.KG_VECTORS_ENABLED else None, source_id=source.id if source else None,
        )
    except kg_retrieve.SourceNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return kg_retrieve.fit_budget(result, settings.AGENT_RESULT_MAX_CHARS * 8)


@router.get("/vectors")
async def vectors_status(
    username: str = Depends(require_auth),
    vectors: kg_vectors.KnowledgeVectors = Depends(get_vectors),
    kdb: AsyncSession = Depends(get_knowledge_session),
) -> dict:
    _require_enabled()
    settings = get_settings()
    state = kg_vectors.STATE.get(username) or kg_vectors.SyncState()
    graph = await kg_store.stats(kdb, username)
    indexed: dict | None = None
    error = state.last_error
    if settings.KG_VECTORS_ENABLED:
        try:
            indexed = await vectors.store.count(username)
        except Exception as exc:  # noqa: BLE001 - Qdrant giù: lo stato lo dichiara, non fallisce
            error = error or f"Qdrant non raggiungibile ({type(exc).__name__})."
    return {
        "enabled": settings.KG_VECTORS_ENABLED, "syncing": state.running,
        "graph": {"entities": graph.get("entities", 0), "relations": graph.get("relations", 0)},
        "indexed": indexed,
        "up_to_date": bool(indexed) and indexed.get("entity") == graph.get("entities", 0) and indexed.get("relation") == graph.get("relations", 0),
        "last_report": state.last_report, "last_error": error,
    }


@router.post("/vectors/sync", status_code=status.HTTP_202_ACCEPTED)
async def vectors_sync(
    username: str = Depends(require_auth),
    vectors: kg_vectors.KnowledgeVectors = Depends(get_vectors),
    kfactory=Depends(get_knowledge_session_factory),
) -> dict:
    """Costruisce o ripara l'indice vettoriale (serve una volta per i grafi creati prima del Blocco 7.3)."""
    _require_enabled()
    if not get_settings().KG_VECTORS_ENABLED:
        raise HTTPException(status_code=409, detail="I vettori del grafo sono disattivati (KG_VECTORS_ENABLED=false).")
    state = kg_vectors.STATE.setdefault(username, kg_vectors.SyncState())
    if state.running:
        raise HTTPException(status_code=409, detail="Una sincronizzazione è già in corso.")
    state.running, state.last_error = True, None

    async def work() -> None:
        try:
            report = await kg_vectors.sync_owner(username, factory=kfactory, vectors=vectors)
            state.last_report = report.to_dict()
        except asyncio.CancelledError:
            state.last_error = "Interrotta."
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Sincronizzazione dei vettori del grafo non riuscita per «%s»: %s: %s", username, type(exc).__name__, exc)
            state.last_error = f"{type(exc).__name__}: {str(exc)[:300]}"
        finally:
            state.running = False

    state.task = asyncio.ensure_future(work())
    return {"started": True}


# ------------------------------------------------------------------------------------- esplora file

BROWSE_MAX_ENTRIES = 500


def policy_contains(policy: ToolPolicy, folder: str) -> bool:
    """True se `folder` è dentro l'allowlist (per non offrire come «superiore» una cartella fuori dalle radici)."""
    try:
        policy.resolve(folder)
        return True
    except kg_workspace.PathDenied:
        return False


@router.get("/browse")
async def browse(
    path: str = Query(default="", max_length=1024, description="Cartella da elencare; vuoto = le cartelle autorizzate"),
    _: str = Depends(require_auth),
    policy: ToolPolicy = Depends(get_policy),
) -> dict:
    """Elenco di una cartella DENTRO l'allowlist, per sceglierla da interfaccia invece di scrivere il percorso.
    Stesse regole dell'indicizzazione: niente link simbolici, nomi sensibili né cartelle ignorate; `indexable` dice se un file è ammesso."""
    path = path_map.to_container(path, get_settings().WORKSPACE_PATH_MAP)
    _require_filesystem(policy)
    settings = get_settings()
    if not path.strip():
        pmap = settings.WORKSPACE_PATH_MAP
        roots = [{"name": os.path.basename(r.rstrip("/")) or r, "path": r, "display": path_map.to_display(r, pmap), "kind": "dir", "size": 0, "indexable": True} for r in policy.active_roots()]
        return {"path": "", "display": "", "parent": None, "is_root": True, "entries": roots, "truncated": False}
    try:
        resolved = policy.resolve(path)
    except kg_workspace.PathDenied as exc:
        raise HTTPException(status_code=kg_workspace._DENIED_STATUS.get(exc.code, 403), detail=exc.message) from exc
    real = resolved.real
    if os.path.isfile(real):                     # un file già scelto: si apre la cartella che lo contiene
        real = os.path.dirname(real)
    if not os.path.isdir(real):
        raise HTTPException(status_code=404, detail="La cartella non esiste o non è raggiungibile dal backend (in Docker deve essere montata).")
    entries: list[dict] = []
    truncated = False
    try:
        with os.scandir(real) as it:
            listing = sorted(it, key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
    except OSError as exc:
        raise HTTPException(status_code=403, detail=f"Cartella non leggibile: {exc.strerror or exc}.") from exc
    for entry in listing:
        name = entry.name
        try:
            if entry.is_symlink() or kg_workspace.is_sensitive_name(name):
                continue
            if entry.is_dir(follow_symlinks=False):
                if name.lower() in kg_workspace.SKIP_DIRS:
                    continue
                kind, size, ok = "dir", 0, True
            elif entry.is_file(follow_symlinks=False):
                size = entry.stat(follow_symlinks=False).st_size
                kind, ok = "file", kg_workspace.classify_name(name) is None and kg_workspace._size_reason(size, settings) is None
            else:
                continue
        except OSError:
            continue
        if len(entries) >= BROWSE_MAX_ENTRIES:
            truncated = True
            break
        entries.append({"name": name, "path": entry.path, "display": path_map.to_display(entry.path, settings.WORKSPACE_PATH_MAP), "kind": kind, "size": size, "indexable": ok})
    parent = "" if real == resolved.root or not policy_contains(policy, os.path.dirname(real)) else os.path.dirname(real)
    return {"path": real, "display": path_map.to_display(real, settings.WORKSPACE_PATH_MAP), "parent": parent, "is_root": False, "entries": entries, "truncated": truncated}
