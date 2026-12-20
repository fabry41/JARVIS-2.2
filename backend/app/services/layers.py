"""
Livelli di conoscenza di un documento (L0 Base · L1 Mappa · L2 Grafo): stato, riallineamento, stima e avvio dell'«Approfondisci».

Principi:
- La tabella `document_layers` è un RIEPILOGO. Lo stato vero si deduce sempre dai dati (chunk indicizzati, `documents.analysis`,
  fonte del grafo): `reconcile` lo ricalcola e corregge la riga. Se la tabella manca o è corrotta, nulla smette di funzionare.
- Il backfill all'avvio è idempotente e non cancella né modifica dati dell'utente: scrive solo righe di questa tabella.
- Nessun livello a pagamento (L1, L2) parte senza stima e consenso: lo impone l'endpoint, qui c'è solo la logica.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from typing import Any, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging_config import get_logger
from app.models.database_models import (
    DOC_STATUS_CORRUPTED, DOC_STATUS_FAILED, DOC_STATUS_INDEXED, DOC_STATUS_OCR_ERROR, DOC_STATUS_PROCESSING,
    DOC_STATUS_STALE, AnalysisCache, Document, DocumentLayer, User,
)
from app.models.knowledge_models import (
    KIND_DOCUMENT, STATUS_CANCELLED, STATUS_FAILED, STATUS_INDEXING, STATUS_PENDING, STATUS_READY, KgSource,
)
from app.services import doc_analysis, kg_indexer, kg_store

logger = get_logger("jarvis.layers")

L0, L1, L2 = "L0", "L1", "L2"
LAYERS = (L0, L1, L2)
ENRICHABLE = (L1, L2)                       # L0 nasce con l'upload: non si «approfondisce»
LABELS = {L0: "Base", L1: "Mappa", L2: "Grafo"}

NONE, RUNNING, READY, FAILED, STALE = "none", "running", "ready", "failed", "stale"


@dataclass(frozen=True)
class LayerState:
    layer: str
    status: str
    model: str | None = None
    generated_at: dt.datetime | None = None
    llm_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    detail: str | None = None


def _naive(value: dt.datetime | None) -> dt.datetime | None:
    if value is None:
        return None
    return value.astimezone(dt.timezone.utc).replace(tzinfo=None) if value.tzinfo else value


# ----------------------------------------------------------------------------------------------- deduzione

def derive_l0(doc: Document) -> LayerState:
    status = {
        DOC_STATUS_INDEXED: READY if doc.chunk_count > 0 else NONE,
        DOC_STATUS_PROCESSING: RUNNING, DOC_STATUS_STALE: STALE,
        DOC_STATUS_FAILED: FAILED, DOC_STATUS_OCR_ERROR: FAILED, DOC_STATUS_CORRUPTED: FAILED,
    }.get(doc.status, NONE)
    return LayerState(L0, status, model=doc.embedding_model, generated_at=doc.updated_at if status == READY else None,
                      detail=doc.status_detail if status in (FAILED, STALE) else None)


def derive_l1(doc: Document) -> LayerState:
    if doc_analysis.is_running(doc.id):
        return LayerState(L1, RUNNING, model=doc.analysis_model)
    if (doc.analysis or "").strip():
        return LayerState(L1, READY, model=doc.analysis_model, generated_at=doc.analysis_at)
    return LayerState(L1, NONE)


def derive_l2(source: KgSource | None, *, running: bool = False) -> LayerState:
    if source is None:
        return LayerState(L2, RUNNING if running else NONE)
    status = {STATUS_READY: READY, STATUS_INDEXING: RUNNING, STATUS_PENDING: RUNNING,
              STATUS_FAILED: FAILED, STATUS_CANCELLED: FAILED}.get(source.status, NONE)
    # Una nuova indicizzazione fallita o annullata lascia il grafo precedente intatto: se c'è, il livello è pronto.
    if status == FAILED and source.content_hash is not None and (source.entity_count or 0) > 0:
        status = READY
    return LayerState(L2, status, model=source.model, generated_at=getattr(source, "updated_at", None),
                      llm_calls=source.llm_calls or 0, tokens_in=source.tokens_in or 0, tokens_out=source.tokens_out or 0,
                      detail=source.detail if status in (FAILED, RUNNING, READY) else None)   # pronto: la nota dice cosa è stato saltato (triage 10.3)


async def _source_of(owner: str, doc_id: str, kfactory: async_sessionmaker[AsyncSession] | None) -> KgSource | None:
    if kfactory is None:
        return None
    try:
        async with kfactory() as kdb:
            return await kg_store.get_source_by_ref(kdb, owner, KIND_DOCUMENT, doc_id)
    except Exception as exc:  # noqa: BLE001 - senza il database del grafo L2 risulta «nessuno», L0/L1 restano veri
        logger.warning("Stato del grafo non leggibile per %s (%s: %s).", doc_id, type(exc).__name__, exc)
        return None


async def derive(doc: Document, owner: str, kfactory: async_sessionmaker[AsyncSession] | None) -> list[LayerState]:
    source = await _source_of(owner, doc.id, kfactory)
    running = kg_indexer.is_running(kg_indexer.job_key(owner, KIND_DOCUMENT, doc.id))
    return [derive_l0(doc), derive_l1(doc), derive_l2(source, running=running)]


# ----------------------------------------------------------------------------------------------- tabella

async def reconcile(db: AsyncSession, doc: Document, owner: str, kfactory) -> list[LayerState]:
    """Ricalcola lo stato dai dati e lo scrive nella tabella (solo se cambia). Restituisce SEMPRE lo stato dedotto,
    anche se la scrittura fallisce: la tabella non è mai la fonte. Dopo un fallimento (rollback) `doc` è scaduto: i chiamanti
    leggono ciò che serve PRIMA di chiamarla."""
    states = await derive(doc, owner, kfactory)
    doc_id, user_id = doc.id, doc.user_id          # dopo un rollback l'oggetto è scaduto: niente accessi lazy
    try:
        rows = {r.layer: r for r in (await db.execute(select(DocumentLayer).where(DocumentLayer.document_id == doc_id))).scalars()}
        changed = False
        for st in states:
            row = rows.get(st.layer)
            if row is None:
                row = DocumentLayer(document_id=doc_id, user_id=user_id, layer=st.layer)
                rows[st.layer] = row
                db.add(row)
                changed = True
            newer = st.status == READY and (row.status != READY or _naive(row.generated_at) != _naive(st.generated_at))
            new = dict(status=st.status, model=st.model, llm_calls=st.llm_calls, tokens_in=st.tokens_in,
                       tokens_out=st.tokens_out, detail=st.detail, generated_at=_naive(st.generated_at))
            if st.layer == L1:
                # Il costo reale della Mappa non si deduce dai dati: lo scrive `finish_l1`. Resta finché la Mappa c'è.
                for k in ("llm_calls", "tokens_in", "tokens_out"):
                    new[k] = getattr(row, k) if st.status == READY else 0
            if row.version == 0 and not newer and st.status == READY:
                newer = True
            if any(getattr(row, k) != v for k, v in new.items()) or newer:
                for k, v in new.items():
                    setattr(row, k, v)
                if newer:
                    row.version = (row.version or 0) + 1
                row.updated_at = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
                changed = True
        if changed:
            await db.commit()
    except Exception as exc:  # noqa: BLE001 - la tabella è un riepilogo: un errore non deve toccare nulla d'altro
        await db.rollback()
        logger.warning("Tabella dei livelli non aggiornata per %s (%s: %s).", doc_id, type(exc).__name__, exc)
    return states


# ----------------------------------------------------------------------------------------------- L1: costo reale e cache

async def cache_find(db: AsyncSession, user_id: str, content_hash: str) -> AnalysisCache | None:
    """Mappa già pagata per questo contenuto (stesso utente, stesso SHA-256). Mai solleva: senza cache si rifà e basta."""
    if not content_hash:
        return None
    try:
        return (await db.execute(select(AnalysisCache).where(
            AnalysisCache.user_id == user_id, AnalysisCache.content_hash == content_hash))).scalars().first()
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        logger.warning("Cache delle Mappe non leggibile (%s).", type(exc).__name__)
        return None


async def cache_remember(db: AsyncSession, doc: Document, stats: dict[str, Any] | None = None) -> bool:
    """Salva (o aggiorna) la copia della Mappa del documento. True se ha scritto. Mai solleva, mai cancella."""
    text = (doc.analysis or "").strip()
    if not text or not doc.content_hash:
        return False
    doc_id, user_id, content_hash, filename = doc.id, doc.user_id, doc.content_hash, doc.filename[:255]
    analysis, model, at = doc.analysis, doc.analysis_model, doc.analysis_at
    try:
        row = (await db.execute(select(AnalysisCache).where(
            AnalysisCache.user_id == user_id, AnalysisCache.content_hash == content_hash))).scalars().first()
        if row is None:
            row = AnalysisCache(user_id=user_id, content_hash=content_hash, analysis=analysis or "")
            db.add(row)
        elif row.analysis == analysis and not stats:
            return False
        row.filename, row.analysis, row.model, row.generated_at = filename, analysis or "", model, _naive(at)
        if stats and stats.get("coverage"):
            row.coverage = json.dumps(stats["coverage"], ensure_ascii=False)
        if stats:
            row.llm_calls, row.tokens_in, row.tokens_out = stats.get("calls", 0), stats.get("tokens_in", 0), stats.get("tokens_out", 0)
        row.updated_at = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        await db.commit()
        return True
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        logger.warning("Copia della Mappa non salvata per %s (%s: %s).", doc_id, type(exc).__name__, exc)
        return False


async def restore_from_cache(db: AsyncSession, doc: Document) -> AnalysisCache | None:
    """Rimette sul documento la Mappa già pagata per lo stesso contenuto. Nessuna richiesta al modello, nessun costo.
    Non sovrascrive una Mappa esistente. Restituisce la riga usata o None."""
    if (doc.analysis or "").strip():
        return None
    hit = await cache_find(db, doc.user_id, doc.content_hash)
    if hit is None:
        return None
    hit_id = hit.id
    try:
        doc.analysis, doc.analysis_model, doc.analysis_at = hit.analysis, hit.model, hit.generated_at
        db.add(doc)
        await db.commit()
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        logger.warning("Mappa dalla cache non ripristinata (%s).", type(exc).__name__)
        return None
    return await db.get(AnalysisCache, hit_id)


async def _set_l1_cost(db: AsyncSession, doc: Document, stats: dict[str, Any]) -> None:
    """Scrive il costo reale nella riga L1. Se un `reconcile` concorrente crea la riga nello stesso istante
    (vincolo di unicità), si rilegge e si aggiorna: il costo pagato non si perde."""
    doc_id, user_id = doc.id, doc.user_id
    for attempt in (1, 2, 3):
        try:
            row = (await db.execute(select(DocumentLayer).where(DocumentLayer.document_id == doc_id, DocumentLayer.layer == L1))).scalars().first()
            if row is None:
                row = DocumentLayer(document_id=doc_id, user_id=user_id, layer=L1)
                db.add(row)
            row.llm_calls, row.tokens_in, row.tokens_out = stats.get("calls", 0), stats.get("tokens_in", 0), stats.get("tokens_out", 0)
            if stats.get("coverage"):
                row.coverage = json.dumps(stats["coverage"], ensure_ascii=False)
            row.updated_at = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
            await db.commit()
            return
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            if attempt == 3:
                logger.warning("Costo della Mappa non registrato per %s (%s).", doc_id, type(exc).__name__)


async def finish_l1(session_factory: async_sessionmaker[AsyncSession], kfactory, doc_id: str, owner: str,
                    stats: dict[str, Any], outcome: str) -> None:
    """A fine analisi: registra il costo REALE (richieste e token) e la copia in cache, poi riallinea la riga.
    Con esito fallito il costo speso si scrive solo nel log (la Mappa precedente, se c'è, resta com'era)."""
    logger.info("Mappa di %s (%s): %d richieste, %d token in ingresso, %d in uscita.", doc_id, outcome,
                stats.get("calls", 0), stats.get("tokens_in", 0), stats.get("tokens_out", 0))
    try:
        async with session_factory() as db:
            doc = await db.get(Document, doc_id)
            if doc is None:
                return
            if outcome == doc_analysis.DONE and stats.get("calls", 0) > 0:
                await _set_l1_cost(db, doc, stats)
                doc = await db.get(Document, doc_id)
                if doc is not None:
                    await cache_remember(db, doc, stats)
            doc = await db.get(Document, doc_id)
            if doc is not None:
                await reconcile(db, doc, owner, kfactory)
    except Exception as exc:  # noqa: BLE001 - il riepilogo non deve mai toccare l'analisi
        logger.warning("Chiusura della Mappa non registrata per %s (%s).", doc_id, type(exc).__name__)


def parse_coverage(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


async def map_coverage(db: AsyncSession, doc: Document) -> dict[str, Any] | None:
    """Copertura della Mappa: dalla riga L1 (ultima generazione) o, in mancanza, dalla copia in cache. None se non registrata."""
    if not (doc.analysis or "").strip():
        return None
    try:
        row = (await db.execute(select(DocumentLayer).where(DocumentLayer.document_id == doc.id, DocumentLayer.layer == L1))).scalars().first()
        found = parse_coverage(row.coverage) if row is not None else None
        if found is None:
            hit = await cache_find(db, doc.user_id, doc.content_hash)
            found = parse_coverage(hit.coverage) if hit is not None else None
        return found
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        logger.warning("Copertura della Mappa non leggibile (%s).", type(exc).__name__)
        return None


async def clear_coverage(db: AsyncSession, doc_id: str) -> None:
    """Dopo l'eliminazione della Mappa la copertura registrata non vale più (la copia in cache resta)."""
    try:
        row = (await db.execute(select(DocumentLayer).where(DocumentLayer.document_id == doc_id, DocumentLayer.layer == L1))).scalars().first()
        if row is not None and row.coverage:
            row.coverage = None
            await db.commit()
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        logger.warning("Copertura non azzerata per %s (%s).", doc_id, type(exc).__name__)


async def stored_rows(db: AsyncSession, doc_id: str) -> dict[str, DocumentLayer]:
    """Righe della tabella per un documento; vuoto se la tabella manca o non risponde (è solo un riepilogo)."""
    try:
        return {r.layer: r for r in (await db.execute(select(DocumentLayer).where(DocumentLayer.document_id == doc_id))).scalars()}
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        logger.warning("Tabella dei livelli non leggibile (%s).", type(exc).__name__)
        return {}


async def backfill(session_factory: async_sessionmaker[AsyncSession], kfactory, *, batch: int = 100) -> dict[str, int]:
    """Riallinea la tabella a TUTTI i documenti esistenti. Idempotente: una seconda esecuzione non cambia nulla.
    Non cancella e non modifica documenti, analisi o grafo."""
    docs = failed = saved = analyzed = mismatches = 0
    async with session_factory() as db:
        users = {u.id: u.username for u in (await db.execute(select(User))).scalars()}
        offset = 0
        while True:
            page = (await db.execute(select(Document).order_by(Document.id).offset(offset).limit(batch))).scalars().all()
            if not page:
                break
            for doc in page:
                doc_id, owner = doc.id, users.get(doc.user_id)
                if owner is None:
                    continue
                try:
                    has_analysis = bool((doc.analysis or "").strip())
                    if has_analysis:
                        analyzed += 1
                        saved += 1 if await cache_remember(db, doc) else 0       # seconda copia di ogni Mappa già pagata
                    states = await reconcile(db, doc, owner, kfactory)
                    if has_analysis and next(st for st in states if st.layer == L1).status not in (READY, RUNNING):
                        mismatches += 1
                    docs += 1
                except Exception as exc:  # noqa: BLE001
                    failed += 1
                    logger.warning("Backfill livelli: documento %s saltato (%s).", doc_id, type(exc).__name__)
            offset += batch
    # `mismatches`: documenti con analisi che la riga L1 NON dà per pronta (deve essere 0)
    return {"documents": docs, "failed": failed, "analyses": analyzed, "analyses_copied": saved, "l1_mismatches": mismatches}


async def forget(db: AsyncSession, doc_id: str) -> None:
    """Toglie le righe di un documento eliminato (solo questa tabella)."""
    try:
        for row in (await db.execute(select(DocumentLayer).where(DocumentLayer.document_id == doc_id))).scalars():
            await db.delete(row)
        await db.commit()
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        logger.warning("Righe dei livelli non rimosse per %s (%s).", doc_id, type(exc).__name__)


def state_out(st: LayerState, row: DocumentLayer | None = None) -> dict[str, Any]:
    if st.layer == L1 and row is not None and st.status == READY:        # il costo reale della Mappa sta nella riga
        st = LayerState(st.layer, st.status, st.model, st.generated_at, row.llm_calls or 0, row.tokens_in or 0, row.tokens_out or 0, st.detail)
    return {
        "layer": st.layer, "label": LABELS[st.layer], "status": st.status, "version": row.version if row else 0,
        "model": st.model, "generated_at": st.generated_at.isoformat() if st.generated_at else None,
        "llm_calls": st.llm_calls, "tokens_in": st.tokens_in, "tokens_out": st.tokens_out, "detail": st.detail,
        "enrichable": st.layer in ENRICHABLE,
    }


# ----------------------------------------------------------------------------------------------- stima

async def estimate(doc: Document, owner: str, layers: Sequence[str], *, store, kfactory, settings, force: bool = False, db: AsyncSession | None = None) -> dict[str, Any]:
    """Costo dell'«Approfondisci» PRIMA di farlo, per livello. Non usa nessun modello. Un livello già pronto costa 0
    (salvo `force`). Per L2 le parti già in cache non si pagano."""
    states = {s.layer: s for s in await derive(doc, owner, kfactory)}
    out: dict[str, Any] = {}
    if L1 in layers:
        records = await store.scan_document_chunks(doc.id, max_chunks=settings.ANALYSIS_MAX_CHUNKS)
        work = doc_analysis.estimate_work(doc_analysis.pages_from_records(records), settings.ANALYSIS_SINGLE_MAX_CHARS, settings.ANALYSIS_BLOCK_CHARS)
        already = states[L1].status == READY and not force
        # Stesso file già analizzato in passato (eliminato e ricaricato): la Mappa si recupera gratis, senza modello.
        cached = None
        if db is not None and not force and states[L1].status not in (READY, RUNNING):
            cached = await cache_find(db, doc.user_id, doc.content_hash)
        free = already or cached is not None
        out[L1] = {
            "label": LABELS[L1], "already": already, "running": states[L1].status == RUNNING, "cached": cached is not None,
            "cached_from": cached.filename if cached else None,
            "calls": 0 if free else work["blocks"], "tokens_in": 0 if free else work["tokens_estimate"], "tokens_out": None,
            "pages": work["pages"], "chars": work["chars"], "single_prompt": work["single_prompt"],
            "model": None,          # l'analisi usa il modello della chat, scelto da chi approfondisce
        }
    if L2 in layers:
        plan = await kg_indexer.prepare_document(doc, store, settings, kfactory)
        est = plan.estimate(settings)
        source = await _source_of(owner, doc.id, kfactory)
        up_to_date = bool(source and source.status == STATUS_READY and source.content_hash == plan.content_hash)
        already = up_to_date and not force
        calls = 0 if already else est["calls_estimate"]
        out[L2] = {
            "label": LABELS[L2], "already": already, "running": states[L2].status == RUNNING, "calls": calls,
            "max_calls_suggested": 0 if already else est["max_calls_suggested"],
            "tokens_in": 0 if already else est["tokens_in_estimate"], "tokens_out": 0 if already else est["tokens_out_estimate"],
            "cached_segments": est["cached_segments"], "segments": est["segments"], "pages": est["pages"], "chars": est["chars"],
            "model": est["model"],
        }
    return {
        "document_id": doc.id, "filename": doc.filename, "layers": out,
        "total_calls": sum(v["calls"] for v in out.values()),
        "total_tokens_in": sum(v["tokens_in"] for v in out.values()),
    }
