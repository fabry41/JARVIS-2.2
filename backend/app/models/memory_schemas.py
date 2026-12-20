"""
Schemi Pydantic (richieste e risposte) dell'API della memoria operativa (Fase 6).
"""
from __future__ import annotations

import datetime as dt
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Category = Literal["profilo", "progetti", "studio"]
Status = Literal["active", "pending", "rejected"]
OnConflict = Literal["ask", "replace", "keep_both"]


def _as_utc(value: dt.datetime) -> dt.datetime:
    """SQLite restituisce datetime senza fuso: sono sempre UTC, e il client deve saperlo (altrimenti li legge come locali)."""
    return value.replace(tzinfo=dt.timezone.utc) if value.tzinfo is None else value.astimezone(dt.timezone.utc)


class MemoryItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    category: Category
    content: str
    topic: str | None
    status: Status
    source: Literal["manual", "reflection"]
    confidence: float | None
    evidence: str | None
    source_chat_id: str | None
    # Proposta sostitutiva: se approvata elimina la voce attiva `supersedes_id` (il cui testo è in `supersedes_content`).
    supersedes_id: str | None = None
    supersedes_content: str | None = None
    created_at: dt.datetime
    updated_at: dt.datetime

    @field_validator("created_at", "updated_at")
    @classmethod
    def _utc(cls, value: dt.datetime) -> dt.datetime:
        return _as_utc(value)


class MemoryCreateResponse(MemoryItemResponse):
    """Voce creata + cosa è successo: `created`, `updated` (ha affinato una voce generica), `replaced` (ha sostituito una
    voce contraddetta) o `restored` (era ignorata)."""

    outcome: Literal["created", "updated", "replaced", "restored"]


class ReflectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chat_id: str = Field(min_length=1, max_length=64)


class MemoryContextResponse(BaseModel):
    """Anteprima di ciò che il modello riceve: il blocco di memoria nel prompt di sistema (solo voci attive)."""

    enabled: bool       # USER_MEMORY_INJECT: se False il blocco NON viene inviato al modello
    shown: int
    omitted: int
    chars: int
    max_chars: int
    text: str


class ReflectResponse(BaseModel):
    """Esito di una riflessione su richiesta: `status` è uno tra done, not_enough_messages, busy, failed, rejected…"""

    status: str
    detail: str | None
    proposed: int
    skipped: dict[str, int]
    items: list[MemoryItemResponse]


class MemoryCategoryCounts(BaseModel):
    active: int
    pending: int


class MemoryListResponse(BaseModel):
    items: list[MemoryItemResponse]
    counts: dict[str, MemoryCategoryCounts]
    pending_total: int
    max_items: int
    max_item_chars: int


class MemoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Category
    content: str = Field(min_length=1, max_length=5000)  # il limite vero (configurabile) lo applica l'archivio, con un messaggio chiaro
    topic: str | None = Field(default=None, max_length=500)
    # Se contraddice una voce già presente: `ask` = 409 con la voce in conflitto; `replace` = la sostituisce; `keep_both` = salva comunque.
    on_conflict: OnConflict = "ask"


class MemoryUpdate(BaseModel):
    """Modifica parziale: solo i campi presenti nel corpo cambiano (`topic: null` cancella l'argomento)."""

    model_config = ConfigDict(extra="forbid")

    category: Category | None = None
    content: str | None = Field(default=None, max_length=5000)
    topic: str | None = Field(default=None, max_length=500)
    on_conflict: OnConflict = "ask"  # `replace` elimina l'altra voce (registrato); `keep_both` le tiene entrambe

    def changes(self) -> dict[str, Any]:
        sent = self.model_fields_set
        data: dict[str, Any] = {}
        if "category" in sent and self.category is not None:
            data["category"] = self.category
        if "content" in sent and self.content is not None:
            data["content"] = self.content
        if "topic" in sent:
            data["topic"] = self.topic
        return data


class MemoryEventResponse(BaseModel):
    id: int
    item_id: str
    action: str
    actor: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    at: dt.datetime

    @field_validator("at")
    @classmethod
    def _utc(cls, value: dt.datetime) -> dt.datetime:
        return _as_utc(value)

    @field_validator("before", "after", mode="before")
    @classmethod
    def _parse_json(cls, value: Any) -> Any:
        if isinstance(value, str):
            try:
                return json.loads(value)
            except ValueError:
                return None
        return value
