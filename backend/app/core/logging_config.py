"""
Configurazione del sistema di logging di JARVIS 2.2.
Gestisce output su console (leggibile in sviluppo) e su file con
rotazione automatica (persistenza per la Tab Diagnostica del frontend).
"""
from __future__ import annotations

import logging
import logging.handlers
import sys

from app.core.config import get_settings

_LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_LOGGER_NAMESPACE = "jarvis"


def configure_logging() -> logging.Logger:
    """
    Inizializza il logger radice 'jarvis' con:
    - handler console (stdout);
    - handler file con rotazione (5 MB x 5 backup) in logs/jarvis.log.

    Idempotente: chiamate ripetute non duplicano gli handler.
    """
    settings = get_settings()
    settings.ensure_runtime_directories()
    log_file = "logs/jarvis.log"

    root_logger = logging.getLogger(_LOGGER_NAMESPACE)
    root_logger.setLevel(settings.LOG_LEVEL)
    root_logger.propagate = False

    if root_logger.handlers:
        return root_logger

    formatter = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    console_handler.setLevel(settings.LOG_LEVEL)
    root_logger.addHandler(console_handler)

    file_handler = logging.handlers.RotatingFileHandler(
        filename=log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.setLevel(settings.LOG_LEVEL)
    root_logger.addHandler(file_handler)

    # WebSocket handler: trasmette ogni riga di log alla Tab Diagnostica del
    # frontend in real-time. Importazione lazy per evitare cicli di import
    # (ws_log_broadcaster importa get_logger, che importa configure_logging).
    from app.core.ws_log_broadcaster import WebSocketLogHandler  # noqa: PLC0415

    ws_handler = WebSocketLogHandler()
    ws_handler.setFormatter(formatter)
    ws_handler.setLevel(logging.WARNING)  # Solo WARNING+ via WebSocket, DEBUG/INFO restano su file
    root_logger.addHandler(ws_handler)

    # Silenzia il rumore delle librerie di terze parti mantenendo i WARNING.
    for noisy_logger in ("uvicorn.access", "httpx", "httpcore"):
        logging.getLogger(noisy_logger).setLevel(logging.WARNING)

    return root_logger


def get_logger(name: str) -> logging.Logger:
    """Restituisce un child logger nel namespace 'jarvis.<name>'."""
    return logging.getLogger(f"{_LOGGER_NAMESPACE}.{name}")