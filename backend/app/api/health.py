"""
Endpoint di monitoraggio dello stato del sistema (GET /health, GET /diagnostics).
"""
from __future__ import annotations

import datetime as dt
import time

import httpx
import psutil
from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging_config import get_logger
from app.database import get_session

router = APIRouter(tags=["Sistema"])
logger = get_logger("health")

_START_TIME = time.monotonic()


@router.get("/health", summary="Verifica rapida di attività del backend")
async def health_check() -> dict:
    """Ritorna OK immediato se il processo FastAPI è vivo (usato dall'healthcheck Docker)."""
    return {
        "status": "ok",
        "service": "jarvis-backend",
        "uptime_seconds": round(time.monotonic() - _START_TIME, 2),
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
    }


async def _check_database(session: AsyncSession) -> dict:
    """Verifica che la connessione al database SQLite sia funzionante."""
    try:
        await session.execute(text("SELECT 1"))
        return {"status": "ok"}
    except Exception as exc:  # noqa: BLE001 — vogliamo intercettare qualsiasi errore DB per la diagnostica
        logger.error("Diagnostica DB fallita: %s", exc)
        return {"status": "error", "detail": str(exc)}


async def _check_http_service(name: str, url: str, timeout: float = 2.0) -> dict:
    """Effettua un ping HTTP best-effort verso un servizio dipendente (Qdrant/SearxNG/OmniRoute)."""
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(url)
            if response.status_code < 500:
                return {"status": "ok", "http_status": response.status_code}
            return {"status": "degraded", "http_status": response.status_code}
    except httpx.RequestError as exc:
        logger.warning("Servizio '%s' non raggiungibile su %s: %s", name, url, exc)
        return {"status": "unreachable", "detail": str(exc)}


@router.get("/diagnostics", summary="Diagnostica estesa di sistema e dipendenze")
async def diagnostics(session: AsyncSession = Depends(get_session)) -> dict:
    """
    Raccoglie lo stato di:
    - risorse hardware (RAM/CPU) dell'host WSL2;
    - connessione al database SQLite;
    - raggiungibilità di Qdrant, SearxNG e OmniRoute.
    """
    settings = get_settings()

    virtual_memory = psutil.virtual_memory()
    hardware = {
        "ram_total_mb": round(virtual_memory.total / (1024 * 1024), 1),
        "ram_used_mb": round(virtual_memory.used / (1024 * 1024), 1),
        "ram_percent": virtual_memory.percent,
        "cpu_percent": psutil.cpu_percent(interval=0.2),
    }

    database_status = await _check_database(session)

    qdrant_url = f"http://{settings.QDRANT_HOST}:{settings.QDRANT_HTTP_PORT}/readyz"
    services = {
        "qdrant": await _check_http_service("qdrant", qdrant_url),
        "searxng": await _check_http_service("searxng", settings.SEARXNG_BASE_URL),
        "omniroute": await _check_http_service("omniroute", settings.OMNIROUTE_BASE_URL),
    }

    overall_ok = database_status["status"] == "ok" and hardware["ram_percent"] < 95
    return {
        "status": "ok" if overall_ok else "degraded",
        "environment": settings.ENVIRONMENT,
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
        "hardware": hardware,
        "database": database_status,
        "services": services,
    }