"""
OCR locale (Fase 3) con Tesseract e immagini pagina.

- Tesseract è usato da riga di comando (subprocess, immagine su stdin, testo su stdout): nessuna
  dipendenza Python in più e nessun file temporaneo. Se non è installato, `available()` è False e
  l'ingestione degrada con un messaggio chiaro (i PDF testuali continuano a funzionare).
- pypdfium2 (installato insieme a pdfplumber) rende le pagine dei PDF in immagini; Pillow le gestisce.
- Le immagini delle pagine vengono salvate in `<cartella dati>/pages/<doc_id>/<n>.png`, accanto alla
  cartella degli upload (non dentro): servono al "source grounding" visivo (Fase 4) e al pannello fonte.

Tutte le funzioni sono sincrone e CPU/IO-bound: vanno chiamate con asyncio.to_thread().
"""
from __future__ import annotations

import io
import os
import shutil
import subprocess
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageOps

from app.core.logging_config import get_logger

logger = get_logger("ocr")

Image.MAX_IMAGE_PIXELS = 80_000_000  # oltre: DecompressionBombError (trattato come file corrotto)
PAGE_IMAGE_MAX_SIDE = 1600


class OcrError(RuntimeError):
    """L'OCR di una pagina o di un'immagine è fallito."""


class OcrUnavailableError(OcrError):
    """Tesseract non è installato."""


# --- Tesseract -----------------------------------------------------------------------


def tesseract_path() -> str | None:
    return shutil.which("tesseract")


def available() -> bool:
    return tesseract_path() is not None


def _flatten(img: Image.Image) -> Image.Image:
    """Immagini con trasparenza: sfondo bianco (altrimenti il nero renderebbe illeggibile il testo)."""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(background, rgba).convert("RGB")
    return img


def flatten_alpha(img: Image.Image) -> Image.Image:
    """Versione pubblica di `_flatten` (usata anche dal servizio di visione)."""
    return _flatten(img)


def ocr_image(img: Image.Image, langs: str, timeout: float) -> str:
    """Riconosce il testo di un'immagine. Solleva OcrUnavailableError / OcrError."""
    exe = tesseract_path()
    if exe is None:
        raise OcrUnavailableError("Tesseract non è installato.")
    buffer = io.BytesIO()
    _flatten(img).convert("L").save(buffer, format="PNG")
    try:
        proc = subprocess.run(  # noqa: S603 — percorso risolto con which, argomenti fissi
            [exe, "stdin", "stdout", "-l", langs, "--psm", "3"],
            input=buffer.getvalue(),
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise OcrError(f"Tesseract non ha risposto entro {timeout:g} secondi.") from exc
    except OSError as exc:
        raise OcrError(f"Impossibile avviare Tesseract: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise OcrError(f"Tesseract ha restituito un errore: {detail[-1] if detail else proc.returncode}")
    return proc.stdout.decode("utf-8", "replace").strip()


# --- Rendering e lettura immagini ------------------------------------------------------


def open_pdf(path: str) -> "pdfium.PdfDocument":
    try:
        return pdfium.PdfDocument(path)
    except Exception as exc:  # noqa: BLE001 — pdfium solleva PdfiumError e altro
        raise OcrError(f"Impossibile aprire il PDF per il rendering: {exc}") from exc


def render_page(pdf: "pdfium.PdfDocument", index: int, dpi: int) -> Image.Image:
    """Rende la pagina `index` (0-based) a `dpi` punti per pollice."""
    page = pdf[index]
    try:
        return page.render(scale=dpi / 72).to_pil()
    except Exception as exc:  # noqa: BLE001
        raise OcrError(f"Rendering della pagina {index + 1} fallito: {exc}") from exc
    finally:
        page.close()


def load_image(path: str) -> Image.Image:
    """Apre un'immagine caricata dall'utente, rispettando l'orientamento EXIF (foto da telefono)."""
    with Image.open(path) as img:
        img.load()
        return ImageOps.exif_transpose(img)


# --- Immagini pagina su disco -----------------------------------------------------------


def pages_root(upload_dir: str) -> Path:
    return Path(upload_dir).resolve().parent / "pages"


def pages_dir(upload_dir: str, doc_id: str) -> Path:
    return pages_root(upload_dir) / doc_id


def page_image_path(upload_dir: str, doc_id: str, page_number: int) -> Path:
    return pages_dir(upload_dir, doc_id) / f"{page_number}.png"


def save_page_image(img: Image.Image, upload_dir: str, doc_id: str, page_number: int) -> Path:
    """Salva la pagina in PNG (lato massimo 1600 px) in modo atomico."""
    target = page_image_path(upload_dir, doc_id, page_number)
    target.parent.mkdir(parents=True, exist_ok=True)
    out = _flatten(img)
    if out.mode not in ("RGB", "L"):
        out = out.convert("RGB")
    out = out.copy()
    out.thumbnail((PAGE_IMAGE_MAX_SIDE, PAGE_IMAGE_MAX_SIDE))
    tmp = target.with_suffix(".png.tmp")
    out.save(tmp, format="PNG")
    os.replace(tmp, target)
    return target


def remove_pages(upload_dir: str, doc_id: str) -> None:
    shutil.rmtree(pages_dir(upload_dir, doc_id), ignore_errors=True)
