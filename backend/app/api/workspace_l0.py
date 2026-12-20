"""
L0 «Base» dei file del workspace (Studio): indicizzazione locale e gratuita, stato rispetto al disco, ricerca.

POST   /knowledge/workspace/plan     — cosa farebbe l'indicizzazione: nuovi, modificati, invariati, spariti (nessuna scrittura)
POST   /knowledge/workspace/index    — avvia in background (202); `remove_missing` toglie i file spariti dal disco
GET    /knowledge/workspace/state    — avanzamento dell'ultimo lavoro per un percorso
GET    /knowledge/workspace/files    — file indicizzati con stato: indexed · stale (modificato dopo) · missing · failed
DELETE /knowledge/workspace/files    — toglie un file dall'indice
POST   /knowledge/workspace/search   — ricerca ibrida nei file indicizzati

Nessun costo (embedding locale) e nessun dato verso il cloud, ma i file sono contenuto del PC: il Kill Switch FileSystem
vale per ogni endpoint (423 se bloccato). Tutto per utente.
"""
from __future__ import annotations

import asyncio
import os

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlmodel import select

from app.api.knowledge import FS_BLOCKED_MESSAGE, get_policy
from app.core.config import Settings, get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.api.documents import get_session_factory
from app.database import get_session
from app.models.database_models import User
from app.services import path_map
from app.services import workspace_l0 as w0
from app.services.embeddings import get_embedder
from app.services.kg_indexer import SourceError
from app.services.qdrant_store import QdrantStore, get_qdrant_store
from app.services.tool_policy import ToolPolicy

router = APIRouter(prefix="/knowledge/workspace", tags=["L0 workspace"])
logger = get_logger("workspace_l0_api")

_BACKGROUND: set[asyncio.Task] = set()
_JOBS: dict[str, dict] = {}


class PathBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1024)

    @field_validator("path")
    @classmethod
    def _pc_path(cls, v: str) -> str:
        return path_map.to_container(v, get_settings().WORKSPACE_PATH_MAP)


class IndexBody(PathBody):
    remove_missing: bool = False


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=2, max_length=500)
    path: str | None = Field(default=None, max_length=1024, description="Solo i file sotto questo percorso")

    @field_validator("path")
    @classmethod
    def _pc_path(cls, v: str | None) -> str | None:
        return path_map.to_container(v, get_settings().WORKSPACE_PATH_MAP) if v else v
    top_k: int = Field(default=8, ge=1, le=30)


def _settings() -> Settings:
    return get_settings()  # risolto alla chiamata (così i test possono sostituirlo)


def _require_fs(policy: ToolPolicy) -> None:
    if policy.is_blocked("filesystem"):
        raise HTTPException(status_code=423, detail=FS_BLOCKED_MESSAGE)


def _fail(exc: SourceError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.message)


def _key(owner: str, path: str) -> str:
    return f"{owner}\x00{path}"


async def _user_id(db: AsyncSession, owner: str) -> str:
    user = (await db.execute(select(User).where(User.username == owner))).scalars().first()
    if user is None:
        raise HTTPException(status_code=404, detail="Utente non trovato.")
    return user.id


@router.post("/plan")
async def plan_index(
    body: PathBody, owner: str = Depends(require_auth), policy: ToolPolicy = Depends(get_policy), db: AsyncSession = Depends(get_session),
    factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory), settings: Settings = Depends(_settings),
) -> dict:
    _require_fs(policy)
    user_id = await _user_id(db, owner)
    try:
        pl = await w0.plan(factory, user_id, policy, body.path, settings)
    except SourceError as exc:
        raise _fail(exc) from exc
    return {
        "root": pl.root, "root_display": path_map.to_display(pl.root, settings.WORKSPACE_PATH_MAP), "new": len(pl.new), "changed": len(pl.changed), "unchanged": len(pl.unchanged), "missing": len(pl.missing),
        "to_do": pl.to_do, "skipped": pl.skipped, "too_large": pl.too_large, "truncated": pl.truncated,
        "changed_files": pl.changed[:20], "new_files": pl.new[:20], "missing_files": pl.missing[:20],
    }


@router.post("/index", status_code=status.HTTP_202_ACCEPTED)
async def start_index(
    body: IndexBody, owner: str = Depends(require_auth), policy: ToolPolicy = Depends(get_policy),
    db: AsyncSession = Depends(get_session), store: QdrantStore = Depends(get_qdrant_store), embedder=Depends(get_embedder),
    factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory), settings: Settings = Depends(_settings),
) -> dict:
    _require_fs(policy)
    user_id = await _user_id(db, owner)
    try:
        pl = await w0.plan(factory, user_id, policy, body.path, settings)  # valida subito percorso e permessi
    except SourceError as exc:
        raise _fail(exc) from exc
    key = _key(owner, pl.root)
    if _JOBS.get(key, {}).get("state") == "running":
        return {"started": False, "reason": "già in corso", **_public(_JOBS[key])}
    job = {"state": "running", "done": 0, "total": pl.to_do, "current": "", "cancel": False, "result": None, "error": None}
    _JOBS[key] = job

    def progress(done: int, total: int, path: str) -> None:
        job.update(done=done, total=total, current=os.path.basename(path))

    async def run() -> None:
        try:
            res = await w0.index_files(
                factory=factory, store=store, embedder=embedder, user_id=user_id, policy=policy, raw_path=body.path,
                settings=settings, remove_missing=body.remove_missing, progress=progress, is_cancelled=lambda: job["cancel"] or policy.is_blocked("filesystem"),
            )
            job["result"] = {"indexed": res.indexed, "unchanged": res.unchanged, "removed": res.removed, "chunks": res.chunks, "failed": res.failed}
            job["state"] = "cancelled" if job["cancel"] else "done"
        except Exception as exc:  # noqa: BLE001
            logger.exception("Indicizzazione L0 fallita")
            job["error"], job["state"] = f"{type(exc).__name__}: {exc}"[:300], "failed"

    task = asyncio.create_task(run())
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    return {"started": True, **_public(job)}


def _public(job: dict) -> dict:
    return {k: job[k] for k in ("state", "done", "total", "current", "result", "error")}


@router.get("/state")
async def index_state(path: str = Query(min_length=1, max_length=1024), owner: str = Depends(require_auth), policy: ToolPolicy = Depends(get_policy)) -> dict:
    _require_fs(policy)
    try:
        real = policy.resolve(path_map.to_container(path, get_settings().WORKSPACE_PATH_MAP)).real
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    job = _JOBS.get(_key(owner, real))
    return _public(job) if job else {"state": "idle", "done": 0, "total": 0, "current": "", "result": None, "error": None}


@router.post("/cancel")
async def cancel_index(body: PathBody, owner: str = Depends(require_auth), policy: ToolPolicy = Depends(get_policy)) -> dict:
    _require_fs(policy)
    try:
        real = policy.resolve(body.path).real
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    job = _JOBS.get(_key(owner, real))
    if job and job["state"] == "running":
        job["cancel"] = True
        return {"cancelled": True}
    return {"cancelled": False}


@router.get("/files")
async def list_files(owner: str = Depends(require_auth), db: AsyncSession = Depends(get_session)) -> list[dict]:
    """File del workspace indicizzati con lo stato rispetto al disco. `document_id` è l'id da usare con gli endpoint dei
    Documenti (livelli, Mappa, Digest `doc:<id>`, Grafo)."""
    user_id = await _user_id(db, owner)
    pmap = get_settings().WORKSPACE_PATH_MAP
    docs = sorted(await w0.docs_of(db, user_id), key=lambda d: d.source_path or "")
    return [
        {"document_id": d.id, "path": d.source_path, "display": path_map.to_display(d.source_path, pmap), "state": st, "chunks": d.chunk_count, "size": d.file_size,
         "indexed_at": d.updated_at.isoformat(), "detail": d.status_detail}
        for d, st in await w0.refresh_states(db, docs)
    ]


@router.delete("/files", status_code=status.HTTP_204_NO_CONTENT, response_class=Response, response_model=None)
async def delete_file(
    path: str = Query(min_length=1, max_length=1024), owner: str = Depends(require_auth), db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store), factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> None:
    """Toglie il file dall'indice (pezzi, Mappa, Digest, Grafo). Il file sul PC non viene toccato."""
    user_id = await _user_id(db, owner)
    if not await w0.remove(factory, store, user_id, path_map.to_container(path, get_settings().WORKSPACE_PATH_MAP)):
        raise HTTPException(status_code=404, detail="File non indicizzato.")


@router.post("/search")
async def search_files(
    body: SearchBody, owner: str = Depends(require_auth), policy: ToolPolicy = Depends(get_policy), db: AsyncSession = Depends(get_session),
    store: QdrantStore = Depends(get_qdrant_store), embedder=Depends(get_embedder),
    factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory), settings: Settings = Depends(_settings),
) -> dict:
    _require_fs(policy)
    user_id = await _user_id(db, owner)
    prefix = None
    if body.path:
        try:
            prefix = policy.resolve(body.path).real
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    results = await w0.search(factory=factory, store=store, embedder=embedder, user_id=user_id, query=body.query,
                              path_prefix=prefix, top_k=body.top_k, min_similarity=settings.SEARCH_MIN_SIMILARITY)
    return {"results": results}
