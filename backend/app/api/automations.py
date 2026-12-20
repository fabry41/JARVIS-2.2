"""Automazioni (Blocco 12.2): elenco, creazione, modifica, attiva/disattiva, «esegui ora», elimina."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.database import async_session_factory
from app.models.database_models import Automation
from app.services import automations as au, notifier
from app.services import saved_tools as st

router = APIRouter(prefix="/automations", tags=["automations"])

_service: au.AutomationService | None = None


def build_service() -> au.AutomationService:
    from app.api.agent import launch_headless_run

    def notify(username: str, title: str, body: str, chat_id: str | None) -> None:
        notifier.notify(notifier.Notification(username, notifier.KIND_DONE, title, body, chat_id, tag=f"auto-{chat_id}"))

    return au.AutomationService(get_settings(), async_session_factory, launch_headless_run, notify=notify)


def get_service() -> au.AutomationService:
    global _service
    if _service is None:
        _service = build_service()
    return _service


def set_service(service: au.AutomationService | None) -> None:
    """Sostituisce il servizio (test) o lo azzera."""
    global _service
    _service = service


class AutomationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=120)
    kind: str = au.KIND_PROMPT
    prompt: str | None = Field(default=None, max_length=au.MAX_PROMPT_CHARS + 100)
    tool_name: str | None = Field(default=None, max_length=48)
    model: str = Field(default="auto", max_length=200)
    trigger: str = au.TRIGGER_SCHEDULE
    schedule: dict[str, Any] | None = None
    event: str | None = None
    notify: str = "problems"
    enabled: bool = True


class EnabledBody(BaseModel):
    enabled: bool


def _bad(exc: au.AutomationError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"code": exc.code, "message": exc.message})


async def _apply(a: Automation, body: AutomationBody, username: str) -> Automation:
    settings = get_settings()
    name, tool_name, sched = au.validate_fields(
        name=body.name, kind=body.kind, prompt=body.prompt, tool_name=body.tool_name, trigger=body.trigger, schedule=body.schedule,
        event=body.event, notify=body.notify, min_interval_min=settings.AUTOMATION_MIN_INTERVAL_MIN,
    )
    if tool_name is not None:
        row = await st.SavedToolStore(async_session_factory).get(username, tool_name)
        if row is None or row.kind == st.KIND_RECIPE:
            raise au.AutomationError("invalid_tool", f"Non esiste uno strumento eseguibile chiamato «{tool_name}» (le ricette non si eseguono da sole).")
    a.name, a.kind, a.prompt, a.tool_name, a.model = name, body.kind, (body.prompt or "").strip() or None, tool_name, body.model or "auto"
    a.trigger, a.event, a.notify, a.enabled = body.trigger, body.event if body.trigger == au.TRIGGER_EVENT else None, body.notify, body.enabled
    a.schedule_json = json.dumps(sched) if sched else None
    a.next_run_at = au.next_run(sched, au.now_utc(), settings.AUTOMATION_TIMEZONE) if sched and a.enabled else None
    return a


@router.get("", summary="Le tue automazioni")
async def list_automations(username: str = Depends(require_auth)) -> dict[str, Any]:
    svc = get_service()
    rows = await svc.store.list(username)
    settings = get_settings()
    return {
        "automations": [au.public(r) for r in rows], "max": settings.AUTOMATION_MAX_PER_USER, "enabled": settings.AUTOMATIONS_ENABLED,
        "events": au.EVENTS, "min_interval_min": settings.AUTOMATION_MIN_INTERVAL_MIN, "timezone": settings.AUTOMATION_TIMEZONE,
    }


@router.post("", summary="Crea un'automazione")
async def create_automation(body: AutomationBody, username: str = Depends(require_auth)) -> dict[str, Any]:
    svc = get_service()
    if await svc.store.count(username) >= get_settings().AUTOMATION_MAX_PER_USER:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "too_many", "message": "Hai raggiunto il numero massimo di automazioni."})
    try:
        a = await _apply(Automation(username=username, name="x", kind=au.KIND_PROMPT, trigger=au.TRIGGER_SCHEDULE, created_at=au.now_utc()), body, username)
        if any(r.name == a.name for r in await svc.store.list(username)):
            raise au.AutomationError("name_taken", f"Esiste già un'automazione «{a.name}».")
    except au.AutomationError as exc:
        raise _bad(exc) from exc
    return {"automation": au.public(await svc.store.create(a))}


@router.put("/{automation_id}", summary="Modifica un'automazione")
async def update_automation(automation_id: str, body: AutomationBody, username: str = Depends(require_auth)) -> dict[str, Any]:
    svc = get_service()
    a = await svc.store.get(username, automation_id)
    if a is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Automazione non trovata.")
    try:
        await _apply(a, body, username)
        if any(r.name == a.name and r.id != a.id for r in await svc.store.list(username)):
            raise au.AutomationError("name_taken", f"Esiste già un'automazione «{a.name}».")
    except au.AutomationError as exc:
        raise _bad(exc) from exc
    await svc.store.save(a)
    return {"automation": au.public(a)}


@router.patch("/{automation_id}", summary="Attiva o disattiva")
async def set_enabled(automation_id: str, body: EnabledBody, username: str = Depends(require_auth)) -> dict[str, Any]:
    svc = get_service()
    a = await svc.store.get(username, automation_id)
    if a is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Automazione non trovata.")
    a.enabled = body.enabled
    if a.trigger == au.TRIGGER_SCHEDULE:  # riattivata: riparte da adesso, non recupera le scadenze passate
        a.next_run_at = au.next_run(json.loads(a.schedule_json or "{}"), au.now_utc(), get_settings().AUTOMATION_TIMEZONE) if body.enabled else None
    await svc.store.save(a)
    return {"enabled": a.enabled, "next_run_at": au.public(a)["next_run_at"]}


@router.post("/disable-all", summary="Disattiva tutte le tue automazioni")
async def disable_all(username: str = Depends(require_auth)) -> dict[str, Any]:
    return {"disabled": await get_service().store.disable_all(username)}


@router.post("/{automation_id}/run", summary="Esegui ora")
async def run_now(automation_id: str, username: str = Depends(require_auth)) -> dict[str, Any]:
    svc = get_service()
    if not get_settings().AUTOMATIONS_ENABLED:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Le automazioni sono disattivate.")
    a = await svc.store.get(username, automation_id)
    if a is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Automazione non trovata.")
    if a.id in svc._running:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="È già in esecuzione.")
    svc._spawn(svc.run(a.id, username))
    return {"started": True}


@router.delete("/{automation_id}", summary="Elimina un'automazione")
async def delete_automation(automation_id: str, username: str = Depends(require_auth)) -> dict[str, Any]:
    if not await get_service().store.delete(username, automation_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Automazione non trovata.")
    return {"deleted": True}
