"""
Scratchpad di sessione (Fase 2): la "memoria di lavoro" di una chat.

È un piccolo documento JSON con sezioni fisse, salvato in `chat_sessions.session_memory`.
Contiene ciò che deve sopravvivere alla cronologia: decisioni prese, vincoli tecnici (percorsi,
porte, variabili), fatti accertati, cose da fare. Viene iniettato nel contesto del modello al
posto dei messaggi più vecchi, e può essere corretto a mano dall'utente (Inspector Memoria).

Formato:
    {"obiettivo": "…", "decisioni": ["…"], "vincoli": ["…"], "fatti": ["…"], "da_fare": ["…"]}

- l'API di scrittura (PUT) è STRICT: sezioni sconosciute o testi troppo lunghi sono errori;
- il caricamento dal database è TOLLERANTE: un blob vecchio, vuoto o rovinato non deve mai
  rompere una chat (si riparte da una memoria vuota e si registra un avviso).
"""
from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.logging_config import get_logger

logger = get_logger("session_memory")

MAX_ITEM_CHARS = 400
MAX_ITEMS_PER_SECTION = 40
MAX_GOAL_CHARS = 500

LIST_SECTIONS = ("decisioni", "vincoli", "fatti", "da_fare")
SECTION_TITLES = {
    "obiettivo": "Obiettivo",
    "decisioni": "Decisioni prese",
    "vincoli": "Vincoli e parametri tecnici",
    "fatti": "Fatti accertati",
    "da_fare": "Da fare",
}


class SessionMemory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    obiettivo: str = Field(default="", max_length=MAX_GOAL_CHARS)
    decisioni: list[str] = Field(default_factory=list, max_length=MAX_ITEMS_PER_SECTION)
    vincoli: list[str] = Field(default_factory=list, max_length=MAX_ITEMS_PER_SECTION)
    fatti: list[str] = Field(default_factory=list, max_length=MAX_ITEMS_PER_SECTION)
    da_fare: list[str] = Field(default_factory=list, max_length=MAX_ITEMS_PER_SECTION)

    @field_validator("obiettivo")
    @classmethod
    def _strip_goal(cls, v: str) -> str:
        return " ".join(v.split())

    @field_validator("decisioni", "vincoli", "fatti", "da_fare")
    @classmethod
    def _clean_items(cls, items: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in items:
            text = " ".join(item.split())
            if not text:
                continue  # le voci vuote (righe lasciate vuote nell'editor) si scartano
            if len(text) > MAX_ITEM_CHARS:
                raise ValueError(f"Ogni voce può avere al massimo {MAX_ITEM_CHARS} caratteri.")
            if text not in cleaned:  # niente doppioni
                cleaned.append(text)
        return cleaned

    def is_empty(self) -> bool:
        return not self.obiettivo and not any(getattr(self, s) for s in LIST_SECTIONS)


def dump_memory(memory: SessionMemory) -> str:
    return json.dumps(memory.model_dump(), ensure_ascii=False, separators=(",", ":"))


def size_chars(memory: SessionMemory) -> int:
    """Dimensione dello scratchpad serializzato (è il valore confrontato con MEMORY_MAX_CHARS)."""
    return len(dump_memory(memory))


def load_memory(raw: str | None) -> SessionMemory:
    """Legge il blob salvato; in caso di contenuto non valido recupera il possibile, mai un errore."""
    if not raw or not raw.strip():
        return SessionMemory()
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        logger.warning("session_memory non è JSON valido: riparto da una memoria vuota.")
        return SessionMemory()
    if not isinstance(data, dict):
        logger.warning("session_memory non è un oggetto JSON: riparto da una memoria vuota.")
        return SessionMemory()

    known = {k: v for k, v in data.items() if k == "obiettivo" or k in LIST_SECTIONS}
    try:
        return SessionMemory.model_validate(known)
    except ValidationError:
        pass
    # Recupero sezione per sezione: una sezione rovinata non fa perdere le altre.
    recovered: dict[str, object] = {}
    for key, value in known.items():
        try:
            SessionMemory.model_validate({key: value})
            recovered[key] = value
        except ValidationError:
            logger.warning("session_memory: sezione '%s' non valida, scartata.", key)
    return SessionMemory.model_validate(recovered)


def render_for_prompt(memory: SessionMemory) -> str:
    """Testo da mettere nel prompt di sistema; stringa vuota se la memoria è vuota."""
    if memory.is_empty():
        return ""
    lines = [
        "## Memoria della sessione",
        "Decisioni e fatti già stabiliti in questa conversazione: rispettali e non richiederli di nuovo.",
    ]
    if memory.obiettivo:
        lines.append(f"{SECTION_TITLES['obiettivo']}: {memory.obiettivo}")
    for section in LIST_SECTIONS:
        items = getattr(memory, section)
        if items:
            lines.append(f"{SECTION_TITLES[section]}:")
            lines.extend(f"- {item}" for item in items)
    return "\n".join(lines)
