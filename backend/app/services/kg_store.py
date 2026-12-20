"""
Archivio del grafo della conoscenza (Fase 7.1): lettura e scrittura in `knowledge_graph.db`.

Regole:
- tutto è per `owner` (username); nessuna funzione legge o scrive dati di un altro utente;
- la scrittura di una fonte è TRANSAZIONALE (`replace_graph`): o il nuovo contributo sostituisce per intero il
  vecchio, o il vecchio resta com'era (un'indicizzazione fallita o annullata non danneggia mai il grafo esistente);
- cancellare una fonte elimina solo le SUE menzioni: le entità e le relazioni che restano senza menzioni spariscono,
  quelle citate anche da altre fonti restano (nessun nodo orfano, nessuna perdita di dati altrui);
- la descrizione di un'entità non è salvata sul nodo ma ricavata dalle menzioni (così non invecchia quando si toglie
  una fonte): `entity_description` sceglie la più ricca.
"""
from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging_config import get_logger
from app.models.knowledge_models import (
    STATUS_READY,
    KgCache,
    KgEntity,
    KgEntityMention,
    KgRelation,
    KgRelationMention,
    KgSegment,
    KgSource,
)
from app.services.kg_extract import Extraction, Segment, normalize_key

logger = get_logger("kg_store")

_CHUNK = 400  # elementi per clausola IN (il limite dei parametri di SQLite è molto più alto: resta un margine)

PROGRESS_FIELDS = frozenset({
    "status", "detail", "segments_total", "segments_done", "segments_failed", "llm_calls", "cached_segments",
    "tokens_in", "tokens_out", "finished_at", "started_at",
})


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _chunks(items: Sequence, size: int = _CHUNK) -> Iterable[Sequence]:
    for start in range(0, len(items), size):
        yield items[start:start + size]


# ------------------------------------------------------------------------------------------- fonti

async def get_source(db: AsyncSession, owner: str, source_id: str) -> KgSource | None:
    source = await db.get(KgSource, source_id)
    return source if source is not None and source.owner == owner else None


async def get_source_by_ref(db: AsyncSession, owner: str, kind: str, ref: str) -> KgSource | None:
    stmt = select(KgSource).where(KgSource.owner == owner, KgSource.kind == kind, KgSource.ref == ref)
    return (await db.execute(stmt)).scalars().first()


async def list_sources(db: AsyncSession, owner: str) -> list[KgSource]:
    stmt = select(KgSource).where(KgSource.owner == owner).order_by(KgSource.updated_at.desc())
    return list((await db.execute(stmt)).scalars())


async def find_sources_by_ref(db: AsyncSession, kind: str, ref: str) -> list[KgSource]:
    """Fonti di qualunque utente con quel riferimento (serve alla pulizia quando un documento viene eliminato)."""
    stmt = select(KgSource).where(KgSource.kind == kind, KgSource.ref == ref)
    return list((await db.execute(stmt)).scalars())


async def begin_indexing(
    db: AsyncSession, *, owner: str, kind: str, ref: str, title: str, model: str,
    segments_total: int, consent_max_calls: int, status: str = "indexing",
) -> KgSource:
    """Crea la fonte o la riporta a «in corso» azzerando gli avanzamenti e i costi dell'indicizzazione PRECEDENTE.
    Conteggi di entità/relazioni e `content_hash` restano quelli del grafo esistente finché non lo si sostituisce."""
    source = await get_source_by_ref(db, owner, kind, ref)
    now = _now()
    if source is None:
        source = KgSource(owner=owner, kind=kind, ref=ref, title=title[:255])
        db.add(source)
    source.title = title[:255]
    source.status = status  # «pending» per i file di un lotto in attesa del proprio turno
    source.detail = None
    source.model = model
    source.segments_total = segments_total
    source.segments_done = 0
    source.segments_failed = 0
    source.llm_calls = 0
    source.cached_segments = 0
    source.tokens_in = 0
    source.tokens_out = 0
    source.consent_max_calls = consent_max_calls
    source.started_at = now if status == "indexing" else None
    source.finished_at = None
    source.updated_at = now
    await db.commit()
    return source


async def fail_pending(db: AsyncSession, source_ids: Sequence[str], status: str, detail: str) -> int:
    """Chiude con `status`/`detail` le fonti di un lotto rimaste «pending» (mai quelle già partite o finite)."""
    done = 0
    now = _now()
    for part in _chunks(list(source_ids)):
        result = await db.execute(
            update(KgSource).where(KgSource.id.in_(part), KgSource.status == "pending")
            .values(status=status, detail=detail[:1000], finished_at=now, updated_at=now)
        )
        done += result.rowcount or 0
    await db.commit()
    return done


async def update_progress(db: AsyncSession, source_id: str, **fields) -> None:
    """Aggiorna avanzamento/stato di una fonte. Solo i campi di PROGRESS_FIELDS (un nome sbagliato è un bug: solleva)."""
    unknown = set(fields) - PROGRESS_FIELDS
    if unknown:
        raise ValueError(f"Campi non aggiornabili: {sorted(unknown)}")
    if "detail" in fields and fields["detail"] is not None:
        fields["detail"] = str(fields["detail"])[:1000]
    await db.execute(update(KgSource).where(KgSource.id == source_id).values(updated_at=_now(), **fields))
    await db.commit()


async def delete_source(db: AsyncSession, source_id: str) -> bool:
    """Elimina la fonte e il suo contributo al grafo. True se esisteva."""
    source = await db.get(KgSource, source_id)
    if source is None:
        return False
    await _remove_contributions(db, source.owner, source_id)
    await db.delete(source)
    await db.commit()
    return True


# ------------------------------------------------------------------------------ scrittura del grafo

async def _remove_contributions(db: AsyncSession, owner: str, source_id: str) -> None:
    """Toglie segmenti e menzioni della fonte, poi entità e relazioni rimaste senza menzioni. Non fa commit."""
    await db.execute(delete(KgRelationMention).where(KgRelationMention.source_id == source_id))
    await db.execute(delete(KgEntityMention).where(KgEntityMention.source_id == source_id))
    await db.execute(delete(KgSegment).where(KgSegment.source_id == source_id))
    await db.execute(
        delete(KgRelation).where(
            KgRelation.owner == owner, ~KgRelation.id.in_(select(KgRelationMention.relation_id)),
        )
    )
    await db.execute(
        delete(KgEntity).where(
            KgEntity.owner == owner, ~KgEntity.id.in_(select(KgEntityMention.entity_id)),
        )
    )
    # Difesa: una relazione non può sopravvivere a uno dei suoi estremi.
    await db.execute(
        delete(KgRelation).where(
            KgRelation.owner == owner,
            (~KgRelation.a_id.in_(select(KgEntity.id))) | (~KgRelation.b_id.in_(select(KgEntity.id))),
        )
    )
    await db.execute(
        delete(KgRelationMention).where(~KgRelationMention.relation_id.in_(select(KgRelation.id)))
    )


async def _entities_by_key(db: AsyncSession, owner: str, keys: list[str]) -> dict[str, KgEntity]:
    found: dict[str, KgEntity] = {}
    for part in _chunks(keys):
        rows = await db.execute(select(KgEntity).where(KgEntity.owner == owner, KgEntity.name_key.in_(part)))
        for entity in rows.scalars():
            found[entity.name_key] = entity
    return found


async def replace_graph(
    db: AsyncSession,
    *,
    source_id: str,
    owner: str,
    segments: list[Segment],
    extractions: dict[int, Extraction],
    content_hash: str,
    status_detail: str | None = None,
    stats: dict | None = None,
) -> tuple[int, int]:
    """
    Sostituisce in UNA transazione il contributo della fonte con quello nuovo (`extractions`: indice del segmento →
    estrazione). Restituisce (entità, relazioni) di questa fonte. Se qualcosa fallisce, rollback: il grafo di prima
    resta intatto. `stats` aggiorna i costi reali (campi di PROGRESS_FIELDS).
    """
    try:
        await _remove_contributions(db, owner, source_id)

        segment_ids: dict[int, str] = {}
        for segment in segments:
            segment_id = str(uuid.uuid4())
            segment_ids[segment.idx] = segment_id
            db.add(KgSegment(id=segment_id, source_id=source_id, idx=segment.idx, label=segment.label, text=segment.text))

        # Entità: una per (owner, chiave normalizzata). Le nuove si creano, le esistenti si riusano.
        wanted: dict[str, tuple[str, str]] = {}
        for extraction in extractions.values():
            for entity in extraction.entities:
                key = normalize_key(entity.name)
                if key and key not in wanted:
                    wanted[key] = (entity.name, entity.type)
        existing = await _entities_by_key(db, owner, list(wanted))
        for key, (name, kind) in wanted.items():
            current = existing.get(key)
            if current is None:
                existing[key] = KgEntity(owner=owner, name=name[:200], name_key=key[:200], type=kind)
                db.add(existing[key])
        await db.flush()
        for key, (_name, kind) in wanted.items():
            current = existing[key]
            if current.type == "altro" and kind != "altro":
                current.type = kind  # un tipo specifico batte «altro»

        source_entities: set[str] = set()
        for idx, extraction in extractions.items():
            segment_id = segment_ids.get(idx)
            if segment_id is None:
                continue
            for entity in extraction.entities:
                node = existing.get(normalize_key(entity.name))
                if node is None:
                    continue
                source_entities.add(node.id)
                db.add(KgEntityMention(entity_id=node.id, source_id=source_id, segment_id=segment_id, description=entity.description))

        # Relazioni: non orientate, (a_id < b_id).
        pairs: dict[tuple[str, str], KgRelation] = {}
        involved = sorted({e.id for e in existing.values()})
        for part in _chunks(involved):
            rows = await db.execute(select(KgRelation).where(KgRelation.owner == owner, KgRelation.a_id.in_(part)))
            for relation in rows.scalars():
                pairs[(relation.a_id, relation.b_id)] = relation
        source_relations: set[str] = set()
        for idx, extraction in extractions.items():
            segment_id = segment_ids.get(idx)
            if segment_id is None:
                continue
            for relation in extraction.relations:
                a = existing.get(normalize_key(relation.a))
                b = existing.get(normalize_key(relation.b))
                if a is None or b is None or a.id == b.id:
                    continue
                pair = (a.id, b.id) if a.id < b.id else (b.id, a.id)
                node = pairs.get(pair)
                if node is None:
                    node = KgRelation(owner=owner, a_id=pair[0], b_id=pair[1])
                    db.add(node)
                    await db.flush()
                    pairs[pair] = node
                source_relations.add(node.id)
                db.add(KgRelationMention(
                    relation_id=node.id, source_id=source_id, segment_id=segment_id,
                    keywords=relation.keywords, description=relation.description,
                ))

        values: dict = {
            "status": STATUS_READY, "detail": (status_detail or None) and status_detail[:1000],
            "content_hash": content_hash, "entity_count": len(source_entities),
            "relation_count": len(source_relations), "finished_at": _now(), "updated_at": _now(),
        }
        for key, value in (stats or {}).items():
            if key in PROGRESS_FIELDS and key not in values:
                values[key] = value
        await db.execute(update(KgSource).where(KgSource.id == source_id).values(**values))
        await db.commit()
        return len(source_entities), len(source_relations)
    except BaseException:
        await db.rollback()
        raise


# ---------------------------------------------------------------------------------------------- cache

async def cache_get_many(db: AsyncSession, keys: Sequence[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for part in _chunks(list(keys)):
        rows = await db.execute(select(KgCache.key, KgCache.payload).where(KgCache.key.in_(part)))
        found.update({key: payload for key, payload in rows.all()})
    return found


async def cache_put(db: AsyncSession, key: str, payload: str) -> None:
    stmt = sqlite_insert(KgCache).values(key=key, payload=payload, created_at=_now()).on_conflict_do_nothing()
    await db.execute(stmt)
    await db.commit()


async def prune_cache(db: AsyncSession, max_entries: int) -> int:
    """Elimina i risultati più vecchi oltre `max_entries`. Restituisce quanti ne ha tolti."""
    total = (await db.execute(select(func.count()).select_from(KgCache))).scalar_one()
    extra = total - max_entries
    if extra <= 0:
        return 0
    oldest = select(KgCache.key).order_by(KgCache.created_at.asc()).limit(extra)
    await db.execute(delete(KgCache).where(KgCache.key.in_(oldest)))
    await db.commit()
    return extra


# ----------------------------------------------------------------------------------------- consultazione

@dataclass(frozen=True)
class EntityView:
    id: str
    name: str
    type: str
    mentions: int
    description: str


def entity_description(descriptions: Iterable[str]) -> str:
    """La descrizione più ricca tra quelle date alle menzioni (la più lunga: dice di più)."""
    return max((d for d in descriptions if d), key=len, default="")


async def _entity_views(db: AsyncSession, entities: list[KgEntity]) -> list[EntityView]:
    if not entities:
        return []
    ids = [e.id for e in entities]
    counts: dict[str, int] = {}
    best: dict[str, str] = {}
    for part in _chunks(ids):
        rows = await db.execute(
            select(KgEntityMention.entity_id, KgEntityMention.description).where(KgEntityMention.entity_id.in_(part))
        )
        for entity_id, description in rows.all():
            counts[entity_id] = counts.get(entity_id, 0) + 1
            if len(description or "") > len(best.get(entity_id, "")):
                best[entity_id] = description
    return [EntityView(e.id, e.name, e.type, counts.get(e.id, 0), best.get(e.id, "")) for e in entities]


async def top_entities_for_source(db: AsyncSession, owner: str, source_id: str, limit: int = 15) -> list[EntityView]:
    """Le entità più citate da UNA fonte (più menzioni prima)."""
    rows = await db.execute(
        select(KgEntityMention.entity_id, func.count().label("n"))
        .where(KgEntityMention.source_id == source_id)
        .group_by(KgEntityMention.entity_id)
        .order_by(func.count().desc())
        .limit(limit)
    )
    ranked = [(entity_id, n) for entity_id, n in rows.all()]
    if not ranked:
        return []
    entities = {
        e.id: e for e in (
            await db.execute(select(KgEntity).where(KgEntity.owner == owner, KgEntity.id.in_([r[0] for r in ranked])))
        ).scalars()
    }
    views = await _entity_views(db, [entities[i] for i, _ in ranked if i in entities])
    order = {entity_id: pos for pos, (entity_id, _n) in enumerate(ranked)}
    return sorted(views, key=lambda v: order[v.id])


async def search_entities(db: AsyncSession, owner: str, q: str | None, limit: int = 50) -> list[EntityView]:
    """Entità dell'utente il cui nome contiene `q` (senza `q`: tutte), le più citate per prime."""
    mention_count = (
        select(KgEntityMention.entity_id, func.count().label("n")).group_by(KgEntityMention.entity_id).subquery()
    )
    stmt = (
        select(KgEntity)
        .outerjoin(mention_count, mention_count.c.entity_id == KgEntity.id)
        .where(KgEntity.owner == owner)
    )
    key = normalize_key(q or "")
    if key:
        escaped = key.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(KgEntity.name_key.like(f"%{escaped}%", escape="\\"))
    stmt = stmt.order_by(func.coalesce(mention_count.c.n, 0).desc(), KgEntity.name_key.asc()).limit(limit)
    entities = list((await db.execute(stmt)).scalars())
    return await _entity_views(db, entities)


async def graph_snapshot(db: AsyncSession, owner: str, *, source_id: str | None = None, limit: int = 60) -> dict:
    """Sottografo da disegnare: le `limit` entità più citate (di UNA fonte se `source_id`) e le relazioni FRA di esse.
    `total_*` dicono quanto grafo resta fuori, così la UI può dichiarare che sta mostrando una parte."""
    limit = max(1, min(int(limit), 300))
    if source_id:
        ranked_stmt = (
            select(KgEntityMention.entity_id, func.count().label("n"))
            .join(KgEntity, KgEntity.id == KgEntityMention.entity_id)
            .where(KgEntityMention.source_id == source_id, KgEntity.owner == owner)
            .group_by(KgEntityMention.entity_id)
        )
    else:
        ranked_stmt = (
            select(KgEntityMention.entity_id, func.count().label("n"))
            .join(KgEntity, KgEntity.id == KgEntityMention.entity_id)
            .where(KgEntity.owner == owner)
            .group_by(KgEntityMention.entity_id)
        )
    ranked = (await db.execute(ranked_stmt.order_by(func.count().desc(), KgEntityMention.entity_id).limit(limit))).all()
    total_entities = (await db.execute(
        select(func.count(func.distinct(KgEntityMention.entity_id)))
        .join(KgEntity, KgEntity.id == KgEntityMention.entity_id)
        .where(KgEntity.owner == owner, *([KgEntityMention.source_id == source_id] if source_id else []))
    )).scalar_one()
    ids = [entity_id for entity_id, _n in ranked]
    if not ids:
        return {"nodes": [], "edges": [], "total_entities": 0, "total_relations": 0}
    entities = {e.id: e for e in (await db.execute(select(KgEntity).where(KgEntity.owner == owner, KgEntity.id.in_(ids)))).scalars()}
    views = {v.id: v for v in await _entity_views(db, [entities[i] for i in ids if i in entities])}
    nodes = [
        {"id": v.id, "name": v.name, "type": v.type, "mentions": dict(ranked)[v.id], "description": v.description}
        for v in (views[i] for i in ids if i in views)
    ]
    relation_stmt = select(KgRelation).where(KgRelation.owner == owner, KgRelation.a_id.in_(ids), KgRelation.b_id.in_(ids))
    relations = list((await db.execute(relation_stmt)).scalars())
    details: dict[str, list[tuple[str, str]]] = {}
    for part in _chunks([r.id for r in relations]):
        mention_stmt = select(KgRelationMention.relation_id, KgRelationMention.keywords, KgRelationMention.description).where(
            KgRelationMention.relation_id.in_(part), *([KgRelationMention.source_id == source_id] if source_id else [])
        )
        for relation_id, keywords, description in (await db.execute(mention_stmt)).all():
            details.setdefault(relation_id, []).append((keywords or "", description or ""))
    edges = []
    for r in sorted(relations, key=lambda r: (r.a_id, r.b_id)):
        mentions = details.get(r.id, [])
        if source_id and not mentions:
            continue                                    # la relazione esiste solo grazie ad altre fonti
        words = list(dict.fromkeys(k.strip() for kw, _d in mentions for k in kw.split(",") if k.strip()))[:3]
        edges.append({
            "id": r.id, "source": r.a_id, "target": r.b_id, "weight": max(1, len(mentions)),
            "keywords": ", ".join(words), "description": entity_description(d for _k, d in mentions),
        })
    total_relations = (await db.execute(select(func.count()).select_from(KgRelation).where(KgRelation.owner == owner))).scalar_one()
    return {"nodes": nodes, "edges": edges, "total_entities": total_entities, "total_relations": total_relations}


async def stats(db: AsyncSession, owner: str) -> dict:
    by_status = {
        status: n for status, n in (
            await db.execute(
                select(KgSource.status, func.count()).where(KgSource.owner == owner).group_by(KgSource.status)
            )
        ).all()
    }
    entities = (await db.execute(select(func.count()).select_from(KgEntity).where(KgEntity.owner == owner))).scalar_one()
    relations = (await db.execute(select(func.count()).select_from(KgRelation).where(KgRelation.owner == owner))).scalar_one()
    return {
        "sources": sum(by_status.values()),
        "sources_by_status": by_status,
        "entities": entities,
        "relations": relations,
    }
