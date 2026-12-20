"""
Immagini inviate direttamente al modello della chat (Fase 4): "guarda questa foto e rispondimi".

Diverso da POST /upload/vision, che TRASCRIVE il testo di un'immagine e lo indicizza come documento: qui l'immagine
viaggia insieme alla domanda, nel formato multimodale OpenAI (`image_url`), al modello scelto nella chat (oppure a
`jarvis-vision-router`) e non entra in Qdrant.

- Le immagini arrivano come data-URI (PNG, JPEG, WebP). Si validano (formato, peso, contenuto reale) e si
  ricodificano in JPEG con lato massimo `CHAT_IMAGE_MAX_SIDE`: payload leggero e nessun metadato (EXIF, GPS) inoltrato.
- Si salvano con il messaggio (`chat_messages.images`) per rimostrarle in cronologia.
- Nelle domande successive il modello rivede le immagini solo se (a) sono tra le ultime `CHAT_IMAGE_HISTORY` e (b) la
  richiesta usa lo STESSO modello che le aveva ricevute: così non si inviano mai immagini a un modello che non le
  ha accettate (un modello solo-testo risponderebbe con un errore a ogni messaggio).
"""
from __future__ import annotations

import base64
import binascii
import io
import json
import re

from PIL import Image, ImageOps

from app.core.logging_config import get_logger
from app.services import vision

logger = get_logger("chat_images")

IMAGE_ONLY_PROMPT = "Descrivi l'immagine."
HIDDEN_IMAGE_NOTE = "[📎 A questo messaggio era allegata un'immagine, che ora non è più visibile.]"
_DATA_URL_RE = re.compile(r"^data:(image/(?:png|jpeg|webp));base64,([A-Za-z0-9+/=\s]+)$")
_B64_OVERHEAD = 4 / 3


class ChatImageError(ValueError):
    """Immagine non accettabile; il messaggio è in italiano e si mostra all'utente (HTTP 422)."""


def normalize_images(data_urls: list[str], settings) -> list[str]:
    """
    Valida e normalizza le immagini di una richiesta → data-URI JPEG pronti per il modello e per il database.
    Sincrona e CPU-bound: va chiamata con asyncio.to_thread(). Solleva ChatImageError.
    """
    max_count = settings.CHAT_IMAGE_MAX_COUNT
    if len(data_urls) > max_count:
        raise ChatImageError(f"Al massimo {max_count} immagini per messaggio (ne hai allegate {len(data_urls)}).")
    max_bytes = settings.CHAT_IMAGE_MAX_BYTES
    out: list[str] = []
    for position, url in enumerate(data_urls, start=1):
        label = f"Immagine {position}"
        if not isinstance(url, str) or len(url) > max_bytes * _B64_OVERHEAD + 200:
            raise ChatImageError(f"{label}: troppo pesante (massimo {max_bytes // (1024 * 1024)} MB).")
        match = _DATA_URL_RE.match(url)
        if match is None:
            raise ChatImageError(f"{label}: formato non supportato (ammessi PNG, JPEG e WebP).")
        try:
            raw = base64.b64decode(re.sub(r"\s+", "", match.group(2)), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ChatImageError(f"{label}: dati dell'immagine non validi.") from exc
        if len(raw) > max_bytes:
            raise ChatImageError(f"{label}: troppo pesante (massimo {max_bytes // (1024 * 1024)} MB).")
        try:
            with Image.open(io.BytesIO(raw)) as opened:
                opened.load()
                img = ImageOps.exif_transpose(opened)
        except Exception as exc:  # noqa: BLE001 — Pillow solleva molti tipi (anche DecompressionBombError)
            raise ChatImageError(f"{label}: il file non è un'immagine valida.") from exc
        jpeg = vision.prepare_image(img, settings.CHAT_IMAGE_MAX_SIDE)
        out.append("data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii"))
    return out


def dump_images(images: list[str] | None) -> str | None:
    return json.dumps(images) if images else None


def load_images(raw: str | None) -> list[str] | None:
    """Immagini salvate con un messaggio; un valore rovinato non deve mai rompere la chat."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, list):
        return None
    images = [u for u in data if isinstance(u, str) and u.startswith("data:image/")]
    return images or None


def history_image_ids(rows: list, model: str, limit: int) -> set[str]:
    """
    Id dei messaggi della cronologia le cui immagini si rimandano al modello: tra gli ultimi `limit` messaggi con
    immagini, solo quelli inviati a `model` (vedi docstring del modulo). `rows` = messaggi ORM in ordine cronologico.
    """
    if limit <= 0 or not model:
        return set()
    with_images = [m for m in rows if m.role == "user" and getattr(m, "images", None)]
    return {m.id for m in with_images[-limit:] if getattr(m, "image_model", None) == model}


def to_model_messages(messages: list[dict]) -> list[dict]:
    """
    Messaggi con chiave `images` → formato multimodale OpenAI: content = [{"type":"text"}, {"type":"image_url"}…].
    Gli altri messaggi restano come sono; la chiave `images` non arriva mai al provider.
    """
    out: list[dict] = []
    for m in messages:
        images = m.get("images")
        if not images:
            out.append({k: v for k, v in m.items() if k != "images"})
            continue
        parts: list[dict] = [{"type": "text", "text": m["content"]}]
        parts += [{"type": "image_url", "image_url": {"url": url}} for url in images]
        out.append({**{k: v for k, v in m.items() if k not in ("images", "content")}, "content": parts})
    return out
