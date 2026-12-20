"""
API audio STT/TTS a plugin (Fase 7.7).

GET  /audio/status          — stato: attivo?, provider (con cosa sanno fare e se sono cloud), plugin caricati, limiti
POST /audio/transcriptions  — voce → testo (multipart: `file`, `language` facoltativa, `consent`)
POST /audio/speech          — testo → voce (JSON: `text`, `voice`, `format`, `language`, `consent`); risponde con i byte audio

L'audio resta spento finché non lo si attiva (AUDIO_ENABLED=true → altrimenti 503). Con un provider cloud serve `consent=true`
(i dati escono dalla macchina). Non configurato → 501; file troppo grande → 413; formato non audio → 415; troppe richieste
insieme → 429. Tutti gli endpoint richiedono JWT. Il contenuto (audio, testo) non viene mai scritto nei log né conservato.
"""
from __future__ import annotations

import re
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.core.logging_config import get_logger
from app.services import audio as audio_svc

router = APIRouter(prefix="/audio", tags=["Audio"])
logger = get_logger("audio_api")

_running = 0  # richieste in corso (solo event loop: nessun await tra controllo e incremento)
_LANG = re.compile(r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=20000, description="Testo da leggere (tetto: AUDIO_TTS_MAX_CHARS).")
    voice: str | None = Field(default=None, min_length=1, max_length=64)
    format: Literal["mp3", "wav", "opus", "flac", "aac"] = "mp3"
    language: str | None = Field(default=None, max_length=16)
    consent: bool = Field(default=False, description="Consenso esplicito: con un provider cloud il testo esce dalla macchina.")


def _require_enabled(settings) -> None:
    if not settings.AUDIO_ENABLED:
        raise HTTPException(status_code=503, detail="L'audio è disattivato (AUDIO_ENABLED=false).")


def _language(value: str | None) -> str | None:
    value = (value or "").strip() or None
    if value is not None and not _LANG.match(value):
        raise HTTPException(status_code=422, detail="Lingua non valida (es. «it», «en», «pt-BR»).")
    return value


def _consent(provider, consent: bool) -> None:
    if provider.cloud and not consent:
        raise HTTPException(status_code=422, detail=f"Il provider «{provider.name}» è in cloud: serve consent=true (l'audio o il testo escono dalla macchina).")


async def _run(coro_factory):
    global _running
    settings = get_settings()
    if _running >= settings.AUDIO_MAX_CONCURRENT:
        raise HTTPException(status_code=429, detail="Troppe richieste audio insieme: riprova tra poco.")
    _running += 1
    try:
        return await coro_factory()
    except audio_svc.AudioError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    finally:
        _running -= 1


@router.get("/status", summary="Stato dell'audio: provider, plugin, limiti")
async def status(_: str = Depends(require_auth)) -> dict:
    settings = get_settings()
    registry = audio_svc.get_registry(settings)

    def side(kind: str, name: str, model: str) -> dict:
        try:
            provider = registry.stt(name) if kind == "stt" else registry.tts(name)
        except audio_svc.AudioError as exc:
            return {"provider": name, "available": False, "configured": False, "reason": exc.message}
        configured = bool(model) if provider.name == "omniroute" else True
        return {"provider": name, "available": True, "cloud": provider.cloud, "configured": configured}

    return {
        "enabled": settings.AUDIO_ENABLED,
        "stt": side("stt", settings.AUDIO_STT_PROVIDER, settings.AUDIO_STT_MODEL),
        "tts": side("tts", settings.AUDIO_TTS_PROVIDER, settings.AUDIO_TTS_MODEL),
        "providers": registry.describe(),
        "plugins": registry.plugin_report,
        "limits": {"max_audio_bytes": settings.AUDIO_MAX_BYTES, "max_tts_chars": settings.AUDIO_TTS_MAX_CHARS, "tts_formats": list(audio_svc.TTS_FORMATS)},
    }


@router.post("/transcriptions", summary="Voce → testo")
async def transcriptions(
    file: UploadFile = File(...),
    language: str | None = Form(default=None),
    consent: bool = Form(default=False),
    _: str = Depends(require_auth),
) -> dict:
    settings = get_settings()
    _require_enabled(settings)
    try:
        provider = audio_svc.get_registry(settings).stt(settings.AUDIO_STT_PROVIDER)
    except audio_svc.AudioError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    _consent(provider, consent)
    lang = _language(language)
    data = await file.read(settings.AUDIO_MAX_BYTES + 1)
    filename = re.sub(r"[^A-Za-z0-9._-]", "_", (file.filename or "audio").rsplit("/", 1)[-1])[:80] or "audio"
    try:
        audio_svc.validate_upload(filename, file.content_type or "", len(data), settings.AUDIO_MAX_BYTES)
    except audio_svc.AudioError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    result = await _run(lambda: provider.transcribe(data, filename, file.content_type or "application/octet-stream", lang))
    logger.info("Trascrizione eseguita (provider=%s, %d byte).", provider.name, len(data))
    return {"text": result.text, "language": result.language, "duration_s": result.duration_s, "provider": result.provider}


@router.post("/speech", summary="Testo → voce", response_class=Response)
async def speech(body: SpeechRequest, _: str = Depends(require_auth)) -> Response:
    settings = get_settings()
    _require_enabled(settings)
    if len(body.text) > settings.AUDIO_TTS_MAX_CHARS:
        raise HTTPException(status_code=413, detail=f"Il testo supera il limite di {settings.AUDIO_TTS_MAX_CHARS} caratteri.")
    try:
        provider = audio_svc.get_registry(settings).tts(settings.AUDIO_TTS_PROVIDER)
    except audio_svc.AudioError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    _consent(provider, body.consent)
    lang = _language(body.language)
    result = await _run(lambda: provider.synthesize(body.text, body.voice, body.format, lang))
    logger.info("Sintesi eseguita (provider=%s, %d caratteri, %d byte).", provider.name, len(body.text), len(result.audio))
    return Response(content=result.audio, media_type=result.content_type, headers={"X-Audio-Provider": result.provider, "Cache-Control": "no-store"})
