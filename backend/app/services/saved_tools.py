"""
Registro degli strumenti riutilizzabili salvati dall'agente (Blocco 11.4).

Qui vive solo la LOGICA DEL REGISTRO (validazione, limiti, archivio per utente). Eseguire uno strumento salvato NON passa da qui: gli
handler in `local_tools` rimandano al terminale vero (sandbox o host), così rischio, approvazioni, kill switch e audit sono identici a
quelli di un comando scritto al momento. Nessuna corsia preferenziale per il codice «già approvato una volta».
"""
from __future__ import annotations

import datetime as dt
import hashlib
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func
from sqlmodel import select

from app.models.database_models import SavedTool

KIND_SANDBOX = "sandbox"
KIND_HOST = "host"
KIND_RECIPE = "recipe"
KINDS = (KIND_SANDBOX, KIND_HOST, KIND_RECIPE)
LANGUAGES = {KIND_SANDBOX: ("bash", "python"), KIND_HOST: ("powershell", "cmd"), KIND_RECIPE: (None,)}

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,39}$")
MAX_PER_USER = 100
MAX_BODY_CHARS = 8000
MAX_DESC_CHARS = 300


class SavedToolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def sha256_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def validate(name: str, kind: str, description: str, language: str | None, body: str) -> tuple[str, str | None]:
    """Controlla i campi e restituisce (nome normalizzato, linguaggio). Solleva SavedToolError."""
    name = (name or "").strip().lower()
    if not NAME_RE.match(name):
        raise SavedToolError("invalid_name", "Nome non valido: usa 3–40 caratteri minuscoli, cifre o _, iniziando con una lettera (es. stato_docker).")
    if kind not in KINDS:
        raise SavedToolError("invalid_kind", f"Tipo non valido: usa uno tra {', '.join(KINDS)}.")
    language = (language or None) if kind != KIND_RECIPE else None
    if language not in LANGUAGES[kind]:
        allowed = ", ".join(l for l in LANGUAGES[kind] if l) or "nessuno"
        raise SavedToolError("invalid_language", f"Linguaggio non valido per «{kind}»: ammessi {allowed}.")
    if not (description or "").strip() or len(description) > MAX_DESC_CHARS:
        raise SavedToolError("invalid_description", f"Serve una descrizione di 1–{MAX_DESC_CHARS} caratteri (quando usare lo strumento).")
    if not (body or "").strip():
        raise SavedToolError("empty_body", "Il contenuto dello strumento è vuoto.")
    if len(body) > MAX_BODY_CHARS:
        raise SavedToolError("body_too_long", f"Contenuto troppo lungo: massimo {MAX_BODY_CHARS} caratteri.")
    return name, language


def public(tool: SavedTool, *, with_body: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": tool.id, "name": tool.name, "kind": tool.kind, "description": tool.description, "language": tool.language,
        "enabled": tool.enabled, "use_count": tool.use_count,
        "created_at": tool.created_at.isoformat() if tool.created_at else None,
        "last_used_at": tool.last_used_at.isoformat() if tool.last_used_at else None,
    }
    if with_body:
        out["body"] = tool.body
    return out


@dataclass
class SavedToolStore:
    """Archivio per utente: ogni metodo filtra SEMPRE per `username` (un utente non vede né tocca gli strumenti di un altro)."""

    factory: Any

    async def list(self, username: str, *, enabled_only: bool = False) -> list[SavedTool]:
        async with self.factory() as db:
            stmt = select(SavedTool).where(SavedTool.username == username)
            if enabled_only:
                stmt = stmt.where(SavedTool.enabled == True)  # noqa: E712 — espressione SQL
            rows = (await db.execute(stmt.order_by(SavedTool.name))).scalars().all()
            return list(rows)

    async def get(self, username: str, name: str) -> SavedTool | None:
        async with self.factory() as db:
            return (await db.execute(select(SavedTool).where(SavedTool.username == username, SavedTool.name == name))).scalars().first()

    async def create(self, username: str, *, name: str, kind: str, description: str, language: str | None, body: str, chat_id: str | None) -> SavedTool:
        name, language = validate(name, kind, description, language, body)
        async with self.factory() as db:
            count = (await db.execute(select(func.count()).select_from(SavedTool).where(SavedTool.username == username))).scalar_one()
            if count >= MAX_PER_USER:
                raise SavedToolError("too_many", f"Hai già {MAX_PER_USER} strumenti salvati: eliminane qualcuno prima di salvarne altri.")
            existing = (await db.execute(select(SavedTool).where(SavedTool.username == username, SavedTool.name == name))).scalars().first()
            if existing is not None:
                raise SavedToolError("name_taken", f"Esiste già uno strumento «{name}»: scegli un altro nome (o chiedi all'utente di eliminare il vecchio).")
            tool = SavedTool(
                username=username, name=name, kind=kind, description=description.strip(), language=language, body=body,
                body_sha256=sha256_of(body), created_chat_id=chat_id,
            )
            db.add(tool)
            await db.commit()
            await db.refresh(tool)
            return tool

    async def mark_used(self, tool_id: str) -> None:
        async with self.factory() as db:
            tool = await db.get(SavedTool, tool_id)
            if tool is not None:
                tool.use_count += 1
                tool.last_used_at = dt.datetime.now(dt.timezone.utc)
                await db.commit()

    async def set_enabled(self, username: str, tool_id: str, enabled: bool) -> bool:
        async with self.factory() as db:
            tool = await db.get(SavedTool, tool_id)
            if tool is None or tool.username != username:
                return False
            tool.enabled = enabled
            await db.commit()
            return True

    async def disable_all(self, username: str) -> int:
        async with self.factory() as db:
            rows = (await db.execute(select(SavedTool).where(SavedTool.username == username, SavedTool.enabled == True))).scalars().all()  # noqa: E712
            for r in rows:
                r.enabled = False
            await db.commit()
            return len(rows)

    async def delete(self, username: str, tool_id: str) -> bool:
        async with self.factory() as db:
            tool = await db.get(SavedTool, tool_id)
            if tool is None or tool.username != username:
                return False
            await db.delete(tool)
            await db.commit()
            return True
