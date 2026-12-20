"""
Livelli dei documenti e «Approfondisci»:

    GET  /layers                              stato dei livelli di tutti i tuoi documenti (dalla tabella)
    GET  /documents/{id}/layers               stato dei livelli di un documento (ricalcolato dai dati)
    POST /documents/{id}/enrich/estimate      costo PRIMA di approfondire (richieste, token), per livello, senza usare il modello
    POST /documents/{id}/enrich               avvia i livelli scelti: serve `consent=true` e un tetto `max_calls` ≥ stima

L1 «Mappa» usa il motore dell'analisi (modello della chat); L2 «Grafo» usa l'indicizzatore (modello di estrazione).
Nessun livello a pagamento parte da solo: né all'upload né altrove.
"""
from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.api.documents import get_session_factory
from app.database import get_session
from app.knowledge_db import get_knowledge_session_factory
from app.models.database_models import DOC_STATUS_INDEXED, Document, DocumentLayer, User
from app.models.schemas import DocumentAnalysisResponse
from app.services import doc_analysis, kg_indexer, kg_store, layers
from app.services.kg_indexer import SourceError
from app.services.qdrant_store import QdrantStore, get_qdrant_store

logger = get_logger("jarvis.layers")
router = APIRouter(tags=["layers"])
_BACKGROUND: set[asyncio.Task] = set()


class EstimateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    layers: list[Literal["L1", "L2"]] = Field(min_length=1, max_length=2)
    force: bool = False


class EnrichRequest(EstimateRequest):
    consent: bool = False
    max_calls: int = Field(default=0, ge=0, le=100_000)       # tetto approvato: sotto la stima → 409
    model: str | None = Field(default=None, min_length=1, max_length=255)   # modello della chat, per L1


async def _user(db: AsyncSession, username: str) -> User:
    user = (await db.execute(select(User).where(User.username == username))).scalars().first()
    if user is None:
        raise HTTPException(status_code=401, detail="Utente non trovato.")
    return user


async def _owned(db: AsyncSession, user: User, doc_id: str) -> Document:
    doc = await db.get(Document, doc_id)
    if doc is None or doc.user_id != user.id:
        raise HTTPException(status_code=404, detail="Documento non trovato.")
    return doc


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


async def _out(db: AsyncSession, doc: Document, states: list[layers.LayerState], doc_id: str, filename: str) -> dict:
    rows = await layers.stored_rows(db, doc_id)
    return {"document_id": doc_id, "filename": filename, "layers": [layers.state_out(s, rows.get(s.layer)) for s in states]}


@router.get("/layers")
async def list_layers(username: str = Depends(require_auth), db: AsyncSession = Depends(get_session)) -> list[dict]:
    """Riepilogo dalla tabella (veloce, per i badge). Per lo stato esatto di un documento: GET /documents/{id}/layers."""
    user = await _user(db, username)
    docs = {d.id: d for d in (await db.execute(select(Document).where(Document.user_id == user.id))).scalars()}
    rows = (await db.execute(select(DocumentLayer).where(DocumentLayer.user_id == user.id))).scalars().all()
    by_doc: dict[str, dict[str, DocumentLayer]] = {}
    for r in rows:
        by_doc.setdefault(r.document_id, {})[r.layer] = r
    out = []
    for doc_id, doc in docs.items():
        mine = by_doc.get(doc_id, {})
        out.append({
            "document_id": doc_id, "filename": doc.filename, "source_kind": doc.source_kind, "source_path": doc.source_path,
            "layers": [{"layer": l, "label": layers.LABELS[l], "status": mine[l].status if l in mine else None,
                        "version": mine[l].version if l in mine else 0, "enrichable": l in layers.ENRICHABLE} for l in layers.LAYERS],
        })
    return out


@router.get("/documents/{doc_id}/layers")
async def get_layers(
    doc_id: str, username: str = Depends(require_auth), db: AsyncSession = Depends(get_session),
    kfactory: async_sessionmaker[AsyncSession] = Depends(get_knowledge_session_factory),
) -> dict:
    user = await _user(db, username)
    doc = await _owned(db, user, doc_id)
    doc_id, filename = doc.id, doc.filename
    states = await layers.reconcile(db, doc, username, kfactory)
    return await _out(db, doc, states, doc_id, filename)


def _need_indexed(doc: Document) -> None:
    if doc.status != DOC_STATUS_INDEXED:
        raise HTTPException(status_code=409, detail=f"«{doc.filename}» non è ancora consultabile: attendi l'indicizzazione.")


def _need_graph_enabled(wanted: list[str]) -> None:
    if layers.L2 in wanted and not get_settings().KNOWLEDGE_ENABLED:
        raise HTTPException(status_code=503, detail="Il grafo della conoscenza è disattivato (KNOWLEDGE_ENABLED).")


async def _estimate(doc: Document, username: str, body: EstimateRequest, store: QdrantStore, kfactory, db: AsyncSession | None = None) -> dict:
    try:
        return await layers.estimate(doc, username, _unique(list(body.layers)), store=store, kfactory=kfactory,
                                     settings=get_settings(), force=body.force, db=db)
    except SourceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("Stima dei livelli fallita (%s): %s", type(exc).__name__, exc)
        raise HTTPException(status_code=503, detail="Il database dei documenti non risponde.") from exc


@router.get("/documents/{doc_id}/layers/L1", response_model=DocumentAnalysisResponse)
async def get_map(doc_id: str, username: str = Depends(require_auth), db: AsyncSession = Depends(get_session)) -> DocumentAnalysisResponse:
    """Testo della Mappa (L1) salvata sul documento; i campi sono vuoti se non c'è."""
    user = await _user(db, username)
    doc = await _owned(db, user, doc_id)
    return DocumentAnalysisResponse(document_id=doc.id, analysis=doc.analysis, model=doc.analysis_model, analyzed_at=doc.analysis_at,
                                    coverage=await layers.map_coverage(db, doc))


@router.delete("/documents/{doc_id}/layers/L1", status_code=status.HTTP_204_NO_CONTENT)
async def delete_map(
    doc_id: str, username: str = Depends(require_auth), db: AsyncSession = Depends(get_session),
    kfactory: async_sessionmaker[AsyncSession] = Depends(get_knowledge_session_factory),
) -> Response:
    """Elimina la Mappa del documento (la copia in cache, se c'è, resta: si può recuperare gratis)."""
    user = await _user(db, username)
    doc = await _owned(db, user, doc_id)
    if doc_analysis.is_running(doc.id):
        raise HTTPException(status_code=409, detail="La Mappa è in corso: attendi la fine o annullala.")
    doc.analysis = None
    doc.analysis_model = None
    doc.analysis_at = None
    db.add(doc)
    await db.commit()
    await layers.clear_coverage(db, doc.id)
    await layers.reconcile(db, doc, username, kfactory)            # riepilogo dei livelli (mai solleva)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/documents/{doc_id}/layers/L1/cancel", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_map(doc_id: str, username: str = Depends(require_auth), db: AsyncSession = Depends(get_session)) -> Response:
    """Annulla la Mappa in corso: il documento resta com'era (l'eventuale Mappa precedente non si tocca)."""
    user = await _user(db, username)
    doc = await _owned(db, user, doc_id)
    if not doc_analysis.cancel(doc.id):
        raise HTTPException(status_code=409, detail=f"Nessuna Mappa in corso per '{doc.filename}'.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/documents/{doc_id}/enrich/estimate")
async def estimate_enrich(
    doc_id: str, body: EstimateRequest, username: str = Depends(require_auth), db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store),
    kfactory: async_sessionmaker[AsyncSession] = Depends(get_knowledge_session_factory),
) -> dict:
    user = await _user(db, username)
    doc = await _owned(db, user, doc_id)
    _need_indexed(doc)
    _need_graph_enabled(body.layers)
    return await _estimate(doc, username, body, store, kfactory, db)


@router.post("/documents/{doc_id}/enrich", status_code=202)
async def enrich(
    doc_id: str, body: EnrichRequest, username: str = Depends(require_auth), db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store),
    kfactory: async_sessionmaker[AsyncSession] = Depends(get_knowledge_session_factory),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> dict:
    """Avvia in background i livelli scelti. Senza `consent=true` → 400; `max_calls` sotto la stima → 409."""
    settings = get_settings()
    if not body.consent:
        raise HTTPException(status_code=400, detail="Serve il consenso esplicito (consent=true): L1 e L2 usano richieste al modello. "
                                                    "Vedi POST /documents/{id}/enrich/estimate per il costo.")
    wanted = _unique(list(body.layers))
    if layers.L1 in wanted and not body.model:
        raise HTTPException(status_code=422, detail="Per la Mappa (L1) indica il modello della chat (`model`).")
    user = await _user(db, username)
    doc = await _owned(db, user, doc_id)
    _need_indexed(doc)
    _need_graph_enabled(wanted)
    doc_id, filename = doc.id, doc.filename

    est = await _estimate(doc, username, body, store, kfactory, db)
    if body.max_calls < est["total_calls"]:
        raise HTTPException(status_code=409, detail=f"Il tetto approvato ({body.max_calls} richieste) è sotto la stima attuale "
                                                    f"({est['total_calls']}). Rifai la stima e conferma di nuovo.")
    started: list[str] = []
    restored: list[str] = []
    skipped: dict[str, str] = {}
    refused: dict[str, str] = {}

    if layers.L1 in wanted:
        if est["layers"][layers.L1]["already"]:
            skipped[layers.L1] = "già pronto (usa force=true per rifarlo)"
        elif est["layers"][layers.L1].get("cached"):
            if await layers.restore_from_cache(db, doc) is not None:
                restored.append(layers.L1)           # stesso file già analizzato: recuperata gratis, senza modello
            else:
                refused[layers.L1] = "copia in cache non ripristinabile: riprova"
        elif not doc_analysis.claim(doc.id):
            refused[layers.L1] = "analisi già in corso"
        else:
            async def run_l1() -> None:
                stats: dict[str, int] = {}
                outcome = doc_analysis.FAILED
                try:
                    outcome = await doc_analysis.analyze_document(doc_id=doc.id, model=body.model, session_factory=session_factory,
                                                                  store=store, settings=settings, emit=lambda _e: None, stats=stats)
                finally:
                    doc_analysis.release(doc.id)
                    await layers.finish_l1(session_factory, kfactory, doc.id, username, stats, outcome)

            _spawn(run_l1(), doc.id, doc_analysis.register_task)
            started.append(layers.L1)

    if layers.L2 in wanted:
        if est["layers"][layers.L2]["already"]:
            skipped[layers.L2] = "già pronto (usa force=true per rifarlo)"
        else:
            try:
                await _start_graph(doc, username, est["layers"][layers.L2], body.max_calls, store, kfactory, session_factory)
                started.append(layers.L2)
            except HTTPException as exc:
                refused[layers.L2] = str(exc.detail)

    states = await layers.reconcile(db, doc, username, kfactory)
    return {**(await _out(db, doc, states, doc_id, filename)), "started": started, "restored": restored, "skipped": skipped, "refused": refused,
            "estimate": {"total_calls": est["total_calls"], "total_tokens_in": est["total_tokens_in"]}}


def _spawn(coro, key, register) -> asyncio.Task:
    task = asyncio.ensure_future(coro)
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    register(key, task)
    return task


async def _reconcile_later(doc_id: str, username: str, session_factory, kfactory) -> None:
    """A fine lavoro riallinea la riga dei livelli (solo riepilogo: se fallisce non cambia nulla)."""
    try:
        async with session_factory() as db:
            doc = await db.get(Document, doc_id)
            if doc is not None:
                await layers.reconcile(db, doc, username, kfactory)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Riallineamento livelli non riuscito per %s (%s).", doc_id, type(exc).__name__)


async def _start_graph(doc: Document, username: str, est_l2: dict, max_calls: int, store, kfactory, session_factory) -> None:
    settings = get_settings()
    try:
        plan = await kg_indexer.prepare_document(doc, store, settings, kfactory)
    except SourceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    key = kg_indexer.job_key(username, plan.kind, plan.ref)
    refusal = kg_indexer.claim(key, settings)
    if refusal:
        raise HTTPException(status_code=409, detail=refusal)
    try:
        async with kfactory() as kdb:
            source = await kg_store.begin_indexing(
                kdb, owner=username, kind=plan.kind, ref=plan.ref, title=plan.title, model=settings.KG_EXTRACT_MODEL,
                segments_total=len(plan.segments), consent_max_calls=max_calls,
            )
    except BaseException:
        kg_indexer.release(key)
        raise

    async def run() -> None:
        try:
            await kg_indexer.run_job(source_id=source.id, key=key, plan=plan, settings=settings, factory=kfactory, max_calls=max_calls)
        finally:
            await _reconcile_later(doc.id, username, session_factory, kfactory)

    _spawn(run(), key, kg_indexer.register_task)
