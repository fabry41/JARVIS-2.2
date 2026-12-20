"""
Notifiche all'utente (Blocco 11.2/11.3): un solo punto da cui l'agente avvisa «ho finito» / «mi serve un permesso» quando
nessun client sta guardando l'esecuzione (iPhone in background).

Il notificatore non sa NULLA di come si consegna un avviso: i canali (Web Push in 11.3) si registrano con `register_channel`.
Regole:
- fail-open: un canale difettoso o lento non ferma mai l'agente; gli errori vanno nel log, mai all'utente;
- nessun contenuto sensibile: titolo e testo sono brevi e scritti da JARVIS (mai l'output di un comando, mai un percorso);
- niente doppioni: stessa (utente, chat, tipo) entro `DEDUP_S` secondi = un solo avviso;
- si avvisa SOLO se nessun client è collegato (`attached == 0`): con la chat aperta l'utente vede già tutto.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from app.core.logging_config import get_logger

logger = get_logger("notifier")

DEDUP_S = 20.0
KIND_DONE = "run_done"
KIND_FAILED = "run_failed"
KIND_APPROVAL = "approval_needed"
KINDS = (KIND_DONE, KIND_FAILED, KIND_APPROVAL)


@dataclass(frozen=True)
class Notification:
    username: str
    kind: str
    title: str
    body: str
    chat_id: str | None = None
    tag: str | None = None          # stesso tag = l'avviso nuovo sostituisce il vecchio sul telefono

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "title": self.title, "body": self.body, "chat_id": self.chat_id, "tag": self.tag}


Channel = Callable[[Notification], Awaitable[None]]

_channels: list[Channel] = []
_last_sent: dict[tuple[str, str | None, str], float] = {}
_tasks: set["asyncio.Task[None]"] = set()   # riferimenti forti: senza, il loop può raccogliere il task a metà invio


def register_channel(channel: Channel) -> Callable[[], None]:
    """Aggiunge un canale di consegna. Restituisce la funzione che lo toglie."""
    _channels.append(channel)

    def remove() -> None:
        if channel in _channels:
            _channels.remove(channel)

    return remove


def clear_channels() -> None:
    _channels.clear()
    _last_sent.clear()


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


async def _deliver(note: Notification) -> None:
    for channel in list(_channels):
        try:
            await asyncio.wait_for(channel(note), timeout=15)
        except Exception as exc:  # noqa: BLE001 — fail-open
            logger.warning("Canale di notifica in errore (%s): %s", getattr(channel, "__name__", "canale"), exc)


def notify(note: Notification, *, now: Callable[[], float] = time.monotonic) -> bool:
    """Programma la consegna (non attende). False se non c'è nessun canale o è un doppione."""
    if not _channels:
        return False
    key = (note.username, note.chat_id, note.kind)
    t = now()
    if t - _last_sent.get(key, -1e9) < DEDUP_S:
        return False
    if len(_last_sent) > 200:
        _last_sent.clear()
    _last_sent[key] = t
    try:
        task = asyncio.get_running_loop().create_task(_deliver(note))
    except RuntimeError:
        return False
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return True


def listener_for_run(username: str, chat_id: str, attached: Callable[[], int], chat_title: Callable[[], str | None] | None = None) -> Callable[[dict[str, Any]], None]:
    """Ascoltatore di eventi AG-UI per un'esecuzione: avvisa se nessun client è collegato."""

    def on_event(event: dict[str, Any]) -> None:
        kind = event.get("event")
        if kind not in ("human_approval_required", "run_finished", "run_error"):
            return
        if attached() > 0:
            return
        title = _short(chat_title() or "", 60) if chat_title else ""
        where = f" — {title}" if title else ""
        if kind == "human_approval_required":
            note = Notification(
                username, KIND_APPROVAL, "JARVIS ha bisogno del tuo permesso",
                f"L'agente aspetta una tua decisione{where}. Apri JARVIS per approvare o rifiutare.", chat_id, tag=f"approval-{chat_id}",
            )
        elif kind == "run_error":
            note = Notification(
                username, KIND_FAILED, "JARVIS: esecuzione non riuscita", f"Qualcosa è andato storto{where}. Apri la chat per i dettagli.",
                chat_id, tag=f"done-{chat_id}",
            )
        else:  # run_finished
            status = event.get("status")
            if status == "stopped":
                return
            if status == "failed":
                return                      # l'errore ha già avvisato (run_error)
            text = "Ho finito" + where + "." if status == "completed" else "Mi sono fermato prima di finire" + where + "."
            note = Notification(username, KIND_DONE, "JARVIS ha finito", text, chat_id, tag=f"done-{chat_id}")
        notify(note)

    return on_event
