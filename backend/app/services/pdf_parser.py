"""
Estrazione del testo da PDF testuali (Fase 2) con pdfplumber.

Gli errori sono classificati per mappare i badge di stato del frontend:
- PdfCorruptedError  → "File Corrotto" (non apribile, malformato, protetto da password);
- PdfNoTextError     → "Errore OCR" (aperto correttamente ma senza testo estraibile: tipicamente
                       una scansione; l'OCR arriva in Fase 3, la visione cloud in Fase 4).

Le tabelle (con linee di bordo) vengono estratte per celle e non per righe di testo, che
mescolerebbe le colonne: ogni riga diventa "Intestazione: valore | Intestazione: valore | …",
quindi anche un chunk che inizia a metà tabella resta comprensibile. Le tabelle senza bordi non
vengono rilevate e restano nel testo normale.

L'estrazione è CPU-bound e sincrona: va chiamata con asyncio.to_thread().
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect

from app.core.logging_config import get_logger
from app.services.chunker import PageText

logger = get_logger("pdf_parser")


class PdfCorruptedError(RuntimeError):
    """Il file non è un PDF leggibile."""


class PdfEncryptedError(PdfCorruptedError):
    """Il PDF è protetto da password."""


class PdfNoTextError(RuntimeError):
    """Il PDF è valido ma non contiene testo estraibile."""


TABLE_CELL_SEP = " | "  # il chunker riconosce i blocchi di tabella da questo separatore
_WS_RE = re.compile(r"\s+")


def _clean_cell(value: object) -> str:
    return _WS_RE.sub(" ", str(value)).strip() if value is not None else ""


@dataclass
class TableContext:
    """
    Intestazione dell'ultima tabella vista. Una tabella che continua nella pagina dopo senza
    ripetere la riga di intestazione (frequente nei cronoprogrammi e negli elenchi lunghi) la
    eredita da qui: altrimenti la sua prima riga di dati verrebbe scambiata per l'intestazione e
    tutte le altre righe avrebbero etichette sbagliate (es. "30/09/2026: 01/10/2026").
    """

    header: list[str] | None = None


_DATE_RE = re.compile(r"^\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}$")
_NUMBER_RE = re.compile(r"^[-+]?\d+([.,]\d+)?%?$")


def _shape(cell: str) -> str:
    if not cell:
        return "empty"
    if _DATE_RE.match(cell):
        return "date"
    if _NUMBER_RE.match(cell):
        return "number"
    return "text"


def _is_data_row(row: list[str], others: list[list[str]], carried: list[str] | None) -> bool:
    """
    True se `row` (la prima riga della tabella) è una riga di dati e non l'intestazione.
    - una DATA è un dato se le altre righe hanno date nella stessa colonna, o se l'intestazione
      ereditata ha lì un'etichetta di testo; le intestazioni non contengono date;
    - un NUMERO è un dato solo con un'intestazione ereditata di testo nella stessa colonna
      (una riga di anni come intestazione "2023 | 2024" resta un'intestazione).
    """
    for i, cell in enumerate(row):
        shape = _shape(cell)
        if shape not in ("date", "number"):
            continue
        carried_is_label = carried is not None and i < len(carried) and _shape(carried[i]) == "text"
        if shape == "date":
            column = [_shape(r[i]) for r in others if i < len(r) and r[i]]
            if column and column.count("date") * 2 >= len(column):
                return True
        if carried_is_label:
            return True
    return False


def render_table(rows: list[list[object]], ctx: TableContext | None = None) -> str:
    """
    Trasforma le righe di una tabella in testo: una riga per riga di tabella, con la riga di
    intestazione usata come "Colonna: valore". Celle vuote omesse; "" se non resta nulla.

    - Se la prima riga è in realtà una riga di dati (date) e `ctx` ha l'intestazione di una
      tabella precedente con lo stesso numero di colonne, si usa quella (tabella che continua).
    - Se è una riga di dati e non c'è nessuna intestazione, le celle restano senza etichetta:
      meglio nessuna etichetta che quella sbagliata.
    - Una tabella con meno di 2 righe o 2 colonne non è una vera tabella: "" (salvo una riga
      sola che continua una tabella con intestazione nota).
    `ctx` viene aggiornato con l'intestazione usata.
    """
    cleaned = [[_clean_cell(c) for c in row] for row in rows]
    cleaned = [row for row in cleaned if any(row)]
    columns = max((len(r) for r in cleaned), default=0)
    if not cleaned or columns < 2:
        return ""
    carried = ctx.header if ctx is not None and ctx.header and len(ctx.header) == columns else None
    first, rest = cleaned[0], cleaned[1:]

    header: list[str] | None
    if carried is not None and first != carried and _is_data_row(first, rest, carried):
        header, body = carried, cleaned  # continuazione: tutte le righe sono dati
    elif not rest:
        return ""
    elif _is_data_row(first, rest, None):
        header, body = None, cleaned  # nessuna intestazione: celle senza etichetta
    else:
        header, body = first, rest

    lines: list[str] = []
    for row in body:
        cells = []
        for i, value in enumerate(row):
            if not value:
                continue
            name = header[i] if header and i < len(header) else ""
            cells.append(f"{name}: {value}" if name else value)
        if cells:
            lines.append(TABLE_CELL_SEP.join(cells))
    if not lines:
        return ""
    if ctx is not None:
        ctx.header = header
    if len(lines) == 1 and TABLE_CELL_SEP not in lines[0]:
        lines[0] += TABLE_CELL_SEP.rstrip()  # una sola cella: mantiene comunque il marcatore di tabella
    return "\n".join(lines)


def extract_page_text(page: "pdfplumber.page.Page", ctx: TableContext | None = None) -> str:
    """Testo della pagina in ordine verticale, con le tabelle rese per celle (`ctx` porta l'intestazione da una pagina all'altra)."""
    try:
        found = page.find_tables()
    except Exception as exc:  # noqa: BLE001 — la ricerca tabelle non deve mai far perdere la pagina
        logger.debug("Rilevamento tabelle fallito: %s", exc)
        if ctx is not None:
            ctx.header = None
        return page.extract_text() or ""

    tables: list[tuple[float, float, str]] = []
    for table in found:
        try:
            rendered = render_table(table.extract(), ctx)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Estrazione tabella fallita: %s", exc)
            continue
        if rendered:
            tables.append((table.bbox[1], table.bbox[3], rendered))
    if not tables:
        if ctx is not None:
            ctx.header = None  # una pagina senza tabelle interrompe la continuità
        return page.extract_text() or ""

    tables.sort()
    x0, page_top, x1, page_bottom = page.bbox
    parts: list[str] = []
    cursor = page_top

    def band(top: float, bottom: float) -> None:
        if bottom - top < 1:
            return
        text = page.crop((x0, max(top, page_top), x1, min(bottom, page_bottom))).extract_text() or ""
        if text.strip():
            parts.append(text)

    for top, bottom, rendered in tables:
        if top < cursor:  # tabelle sovrapposte: tiene la prima
            continue
        band(cursor, top)
        parts.append(rendered)
        cursor = bottom
    band(cursor, page_bottom)
    return "\n\n".join(parts)


@dataclass(frozen=True)
class ParsedPdf:
    pages: list[PageText]  # solo le pagine con testo non vuoto
    page_count: int  # pagine totali del documento
    failed_pages: int  # pagine la cui estrazione ha sollevato un errore
    notes: tuple[str, ...] = ()  # avvisi per l'utente (es. visione cloud non raggiungibile): finiscono in status_detail


def extract_pdf_pages(path: str) -> ParsedPdf:
    """
    Estrae il testo pagina per pagina.

    Solleva PdfEncryptedError / PdfCorruptedError se il file non è leggibile e
    PdfNoTextError se nessuna pagina contiene testo. Un errore su una singola pagina
    non interrompe l'estrazione: la pagina viene saltata e contata in failed_pages.
    """
    try:
        pdf = pdfplumber.open(path)
    except PDFPasswordIncorrect as exc:
        raise PdfEncryptedError("Il PDF è protetto da password.") from exc
    except FileNotFoundError:
        raise
    except Exception as exc:  # noqa: BLE001 — pdfminer solleva molti tipi diversi
        raise PdfCorruptedError(
            f"Impossibile aprire il PDF ({type(exc).__name__}): il file è malformato."
        ) from exc

    pages: list[PageText] = []
    failed = 0
    ctx = TableContext()
    with pdf:
        page_count = len(pdf.pages)
        if page_count == 0:
            raise PdfCorruptedError("Il PDF non contiene pagine.")
        for number, page in enumerate(pdf.pages, start=1):
            try:
                text = extract_page_text(page, ctx)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                logger.warning("Estrazione fallita a pagina %d di %s: %s", number, path, exc)
                continue
            finally:
                page.flush_cache()  # libera la memoria: i libri possono avere centinaia di pagine
            if text.strip():
                pages.append(PageText(pagina=number, text=text))

    if not pages:
        if failed == page_count:
            raise PdfCorruptedError("Nessuna pagina del PDF è leggibile.")
        raise PdfNoTextError(
            "Nessun testo estraibile: il PDF sembra una scansione (immagini). "
            "L'OCR sarà disponibile nella Fase 3."
        )
    return ParsedPdf(pages=pages, page_count=page_count, failed_pages=failed)
