"""
Indicizzazione di una fonte nel grafo della conoscenza (Fase 7.1): preparazione, stima, job in background.

Flusso (documento della Fase 2):
  1. `prepare_document`: legge il testo dai chunk di Qdrant (`doc_analysis.pages_from_records`), lo divide in segmenti
     e controlla la cache → `SourcePlan` con la STIMA del costo (richieste, token). Nessuna richiesta al modello.
  2. L'utente vede la stima e dà il consenso (`max_calls`: tetto di richieste, nuovi tentativi compresi).
  3. `run_job` (task in background, uno per fonte, `KG_MAX_CONCURRENT_JOBS` in tutto): estrae i segmenti non in cache
     con concorrenza limitata, salva ogni risultato valido in cache, aggiorna l'avanzamento sulla fonte e, a lavoro
     finito, sostituisce il contributo della fonte nel grafo in UNA transazione.

Garanzie:
- fail-closed sul costo: mai più richieste del tetto approvato; un errore fatale (chiave, modello assente, quota)
  ferma tutto subito invece di bruciare richieste;
- un'indicizzazione fallita, annullata o interrotta non tocca il grafo esistente; i segmenti già pagati restano in
  cache (rilanciare costa solo il resto);
- se troppi segmenti falliscono (`KG_MAX_FAILED_RATIO`) la fonte NON si pubblica a metà: un grafo bucato darebbe
  risposte incomplete senza dirlo;
- al riavvio i job rimasti «in corso» diventano «failed» (`recover_interrupted`).
"""
from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging_config import get_logger
from app.models.knowledge_models import (
    KIND_DOCUMENT,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_INDEXING,
    KgSource,
)
from app.services import kg_extract, kg_store, kg_vectors, segment_triage
from app.services.doc_analysis import pages_from_records
from app.services.kg_extract import Budget, ExtractError, Extraction, Segment

logger = get_logger("kg_indexer")

MAX_ERROR_SAMPLES = 3


class SourceError(Exception):
    """La fonte non si può indicizzare. `status` è il codice HTTP suggerito, `message` è per l'utente."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class SourcePlan:
    kind: str
    ref: str
    title: str
    content_hash: str
    segments: list[Segment]
    cached: dict[int, Extraction] = field(default_factory=dict)  # segmenti già pagati: idx → estrazione
    pages: int = 0
    chars: int = 0

    def estimate(self, settings) -> dict:
        data = kg_extract.estimate_cost(self.segments, set(self.cached), settings)
        data.update({"pages": self.pages, "chars": self.chars, "title": self.title, "content_hash": self.content_hash})
        return data


# ---------------------------------------------------------------------------------------- preparazione

def text_hash(pages: list[tuple[int, str]]) -> str:
    digest = hashlib.sha256()
    for number, text in pages:
        digest.update(f"{number}\x1f{text}\x1e".encode("utf-8"))
    return digest.hexdigest()


async def _cached_extractions(factory: async_sessionmaker[AsyncSession], segments: list[Segment], settings) -> dict[int, Extraction]:
    keys = {s.idx: kg_extract.cache_key(s, settings) for s in segments}
    async with factory() as db:
        stored = await kg_store.cache_get_many(db, list(keys.values()))
    found: dict[int, Extraction] = {}
    for idx, key in keys.items():
        raw = stored.get(key)
        parsed = Extraction.from_json(raw) if raw else None
        if parsed is not None:
            found[idx] = parsed
    return found


async def prepare_document(doc, store, settings, factory: async_sessionmaker[AsyncSession]) -> SourcePlan:
    """Piano di indicizzazione di un documento INDICIZZATO (testo dai chunk di Qdrant). Non chiama il modello."""
    try:
        records = await store.scan_document_chunks(doc.id, max_chunks=settings.ANALYSIS_MAX_CHUNKS)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Grafo: lettura chunk fallita per %s (%s): %s", doc.id, type(exc).__name__, exc)
        raise SourceError(503, "Il database dei documenti non risponde.") from exc
    pages = pages_from_records(records)
    if not pages:
        raise SourceError(422, f"«{doc.filename}» non contiene testo da analizzare.")
    segments = kg_extract.segment_pages(pages, settings.KG_SEGMENT_CHARS)
    if len(segments) > settings.KG_MAX_SEGMENTS_PER_SOURCE:
        raise SourceError(
            413,
            f"«{doc.filename}» è troppo grande per un'unica indicizzazione: {len(segments)} segmenti "
            f"(massimo {settings.KG_MAX_SEGMENTS_PER_SOURCE}, KG_MAX_SEGMENTS_PER_SOURCE).",
        )
    cached = await _cached_extractions(factory, segments, settings)
    return SourcePlan(
        kind=KIND_DOCUMENT, ref=doc.id, title=doc.filename, content_hash=text_hash(pages), segments=segments,
        cached=cached, pages=len(pages), chars=sum(len(t) for _n, t in pages),
    )


# ------------------------------------------------------------------------------------------ registro job

JobKey = tuple[str, str, str]  # (owner, kind, ref)

_TASKS: dict[JobKey, asyncio.Task] = {}
_CLAIMED: set[JobKey] = set()
_ALIAS: dict[JobKey, JobKey] = {}  # fonte di un lotto → chiave del lotto (annullare una annulla tutto il lotto)


def job_key(owner: str, kind: str, ref: str) -> JobKey:
    return (owner, kind, ref)


def is_running(key: JobKey) -> bool:
    return key in _CLAIMED or key in _ALIAS


def running_count() -> int:
    return len(_CLAIMED)


def claim(key: JobKey, settings, members: Sequence[JobKey] = ()) -> str | None:
    """Prenota un posto per un job (o per un lotto: `members` sono le fonti che il lotto elaborerà).
    None = prenotato; altrimenti il motivo del rifiuto (messaggio per l'utente)."""
    if key in _CLAIMED or any(is_running(m) for m in members):
        return "Questa fonte è già in indicizzazione."
    if len(_CLAIMED) >= settings.KG_MAX_CONCURRENT_JOBS:
        return "Un'altra indicizzazione è in corso: attendi che finisca (o annullala)."
    _CLAIMED.add(key)
    for member in members:
        _ALIAS[member] = key
    return None


def release(key: JobKey) -> None:
    _CLAIMED.discard(key)
    _TASKS.pop(key, None)
    for member in [m for m, owner_key in _ALIAS.items() if owner_key == key]:
        del _ALIAS[member]


def register_task(key: JobKey, task: asyncio.Task) -> None:
    _TASKS[key] = task


def cancel(key: JobKey) -> bool:
    task = _TASKS.get(_ALIAS.get(key, key))
    if task is None or task.done():
        return False
    task.cancel()
    return True


async def shutdown_jobs() -> None:
    """Allo spegnimento: annulla i job in corso e li attende (le fonti restano `indexing` finché non riparte il backend,
    dove `recover_interrupted` le segna `failed`)."""
    tasks = [t for t in _TASKS.values() if not t.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _TASKS.clear()
    _CLAIMED.clear()
    _ALIAS.clear()


# ----------------------------------------------------------------------------------------------- job

Guard = Callable[[], str | None]  # restituisce il motivo per cui il lavoro deve fermarsi (es. Kill Switch), o None


@dataclass
class SourceOutcome:
    status: str
    fatal: bool = False      # errore che rende inutile proseguire con altre fonti (chiave, modello, quota, blocco)
    message: str = ""


async def _progress(factory: async_sessionmaker[AsyncSession], source_id: str, **fields) -> None:
    try:
        async with factory() as db:
            await kg_store.update_progress(db, source_id, **fields)
    except Exception as exc:  # noqa: BLE001 — l'avanzamento è un servizio: non deve mai far fallire il job
        logger.warning("Grafo: aggiornamento dell'avanzamento non riuscito: %s: %s", type(exc).__name__, exc)


async def run_job(
    *, source_id: str, key: JobKey, plan: SourcePlan, settings, factory: async_sessionmaker[AsyncSession], max_calls: int,
    guard: Guard | None = None,
) -> None:
    """Job di UNA fonte. Non solleva mai (salvo CancelledError, che rilancia dopo aver registrato l'esito)."""
    try:
        await run_source(
            source_id=source_id, owner=key[0], plan=plan, settings=settings, factory=factory,
            budget=Budget(max_calls), max_calls=max_calls, guard=guard,
        )
        await kg_vectors.sync_best_effort(key[0], settings, factory)  # vettori di entità/relazioni (Blocco 7.3)
    finally:
        release(key)


async def run_source(
    *, source_id: str, owner: str, plan: SourcePlan, settings, factory: async_sessionmaker[AsyncSession],
    budget: Budget, max_calls: int, guard: Guard | None = None,
) -> SourceOutcome:
    """Elabora una fonte con il `budget` dato (condiviso se è un lotto). Non rilascia il posto del job. Non solleva
    mai (salvo CancelledError, che rilancia dopo aver registrato l'esito). `guard` è consultato prima di OGNI richiesta:
    se indica un motivo (Kill Switch) il lavoro si ferma subito come errore fatale."""
    segments = plan.segments
    results: dict[int, Extraction] = dict(plan.cached)
    failures: list[tuple[int, str]] = []
    fatal: ExtractError | None = None
    budget_hit = False
    salvaged: list[int] = []
    triaged: list[tuple[int, str]] = []     # segmenti di servizio (indice, bibliografia…) non estratti: (idx, tipo)
    calls_before = budget.used
    counters = {"tokens_in": 0, "tokens_out": 0}
    todo = [s for s in segments if s.idx not in plan.cached]
    progress_lock = asyncio.Lock()
    slots = asyncio.Semaphore(settings.KG_EXTRACT_CONCURRENCY)

    async def publish() -> None:
        async with progress_lock:
            await _progress(
                factory, source_id, segments_done=len(results), segments_failed=len(failures),
                llm_calls=budget.used - calls_before, tokens_in=counters["tokens_in"], tokens_out=counters["tokens_out"],
            )

    async def work(client, segment: Segment) -> None:
        nonlocal fatal, budget_hit
        async with slots:
            if fatal is not None:
                return
            blocked = guard() if guard is not None else None
            if blocked:
                fatal = fatal or ExtractError("fatal", blocked)
                return
            # Triage (10.3): solo documenti; fail-open (ogni problema → si estrae). Freno sulla quota di segmenti saltabili.
            if plan.kind == KIND_DOCUMENT and len(triaged) < max(3, int(settings.DECISION_TRIAGE_MAX_SKIP_RATIO * len(segments))):
                verdict = await segment_triage.triage_segment(settings, segment)
                if verdict.skip:
                    results[segment.idx] = Extraction()       # esito vuoto, NON in cache: rilanciando si ridecide (gratis)
                    triaged.append((segment.idx, verdict.kind))
                    await publish()
                    return
            try:
                reply = await kg_extract.call_model(
                    client, settings, kg_extract.build_messages(plan.title, segment, settings), budget,
                )
            except ExtractError as exc:
                if exc.kind == "fatal":
                    fatal = fatal or exc
                else:
                    budget_hit = budget_hit or exc.kind == "budget"
                    failures.append((segment.idx, exc.message))
                await publish()
                return
            counters["tokens_in"] += reply.tokens_in
            counters["tokens_out"] += reply.tokens_out
            parsed = kg_extract.parse_extraction(reply.text, settings)
            if parsed is None and not budget.exhausted:
                # Un solo nuovo tentativo (costa una richiesta del tetto): spesso il JSON era troncato dal limite di token.
                try:
                    again = await kg_extract.call_model(
                        client, settings, kg_extract.repair_messages(kg_extract.build_messages(plan.title, segment, settings), reply.text, settings),
                        budget, max_tokens=int(settings.KG_EXTRACT_MAX_OUTPUT_TOKENS * 1.5),
                    )
                except ExtractError as exc:
                    if exc.kind == "fatal":
                        fatal = fatal or exc
                        await publish()
                        return
                    budget_hit = budget_hit or exc.kind == "budget"
                    again = None
                if again is not None:
                    counters["tokens_in"] += again.tokens_in
                    counters["tokens_out"] += again.tokens_out
                    parsed = kg_extract.parse_extraction(again.text, settings)
                    if parsed is None:
                        # Ultima risorsa: si tengono gli elementi COMPLETI di ciò che è arrivato (il resto del segmento si perde).
                        best = max((kg_extract.parse_extraction(t, settings, salvage=True) for t in (reply.text, again.text)),
                                   key=lambda e: len(e.entities) if e else -1)
                        if best is not None:
                            parsed = best
                            salvaged.append(segment.idx)
            if parsed is None:
                failures.append((segment.idx, "Risposta del modello non utilizzabile (JSON assente o non valido, anche dopo un nuovo tentativo)."))
            else:
                results[segment.idx] = parsed
                try:
                    async with factory() as db:
                        await kg_store.cache_put(db, kg_extract.cache_key(segment, settings), parsed.to_json())
                except Exception as exc:  # noqa: BLE001 — la cache è un'ottimizzazione
                    logger.warning("Grafo: salvataggio in cache non riuscito: %s: %s", type(exc).__name__, exc)
            await publish()

    try:
        await _progress(
            factory, source_id, status=STATUS_INDEXING, segments_total=len(segments), segments_done=len(results),
            cached_segments=len(plan.cached), started_at=kg_store._now(),
        )
        if todo:
            async with kg_extract.make_client(settings) as client:
                await asyncio.gather(*(work(client, s) for s in todo))
        return await _conclude(
            source_id=source_id, owner=owner, plan=plan, settings=settings, factory=factory, results=results,
            failures=failures, fatal=fatal, budget_hit=budget_hit, calls=budget.used - calls_before,
            counters=counters, max_calls=max_calls, salvaged=salvaged, triaged=triaged,
        )
    except asyncio.CancelledError:
        try:
            await asyncio.shield(_progress(
                factory, source_id, status=STATUS_CANCELLED, finished_at=kg_store._now(),
                detail="Annullata. Il grafo esistente non è stato modificato; i segmenti già estratti restano in cache.",
            ))
        except BaseException:  # noqa: BLE001
            pass
        raise
    except Exception as exc:  # noqa: BLE001 — qualunque imprevisto diventa uno stato leggibile, mai un job appeso
        logger.error("Grafo: indicizzazione di «%s» fallita: %s: %s", plan.title, type(exc).__name__, exc, exc_info=True)
        await _progress(
            factory, source_id, status=STATUS_FAILED, finished_at=kg_store._now(),
            detail=f"Errore interno ({type(exc).__name__}): {str(exc)[:300]}. Il grafo esistente non è stato modificato.",
        )
        return SourceOutcome(STATUS_FAILED, message=str(exc))


async def _conclude(
    *, source_id: str, owner: str, plan: SourcePlan, settings, factory, results: dict[int, Extraction],
    failures: list[tuple[int, str]], fatal: ExtractError | None, budget_hit: bool, calls: int,
    counters: dict, max_calls: int, salvaged: Sequence[int] = (), triaged: Sequence[tuple[int, str]] = (),
) -> SourceOutcome:
    total = len(plan.segments)
    stats = {
        "segments_total": total, "segments_done": len(results), "segments_failed": len(failures),
        "llm_calls": calls, "cached_segments": len(plan.cached),
        "tokens_in": counters["tokens_in"], "tokens_out": counters["tokens_out"],
    }
    kept = "Il grafo esistente non è stato modificato; i segmenti già estratti sono in cache: rilanciando si paga solo il resto."
    if fatal is not None:
        await _progress(factory, source_id, status=STATUS_FAILED, finished_at=kg_store._now(), detail=f"{fatal.message} {kept}", **stats)
        return SourceOutcome(STATUS_FAILED, fatal=True, message=fatal.message)
    samples = "; ".join(sorted({msg for _i, msg in failures})[:MAX_ERROR_SAMPLES])
    too_many = total > 0 and (len(failures) / total > settings.KG_MAX_FAILED_RATIO or not results)
    if too_many:
        reason = f"Tetto di {max_calls} richieste raggiunto. " if budget_hit else ""
        await _progress(
            factory, source_id, status=STATUS_FAILED, finished_at=kg_store._now(),
            detail=f"{reason}{len(failures)} segmenti su {total} non elaborati ({samples}). {kept}", **stats,
        )
        return SourceOutcome(STATUS_FAILED, fatal=budget_hit, message=f"{reason}{samples}".strip())
    notes = []
    if failures:
        notes.append(f"{len(failures)} segmenti su {total} saltati ({samples}): il grafo di questa fonte è parziale.")
    if salvaged:
        notes.append(f"{len(salvaged)} segmenti recuperati solo in parte (risposta del modello troncata): rilanciando non cambia, riduci KG_SEGMENT_CHARS.")
    if triaged:
        labels = {sg.idx: sg.label for sg in plan.segments}
        kinds: dict[str, list[str]] = {}
        for idx, kind in sorted(triaged):
            kinds.setdefault(kind, []).append(labels.get(idx, f"segmento {idx + 1}"))
        parts = []
        for kind, where in sorted(kinds.items()):
            shown = ", ".join(where[:4]) + (f" e altri {len(where) - 4}" if len(where) > 4 else "")
            parts.append(f"{kind} {len(where)} [{shown}]")
        notes.append(f"{len(triaged)} segmenti di servizio non analizzati ({'; '.join(parts)}): nessuna richiesta spesa.")
    note = " ".join(notes) or None
    async with factory() as db:
        entities, relations = await kg_store.replace_graph(
            db, source_id=source_id, owner=owner, segments=plan.segments, extractions=results,
            content_hash=plan.content_hash, status_detail=note, stats=stats,
        )
        await kg_store.prune_cache(db, settings.KG_CACHE_MAX_ENTRIES)
    logger.info(
        "Grafo: «%s» indicizzato: %d entità, %d relazioni, %d richieste, %d segmenti da cache, %d falliti, %d di servizio saltati.",
        plan.title, entities, relations, calls, len(plan.cached), len(failures), len(triaged),
    )
    return SourceOutcome("ready")


# ------------------------------------------------------------------------------------------------ lotti

@dataclass
class BatchItem:
    source_id: str
    key: JobKey
    title: str
    load: Callable[[], Awaitable[SourcePlan]]  # rilegge la fonte al suo turno (niente testo in memoria nell'attesa)


async def _close_pending(factory, items: Sequence[BatchItem], status: str, detail: str) -> None:
    try:
        async with factory() as db:
            await kg_store.fail_pending(db, [i.source_id for i in items], status, detail)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Grafo: chiusura delle fonti in attesa non riuscita: %s: %s", type(exc).__name__, exc)


async def run_batch(
    *, batch_key: JobKey, items: Sequence[BatchItem], settings, factory: async_sessionmaker[AsyncSession],
    max_calls: int, guard: Guard | None = None,
) -> None:
    """Elabora in sequenza le fonti di un lotto (una cartella) con UN solo tetto di richieste condiviso. Si ferma per
    intero su un errore fatale, sul tetto raggiunto o sul blocco (`guard`); le fonti non partite diventano `failed`
    («Non avviata: …») e annullando il lotto diventano `cancelled`. Non solleva mai (salvo CancelledError)."""
    budget = Budget(max_calls)
    position = 0
    cancelled = False
    try:
        for position, item in enumerate(items):
            stop = (guard() if guard is not None else None) or (
                f"Tetto di {max_calls} richieste raggiunto." if budget.exhausted else None
            )
            if stop:
                await _close_pending(factory, items[position:], STATUS_FAILED, f"Non avviata: {stop}")
                return
            try:
                plan = await item.load()
            except SourceError as exc:
                await _close_pending(factory, [item], STATUS_FAILED, exc.message)
                continue
            except Exception as exc:  # noqa: BLE001
                logger.warning("Grafo: lettura di «%s» non riuscita: %s: %s", item.title, type(exc).__name__, exc)
                await _close_pending(factory, [item], STATUS_FAILED, f"Lettura non riuscita ({type(exc).__name__}).")
                continue
            outcome = await run_source(
                source_id=item.source_id, owner=batch_key[0], plan=plan, settings=settings, factory=factory,
                budget=budget, max_calls=max_calls, guard=guard,
            )
            if outcome.fatal:
                await _close_pending(factory, items[position + 1:], STATUS_FAILED, f"Non avviata: {outcome.message}")
                return
    except asyncio.CancelledError:
        cancelled = True
        try:
            await asyncio.shield(_close_pending(
                factory, items[position:], STATUS_CANCELLED, "Annullata prima di iniziare. Il grafo esistente non è stato modificato.",
            ))
        except BaseException:  # noqa: BLE001
            pass
        raise
    finally:
        try:
            if not cancelled:  # le fonti finite prima di un'eventuale interruzione le allinea la prossima sincronizzazione
                await kg_vectors.sync_best_effort(batch_key[0], settings, factory)
        finally:
            release(batch_key)


# ------------------------------------------------------------------------------ avvio, pulizia, riavvio

async def recover_interrupted(factory: async_sessionmaker[AsyncSession]) -> int:
    """Le fonti rimaste «indexing» da un avvio precedente sono orfane: le segna `failed`. Restituisce quante."""
    from sqlalchemy import select

    async with factory() as db:
        rows = list((await db.execute(select(KgSource).where(KgSource.status.in_((STATUS_INDEXING, "pending"))))).scalars())
        for source in rows:
            source.status = STATUS_FAILED
            source.detail = (
                "Interrotta dal riavvio del backend. Il grafo esistente non è stato modificato; rilancia "
                "l'indicizzazione (i segmenti già estratti sono in cache)."
            )
            source.finished_at = kg_store._now()
        await db.commit()
        return len(rows)


async def forget_document(doc_id: str, settings=None, factory: async_sessionmaker[AsyncSession] | None = None) -> int:
    """Chiamata quando un documento viene eliminato: ferma l'eventuale job e toglie il suo contributo al grafo.
    Non solleva mai (l'eliminazione del documento non deve fallire per colpa del grafo). Restituisce le fonti rimosse."""
    try:
        if settings is None:
            from app.core.config import get_settings

            settings = get_settings()
        if not settings.KNOWLEDGE_ENABLED:
            return 0
        if factory is None:
            from app.knowledge_db import knowledge_session_factory

            factory = knowledge_session_factory
        async with factory() as db:
            sources = await kg_store.find_sources_by_ref(db, KIND_DOCUMENT, doc_id)
        removed = 0
        for source in sources:
            key = job_key(source.owner, source.kind, source.ref)
            task = _TASKS.get(key)
            if task is not None and not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=10)
            async with factory() as db:
                removed += 1 if await kg_store.delete_source(db, source.id) else 0
        for owner in sorted({s.owner for s in sources}):
            await kg_vectors.sync_best_effort(owner, settings, factory)
        return removed
    except Exception as exc:  # noqa: BLE001
        logger.warning("Grafo: pulizia per il documento %s non riuscita: %s: %s", doc_id, type(exc).__name__, exc)
        return 0
