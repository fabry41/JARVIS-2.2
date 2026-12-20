"""
Digest delle fonti workspace di Studio, gestito da interfaccia (senza passare dalla chat).

POST   /knowledge/digest/estimate  — stima (nessun modello): file, copertura attuale, chiamate e token da spendere
POST   /knowledge/digest/run       — avvia in background: `consent=true` e `max_calls` ≥ stima, altrimenti 400/409 → 202
GET    /knowledge/digest           — stato (in corso, copertura) e anteprima dei riassunti già generati (`path` = file/cartella)
POST   /knowledge/digest/cancel    — annulla il Digest in corso (i riassunti già fatti restano)

Usa lo stesso motore e lo stesso archivio dei Digest dell'Agente (`services/digest.py`), con una chiave per utente: i riassunti
generati qui li legge l'Agente con `digest_read` (parametro `studio=true`). Il testo dei file va al modello di OmniRoute: è ciò
che il consenso autorizza. Serve il Kill Switch FileSystem sbloccato (come l'indicizzazione delle fonti workspace).
"""
from __future__ import annotations

import asyncio
import hashlib
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.api.knowledge import FS_BLOCKED_MESSAGE, get_policy
from app.core.config import Settings, get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.database import get_session
from app.models.database_models import DOC_STATUS_INDEXED, Document, User
from app.services import digest as dg
from app.services import doc_analysis
from app.services import handoff_source as hs
from app.services import kg_workspace, path_map
from app.services.qdrant_store import QdrantStore, get_qdrant_store
from app.services.kg_indexer import SourceError
from app.services.tool_policy import ToolPolicy

router = APIRouter(prefix="/knowledge/digest", tags=["Digest di Studio"])
logger = get_logger("studio_digest")

_BACKGROUND: set[asyncio.Task] = set()
_JOBS: dict[str, asyncio.Task | None] = {}          # chiave lavoro → task (None = prenotato, task non ancora creato)
_STORE: dg.DigestStore | None = None
PREVIEW_CHARS = 600
DOC_PREFIX = "doc:"   # `path` = «doc:<id>» → un documento caricato (Documenti) invece di un file del workspace


def get_store() -> dg.DigestStore:
    """Archivio dei digest (sostituibile nei test)."""
    global _STORE
    if _STORE is None:
        _STORE = dg.DigestStore(get_settings().DIGEST_DIR)
    return _STORE


def store_key(owner: str) -> str:
    return dg.studio_key(owner)


def job_key(owner: str, target: str) -> str:
    return f"{owner}\x00{target}"


class DigestPath(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1024, description="Percorso di un file o di una cartella del workspace")

    @field_validator("path")
    @classmethod
    def _pc_path(cls, v: str) -> str:
        return path_map.to_container(v, get_settings().WORKSPACE_PATH_MAP)


class DigestRun(DigestPath):
    consent: bool = Field(default=False, description="Consenso esplicito alla spesa di richieste al modello.")
    max_calls: int = Field(ge=1, le=100000, description="Tetto di richieste approvato (almeno la stima).")
    force: bool = Field(default=False, description="Rifà anche i riassunti già aggiornati.")


def _require_fs(policy: ToolPolicy) -> None:
    if policy.is_blocked("filesystem"):
        raise HTTPException(status_code=423, detail=FS_BLOCKED_MESSAGE)


def _model(settings: Settings) -> str:
    return settings.DIGEST_MODEL.strip() or settings.MEMORY_COMPACTOR_MODEL


def _load(policy: ToolPolicy, raw_path: str, settings: Settings) -> tuple[str, dict[str, str], list[dict[str, str]]]:
    """(percorso reale, {percorso file → testo}, esclusi con motivo). Sincrona: va in un thread."""
    scan = kg_workspace.scan(policy, raw_path, settings)
    texts: dict[str, str] = {}
    skipped: list[dict[str, str]] = [{"path": p, "reason": "troppo grande"} for p in scan.too_large]
    for entry in scan.files[: settings.DIGEST_MAX_FILES_PER_RUN * 20]:
        if entry.size > settings.DIGEST_MAX_FILE_BYTES:
            skipped.append({"path": entry.path, "reason": "troppo grande"})
            continue
        try:
            texts[entry.path] = kg_workspace.read_text(policy, entry.path, settings)
        except SourceError as exc:
            skipped.append({"path": entry.path, "reason": exc.message[:120]})
    return scan.target, texts, skipped


async def _document_scope(db: AsyncSession, store: QdrantStore, owner: str, doc_id: str, settings: Settings) -> tuple[str, dict[str, str], list[dict[str, str]]]:
    """Un documento caricato: l'originale per .txt/.md, altrimenti le pagine ricomposte dai pezzi indicizzati."""
    user = (await db.execute(select(User).where(User.username == owner))).scalars().first()
    doc = await db.get(Document, doc_id)
    if user is None or doc is None or doc.user_id != user.id:
        raise HTTPException(status_code=404, detail="Documento non trovato.")
    if doc.status != DOC_STATUS_INDEXED:
        raise HTTPException(status_code=409, detail=f"«{doc.filename}» non è ancora consultabile: attendi l'indicizzazione.")
    try:
        loaded = await asyncio.to_thread(hs.load_stored_document, doc, settings.UPLOAD_DIR, settings)
    except hs.SourceTextError as exc:
        raise HTTPException(status_code=422, detail=exc.message) from exc
    if loaded is not None and loaded.text is not None:
        text = loaded.text
    else:
        try:
            records = await store.scan_document_chunks(doc.id, max_chunks=settings.ANALYSIS_MAX_CHUNKS)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail="Il database dei documenti non risponde.") from exc
        pages = doc_analysis.pages_from_records(records)
        text = "\n\n".join(f"[pagina {n}]\n{t}" for n, t in pages)
    if not text.strip():
        raise HTTPException(status_code=422, detail=f"«{doc.filename}» non contiene testo.")
    return DOC_PREFIX + doc.id, {DOC_PREFIX + doc.id: text}, []


async def _scope(policy: ToolPolicy, path: str, owner: str = "", db: AsyncSession | None = None,
                 qstore: QdrantStore | None = None, settings: Settings | None = None) -> tuple[str, dict[str, str], list[dict[str, str]]]:
    if path.startswith(DOC_PREFIX):
        if db is None or qstore is None:
            raise HTTPException(status_code=500, detail="Documento non raggiungibile.")
        return await _document_scope(db, qstore, owner, path[len(DOC_PREFIX):], settings or get_settings())
    _require_fs(policy)
    try:
        return await asyncio.to_thread(_load, policy, path, get_settings())
    except SourceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


def _is_fresh(entry: dict | None, text: str) -> bool:
    return bool(entry and entry.get("sha256") == dg.sha256_text(text) and entry.get("status") == "ok")


def _todo(texts: dict[str, str], stored: dict[str, dict[str, Any]], force: bool) -> dict[str, str]:
    return {r: t for r, t in texts.items() if force or not _is_fresh(stored.get(r), t)}


def _report(target: str, texts: dict[str, str], skipped: list[dict[str, str]], store: dg.DigestStore, owner: str,
            force: bool = False) -> dict[str, Any]:
    s = get_settings()
    stored = store.all(store_key(owner))
    todo = _todo(texts, stored, force)
    batch = dict(list(todo.items())[: s.DIGEST_MAX_FILES_PER_RUN])
    est = dg.estimate(batch, segment_chars=s.DIGEST_SEGMENT_CHARS, max_segments=s.DIGEST_MAX_SEGMENTS, out_tokens=s.DIGEST_OUT_TOKENS)
    cov = dg.coverage(texts, skipped, stored)
    return {
        "path": target, "model": _model(s), "coverage": cov, "to_do": len(todo), "in_this_run": len(batch),
        "per_run_limit": s.DIGEST_MAX_FILES_PER_RUN, "calls_estimate": est["calls"], "max_calls_suggested": est["calls"] + 1,
        "tokens_in_estimate": est["input_tokens"], "tokens_out_estimate": est["output_tokens"], "partial_files": est["partial_files"],
        "running": is_running(owner, target),
    }


def is_running(owner: str, target: str) -> bool:
    return job_key(owner, target) in _JOBS


@router.post("/estimate")
async def estimate(body: DigestPath, username: str = Depends(require_auth), policy: ToolPolicy = Depends(get_policy),
                   store: dg.DigestStore = Depends(get_store), db: AsyncSession = Depends(get_session),
                   qstore: QdrantStore = Depends(get_qdrant_store)) -> dict:
    """Costo del Digest PRIMA di farlo: nessuna richiesta al modello. I file già riassunti e aggiornati non costano."""
    target, texts, skipped = await _scope(policy, body.path, username, db, qstore)
    if not texts:
        raise HTTPException(status_code=422, detail="Nessun file di testo da riassumere in questo percorso.")
    return _report(target, texts, skipped, store, username)


@router.get("/documents")
async def digest_documents(username: str = Depends(require_auth), store: dg.DigestStore = Depends(get_store)) -> dict:
    """Quali documenti caricati hanno un Digest (aggiornato o no) e quali lo stanno generando: per i badge della lista."""
    stored = store.all(store_key(username))
    done = sorted(p[len(DOC_PREFIX):] for p, e in stored.items() if p.startswith(DOC_PREFIX) and e.get("status") == "ok")
    running = sorted(
        k.split("\x00", 1)[1][len(DOC_PREFIX):] for k in _JOBS
        if k.startswith(f"{username}\x00") and k.split("\x00", 1)[1].startswith(DOC_PREFIX)
    )
    return {"done": done, "running": running}


@router.get("")
async def digest_state(path: str = Query(min_length=1, max_length=1024), username: str = Depends(require_auth),
                       policy: ToolPolicy = Depends(get_policy), store: dg.DigestStore = Depends(get_store),
                       db: AsyncSession = Depends(get_session), qstore: QdrantStore = Depends(get_qdrant_store)) -> dict:
    """Stato del Digest di un file/cartella: copertura e anteprima dei riassunti (il testo completo è nel campo `summary`)."""
    target, texts, skipped = await _scope(policy, path, username, db, qstore)
    report = _report(target, texts, skipped, store, username)
    stored = store.all(store_key(username))
    items = []
    for rel in sorted(texts):
        entry = stored.get(rel)
        if entry is None:
            continue
        state = "errore" if entry.get("status") == "error" else ("aggiornato" if _is_fresh(entry, texts[rel]) else "cambiato dopo il digest")
        summary = entry.get("summary", "") if entry.get("status") != "error" else ""
        items.append({
            "path": rel, "state": state, "partial": bool(entry.get("partial")), "ts": entry.get("ts"), "error": entry.get("error") or entry.get("last_error"),
            "preview": summary[:PREVIEW_CHARS], "summary": summary,
        })
    report["items"] = items
    return report


@router.post("/run", status_code=status.HTTP_202_ACCEPTED)
async def run_digest(body: DigestRun, username: str = Depends(require_auth), policy: ToolPolicy = Depends(get_policy),
                     store: dg.DigestStore = Depends(get_store), db: AsyncSession = Depends(get_session),
                     qstore: QdrantStore = Depends(get_qdrant_store)) -> dict:
    if not body.consent:
        raise HTTPException(status_code=400, detail="Serve il consenso esplicito (consent=true): il Digest invia il testo dei file al modello "
                                                    "(vedi POST /knowledge/digest/estimate per il costo).")
    settings = get_settings()
    target, texts, skipped = await _scope(policy, body.path, username, db, qstore)
    if not texts:
        raise HTTPException(status_code=422, detail="Nessun file di testo da riassumere in questo percorso.")
    report = _report(target, texts, skipped, store, username, body.force)
    if report["in_this_run"] == 0:
        return {**report, "started": False, "message": "Tutti i file hanno già un riassunto aggiornato."}
    if body.max_calls < report["calls_estimate"]:
        raise HTTPException(status_code=409, detail=f"Il tetto approvato ({body.max_calls} richieste) è sotto la stima attuale "
                                                    f"({report['calls_estimate']}). Rifai la stima e conferma di nuovo.")
    key = job_key(username, target)
    if key in _JOBS:
        raise HTTPException(status_code=409, detail="Un Digest di questo percorso è già in corso.")
    _JOBS[key] = None
    batch = dict(list(_todo(texts, store.all(store_key(username)), body.force).items())[: settings.DIGEST_MAX_FILES_PER_RUN])
    task = asyncio.ensure_future(_job(key, username, batch, store, settings, body.force, guard=(lambda: False) if target.startswith(DOC_PREFIX) else (lambda: policy.is_blocked("filesystem"))))
    _JOBS[key] = task
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    return {**report, "started": True, "running": True}


async def _job(key: str, owner: str, batch: dict[str, str], store: dg.DigestStore, settings: Settings, force: bool, guard) -> None:
    from app.services.agent import OmniRouteLlm          # import pigro: agent importa il motore dei digest

    llm = OmniRouteLlm(settings)
    model = _model(settings)

    async def raw_call(messages: list[dict[str, Any]], mdl: str) -> str:
        if guard():
            raise dg.DigestError("blocked", FS_BLOCKED_MESSAGE)
        return (await llm.complete(messages, mdl, max_tokens=settings.DIGEST_MAX_TOKENS)).text

    call = dg.with_retries(raw_call, settings.DIGEST_RETRIES, settings.DIGEST_RETRY_DELAY_S)
    try:
        report = await dg.run(
            store_key(owner), batch, store, call, model, concurrency=settings.DIGEST_CONCURRENCY, budget_s=float(settings.DIGEST_MAX_SECONDS),
            segment_chars=settings.DIGEST_SEGMENT_CHARS, max_segments=settings.DIGEST_MAX_SEGMENTS, max_chars=settings.DIGEST_MAX_CHARS,
            force=force, cache_ns=dg.cache_namespace(owner),
        )
        logger.info("Digest di Studio: %d riassunti, %d errori, %d rimasti.", len(report.done), len(report.failed), len(report.remaining))
    except asyncio.CancelledError:
        logger.info("Digest di Studio annullato dall'utente.")
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("Digest di Studio interrotto (%s).", type(exc).__name__)
    finally:
        _JOBS.pop(key, None)
        try:
            await llm.aclose()
        except Exception:  # noqa: BLE001
            pass


@router.post("/cancel", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_digest(body: DigestPath, username: str = Depends(require_auth), policy: ToolPolicy = Depends(get_policy),
                        db: AsyncSession = Depends(get_session), qstore: QdrantStore = Depends(get_qdrant_store)) -> Response:
    """Ferma il Digest in corso: i riassunti già salvati restano."""
    target, _, _ = await _scope(policy, body.path, username, db, qstore)
    task = _JOBS.get(job_key(username, target))
    if task is None:
        raise HTTPException(status_code=409, detail="Nessun Digest in corso per questo percorso.")
    task.cancel()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
