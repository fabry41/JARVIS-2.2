"""Generazione di immagini tramite il gateway OmniRoute (endpoint OpenAI-compatibile /images/generations)."""
from __future__ import annotations

import base64
import binascii
from typing import Callable

import httpx

from app.services.omniroute_compat import omniroute_headers


class ImageError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _client(settings) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=settings.OMNIROUTE_BASE_URL, timeout=settings.IMAGE_TIMEOUT_S, follow_redirects=True,
        headers=omniroute_headers(settings.OMNIROUTE_API_KEY),
    )


def _sniff(data: bytes) -> tuple[str, str] | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


async def generate(prompt: str, settings, size: str | None = None,
                   client_factory: Callable[[], httpx.AsyncClient] | None = None) -> tuple[bytes, str, str]:
    """→ (byte, estensione, mime). Solleva ImageError con un messaggio in italiano."""
    model = settings.IMAGE_MODEL
    if not model:
        raise ImageError("Generazione immagini non configurata: imposta IMAGE_MODEL (modello immagine di OmniRoute).")
    payload = {"model": model, "prompt": prompt, "n": 1, "size": size or settings.IMAGE_SIZE, "response_format": "b64_json"}
    try:
        async with (client_factory() if client_factory else _client(settings)) as client:
            resp = await client.post("/images/generations", json=payload)
            if resp.status_code != 200:
                detail = ""
                try:
                    err = resp.json().get("error")
                    detail = (err.get("message") if isinstance(err, dict) else str(err or ""))[:200]
                except Exception:  # noqa: BLE001
                    pass
                raise ImageError(f"Il gateway ha rifiutato la richiesta (HTTP {resp.status_code}). {detail}".strip())
            body = resp.json()
            items = body.get("data") if isinstance(body, dict) else None
            item = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else None
            if item is None:
                raise ImageError("Il gateway non ha restituito nessuna immagine.")
            if item.get("b64_json"):
                try:
                    raw = base64.b64decode(item["b64_json"], validate=False)
                except (binascii.Error, ValueError) as exc:
                    raise ImageError("Immagine ricevuta non valida.") from exc
            elif isinstance(item.get("url"), str) and item["url"].startswith(("http://", "https://")):
                got = await client.get(item["url"])
                if got.status_code != 200:
                    raise ImageError(f"Impossibile scaricare l'immagine generata (HTTP {got.status_code}).")
                raw = got.content
            else:
                raise ImageError("Il gateway non ha restituito nessuna immagine.")
    except httpx.TimeoutException as exc:
        raise ImageError("Il gateway non ha risposto in tempo.") from exc
    except httpx.HTTPError as exc:
        raise ImageError("Gateway non raggiungibile.") from exc
    except ValueError as exc:  # JSON non valido
        raise ImageError("Risposta del gateway non valida.") from exc
    kind = _sniff(raw)
    if kind is None:
        raise ImageError("Il gateway non ha restituito un'immagine PNG, JPEG o WebP.")
    return raw, kind[0], kind[1]
