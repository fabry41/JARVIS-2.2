"""Un solo punto d'ingresso per leggere i formati supportati: sceglie il parser dall'estensione del file su disco."""
from __future__ import annotations

import os

from app.services.pdf_parser import ParsedPdf, PdfNoTextError, extract_pdf_pages
from app.services.text_parser import extract_docx, extract_plain_text

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")  # letti con l'OCR dal router di ingestione
SUPPORTED_EXTENSIONS = (".pdf", ".docx", ".txt", ".md") + IMAGE_EXTENSIONS

MIME_BY_EXTENSION = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def extension_of(filename: str) -> str:
    return os.path.splitext(filename or "")[1].lower()


def extract_document_pages(path: str) -> ParsedPdf:
    """Estrae il testo a pagine. Stessi errori del parser PDF (corrotto, protetto, senza testo)."""
    ext = extension_of(path)
    if ext == ".docx":
        return extract_docx(path)
    if ext in (".txt", ".md"):
        return extract_plain_text(path)
    if ext in IMAGE_EXTENSIONS:
        raise PdfNoTextError("Le immagini si leggono con l'OCR (router di ingestione).")
    return extract_pdf_pages(path)
