"""Strumenti salvati dall'agente (Blocco 11.4): elenco, attiva/disattiva, elimina. Creare uno strumento NON si fa da qui: lo propone
l'agente e l'utente lo approva nel momento (così ogni strumento nasce da un comando davvero eseguito e visto)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from app.core.dependencies import require_auth
from app.database import async_session_factory
from app.services import saved_tools as st
from app.services.local_tools import ToolRefusal, ToolRuntime, check_saveable, get_tool_runtime

router = APIRouter(prefix="/saved-tools", tags=["saved-tools"])


class EnabledBody(BaseModel):
    enabled: bool


class FromRunBody(BaseModel):
    chat_id: str
    name: str
    kind: str
    description: str
    language: str | None = None
    body: str


def _store() -> st.SavedToolStore:
    return st.SavedToolStore(async_session_factory)


@router.get("", summary="I tuoi strumenti salvati")
async def list_tools(username: str = Depends(require_auth)) -> dict[str, Any]:
    rows = await _store().list(username)
    return {"tools": [st.public(r) for r in rows], "max": st.MAX_PER_USER}


@router.post("", summary="Salva come strumento un comando appena eseguito (il clic dell'utente è l'approvazione)")
async def save_from_run(body: FromRunBody, username: str = Depends(require_auth), rt: ToolRuntime = Depends(get_tool_runtime)) -> dict[str, Any]:
    """Stessi controlli del salvataggio proposto dall'agente (segreti, rischio, comando già eseguito con exit_code 0 in questa chat)."""
    if rt.category_blocked("saved_tools"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Gli strumenti salvati sono disattivati.")
    try:
        name, language, text = check_saveable(rt, chat_id=body.chat_id, name=body.name, kind=body.kind, description=body.description, language=body.language, body=body.body)
        store = _store()
        if await store.get(username, name) is not None:
            raise ToolRefusal("invalid", "name_taken", f"Esiste già uno strumento «{name}»: scegli un altro nome.")
        tool = await store.create(username, name=name, kind=body.kind, description=body.description, language=language, body=text, chat_id=body.chat_id)
    except ToolRefusal as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"code": exc.code, "message": exc.message}) from exc
    except st.SavedToolError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"code": exc.code, "message": exc.message}) from exc
    try:
        rt._audit(
            tool="saved_tool_save", outcome="ok", actor=username, origin="user_button", arguments={"name": tool.name, "kind": tool.kind},
            code=None, duration_ms=0, chat_id=body.chat_id, summary={"name": tool.name, "kind": tool.kind, "body_sha256": tool.body_sha256, "chars": len(text)}, long_fields={},
        )
    except Exception:  # pragma: no cover - lo strumento è già salvato e visibile in elenco; l'audit mancato si vede nei log
        pass
    return {"saved": True, "tool": st.public(tool)}


@router.patch("/{tool_id}", summary="Attiva o disattiva uno strumento")
async def set_enabled(tool_id: str, body: EnabledBody, username: str = Depends(require_auth)) -> dict[str, Any]:
    if not await _store().set_enabled(username, tool_id, body.enabled):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Strumento non trovato.")
    return {"enabled": body.enabled}


@router.post("/disable-all", summary="Disattiva tutti i tuoi strumenti salvati")
async def disable_all(username: str = Depends(require_auth)) -> dict[str, Any]:
    return {"disabled": await _store().disable_all(username)}


@router.delete("/{tool_id}", summary="Elimina uno strumento")
async def delete_tool(tool_id: str, username: str = Depends(require_auth)) -> dict[str, Any]:
    if not await _store().delete(username, tool_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Strumento non trovato.")
    return {"deleted": True}
