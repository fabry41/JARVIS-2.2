"""
Estrazione del testo da file .txt, .md e .docx.

Nessuna dipendenza in più: il .docx è uno zip di XML e si legge con la libreria standard.

Questi formati non hanno pagine fisse: il testo viene diviso in "pagine virtuali" di circa
`VIRTUAL_PAGE_CHARS` caratteri, spezzate tra un paragrafo e l'altro (nei .md preferibilmente prima di un titolo).
Il numero di pagina serve alle citazioni e alla lettura a blocchi, ma NON corrisponde alla pagina che si vedrebbe
aprendo il file in Word.

Gli errori sono gli stessi del parser PDF, così il resto della pipeline non cambia:
PdfCorruptedError → "File Corrotto", PdfEncryptedError → protetto da password, PdfNoTextError → nessun testo.
"""
from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET

from app.core.logging_config import get_logger
from app.services.chunker import PageText
from app.services.pdf_parser import (
    ParsedPdf, PdfCorruptedError, PdfEncryptedError, PdfNoTextError, TableContext, TABLE_CELL_SEP, render_table,
)

logger = get_logger("text_parser")

VIRTUAL_PAGE_CHARS = 3500
MAX_DOCX_XML_BYTES = 200 * 1024 * 1024   # tetto al testo XML decompresso (difesa da zip bomb)

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"   # .doc vecchio o .docx protetto da password
_BLANK_LINES_RE = re.compile(r"\n\s*\n")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+\S")

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def paginate(blocks: list[str], target: int = VIRTUAL_PAGE_CHARS) -> list[PageText]:
    """Raggruppa i paragrafi in pagine virtuali di circa `target` caratteri (un paragrafo non si spezza qui)."""
    pages: list[PageText] = []
    current: list[str] = []
    size = 0

    def flush() -> None:
        nonlocal current, size
        if current:
            pages.append(PageText(pagina=len(pages) + 1, text="\n\n".join(current)))
        current, size = [], 0

    for block in blocks:
        block = block.strip()
        if not block:
            continue
        starts_section = bool(_HEADING_RE.match(block))
        if current and (size + len(block) > target or (starts_section and size >= target // 2)):
            flush()
        current.append(block)
        size += len(block) + 2
    flush()
    return pages


def _result(blocks: list[str], what: str) -> ParsedPdf:
    pages = paginate(blocks)
    if not pages:
        raise PdfNoTextError(f"Il file {what} non contiene testo.")
    return ParsedPdf(pages=pages, page_count=len(pages), failed_pages=0)


# ------------------------------------------------------------------ .txt / .md

def decode_text(data: bytes) -> str:
    """UTF-8 (anche con BOM); altrimenti Windows-1252, che per l'italiano è la codifica più probabile."""
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def extract_plain_text(path: str) -> ParsedPdf:
    with open(path, "rb") as fh:
        data = fh.read()
    if b"\x00" in data[:8192]:
        raise PdfCorruptedError("Il file contiene dati binari: non sembra un file di testo.")
    text = decode_text(data).replace("\r\n", "\n").replace("\r", "\n")
    return _result(_BLANK_LINES_RE.split(text), "di testo")


# ------------------------------------------------------------------ .docx

def _text_of(element: ET.Element) -> str:
    """Testo di un paragrafo: tabulazioni e a capo diventano spazi/righe; le parti cancellate (w:delText) restano fuori."""
    out: list[str] = []

    def walk(node: ET.Element) -> None:
        for child in node:
            if child.tag == MC_FALLBACK:
                continue                      # alternativa grafica dello stesso contenuto: evita i doppioni
            if child.tag == W + "t":
                out.append(child.text or "")
            elif child.tag == W + "tab":
                out.append(" ")
            elif child.tag in (W + "br", W + "cr"):
                out.append("\n")
            elif child.tag == W + "noBreakHyphen":
                out.append("-")
            else:
                walk(child)

    walk(element)
    return "".join(out).strip()


def _paragraph(p: ET.Element) -> str:
    text = _text_of(p)
    if not text:
        return ""
    props = p.find(W + "pPr")
    style = ""
    numbered = False
    if props is not None:
        node = props.find(W + "pStyle")
        style = (node.get(W + "val") or "") if node is not None else ""
        numbered = props.find(W + "numPr") is not None
    low = style.lower()
    if low == "title" or low == "titolo":
        return f"# {text}"
    match = re.match(r"(?:heading|titolo)\s*(\d)", low)
    if match:
        return f"{'#' * (min(int(match.group(1)), 5) + 1)} {text}"
    if numbered or low.startswith(("listparagraph", "paragrafoelenco")):
        return f"- {text}"
    return text


def _table(tbl: ET.Element, ctx: TableContext) -> str:
    rows: list[list[str]] = []
    for tr in tbl.findall(W + "tr"):
        cells = []
        for tc in tr.findall(W + "tc"):
            cells.append(" ".join(filter(None, (_text_of(p) for p in tc.iter(W + "p")))))
        rows.append(cells)
    rendered = render_table(rows, ctx)
    if rendered:
        return rendered
    ctx.header = None
    return "\n".join(TABLE_CELL_SEP.join(c for c in row if c) for row in rows if any(row))


def _body_blocks(body: ET.Element, ctx: TableContext) -> list[str]:
    blocks: list[str] = []
    for child in body:
        if child.tag == W + "p":
            text = _paragraph(child)
            if text:
                blocks.append(text)
            else:
                ctx.header = None
        elif child.tag == W + "tbl":
            text = _table(child, ctx)
            if text:
                blocks.append(text)
        elif child.tag == W + "sdt":          # controlli di contenuto (indici, moduli)
            content = child.find(W + "sdtContent")
            if content is not None:
                blocks.extend(_body_blocks(content, ctx))
    return blocks


def extract_docx(path: str) -> ParsedPdf:
    with open(path, "rb") as fh:
        head = fh.read(8)
    if head == _OLE_MAGIC:
        raise PdfEncryptedError("Il file è protetto da password o è in un formato Word vecchio (.doc): salvalo come .docx.")
    try:
        with zipfile.ZipFile(path) as archive:
            try:
                info = archive.getinfo("word/document.xml")
            except KeyError as exc:
                raise PdfCorruptedError("Il file non è un documento Word valido (manca word/document.xml).") from exc
            if info.file_size > MAX_DOCX_XML_BYTES:
                raise PdfCorruptedError("Il documento Word è troppo grande per essere letto.")
            xml = archive.read(info)
    except zipfile.BadZipFile as exc:
        raise PdfCorruptedError("Impossibile aprire il documento Word: il file è malformato.") from exc
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise PdfCorruptedError("Il contenuto del documento Word è malformato.") from exc
    body = root.find(W + "body")
    if body is None:
        raise PdfCorruptedError("Il documento Word non ha un corpo di testo.")
    return _result(_body_blocks(body, TableContext()), "Word")
