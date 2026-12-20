"""
Router di ingestione (Fase 3): sceglie come leggere ogni documento.

- PDF: prima il parser di testo (pdfplumber, con tabelle). Le pagine con quasi nessun testo
  (scansioni, pagine-immagine) passano poi dall'OCR Tesseract; le pagine con testo non vengono toccate.
- Immagini (.png .jpg .jpeg .webp): OCR diretto.
- .docx / .txt / .md: parser invariati.
- Modalità "vision" (Fase 4, solo se l'utente la sceglie con POST /upload/vision): le pagine povere di testo
  (o tutte, con scope="all") e le immagini vengono trascritte dal modello di visione di OmniRoute (Markdown +
  LaTeX); se la visione fallisce si ripiega sull'OCR locale. Le trascrizioni si salvano su disco e la
  reindicizzazione le riusa senza richiamare il cloud.

Il lavoro bloccante gira in thread, ma `progress` viene chiamato sempre dall'event loop (la coda SSE
non è thread-safe). Gli errori usano le stesse classi del parser PDF, così la mappatura sui badge di
stato resta quella di prima: PdfNoTextError → "Errore OCR", PdfCorruptedError → "File corrotto".

L'OCR è opzionale: senza Tesseract (o con OCR_ENABLED=false) i PDF testuali funzionano come prima e le
scansioni finiscono in "Errore OCR" con un messaggio che spiega cosa fare.
"""
from __future__ import annotations

import asyncio
import re
from collections.abc import Callable

from app.core.config import Settings
from app.core.logging_config import get_logger
from app.services import ocr, vision
from app.services.chunker import PageText
from app.services.document_parser import IMAGE_EXTENSIONS, extension_of
from app.services.pdf_parser import ParsedPdf, PdfCorruptedError, PdfNoTextError

logger = get_logger("ingest_router")

VISION_SCOPES = ("auto", "all")
_MAX_CONSECUTIVE_VISION_FAILURES = 3  # dopo tre pagine di fila senza risposta si smette di insistere col cloud

ProgressFn = Callable[[str, str, int], None]
ExtractFn = Callable[[str], ParsedPdf]

_PCT_START = 6  # l'estrazione del testo occupa 5 → 6; OCR e immagini 6 → 24; "extracting" è a 25
_PCT_END = 24
_ALNUM_RE = re.compile(r"[^\W_]", re.UNICODE)

_MSG_NO_TESSERACT = (
    "Tesseract non è installato nel container: ricostruisci il backend con "
    "`docker compose up -d --build backend`."
)
_MSG_OCR_OFF = "L'OCR è disattivato (OCR_ENABLED=false nel .env)."


def _alnum(text: str) -> int:
    return len(_ALNUM_RE.findall(text))


def _percent(done: int, total: int) -> int:
    return _PCT_START + round((_PCT_END - _PCT_START) * done / max(total, 1))


async def read_document(
    extract: ExtractFn,
    path: str,
    *,
    doc_id: str,
    settings: Settings,
    progress: ProgressFn,
    vision_mode: bool = False,
    vision_scope: str = "auto",
) -> ParsedPdf:
    """Legge il documento a pagine scegliendo il percorso giusto (vedi docstring del modulo)."""
    ext = extension_of(path)
    if ext in IMAGE_EXTENSIONS:
        if vision_mode:
            return await _read_vision_image(path, doc_id=doc_id, settings=settings, progress=progress)
        return await _read_image(path, doc_id=doc_id, settings=settings, progress=progress)
    if ext == ".pdf":
        if vision_mode:
            return await _read_vision_pdf(
                extract, path, doc_id=doc_id, settings=settings, progress=progress, scope=vision_scope
            )
        return await _read_pdf(extract, path, doc_id=doc_id, settings=settings, progress=progress)
    return await asyncio.to_thread(extract, path)


# --- PDF -------------------------------------------------------------------------------------


def _no_text_message(settings: Settings, *, unavailable: bool, failed: int, attempted: int) -> str:
    base = "Nessun testo estraibile: il PDF sembra una scansione (immagini). "
    if not settings.OCR_ENABLED:
        return base + _MSG_OCR_OFF
    if unavailable:
        return base + _MSG_NO_TESSERACT
    if attempted and failed >= attempted:
        return base + "L'OCR non è riuscito a leggere nessuna pagina (file troppo pesante o danneggiato)."
    return (
        base
        + "Nessun testo riconosciuto neppure con l'OCR: la scansione potrebbe essere vuota, "
        "illeggibile o scritta a mano (per i manoscritti riprova con la visione cloud)."
    )


def _try_save(img, settings: Settings, doc_id: str, number: int) -> None:
    try:
        ocr.save_page_image(img, settings.UPLOAD_DIR, doc_id, number)
    except Exception as exc:  # noqa: BLE001 — l'immagine pagina è accessoria: mai far fallire l'ingestione
        logger.warning("Salvataggio immagine pagina %d di %s fallito: %s", number, doc_id, exc)


async def _read_pdf(
    extract: ExtractFn, path: str, *, doc_id: str, settings: Settings, progress: ProgressFn
) -> ParsedPdf:
    base: ParsedPdf | None = None
    try:
        base = await asyncio.to_thread(extract, path)
    except PdfNoTextError:
        pass  # scansione: ci pensa l'OCR (se disponibile)

    want_ocr = bool(settings.OCR_ENABLED)
    want_images = bool(settings.SAVE_PAGE_IMAGES)
    if base is not None and not want_ocr and not want_images:
        return base
    if base is None and not want_ocr:
        raise PdfNoTextError(_no_text_message(settings, unavailable=False, failed=0, attempted=0))

    unavailable = want_ocr and not ocr.available()
    if base is not None and unavailable and not want_images:
        return base
    if base is None and unavailable:
        raise PdfNoTextError(_no_text_message(settings, unavailable=True, failed=0, attempted=0))

    try:
        pdf = await asyncio.to_thread(ocr.open_pdf, path)
    except ocr.OcrError as exc:
        if base is not None:
            logger.warning("Rendering non disponibile per %s: %s", doc_id, exc)
            return base
        raise PdfCorruptedError(str(exc)) from exc

    texts: dict[int, str] = {p.pagina: p.text for p in base.pages} if base else {}
    try:
        page_count = base.page_count if base else len(pdf)
        if want_images:
            await asyncio.to_thread(ocr.remove_pages, settings.UPLOAD_DIR, doc_id)

        ocr_pages: list[int] = []
        skipped = 0
        if want_ocr and not unavailable:
            low = [n for n in range(1, page_count + 1) if _alnum(texts.get(n, "")) < settings.OCR_MIN_PAGE_CHARS]
            ocr_pages = low[: settings.OCR_MAX_PAGES]
            skipped = len(low) - len(ocr_pages)
        ocr_set = set(ocr_pages)
        image_pages = (
            [n for n in range(1, min(page_count, settings.PAGE_IMAGES_MAX_PAGES) + 1) if n not in ocr_set]
            if want_images
            else []
        )
        work = sorted(ocr_set | set(image_pages))

        ocr_failed = 0
        attempted = 0

        def process(number: int) -> tuple[str, bool]:
            """Rende la pagina, la salva e (se serve) la legge. → (testo, ocr_ok)."""
            img = ocr.render_page(pdf, number - 1, settings.OCR_DPI if number in ocr_set else settings.PAGE_IMAGE_DPI)
            if want_images and number <= settings.PAGE_IMAGES_MAX_PAGES:
                _try_save(img, settings, doc_id, number)
            if number not in ocr_set:
                return "", True
            return ocr.ocr_image(img, settings.OCR_LANGS, settings.OCR_PAGE_TIMEOUT_S), True

        for step, number in enumerate(work):
            is_ocr = number in ocr_set
            if is_ocr:
                progress("ocr", f"OCR pagina {ocr_pages.index(number) + 1}/{len(ocr_pages)}…", _percent(step, len(work)))
            elif step == 0 or work[step - 1] in ocr_set:
                progress("images", "Salvataggio delle immagini delle pagine…", _percent(step, len(work)))
            if is_ocr:
                attempted += 1
            try:
                text, _ = await asyncio.to_thread(process, number)
            except ocr.OcrUnavailableError:
                unavailable = True
                ocr_failed += len(ocr_pages) - (attempted - 1)
                break
            except Exception as exc:  # noqa: BLE001 — una pagina difettosa non ferma le altre
                if is_ocr:
                    ocr_failed += 1
                logger.warning("Elaborazione pagina %d di %s fallita: %s", number, doc_id, exc)
                continue
            if is_ocr and _alnum(text) > _alnum(texts.get(number, "")):
                texts[number] = text
    finally:
        try:
            pdf.close()
        except Exception:  # noqa: BLE001
            pass

    pages = [PageText(pagina=n, text=t) for n, t in sorted(texts.items()) if t.strip()]
    failed = min(page_count, (base.failed_pages if base else 0) + ocr_failed + skipped)
    if not pages:
        raise PdfNoTextError(
            _no_text_message(settings, unavailable=unavailable, failed=ocr_failed, attempted=attempted)
        )
    if base is None:
        logger.info("OCR di %s: %d pagine su %d con testo", doc_id, len(pages), page_count)
    return ParsedPdf(pages=pages, page_count=page_count, failed_pages=failed)


# --- Immagini -----------------------------------------------------------------------------------


async def _read_image(path: str, *, doc_id: str, settings: Settings, progress: ProgressFn) -> ParsedPdf:
    if not settings.OCR_ENABLED:
        raise PdfNoTextError(
            "Per leggere un'immagine serve l'OCR, ma è disattivato (OCR_ENABLED=false nel .env)."
        )
    if not ocr.available():
        raise PdfNoTextError(_MSG_NO_TESSERACT)
    try:
        img = await asyncio.to_thread(ocr.load_image, path)
    except FileNotFoundError:
        raise
    except Exception as exc:  # noqa: BLE001 — Pillow solleva molti tipi diversi
        raise PdfCorruptedError(
            f"Impossibile aprire l'immagine ({type(exc).__name__}): il file è malformato."
        ) from exc

    progress("ocr", "OCR dell'immagine…", 10)
    try:
        text = await asyncio.to_thread(ocr.ocr_image, img, settings.OCR_LANGS, settings.OCR_PAGE_TIMEOUT_S)
    except ocr.OcrUnavailableError as exc:
        raise PdfNoTextError(_MSG_NO_TESSERACT) from exc
    except ocr.OcrError as exc:
        raise PdfNoTextError(f"L'OCR non è riuscito a leggere l'immagine: {exc}") from exc

    if settings.SAVE_PAGE_IMAGES:
        await asyncio.to_thread(ocr.remove_pages, settings.UPLOAD_DIR, doc_id)
        await asyncio.to_thread(_try_save, img, settings, doc_id, 1)
    if not text.strip():
        raise PdfNoTextError(
            "Nessun testo riconosciuto nell'immagine: potrebbe essere sfocata, scritta a mano o una foto senza "
            "scritte. Per manoscritti e formule riprova con la visione cloud; per far guardare una foto o un disegno "
            "al modello allegala in chat con «Mostra al modello»."
        )
    return ParsedPdf(pages=[PageText(pagina=1, text=text)], page_count=1, failed_pages=0)


# --- Visione cloud (Fase 4) ------------------------------------------------------------------


def _open_image_or_raise(path: str):
    """Apre l'immagine; il file malformato diventa PdfCorruptedError (stessa mappatura dell'OCR)."""
    try:
        return ocr.load_image(path)
    except FileNotFoundError:
        raise
    except Exception as exc:  # noqa: BLE001 — Pillow solleva molti tipi diversi
        raise PdfCorruptedError(
            f"Impossibile aprire l'immagine ({type(exc).__name__}): il file è malformato."
        ) from exc


def _vision_failure_message(problem: str | None, *, what: str) -> str:
    """Due casi diversi: la visione ha risposto ma non c'è testo (foto, disegno) oppure non ha potuto rispondere."""
    if problem:
        return (
            f"Lettura con il modello di visione non riuscita: {problem} "
            "Controlla che OmniRoute sia avviato e che il router di visione sia configurato."
        )
    return (
        f"Il modello di visione non ha trovato testo {what}: sembra una foto o un disegno senza scritte. "
        "Per farla guardare al modello e chiederne una descrizione allegala in chat con «Mostra al modello»."
    )


async def _read_vision_image(path: str, *, doc_id: str, settings: Settings, progress: ProgressFn) -> ParsedPdf:
    img = await asyncio.to_thread(_open_image_or_raise, path)
    if settings.SAVE_PAGE_IMAGES:
        await asyncio.to_thread(ocr.remove_pages, settings.UPLOAD_DIR, doc_id)
        await asyncio.to_thread(_try_save, img, settings, doc_id, 1)

    text = await asyncio.to_thread(vision.load_cached, settings.UPLOAD_DIR, doc_id, 1) or ""
    problem: str | None = None
    if not text:
        progress("vision", "Lettura con il modello di visione…", 10)
        try:
            jpeg = await asyncio.to_thread(vision.prepare_image, img, settings.VISION_MAX_SIDE)
            text = await vision.transcribe_image(jpeg, settings)
            if text:
                await asyncio.to_thread(vision.save_cached, settings.UPLOAD_DIR, doc_id, 1, text)
        except vision.VisionError as exc:
            problem = str(exc)
            logger.warning("Visione fallita per l'immagine di %s: %s", doc_id, exc)

    notes: list[str] = []
    if not text.strip() and settings.OCR_ENABLED and ocr.available():
        progress("ocr", "OCR locale dell'immagine…", 15)
        try:
            text = await asyncio.to_thread(ocr.ocr_image, img, settings.OCR_LANGS, settings.OCR_PAGE_TIMEOUT_S)
        except ocr.OcrError as exc:
            logger.warning("OCR di ripiego fallito per %s: %s", doc_id, exc)
            text = ""
        if text.strip() and problem:
            notes.append(f"Visione cloud non riuscita ({problem}): letto con l'OCR locale.")
    if not text.strip():
        raise PdfNoTextError(_vision_failure_message(problem, what="nell'immagine"))
    return ParsedPdf(pages=[PageText(pagina=1, text=text)], page_count=1, failed_pages=0, notes=tuple(notes))


async def _read_vision_pdf(
    extract: ExtractFn, path: str, *, doc_id: str, settings: Settings, progress: ProgressFn, scope: str
) -> ParsedPdf:
    base: ParsedPdf | None = None
    try:
        base = await asyncio.to_thread(extract, path)
    except PdfNoTextError:
        pass  # pagine-immagine: ci pensa la visione

    try:
        pdf = await asyncio.to_thread(ocr.open_pdf, path)
    except ocr.OcrError as exc:
        if base is not None:
            logger.warning("Rendering non disponibile per %s: %s", doc_id, exc)
            return base
        raise PdfCorruptedError(str(exc)) from exc

    texts: dict[int, str] = {p.pagina: p.text for p in base.pages} if base else {}
    notes: list[str] = []
    failed_set: set[int] = set()
    try:
        page_count = base.page_count if base else len(pdf)
        want_images = bool(settings.SAVE_PAGE_IMAGES)
        if want_images:
            await asyncio.to_thread(ocr.remove_pages, settings.UPLOAD_DIR, doc_id)

        low = {n for n in range(1, page_count + 1) if _alnum(texts.get(n, "")) < settings.OCR_MIN_PAGE_CHARS}
        cached = {n for n in vision.cached_pages(settings.UPLOAD_DIR, doc_id) if n <= page_count}
        candidates = list(range(1, page_count + 1)) if scope == "all" else sorted(low)
        fresh = [n for n in candidates if n not in cached]
        cloud = fresh[: settings.VISION_MAX_PAGES]
        over = fresh[settings.VISION_MAX_PAGES :]
        vision_set = set(cloud) | cached  # le già trascritte non costano nulla
        ocr_ready = bool(settings.OCR_ENABLED) and ocr.available()
        image_pages = set(range(1, min(page_count, settings.PAGE_IMAGES_MAX_PAGES) + 1)) if want_images else set()
        work = sorted(vision_set | (low if ocr_ready else set()) | image_pages)
        if over:
            notes.append(
                f"{len(over)} pagine oltre il limite di {settings.VISION_MAX_PAGES} non sono state inviate "
                "alla visione (VISION_MAX_PAGES nel .env)."
            )

        vision_ok = True
        consecutive = 0
        last_problem: str | None = None
        vision_failed_pages = 0
        ocr_rescued = 0
        cloud_index = 0

        async def render(number: int, dpi: int):
            return await asyncio.to_thread(ocr.render_page, pdf, number - 1, dpi)

        for step, number in enumerate(work):
            pct = _percent(step, len(work))
            text = ""
            attempt_failed = False
            save_pending = want_images and number <= settings.PAGE_IMAGES_MAX_PAGES

            try:
                cached_text = vision.load_cached(settings.UPLOAD_DIR, doc_id, number) if number in vision_set else None
                if cached_text is not None:
                    text = cached_text
                elif number in vision_set and vision_ok:
                    cloud_index += 1
                    progress("vision", f"Lettura con il modello di visione: pagina {cloud_index}/{len(cloud)}…", pct)
                    img = await render(number, settings.VISION_DPI)
                    if save_pending:
                        await asyncio.to_thread(_try_save, img, settings, doc_id, number)
                        save_pending = False
                    jpeg = await asyncio.to_thread(vision.prepare_image, img, settings.VISION_MAX_SIDE)
                    try:
                        text = await vision.transcribe_image(jpeg, settings)
                        consecutive = 0
                        if text:
                            await asyncio.to_thread(vision.save_cached, settings.UPLOAD_DIR, doc_id, number, text)
                    except vision.VisionUnavailableError as exc:
                        vision_ok, attempt_failed, last_problem = False, True, str(exc)
                        logger.warning("Visione non utilizzabile per %s: %s", doc_id, exc)
                    except vision.VisionError as exc:
                        attempt_failed, last_problem = True, str(exc)
                        consecutive += 1
                        logger.warning("Visione fallita (pagina %d di %s): %s", number, doc_id, exc)
                        if consecutive >= _MAX_CONSECUTIVE_VISION_FAILURES:
                            vision_ok = False
                    if attempt_failed:
                        vision_failed_pages += 1
                elif number in vision_set:
                    attempt_failed = True  # la visione è già stata data per irraggiungibile
                    vision_failed_pages += 1

                if not text.strip() and number in low and ocr_ready:
                    if number in vision_set and not attempt_failed:
                        pass  # il modello ha visto una pagina davvero vuota: l'OCR non troverebbe altro
                    else:
                        progress("ocr", f"OCR locale della pagina {number}…", pct)
                        img = await render(number, settings.OCR_DPI)
                        if save_pending:
                            await asyncio.to_thread(_try_save, img, settings, doc_id, number)
                            save_pending = False
                        text = await asyncio.to_thread(
                            ocr.ocr_image, img, settings.OCR_LANGS, settings.OCR_PAGE_TIMEOUT_S
                        )
                        if text.strip() and attempt_failed:
                            ocr_rescued += 1

                if save_pending:
                    img = await render(number, settings.PAGE_IMAGE_DPI)
                    await asyncio.to_thread(_try_save, img, settings, doc_id, number)
            except ocr.OcrUnavailableError:
                ocr_ready = False
                attempt_failed = True
            except Exception as exc:  # noqa: BLE001 — una pagina difettosa non ferma le altre
                attempt_failed = True
                logger.warning("Elaborazione pagina %d di %s fallita: %s", number, doc_id, exc)

            if text.strip() and (number in low or _alnum(text) > _alnum(texts.get(number, ""))):
                texts[number] = text
            if attempt_failed and not texts.get(number, "").strip():
                failed_set.add(number)
        for number in over:
            if not texts.get(number, "").strip():
                failed_set.add(number)

        if last_problem and vision_failed_pages:
            tail = (
                f"{ocr_rescued} lette con l'OCR locale."
                if ocr_rescued
                else "nessuna recuperata con l'OCR locale."
            )
            notes.append(
                f"La visione cloud non ha letto {vision_failed_pages} pagine ({last_problem}); {tail}"
            )
    finally:
        try:
            pdf.close()
        except Exception:  # noqa: BLE001
            pass

    pages = [PageText(pagina=n, text=t) for n, t in sorted(texts.items()) if t.strip()]
    if not pages:
        raise PdfNoTextError(_vision_failure_message(last_problem, what="nel PDF"))
    failed = min(page_count, (base.failed_pages if base else 0) + len(failed_set))
    return ParsedPdf(pages=pages, page_count=page_count, failed_pages=failed, notes=tuple(notes))
