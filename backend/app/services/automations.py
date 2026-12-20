"""
Automazioni (Blocco 12.2): compiti che JARVIS esegue da soli, a orario o quando carichi un documento.

Principi:
- ogni esecuzione è una chat nuova («⚙ nome · data») con l'agente di sempre: stessi permessi, approvazioni, kill switch e audit.
  Se serve un'approvazione e non c'è nessuno, l'esecuzione aspetta, ti avvisa con una notifica e, se nessuno risponde, nega;
- una scadenza si «prenota» (si calcola la successiva) PRIMA di eseguire: un riavvio a metà non la fa ripartire due volte;
- se il backend era spento, si recupera UNA sola esecuzione, e solo se la scadenza è recente (AUTOMATION_CATCHUP_H);
- fail-open: un errore in un'automazione non ferma le altre né il backend.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging_config import get_logger
from app.models.database_models import Automation

logger = get_logger("automations")

KIND_PROMPT, KIND_SAVED_TOOL = "prompt", "saved_tool"
KINDS = (KIND_PROMPT, KIND_SAVED_TOOL)
TRIGGER_SCHEDULE, TRIGGER_EVENT = "schedule", "event"
EVENT_DOCUMENT = "document_uploaded"
EVENTS = {EVENT_DOCUMENT: "Quando carico un documento"}
NOTIFY_MODES = ("always", "problems", "never")
MAX_PROMPT_CHARS = 4000
STATUS_COMPLETED, STATUS_PROBLEM, STATUS_FAILED, STATUS_SKIPPED = "completed", "problem", "failed", "skipped"


class AutomationError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def utc(value: dt.datetime | None) -> dt.datetime | None:
    """SQLite restituisce date senza fuso: sono sempre UTC."""
    if value is None:
        return None
    return value.replace(tzinfo=dt.timezone.utc) if value.tzinfo is None else value.astimezone(dt.timezone.utc)


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


# ------------------------------------------------------------------------------------------------ orari
def validate_schedule(schedule: Any, *, min_interval_min: int = 5) -> dict[str, Any]:
    """Orario ammesso: {"type":"daily","time":"HH:MM","weekdays":[0..6]?} (lunedì=0) oppure {"type":"interval","minutes":N}."""
    if not isinstance(schedule, dict):
        raise AutomationError("invalid_schedule", "Orario non valido.")
    kind = schedule.get("type")
    if kind == "interval":
        minutes = schedule.get("minutes")
        if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes < min_interval_min or minutes > 7 * 24 * 60:
            raise AutomationError("invalid_schedule", f"L'intervallo deve essere tra {min_interval_min} minuti e 7 giorni.")
        return {"type": "interval", "minutes": minutes}
    if kind == "daily":
        raw = schedule.get("time")
        try:
            hh, mm = str(raw).split(":")
            hour, minute = int(hh), int(mm)
            if not (0 <= hour < 24 and 0 <= minute < 60) or len(mm) != 2:
                raise ValueError
        except ValueError:
            raise AutomationError("invalid_schedule", "L'ora deve essere nel formato HH:MM (es. 08:00).") from None
        days = schedule.get("weekdays")
        if days in (None, []):
            clean: list[int] | None = None
        elif isinstance(days, list) and all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6 for d in days):
            clean = sorted(set(days))
        else:
            raise AutomationError("invalid_schedule", "I giorni devono essere numeri da 0 (lunedì) a 6 (domenica).")
        out: dict[str, Any] = {"type": "daily", "time": f"{hour:02d}:{minute:02d}"}
        if clean and len(clean) < 7:
            out["weekdays"] = clean
        return out
    raise AutomationError("invalid_schedule", "Tipo di orario non riconosciuto: usa «daily» o «interval».")


def next_run(schedule: dict[str, Any], after: dt.datetime, tz_name: str) -> dt.datetime:
    """Prossima scadenza STRETTAMENTE dopo `after` (UTC). Gli orari «alle 08:00» sono nel fuso `tz_name`, ora legale compresa."""
    after = utc(after) or now_utc()
    if schedule["type"] == "interval":
        return after + dt.timedelta(minutes=int(schedule["minutes"]))
    tz = ZoneInfo(tz_name)
    hour, minute = (int(x) for x in schedule["time"].split(":"))
    days = schedule.get("weekdays")
    local_after = after.astimezone(tz)
    for offset in range(0, 9):
        day = local_after.date() + dt.timedelta(days=offset)
        if days and day.weekday() not in days:
            continue
        candidate = dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz).astimezone(dt.timezone.utc)
        if candidate > after:
            return candidate
    raise AutomationError("invalid_schedule", "Nessuna scadenza trovata.")  # pragma: no cover - 9 giorni coprono ogni settimana


def describe_schedule(schedule: dict[str, Any] | None) -> str:
    if not schedule:
        return ""
    if schedule["type"] == "interval":
        m = schedule["minutes"]
        return f"ogni {m} minuti" if m < 60 or m % 60 else f"ogni {m // 60} ore" if m != 60 else "ogni ora"
    names = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]
    days = schedule.get("weekdays")
    return f"{'ogni giorno' if not days else ', '.join(names[d] for d in days)} alle {schedule['time']}"


# ------------------------------------------------------------------------------------------- validazione
def validate_fields(
    *, name: str, kind: str, prompt: str | None, tool_name: str | None, trigger: str, schedule: Any, event: str | None, notify: str,
    min_interval_min: int = 5,
) -> tuple[str, str | None, dict[str, Any] | None]:
    """Controlla i campi. Restituisce (nome pulito, tool_name normalizzato, orario normalizzato)."""
    name = " ".join((name or "").split())
    if not 1 <= len(name) <= 60:
        raise AutomationError("invalid_name", "Il nome deve essere lungo da 1 a 60 caratteri.")
    if kind not in KINDS:
        raise AutomationError("invalid_kind", "Tipo non valido: «prompt» o «saved_tool».")
    if kind == KIND_PROMPT:
        if not (prompt or "").strip() or len(prompt or "") > MAX_PROMPT_CHARS:
            raise AutomationError("invalid_prompt", f"Serve un testo di 1–{MAX_PROMPT_CHARS} caratteri.")
        tool_name = None
    else:
        tool_name = (tool_name or "").strip().lower()
        if not tool_name:
            raise AutomationError("invalid_tool", "Scegli lo strumento salvato da eseguire.")
    if notify not in NOTIFY_MODES:
        raise AutomationError("invalid_notify", "Notifica non valida: «always», «problems» o «never».")
    sched: dict[str, Any] | None = None
    if trigger == TRIGGER_SCHEDULE:
        sched = validate_schedule(schedule, min_interval_min=min_interval_min)
    elif trigger == TRIGGER_EVENT:
        if event not in EVENTS:
            raise AutomationError("invalid_event", "Evento non riconosciuto.")
    else:
        raise AutomationError("invalid_trigger", "Avvio non valido: «schedule» o «event».")
    return name, tool_name, sched


def public(a: Automation, settings: Settings | None = None) -> dict[str, Any]:
    sched = json.loads(a.schedule_json) if a.schedule_json else None
    iso = lambda d: (utc(d).isoformat() if d else None)  # noqa: E731
    return {
        "id": a.id, "name": a.name, "kind": a.kind, "prompt": a.prompt, "tool_name": a.tool_name, "model": a.model,
        "trigger": a.trigger, "schedule": sched, "schedule_text": describe_schedule(sched), "event": a.event,
        "event_text": EVENTS.get(a.event or "", ""), "notify": a.notify, "enabled": a.enabled,
        "next_run_at": iso(a.next_run_at), "last_run_at": iso(a.last_run_at), "last_status": a.last_status,
        "last_chat_id": a.last_chat_id, "run_count": a.run_count, "created_at": iso(a.created_at),
    }


# ------------------------------------------------------------------------------------------------ archivio
class AutomationStore:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def list(self, username: str) -> list[Automation]:
        async with self._factory() as s:
            return list((await s.execute(select(Automation).where(Automation.username == username).order_by(Automation.created_at))).scalars())

    async def get(self, username: str, automation_id: str) -> Automation | None:
        async with self._factory() as s:
            a = await s.get(Automation, automation_id)
            return a if a is not None and a.username == username else None

    async def count(self, username: str) -> int:
        return len(await self.list(username))

    async def create(self, a: Automation) -> Automation:
        async with self._factory() as s:
            s.add(a)
            await s.commit()
            await s.refresh(a)
            return a

    async def save(self, a: Automation) -> None:
        async with self._factory() as s:
            s.add(a)
            await s.commit()

    async def delete(self, username: str, automation_id: str) -> bool:
        async with self._factory() as s:
            a = await s.get(Automation, automation_id)
            if a is None or a.username != username:
                return False
            await s.delete(a)
            await s.commit()
            return True

    async def disable_all(self, username: str) -> int:
        n = 0
        async with self._factory() as s:
            for a in (await s.execute(select(Automation).where(Automation.username == username, Automation.enabled.is_(True)))).scalars():
                a.enabled = False
                s.add(a)
                n += 1
            await s.commit()
        return n

    async def due(self, now: dt.datetime) -> list[Automation]:
        async with self._factory() as s:
            rows = (await s.execute(select(Automation).where(
                Automation.enabled.is_(True), Automation.trigger == TRIGGER_SCHEDULE, Automation.next_run_at.is_not(None),
            ))).scalars()
            return [a for a in rows if (utc(a.next_run_at) or now) <= now]

    async def by_event(self, username: str, event: str) -> list[Automation]:
        async with self._factory() as s:
            return list((await s.execute(select(Automation).where(
                Automation.enabled.is_(True), Automation.trigger == TRIGGER_EVENT, Automation.event == event, Automation.username == username,
            ))).scalars())


# ------------------------------------------------------------------------------------------- esecuzione
def build_message(a: Automation, extra: str = "") -> str:
    if a.kind == KIND_SAVED_TOOL:
        base = (
            f"Automazione «{a.name}». Esegui lo strumento salvato «{a.tool_name}» (saved_tool_run) e riferisci in poche righe "
            "il risultato. Se qualcosa non va (errore, exit_code diverso da 0, valori anomali) dillo chiaramente nella prima frase."
        )
    else:
        base = f"Automazione «{a.name}» (esecuzione automatica, nessuno sta guardando in questo momento).\n\n{a.prompt}"
    return f"{base}\n\n{extra}".strip() if extra else base


def run_problem(events: list[dict[str, Any]], status: str | None) -> bool:
    """C'è stato un problema? Esecuzione non completata, azione fallita o comando con exit_code diverso da 0."""
    if status != "completed":
        return True
    for e in events:
        kind = e.get("event")
        if kind in ("action_failed", "run_error"):
            return True
        if kind == "action_success":
            r = e.get("result")
            found = [r.get("exit_code")] if isinstance(r, dict) else []
            if isinstance(r, dict) and isinstance(r.get("result"), dict):
                found.append(r["result"].get("exit_code"))
            if any(isinstance(x, int) and x != 0 for x in found):
                return True
    return False


Launcher = Callable[..., Awaitable[Any]]


class AutomationService:
    """Esegue le automazioni e le tiene in orario. `launcher(...)` avvia l'agente senza pagina (api.agent.launch_headless_run)."""

    def __init__(self, settings: Settings, factory: async_sessionmaker[AsyncSession], launcher: Launcher, *, notify: Callable[..., Any] | None = None) -> None:
        self.settings = settings
        self.store = AutomationStore(factory)
        self._launcher = launcher
        self._notify = notify
        self._sem = asyncio.Semaphore(1)         # una automazione alla volta: non soffoca l'agente delle chat
        self._running: set[str] = set()
        self._task: asyncio.Task[None] | None = None
        self._bg: set[asyncio.Task[Any]] = set()

    # -- avvio / arresto
    def start(self) -> None:
        if self._task is None and self.settings.AUTOMATIONS_ENABLED:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        for t in [self._task, *self._bg]:
            if t is not None:
                t.cancel()
        for t in [self._task, *self._bg]:
            if t is not None:
                try:
                    await t
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
        self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — il ciclo non muore mai
                logger.error("Ciclo delle automazioni in errore: %s", exc, exc_info=True)
            await asyncio.sleep(max(1, self.settings.AUTOMATION_TICK_S))

    # -- a orario
    async def tick(self, now: dt.datetime | None = None) -> list[str]:
        """Prenota e lancia le automazioni in scadenza. Restituisce gli id lanciati."""
        if not self.settings.AUTOMATIONS_ENABLED:
            return []
        now = now or now_utc()
        started: list[str] = []
        for a in await self.store.due(now):
            if a.id in self._running:
                continue
            sched = json.loads(a.schedule_json or "{}")
            late = now - (utc(a.next_run_at) or now)
            a.next_run_at = next_run(sched, now, self.settings.AUTOMATION_TIMEZONE)        # prenotata PRIMA di eseguire
            too_old = late > dt.timedelta(hours=self.settings.AUTOMATION_CATCHUP_H)
            if too_old:
                a.last_status = STATUS_SKIPPED
                await self.store.save(a)
                logger.info("Automazione «%s» saltata: la scadenza era di %s fa (backend spento?).", a.name, late)
                continue
            await self.store.save(a)
            self._spawn(self.run(a.id, a.username))
            started.append(a.id)
        return started

    # -- a evento
    async def fire_event(self, username: str, event: str, *, document: str | None = None) -> list[str]:
        if not self.settings.AUTOMATIONS_ENABLED:
            return []
        started: list[str] = []
        now = now_utc()
        for a in await self.store.by_event(username, event):
            last = utc(a.last_run_at)
            if a.id in self._running or (last and (now - last).total_seconds() < self.settings.AUTOMATION_EVENT_COOLDOWN_S):
                logger.info("Automazione «%s»: evento ignorato (già in corso o troppo ravvicinato).", a.name)
                continue
            a.last_run_at = now      # occupa subito il «cooldown»
            await self.store.save(a)
            extra = f"Documento appena caricato: «{document}». Usa quel documento per il compito." if document else ""
            self._spawn(self.run(a.id, a.username, extra=extra, documents=[document] if document else None))
            started.append(a.id)
        return started

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    # -- una esecuzione
    async def run(self, automation_id: str, username: str, *, extra: str = "", documents: list[str] | None = None) -> str:
        """Esegue l'automazione e ne registra l'esito. Restituisce lo stato finale. Non solleva mai."""
        a = await self.store.get(username, automation_id)
        if a is None or automation_id in self._running:
            return STATUS_SKIPPED
        self._running.add(automation_id)
        try:
            async with self._sem:
                return await self._run_locked(a, extra, documents)
        finally:
            self._running.discard(automation_id)

    async def _run_locked(self, a: Automation, extra: str, documents: list[str] | None) -> str:
        started = now_utc()
        stamp = started.astimezone(ZoneInfo(self.settings.AUTOMATION_TIMEZONE)).strftime("%d/%m %H:%M")
        status, chat_id, events, timed_out = STATUS_FAILED, None, [], False
        try:
            active = await self._launcher(
                message=build_message(a, extra), model=a.model or "auto", username=a.username, title=f"⚙ {a.name} · {stamp}",
                allowed_tools=["saved_tool_run", "saved_tool_list"] if a.kind == KIND_SAVED_TOOL else None, selected_documents=documents,
                automation_name=a.name,
            )
            chat_id = active.chat_id
            try:
                await asyncio.wait_for(asyncio.shield(active.task), timeout=self.settings.AUTOMATION_RUN_TIMEOUT_S)
            except asyncio.TimeoutError:
                timed_out = True
                active.task.cancel()
                logger.warning("Automazione «%s» fermata: oltre %d secondi.", a.name, self.settings.AUTOMATION_RUN_TIMEOUT_S)
                try:
                    await active.task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            events = list(active.emitter.events) if active.emitter is not None else []
            fin = next((e for e in reversed(events) if e.get("event") == "run_finished"), None)
            finished = fin.get("status") if fin else None
            status = STATUS_PROBLEM if run_problem(events, finished) else STATUS_COMPLETED
            if timed_out:
                status = STATUS_PROBLEM      # fermata per il tempo: non è «andata bene» nemmeno se l'ultimo evento dice il contrario
            elif finished == "failed":
                status = STATUS_FAILED
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error("Automazione «%s» non avviata: %s", a.name, exc, exc_info=True)
            status = STATUS_FAILED
        await self._record(a.id, a.username, started, status, chat_id)
        self._tell(a, status, chat_id)
        return status

    async def _record(self, automation_id: str, username: str, started: dt.datetime, status: str, chat_id: str | None) -> None:
        a = await self.store.get(username, automation_id)   # riletta: l'utente può averla modificata nel frattempo
        if a is None:
            return
        a.last_run_at, a.last_status, a.last_chat_id, a.run_count = started, status, chat_id or a.last_chat_id, a.run_count + 1
        await self.store.save(a)

    def _tell(self, a: Automation, status: str, chat_id: str | None) -> None:
        if self._notify is None or a.notify == "never" or (a.notify == "problems" and status == STATUS_COMPLETED):
            return
        titles = {STATUS_COMPLETED: "è andata a buon fine", STATUS_PROBLEM: "ha segnalato un problema", STATUS_FAILED: "non è riuscita"}
        try:
            self._notify(a.username, f"Automazione «{a.name}»", f"L'automazione {titles.get(status, 'è finita')}. Apri la chat per i dettagli.", chat_id)
        except Exception as exc:  # noqa: BLE001 — fail-open
            logger.warning("Notifica dell'automazione non inviata: %s", exc)
