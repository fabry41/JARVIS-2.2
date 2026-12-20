"""
Audio STT/TTS a plugin (Fase 7.7).

Il backend non sa trascrivere né sintetizzare: espone un'INTERFACCIA (`AudioProvider`) e un REGISTRO. Ogni provider dichiara
cosa sa fare (`supports_stt`/`supports_tts`) e se manda i dati fuori dalla macchina (`cloud`). Quello incluso, «omniroute»,
usa gli endpoint OpenAI-compatibili del gateway (`/audio/transcriptions`, `/audio/speech`); altri si aggiungono SENZA toccare
il codice, indicando in `AUDIO_PLUGINS` una fabbrica «pacchetto.modulo:funzione» che riceve le impostazioni e restituisce un
provider (o una lista). Un plugin rotto non blocca l'avvio: l'errore resta nello stato (`/audio/status`).

Nulla del contenuto (audio, testo) viene mai scritto nei log.
"""
from __future__ import annotations

import importlib
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol, runtime_checkable

import httpx

from app.core.logging_config import get_logger
from app.services.omniroute_compat import omniroute_headers

logger = get_logger("audio")

_NAME = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
TTS_FORMATS = ("mp3", "wav", "opus", "flac", "aac")
_TTS_TYPES = {"mp3": "audio/mpeg", "wav": "audio/wav", "opus": "audio/ogg", "flac": "audio/flac", "aac": "audio/aac"}
AUDIO_EXTENSIONS = frozenset({"wav", "mp3", "m4a", "mp4", "mpeg", "mpga", "oga", "ogg", "webm", "flac"})


class AudioError(Exception):
    """Errore presentabile all'utente; `status` è il codice HTTP con cui l'API lo riporta."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Transcription:
    text: str
    provider: str
    language: str | None = None
    duration_s: float | None = None


@dataclass(frozen=True)
class Speech:
    audio: bytes
    content_type: str
    provider: str


@runtime_checkable
class AudioProvider(Protocol):
    name: str
    cloud: bool
    supports_stt: bool
    supports_tts: bool

    async def transcribe(self, audio: bytes, filename: str, content_type: str, language: str | None) -> Transcription: ...

    async def synthesize(self, text: str, voice: str | None, fmt: str, language: str | None) -> Speech: ...


class AudioRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, AudioProvider] = {}
        self.plugin_report: list[dict[str, Any]] = []

    def register(self, provider: AudioProvider) -> None:
        name = getattr(provider, "name", None)
        if not isinstance(name, str) or not _NAME.match(name):
            raise ValueError("Nome del provider non valido (minuscole, cifre, - e _, 2–32 caratteri).")
        if name in self._providers:
            raise ValueError(f"Esiste già un provider «{name}».")
        for attr in ("cloud", "supports_stt", "supports_tts"):
            if not isinstance(getattr(provider, attr, None), bool):
                raise ValueError(f"Al provider «{name}» manca l'attributo booleano «{attr}».")
        for method in ("transcribe", "synthesize"):
            if not callable(getattr(provider, method, None)):
                raise ValueError(f"Al provider «{name}» manca il metodo «{method}».")
        self._providers[name] = provider

    def get(self, name: str) -> AudioProvider | None:
        return self._providers.get(name)

    def names(self) -> list[str]:
        return sorted(self._providers)

    def describe(self) -> list[dict[str, Any]]:
        return [{"name": p.name, "cloud": p.cloud, "stt": p.supports_stt, "tts": p.supports_tts} for p in (self._providers[n] for n in self.names())]

    def stt(self, name: str) -> AudioProvider:
        return self._capable(name, "stt")

    def tts(self, name: str) -> AudioProvider:
        return self._capable(name, "tts")

    def _capable(self, name: str, kind: str) -> AudioProvider:
        label = "trascrizione" if kind == "stt" else "sintesi vocale"
        provider = self._providers.get(name)
        if provider is None:
            raise AudioError(501, f"Provider audio «{name}» non disponibile per la {label}. Disponibili: {', '.join(self.names()) or 'nessuno'}.")
        if not (provider.supports_stt if kind == "stt" else provider.supports_tts):
            raise AudioError(501, f"Il provider «{name}» non supporta la {label}.")
        return provider


# ---------------------------------------------------------------------------------------- provider incluso: OmniRoute

class OmniRouteAudio:
    """Gateway OpenAI-compatibile. Cloud (l'audio e il testo escono verso OmniRoute); i modelli sono nelle impostazioni."""

    name = "omniroute"
    cloud = True
    supports_stt = True
    supports_tts = True

    def __init__(self, settings, client_factory: Callable[[], httpx.AsyncClient] | None = None):
        self.settings = settings
        self._client_factory = client_factory

    def _client(self) -> httpx.AsyncClient:
        if self._client_factory:
            return self._client_factory()
        return httpx.AsyncClient(
            base_url=self.settings.OMNIROUTE_BASE_URL, timeout=self.settings.AUDIO_TIMEOUT_S, follow_redirects=True,
            headers=omniroute_headers(self.settings.OMNIROUTE_API_KEY),
        )

    @staticmethod
    def _fail(resp: httpx.Response) -> AudioError:
        code = resp.status_code
        if code in (401, 403):
            return AudioError(502, "OmniRoute ha rifiutato la chiave API.")
        if code in (404, 405):
            return AudioError(501, "Il gateway non espone questo endpoint audio o il modello scelto non lo supporta.")
        if code == 429:
            return AudioError(429, "Il gateway è saturo: riprova tra poco.")
        if code in (400, 413, 415, 422):
            return AudioError(422, "Il gateway ha rifiutato la richiesta (formato o dimensione non accettati dal modello).")
        return AudioError(502, f"Il gateway ha risposto con un errore ({code}).")

    async def transcribe(self, audio: bytes, filename: str, content_type: str, language: str | None) -> Transcription:
        model = self.settings.AUDIO_STT_MODEL
        if not model:
            raise AudioError(501, "Trascrizione non configurata: imposta AUDIO_STT_MODEL.")
        data = {"model": model, "response_format": "json"}
        if language:
            data["language"] = language
        try:
            async with self._client() as client:
                resp = await client.post("/audio/transcriptions", data=data, files={"file": (filename, audio, content_type)})
        except httpx.TimeoutException as exc:
            raise AudioError(504, "Il gateway non ha risposto in tempo.") from exc
        except httpx.HTTPError as exc:
            raise AudioError(502, "Gateway non raggiungibile.") from exc
        if resp.status_code != 200:
            raise self._fail(resp)
        try:
            body = resp.json()
            text = str(body["text"]).strip()
        except (ValueError, KeyError, TypeError) as exc:
            raise AudioError(502, "Risposta del gateway non valida.") from exc
        duration = body.get("duration")
        return Transcription(
            text=text, provider=self.name, language=body.get("language") if isinstance(body.get("language"), str) else language,
            duration_s=float(duration) if isinstance(duration, (int, float)) else None,
        )

    async def synthesize(self, text: str, voice: str | None, fmt: str, language: str | None) -> Speech:
        model = self.settings.AUDIO_TTS_MODEL
        if not model:
            raise AudioError(501, "Sintesi vocale non configurata: imposta AUDIO_TTS_MODEL.")
        payload = {"model": model, "input": text, "voice": voice or self.settings.AUDIO_TTS_VOICE, "response_format": fmt}
        try:
            async with self._client() as client:
                resp = await client.post("/audio/speech", json=payload)
        except httpx.TimeoutException as exc:
            raise AudioError(504, "Il gateway non ha risposto in tempo.") from exc
        except httpx.HTTPError as exc:
            raise AudioError(502, "Gateway non raggiungibile.") from exc
        if resp.status_code != 200:
            raise self._fail(resp)
        if not resp.content:
            raise AudioError(502, "Il gateway ha restituito un audio vuoto.")
        return Speech(audio=resp.content, content_type=_TTS_TYPES.get(fmt, "application/octet-stream"), provider=self.name)


# ---------------------------------------------------------------------------------------------- plugin e registro

def load_plugins(spec: str, registry: AudioRegistry, settings) -> list[dict[str, Any]]:
    """Carica «modulo:fabbrica» separati da virgola. Ogni errore è registrato nel rapporto e NON interrompe gli altri."""
    report: list[dict[str, Any]] = []
    for entry in (e.strip() for e in (spec or "").split(",")):
        if not entry:
            continue
        item: dict[str, Any] = {"plugin": entry, "ok": False, "providers": [], "error": None}
        try:
            module_name, _, factory_name = entry.partition(":")
            if not module_name or not factory_name:
                raise ValueError("formato atteso «pacchetto.modulo:funzione»")
            factory = getattr(importlib.import_module(module_name), factory_name)
            produced = factory(settings)
            for provider in (produced if isinstance(produced, (list, tuple)) else [produced]):
                registry.register(provider)
                item["providers"].append(provider.name)
            item["ok"] = True
        except Exception as exc:  # noqa: BLE001 - un plugin di terzi può fallire in qualunque modo
            item["error"] = f"{type(exc).__name__}: {exc}"[:300]
            logger.warning("Plugin audio %r non caricato: %s", entry, item["error"])
        report.append(item)
    registry.plugin_report = report
    return report


def build_registry(settings) -> AudioRegistry:
    registry = AudioRegistry()
    registry.register(OmniRouteAudio(settings))
    load_plugins(settings.AUDIO_PLUGINS, registry, settings)
    return registry


_registry: AudioRegistry | None = None


def get_registry(settings) -> AudioRegistry:
    global _registry
    if _registry is None:
        _registry = build_registry(settings)
    return _registry


def reset_registry() -> None:
    global _registry
    _registry = None


def validate_upload(filename: str, content_type: str, size: int, max_bytes: int) -> None:
    if size <= 0:
        raise AudioError(422, "Il file audio è vuoto.")
    if size > max_bytes:
        raise AudioError(413, f"Il file audio supera il limite di {max_bytes // 1_000_000} MB.")
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    ct = (content_type or "").split(";")[0].strip().lower()
    if ext not in AUDIO_EXTENSIONS or not (ct.startswith("audio/") or ct in ("video/webm", "video/mp4", "application/octet-stream")):
        raise AudioError(415, f"Formato non supportato: servono file audio ({', '.join(sorted(AUDIO_EXTENSIONS))}).")
