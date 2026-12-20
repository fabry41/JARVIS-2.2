"""
Modelli del grafo della conoscenza (Fase 7, stile LightRAG), nel database separato `knowledge_graph.db`.

Come la memoria operativa (Fase 6) usano una `DeclarativeBase` propria: il loro metadata è distinto da quello di
`jarvis.db`, quindi il grafo si può fare a pezzi, salvare o ricostruire da solo (un solo file in `data/`).

Schema (tutto per `owner` = username):

- `KgSource`   una fonte indicizzata (un documento della Fase 2; dal Blocco 7.2 anche un file del workspace) con stato,
               avanzamento e costi reali.
- `KgSegment`  un pezzo di testo della fonte (la «prova» da citare): etichetta (pagine / righe) e testo.
- `KgEntity`   un'entità unica per utente (chiave normalizzata: «Teorema di Bayes» = «teorema di bayes»).
- `KgEntityMention`   dove un'entità compare (fonte + segmento) con la descrizione data in quel punto.
- `KgRelation` una relazione non orientata tra due entità (`a_id < b_id`).
- `KgRelationMention` dove la relazione compare, con parole chiave e descrizione.
- `KgCache`    risultati di estrazione già pagati, chiave = hash(versione prompt + modello + testo del segmento):
               la reindicizzazione di un testo invariato non richiama il cloud.

Cancellare o reindicizzare una fonte elimina SOLO le sue menzioni; entità e relazioni che restano senza menzioni
spariscono (nessun nodo orfano), quelle citate anche da altre fonti restano.
"""
from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

KIND_DOCUMENT = "document"    # documento caricato (Fase 2), testo letto da Qdrant
KIND_WORKSPACE = "workspace"  # file del workspace/codebase (Blocco 7.2)
KINDS = (KIND_DOCUMENT, KIND_WORKSPACE)

STATUS_PENDING = "pending"      # creata, non ancora partita
STATUS_INDEXING = "indexing"    # estrazione in corso
STATUS_READY = "ready"          # grafo disponibile
STATUS_FAILED = "failed"        # fallita o interrotta: il grafo precedente (se c'era) è intatto
STATUS_CANCELLED = "cancelled"  # annullata dall'utente: il grafo precedente (se c'era) è intatto
STATUSES = (STATUS_PENDING, STATUS_INDEXING, STATUS_READY, STATUS_FAILED, STATUS_CANCELLED)

# Tipi di entità ammessi (qualunque altro valore proposto dal modello diventa «altro»)
ENTITY_TYPES = (
    "persona", "organizzazione", "luogo", "evento", "concetto", "formula",
    "metodo", "tecnologia", "codice", "documento", "altro",
)


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _new_uuid() -> str:
    return str(uuid.uuid4())


class KnowledgeBase(DeclarativeBase):
    """Base dei modelli del database del grafo (metadata separato da quello di jarvis.db)."""


class KgSource(KnowledgeBase):
    __tablename__ = "kg_sources"
    __table_args__ = (
        UniqueConstraint("owner", "kind", "ref", name="uq_kg_source_ref"),
        Index("ix_kg_sources_owner_status", "owner", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    owner: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    ref: Mapped[str] = mapped_column(String(1024), nullable=False)  # id del documento oppure percorso del file
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)  # hash del testo indicizzato

    status: Mapped[str] = mapped_column(String(16), nullable=False, default=STATUS_PENDING)
    detail: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    model: Mapped[str | None] = mapped_column(String(255), nullable=True)

    segments_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    segments_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    segments_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Costi REALI dell'ultima indicizzazione: richieste al modello, segmenti riusati dalla cache, token (se riportati).
    llm_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cached_segments: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    consent_max_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # tetto approvato dall'utente

    entity_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    relation_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class KgSegment(KnowledgeBase):
    __tablename__ = "kg_segments"
    __table_args__ = (Index("ix_kg_segments_source_idx", "source_id", "idx"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    source_id: Mapped[str] = mapped_column(String(36), nullable=False)
    idx: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(64), nullable=False)  # «pagine 3–5», «righe 40–120»
    text: Mapped[str] = mapped_column(Text, nullable=False)


class KgEntity(KnowledgeBase):
    __tablename__ = "kg_entities"
    __table_args__ = (UniqueConstraint("owner", "name_key", name="uq_kg_entity_key"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    owner: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    name_key: Mapped[str] = mapped_column(String(200), nullable=False)
    type: Mapped[str] = mapped_column(String(24), nullable=False, default="altro")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class KgEntityMention(KnowledgeBase):
    __tablename__ = "kg_entity_mentions"
    __table_args__ = (
        Index("ix_kg_em_entity", "entity_id"),
        Index("ix_kg_em_source", "source_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source_id: Mapped[str] = mapped_column(String(36), nullable=False)
    segment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")


class KgRelation(KnowledgeBase):
    __tablename__ = "kg_relations"
    __table_args__ = (UniqueConstraint("owner", "a_id", "b_id", name="uq_kg_relation_pair"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    owner: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    a_id: Mapped[str] = mapped_column(String(36), nullable=False)  # a_id < b_id: la relazione non è orientata
    b_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class KgRelationMention(KnowledgeBase):
    __tablename__ = "kg_relation_mentions"
    __table_args__ = (
        Index("ix_kg_rm_relation", "relation_id"),
        Index("ix_kg_rm_source", "source_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    relation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source_id: Mapped[str] = mapped_column(String(36), nullable=False)
    segment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    keywords: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")


class KgCache(KnowledgeBase):
    __tablename__ = "kg_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[str] = mapped_column(Text, nullable=False)  # JSON dell'estrazione già validata
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, index=True)

