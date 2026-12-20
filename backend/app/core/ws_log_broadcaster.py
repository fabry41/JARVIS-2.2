"""
WebSocket broadcaster per i log di JARVIS 2.2.

Architettura:
  - `WebSocketLogHandler` è un handler standard Python logging che, invece
    di scrivere su file/console, mette ogni riga in una asyncio.Queue.
  - `LogBroadcaster` è un singleton che mantiene la lista dei WebSocket
    attivi e ha un loop asincrono che drena la coda e trasmette a tutti.
  - L'endpoint `GET /ws/logs` (registrato in main.py) accetta la connessione,
    la aggiunge alla lista e rimane in attesa di un messaggio di chiusura.

In questo modo la Tab Diagnostica del frontend riceve i log in real-time
senza polling HTTP, e ogni evento di logging del backend (auth, chat, errori)
appare automaticamente nella console visiva.
"""
from __future__ import annotations

import asyncio
import json
import logging

from fastapi import WebSocket

from app.core.logging_config import get_logger

logger = get_logger("ws_logs")


class LogBroadcaster:
    """Singleton che gestisce la lista di WebSocket connessi e la coda di log."""

    def __init__(self) -> None:
        self._clients: list[WebSocket] = []
        self._queue: asyncio.Queue[str] = asyncio.Queue(maxsize=500)

    def add_client(self, ws: WebSocket) -> None:
        self._clients.append(ws)

    def remove_client(self, ws: WebSocket) -> None:
        try:
            self._clients.remove(ws)
        except ValueError:
            pass

    def enqueue(self, message: str) -> None:
        """Aggiunge un messaggio alla coda (thread-safe, chiamato dall'handler di logging)."""
        try:
            self._queue.put_nowait(message)
        except asyncio.QueueFull:
            pass  # Scarta silenziosamente se la coda è satura (burst di log estremo)

    async def broadcast_loop(self) -> None:
        """Loop asincrono che drena la coda e trasmette ogni messaggio a tutti i client."""
        while True:
            message = await self._queue.get()
            dead: list[WebSocket] = []
            for ws in list(self._clients):
                try:
                    await ws.send_text(message)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                self.remove_client(ws)


broadcaster = LogBroadcaster()


class WebSocketLogHandler(logging.Handler):
    """
    Handler Python logging che instrada ogni record verso il LogBroadcaster.
    Viene registrato sul logger radice 'jarvis' in configure_logging().
    Usa enqueue() (non-async) per essere compatibile con il normale stack
    di logging sincrono di Python.
    """

    def emit(self, record: logging.LogRecord) -> None:
        try:
            payload = json.dumps(
                {
                    "level": record.levelname,
                    "logger": record.name,
                    "message": self.format(record),
                    "ts": record.created,
                },
                ensure_ascii=False,
            )
            broadcaster.enqueue(payload)
        except Exception:
            self.handleError(record)
