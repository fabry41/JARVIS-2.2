"""
API di generazione per lo studio (Fase 7.4): quiz e flashcard dal grafo della conoscenza.

POST /generate/estimate    — STIMA del costo (nessuna richiesta al modello): materiale scelto, token, richieste
POST /generate/quiz        — genera un quiz a scelta multipla (richiede `consent=true`)
POST /generate/flashcard   — genera un set di flashcard (richiede `consent=true`)

Ogni richiesta indica esattamente UNA tra `source_id` (fonte indicizzata, pronta) e `topic` (argomento: i brani più
rilevanti del grafo). Il costo si dichiara prima e il consenso è esplicito; `max_calls` (facoltativo) è il tetto di
richieste al modello approvato (di norma ne basta 1, al massimo `GEN_MAX_CALLS`). Il testo del materiale va al modello
di OmniRoute (cloud). Tutti gli endpoint richiedono JWT; il grafo è per utente (fonte altrui = 404). Kill Switch
«Conoscenza» attivo → 423; grafo disattivato → 503; troppe generazioni insieme → 429.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.api.knowledge import _require_enabled, _require_knowledge, get_policy, get_vectors
from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.knowledge_db import get_knowledge_session_factory
from app.services import kg_vectors, study_generate
from app.services.tool_policy import ToolPolicy

router = APIRouter(prefix="/generate", tags=["Generazione studio"])
logger = get_logger("generate_api")

_running = 0   # generazioni in corso (solo event loop: nessun await tra controllo e incremento)


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str | None = Field(default=None, min_length=1, max_length=64, description="Fonte indicizzata (stato ready).")
    topic: str | None = Field(default=None, min_length=2, max_length=300, description="Argomento da cercare nel grafo.")
    count: int = Field(default=8, ge=1, le=100, description="Quante domande/carte (tetto: GEN_MAX_ITEMS).")
    difficulty: Literal["facile", "media", "difficile"] = "media"
    language: str = Field(default="italiano", min_length=2, max_length=40)
    options: int = Field(default=4, ge=3, le=5, description="Solo quiz: opzioni per domanda.")


class GenerateConfirmed(GenerateRequest):
    consent: bool = Field(default=False, description="Consenso esplicito alla spesa di richieste al modello.")
    max_calls: int | None = Field(default=None, ge=1, le=20, description="Tetto di richieste approvato (default: GEN_MAX_CALLS).")


def _count(body: GenerateRequest, settings) -> int:
    if body.count > settings.GEN_MAX_ITEMS:
        raise HTTPException(status_code=422, detail=f"Al massimo {settings.GEN_MAX_ITEMS} elementi per generazione.")
    return body.count


def _retrieval_deps(kfactory, vectors, settings):
    """Dipendenze del retriever unico per la ricerca per argomento (stesso insieme dello strumento `knowledge_search`)."""
    from app.database import async_session_factory
    from app.services import retrieval
    from app.services.embeddings import get_embedder
    from app.services.qdrant_store import get_qdrant_store
    from app.services.reranker import get_reranker

    return retrieval.RetrievalDeps(
        store=get_qdrant_store(), embedder=get_embedder(), reranker=get_reranker(), doc_factory=async_session_factory,
        kg_factory=kfactory, vectors=vectors if settings.KG_VECTORS_ENABLED else None,
    )


async def _material(body: GenerateRequest, username: str, policy: ToolPolicy, vectors, kfactory, settings):
    _require_enabled()
    _require_knowledge(policy)
    _count(body, settings)
    try:
        return await study_generate.load_material(
            username, source_id=body.source_id, topic=body.topic, settings=settings, factory=kfactory,
            vectors=vectors if settings.KG_VECTORS_ENABLED else None, deps=_retrieval_deps(kfactory, vectors, settings),
        )
    except study_generate.GenerateError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/estimate")
async def estimate_generation(
    body: GenerateConfirmed,
    kind: Literal["quiz", "flashcards"] = "quiz",
    username: str = Depends(require_auth),
    policy: ToolPolicy = Depends(get_policy),
    vectors: kg_vectors.KnowledgeVectors = Depends(get_vectors),
    kfactory=Depends(get_knowledge_session_factory),
) -> dict:
    settings = get_settings()
    material = await _material(body, username, policy, vectors, kfactory, settings)
    return {**study_generate.estimate(kind, material, count=body.count, settings=settings), "material": material.source,
            "taint_reasons": material.taint_reasons}


async def _run(kind: str, body: GenerateConfirmed, username: str, policy: ToolPolicy, vectors, kfactory) -> dict:
    global _running
    _require_enabled()
    _require_knowledge(policy)
    settings = get_settings()
    _count(body, settings)
    if not body.consent:
        raise HTTPException(status_code=422, detail="Serve il consenso esplicito (consent=true): la generazione usa il modello cloud di OmniRoute.")
    if _running >= settings.GEN_MAX_CONCURRENT:
        raise HTTPException(status_code=429, detail="Ci sono già troppe generazioni in corso: riprova tra poco.")
    if body.max_calls is not None:
        settings = settings.model_copy(update={"GEN_MAX_CALLS": min(body.max_calls, settings.GEN_MAX_CALLS)})
    _running += 1
    try:
        return await study_generate.generate(
            kind, username, source_id=body.source_id, topic=body.topic, count=body.count, difficulty=body.difficulty,
            language=body.language, options=body.options, settings=settings, factory=kfactory,
            vectors=vectors if settings.KG_VECTORS_ENABLED else None, deps=_retrieval_deps(kfactory, vectors, settings),
        )
    except study_generate.GenerateError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        _running -= 1


@router.post("/quiz")
async def generate_quiz(
    body: GenerateConfirmed,
    username: str = Depends(require_auth),
    policy: ToolPolicy = Depends(get_policy),
    vectors: kg_vectors.KnowledgeVectors = Depends(get_vectors),
    kfactory=Depends(get_knowledge_session_factory),
) -> dict:
    return await _run(study_generate.KIND_QUIZ, body, username, policy, vectors, kfactory)


@router.post("/flashcard")
async def generate_flashcards(
    body: GenerateConfirmed,
    username: str = Depends(require_auth),
    policy: ToolPolicy = Depends(get_policy),
    vectors: kg_vectors.KnowledgeVectors = Depends(get_vectors),
    kfactory=Depends(get_knowledge_session_factory),
) -> dict:
    return await _run(study_generate.KIND_FLASHCARDS, body, username, policy, vectors, kfactory)
