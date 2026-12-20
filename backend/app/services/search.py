"""
Ricerca ibrida sui documenti (Fase 2): gamba DENSA (embedding semantico) + gamba SPARSE
(BM25 sulle parole esatte), fuse con Reciprocal Rank Fusion.

Le due gambe sono interrogazioni Qdrant separate e la fusione è fatta qui: così ogni
risultato porta con sé
- `score`: punteggio RRF (somma di 1/(60+posizione) in ciascuna gamba; serve solo a ordinare,
  non è in una scala fissa);
- `similarity`: similarità coseno esatta tra domanda e porzione (calcolata dai vettori, anche
  per le porzioni trovate solo da BM25). Attenzione: con i modelli E5/Gemma i coseni dei
  passaggi pertinenti stanno tipicamente in una banda alta e stretta; il valore va letto
  come ordinamento, e le soglie di "confidenza" vanno calibrate sui dati reali;
- `sources`: quali gambe l'hanno trovata (["dense"], ["sparse"] o entrambe): è il modo di
  vedere se la ricerca testuale sta coprendo i buchi del modello semantico.

Isolamento: ogni ricerca è ristretta ai chunk dell'utente (payload `user_id`) e ai soli
documenti indicizzati.
"""
from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field

from qdrant_client import models

from app.services import sparse
from app.services.qdrant_store import DENSE_VECTOR_NAME, QdrantStore

RRF_K = 60


@dataclass(frozen=True)
class SearchFilters:
    corso: str | None = None
    professore: str | None = None
    anno: str | None = None
    argomento: str | None = None
    doc_type: str | None = None
    doc_ids: list[str] | None = None  # restringe a questi documenti (già verificati dall'API)


@dataclass
class SearchHit:
    point_id: str
    doc_id: str
    filename: str
    pagina: int
    chunk_index: int
    text: str
    similarity: float
    score: float
    sources: list[str] = field(default_factory=list)
    corso: str | None = None
    professore: str | None = None
    anno: str | None = None
    argomento: str | None = None
    doc_type: str | None = None
    relevance: float | None = None  # punteggio 0..1 del reranker, se usato


def build_filter(user_id: str, allowed_doc_ids: list[str], filters: SearchFilters) -> models.Filter:
    """Filtro Qdrant: sempre utente + documenti ammessi; in più i filtri richiesti (corrispondenza esatta)."""
    must: list[models.Condition] = [
        models.FieldCondition(key="user_id", match=models.MatchValue(value=user_id)),
        models.FieldCondition(key="doc_id", match=models.MatchAny(any=allowed_doc_ids)),
    ]
    for key in ("corso", "professore", "anno", "argomento", "doc_type"):
        value = getattr(filters, key)
        if value:
            must.append(models.FieldCondition(key=key, match=models.MatchValue(value=value)))
    return models.Filter(must=must)


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _dense_vector(point: models.ScoredPoint) -> list[float] | None:
    vector = point.vector
    if isinstance(vector, dict):
        vector = vector.get(DENSE_VECTOR_NAME)
    return list(vector) if vector else None


async def hybrid_search(
    *,
    store: QdrantStore,
    embedder,
    query: str,
    user_id: str,
    allowed_doc_ids: list[str],
    filters: SearchFilters | None = None,
    top_k: int = 8,
    candidates: int = 50,
    min_similarity: float = 0.0,
    stats: dict | None = None,
) -> list[SearchHit]:
    """
    Ricerca ibrida; restituisce al massimo `top_k` risultati ordinati per rilevanza.

    `min_similarity` scarta, PRIMA del taglio a `top_k`, i risultati con coseno inferiore: se
    nessuno è abbastanza pertinente la lista è vuota ("non è nei documenti"). Vale anche per i
    risultati trovati solo da BM25: una corrispondenza di parole con un passaggio che non parla
    dell'argomento non basta.
    """
    if not allowed_doc_ids:
        return []
    query_filter = build_filter(user_id, allowed_doc_ids, filters or SearchFilters())
    query_vector = await embedder.embed_query(query)
    query_sparse = sparse.encode_query(query)

    legs = [store.search_leg(using="dense", query=query_vector, query_filter=query_filter, limit=candidates)]
    if query_sparse.indices:  # una domanda senza parole utili non ha gamba BM25
        legs.append(store.search_leg(using="sparse", query=query_sparse, query_filter=query_filter, limit=candidates))
    dense_points, *rest = await asyncio.gather(*legs)
    sparse_points = rest[0] if rest else []

    fused: dict[str, SearchHit] = {}
    vectors: dict[str, list[float]] = {}
    for leg_name, points in (("dense", dense_points), ("sparse", sparse_points)):
        for rank, point in enumerate(points, start=1):
            pid = str(point.id)
            payload = point.payload or {}
            hit = fused.get(pid)
            if hit is None:
                hit = fused[pid] = SearchHit(
                    point_id=pid,
                    doc_id=payload.get("doc_id", ""),
                    filename=payload.get("filename", ""),
                    pagina=int(payload.get("pagina", 0)),
                    chunk_index=int(payload.get("chunk_index", 0)),
                    text=payload.get("text", ""),
                    similarity=0.0,
                    score=0.0,
                    corso=payload.get("corso"),
                    professore=payload.get("professore"),
                    anno=payload.get("anno"),
                    argomento=payload.get("argomento"),
                    doc_type=payload.get("doc_type"),
                )
            hit.score += 1.0 / (RRF_K + rank)
            hit.sources.append(leg_name)
            vector = _dense_vector(point)
            if vector is not None:
                vectors[pid] = vector

    for pid, hit in fused.items():
        hit.similarity = cosine(query_vector, vectors[pid]) if pid in vectors else 0.0

    if stats is not None:  # diagnostica: miglior coseno trovato PRIMA della soglia
        stats["candidates"] = len(fused)
        stats["best_similarity"] = max((h.similarity for h in fused.values()), default=None)
    pertinent = [h for h in fused.values() if h.similarity >= min_similarity]
    ranked = sorted(pertinent, key=lambda h: (-h.score, -h.similarity, h.doc_id, h.chunk_index))
    return ranked[:top_k]
