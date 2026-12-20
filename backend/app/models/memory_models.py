"""
Modelli della memoria operativa (Fase 6), nel database separato `users_memory.db`.

Usano una `DeclarativeBase` propria (non SQLModel) proprio perché il loro metadata deve restare
distinto da quello del database principale.

- `MemoryItem`: una voce di memoria (una frase) con categoria, stato e provenienza.
- `MemoryEvent`: registro delle modifiche (chi, cosa, prima/dopo). Sopravvive alla cancellazione
  della voce: serve a ricostruire cosa è successo alla memoria.
"""
from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import DateTime, Float, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Categorie = schede della vista «Memoria JARVIS»
CATEGORY_PROFILO = "profilo"    # preferenze, vincoli, obiettivi, informazioni stabili dell'utente
CATEGORY_PROGETTI = "progetti"  # decisioni architetturali, configurazioni, errori noti
CATEGORY_STUDIO = "studio"      # argomenti, esami, formule, concetti collegati
CATEGORIES = (CATEGORY_PROFILO, CATEGORY_PROGETTI, CATEGORY_STUDIO)

# Stato di una voce
STATUS_ACTIVE = "active"      # confermata: entra nel contesto del modello
STATUS_PENDING = "pending"    # proposta dal Reflection Worker: attende l'utente, NON entra nel contesto
STATUS_REJECTED = "rejected"  # ignorata dall'utente: resta come «lapide» e impedisce di riproporla
STATUSES = (STATUS_ACTIVE, STATUS_PENDING, STATUS_REJECTED)

# Chi ha creato la voce
SOURCE_MANUAL = "manual"
SOURCE_REFLECTION = "reflection"
SOURCES = (SOURCE_MANUAL, SOURCE_REFLECTION)

# Azioni del registro
ACTION_CREATED = "created"
ACTION_PROPOSED = "proposed"
ACTION_EDITED = "edited"
ACTION_APPROVED = "approved"
ACTION_REJECTED = "rejected"
ACTION_RESTORED = "restored"
ACTION_DELETED = "deleted"

ACTOR_USER = "user"
ACTOR_REFLECTION = "reflection"


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _new_uuid() -> str:
    return str(uuid.uuid4())


class MemoryBase(DeclarativeBase):
    """Base dei modelli del database della memoria (metadata separato da quello di jarvis.db)."""


class MemoryItem(MemoryBase):
    __tablename__ = "memory_items"
    __table_args__ = (
        # Una sola voce per (utente, categoria, testo normalizzato): è la deduplicazione esatta.
        UniqueConstraint("owner", "category", "content_key", name="uq_memory_owner_category_key"),
        Index("ix_memory_owner_status", "owner", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    owner: Mapped[str] = mapped_column(String(64), nullable=False)  # username (subject del JWT)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_key: Mapped[str] = mapped_column(String(600), nullable=False)  # testo normalizzato, per i doppioni
    topic: Mapped[str | None] = mapped_column(String(120), nullable=True)  # es. nome del progetto o dell'esame
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=STATUS_ACTIVE)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default=SOURCE_MANUAL)
    # Solo per le proposte del Reflection Worker: quanto è sicuro il modello, perché l'ha dedotta, da quale chat.
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_chat_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # Solo per le proposte «sostitutive» del Reflection Worker (fusione, aggiornamento, contraddizione): se l'utente le
    # approva, la voce attiva indicata qui viene sostituita (eliminata, con registro). NULL = proposta normale.
    supersedes_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class MemoryEvent(MemoryBase):
    __tablename__ = "memory_events"
    __table_args__ = (Index("ix_memory_events_owner_at", "owner", "at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner: Mapped[str] = mapped_column(String(64), nullable=False)
    item_id: Mapped[str] = mapped_column(String(36), nullable=False)  # niente FK: il registro sopravvive alla voce
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    actor: Mapped[str] = mapped_column(String(16), nullable=False)
    before: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON della voce prima
    after: Mapped[str | None] = mapped_column(Text, nullable=True)   # JSON della voce dopo
    at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class ReflectionState(MemoryBase):
    """Avanzamento del Reflection Worker per chat: quanti messaggi ha già analizzato e com'è andata l'ultima volta."""

    __tablename__ = "reflection_state"

    chat_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner: Mapped[str] = mapped_column(String(64), nullable=False)
    message_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # messaggi (utente+assistente) già analizzati
    last_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_proposed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # fallimenti di fila
    last_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
