"""
File e immagini creati da JARVIS nelle risposte (Fase 9.12).

L'agente chiama `file_create` (testo → txt/md/csv/json/html/pdf/docx/pptx, oppure uno zip di file di testo) o
`image_generate`; il risultato si salva qui e la chat mostra una scheda scaricabile. I file stanno in
`GENERATED_DIR/<id>/` (contenuto + `meta.json`), restano `GENERATED_RETENTION_DAYS` giorni e poi si eliminano da soli.
Ogni file appartiene a un utente: un altro utente non lo vede nemmeno (404).
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TEXT_FORMATS = {
    "txt": "text/plain; charset=utf-8", "md": "text/markdown; charset=utf-8", "csv": "text/csv; charset=utf-8",
    "json": "application/json", "html": "text/html; charset=utf-8",
}
# File di codice e di configurazione: testo semplice con l'estensione giusta (si scaricano e si aprono nell'editor).
CODE_EXTENSIONS = (
    "py", "pyi", "js", "mjs", "cjs", "jsx", "ts", "tsx", "java", "kt", "kts", "scala", "groovy", "c", "h", "cpp", "cc", "hpp",
    "cs", "go", "rs", "rb", "php", "swift", "dart", "lua", "r", "pl", "sh", "bash", "zsh", "bat", "cmd", "ps1", "sql",
    "css", "scss", "less", "vue", "svelte", "xml", "yaml", "yml", "toml", "ini", "cfg", "conf", "properties", "gradle",
    "tex", "log", "ipynb", "tsv", "svg", "gitignore", "dockerfile",
)
TEXT_FORMATS.update({ext: "text/plain; charset=utf-8" for ext in CODE_EXTENSIONS})
TEXT_FORMATS["svg"] = "text/plain; charset=utf-8"   # scaricato come testo: nessuno script viene mai eseguito dal browser
BINARY_FORMATS = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "zip": "application/zip",
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp",
}
ALL_FORMATS = {**TEXT_FORMATS, **BINARY_FORMATS}
CREATABLE = tuple(TEXT_FORMATS) + ("pdf", "docx", "pptx", "zip")
_ID_RE = re.compile(r"^[0-9a-f]{32}$")
ZIP_MAX_FILES = 200


class FileError(ValueError):
    """Richiesta non valida; il messaggio è in italiano e arriva al modello e all'utente."""


def safe_name(name: str, default: str = "file") -> str:
    """Solo il nome (niente cartelle, niente caratteri strani), con estensione conservata."""
    base = re.split(r"[\\/]", (name or "").strip())[-1]
    base = re.sub(r"[^\w.\- ()]+", "_", base, flags=re.UNICODE).strip(" .")
    return (base or default)[:120]


def safe_zip_path(name: str) -> str:
    """Percorso relativo dentro lo zip: ammesse sottocartelle, vietati `..`, percorsi assoluti e unità."""
    raw = (name or "").replace("\\", "/").strip()
    if not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise FileError(f"Nome non valido nello zip: «{name}» (usa percorsi relativi, es. src/main.py).")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise FileError(f"Nome non valido nello zip: «{name}» (niente «..»).")
    return "/".join(safe_name(p) for p in parts)


# ------------------------------------------------------------------------------------------ mini Markdown

Block = tuple[str, Any]  # ("h", (livello, testo)) | ("p", testo) | ("li", testo) | ("ol", testo) | ("code", testo)
_INLINE_RE = re.compile(r"(\*\*|__|`)")


def plain(text: str) -> str:
    return _INLINE_RE.sub("", text)


def parse_blocks(text: str) -> list[Block]:
    blocks: list[Block] = []
    para: list[str] = []
    code: list[str] | None = None

    def flush() -> None:
        if para:
            blocks.append(("p", " ".join(x.strip() for x in para)))
            para.clear()

    for line in text.replace("\r\n", "\n").split("\n"):
        if line.strip().startswith("```"):
            if code is None:
                flush()
                code = []
            else:
                blocks.append(("code", "\n".join(code)))
                code = None
            continue
        if code is not None:
            code.append(line)
            continue
        stripped = line.strip()
        if not stripped:
            flush()
            continue
        m = re.match(r"^(#{1,3})\s+(.*)$", stripped)
        if m:
            flush()
            blocks.append(("h", (len(m.group(1)), plain(m.group(2)).strip())))
            continue
        m = re.match(r"^[-*•]\s+(.*)$", stripped)
        if m:
            flush()
            blocks.append(("li", plain(m.group(1))))
            continue
        m = re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if m:
            flush()
            blocks.append(("ol", plain(m.group(1))))
            continue
        para.append(plain(line))
    if code is not None:
        blocks.append(("code", "\n".join(code)))
    flush()
    return blocks


# ------------------------------------------------------------------------------------------------ renderer

def render_docx(text: str, title: str) -> bytes:
    try:
        from docx import Document
    except ImportError as exc:  # pragma: no cover — dipende dall'immagine Docker
        raise FileError("Il formato docx non è disponibile: manca la libreria python-docx (ricostruisci l'immagine backend).") from exc
    doc = Document()
    doc.core_properties.title = title[:200]
    for kind, value in parse_blocks(text):
        if kind == "h":
            doc.add_heading(value[1], level=min(value[0], 3))
        elif kind == "li":
            doc.add_paragraph(value, style="List Bullet")
        elif kind == "ol":
            doc.add_paragraph(value, style="List Number")
        elif kind == "code":
            para = doc.add_paragraph()
            run = para.add_run(value)
            run.font.name = "Courier New"
        else:
            doc.add_paragraph(value)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def render_pptx(text: str, title: str) -> bytes:
    """Ogni titolo (# o ##) apre una diapositiva; i punti elenco e i paragrafi sotto di esso ne sono il corpo."""
    try:
        from pptx import Presentation
        from pptx.util import Pt
    except ImportError as exc:  # pragma: no cover
        raise FileError("Il formato pptx non è disponibile: manca la libreria python-pptx (ricostruisci l'immagine backend).") from exc
    slides: list[tuple[str, list[str]]] = []
    for kind, value in parse_blocks(text):
        if kind == "h" and value[0] <= 2:
            slides.append((value[1], []))
            continue
        if not slides:
            slides.append((title, []))
        line = value[1] if kind == "h" else value
        slides[-1][1].append(line)
    if not slides:
        slides.append((title, []))
    prs = Presentation()
    for heading, lines in slides:
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = heading[:200]
        frame = slide.placeholders[1].text_frame
        frame.clear()
        for i, line in enumerate(lines[:12] or [""]):
            para = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
            para.text = line[:600]
            para.font.size = Pt(20)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def render_pdf(text: str, title: str) -> bytes:
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import cm
        from reportlab.platypus import ListFlowable, ListItem, Paragraph, Preformatted, SimpleDocTemplate, Spacer
        from xml.sax.saxutils import escape
    except ImportError as exc:  # pragma: no cover
        raise FileError("Il formato pdf non è disponibile: manca la libreria reportlab (ricostruisci l'immagine backend).") from exc
    styles = getSampleStyleSheet()
    code_style = ParagraphStyle("code", parent=styles["Code"], fontSize=8, leading=10)
    story: list[Any] = []
    pending: list[Any] = []
    pending_kind = ""

    def flush_list() -> None:
        nonlocal pending, pending_kind
        if pending:
            story.append(ListFlowable(pending, bulletType="1" if pending_kind == "ol" else "bullet", leftIndent=14))
            story.append(Spacer(1, 4))
        pending, pending_kind = [], ""

    for kind, value in parse_blocks(text):
        if kind in ("li", "ol"):
            if pending_kind and pending_kind != kind:
                flush_list()
            pending_kind = kind
            pending.append(ListItem(Paragraph(escape(value), styles["BodyText"])))
            continue
        flush_list()
        if kind == "h":
            story.append(Paragraph(escape(value[1]), styles[f"Heading{min(value[0], 3)}"]))
        elif kind == "code":
            story.append(Preformatted(value, code_style))
            story.append(Spacer(1, 6))
        else:
            story.append(Paragraph(escape(value), styles["BodyText"]))
    flush_list()
    if not story:
        story.append(Paragraph(" ", styles["BodyText"]))
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, title=title[:200], leftMargin=2 * cm, rightMargin=2 * cm,
                      topMargin=2 * cm, bottomMargin=2 * cm).build(story)
    return buf.getvalue()


def render_zip(files: list[dict[str, str]], max_bytes: int) -> bytes:
    if not files:
        raise FileError("Per uno zip indica «files»: un elenco di {name, content}.")
    if len(files) > ZIP_MAX_FILES:
        raise FileError(f"Al massimo {ZIP_MAX_FILES} file in uno zip.")
    buf = io.BytesIO()
    seen: set[str] = set()
    total = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for item in files:
            path = safe_zip_path(str(item.get("name", "")))
            if path in seen:
                raise FileError(f"Nome duplicato nello zip: «{path}».")
            seen.add(path)
            data = str(item.get("content", "")).encode("utf-8")
            total += len(data)
            if total > max_bytes:
                raise FileError("Il contenuto dello zip supera la dimensione massima consentita.")
            zf.writestr(path, data)
    return buf.getvalue()


def strip_fence(content: str) -> str:
    """Il modello a volte avvolge il codice in ```linguaggio … ```: nel file va solo il codice."""
    m = re.match(r"^\s*```[^\n]*\n(.*?)\n?```\s*$", content, re.DOTALL)
    return m.group(1) if m and "```" not in m.group(1) else content


def render(fmt: str, content: str, title: str, files: list[dict[str, str]] | None, max_bytes: int) -> bytes:
    if fmt in TEXT_FORMATS:
        return (content if fmt in ("md", "txt") else strip_fence(content)).encode("utf-8")
    if fmt == "pdf":
        return render_pdf(content, title)
    if fmt == "docx":
        return render_docx(content, title)
    if fmt == "pptx":
        return render_pptx(content, title)
    if fmt == "zip":
        return render_zip(files or [], max_bytes)
    raise FileError(f"Formato non supportato: «{fmt}». Ammessi: {', '.join(CREATABLE)}.")


# ----------------------------------------------------------------------------------------------- archivio

@dataclass(frozen=True)
class StoredFile:
    id: str
    owner: str
    name: str
    mime: str
    size: int
    kind: str          # "file" | "image"
    created: float
    expires: float
    path: Path

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "mime": self.mime, "size": self.size, "kind": self.kind,
                "created": int(self.created), "expires": int(self.expires)}


class GeneratedStore:
    def __init__(self, base_dir: str, retention_days: int, max_bytes: int) -> None:
        self.base = Path(base_dir)
        self.retention_s = max(1, retention_days) * 86400
        self.max_bytes = max_bytes

    def save(self, owner: str, name: str, data: bytes, *, mime: str | None = None, kind: str = "file") -> StoredFile:
        if not data:
            raise FileError("Il file creato è vuoto.")
        if len(data) > self.max_bytes:
            raise FileError(f"Il file supera il limite di {self.max_bytes // (1024 * 1024)} MB.")
        name = safe_name(name)
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        mime = mime or ALL_FORMATS.get(ext, "application/octet-stream")
        fid = uuid.uuid4().hex
        folder = self.base / fid
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "content.bin"
        now = time.time()
        meta = {"id": fid, "owner": owner, "name": name, "mime": mime, "size": len(data), "kind": kind,
                "created": now, "expires": now + self.retention_s}
        path.write_bytes(data)
        (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        self.cleanup()
        return StoredFile(path=path, **meta)

    def get(self, owner: str, fid: str) -> StoredFile | None:
        if not _ID_RE.match(fid or ""):
            return None
        folder = self.base / fid
        try:
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
            stored = StoredFile(path=folder / "content.bin", **meta)
        except (OSError, ValueError, TypeError):
            return None
        if stored.owner != owner or stored.expires < time.time() or not stored.path.is_file():
            return None
        return stored

    def delete(self, owner: str, fid: str) -> bool:
        stored = self.get(owner, fid)
        if stored is None:
            return False
        shutil.rmtree(self.base / fid, ignore_errors=True)
        return True

    def cleanup(self, now: float | None = None) -> int:
        """Elimina i file scaduti (e le cartelle senza metadati leggibili e più vecchie di un giorno). Mai un errore."""
        now = time.time() if now is None else now
        removed = 0
        try:
            entries = list(self.base.iterdir()) if self.base.is_dir() else []
        except OSError:
            return 0
        for folder in entries:
            if not folder.is_dir():
                continue
            try:
                expires = float(json.loads((folder / "meta.json").read_text(encoding="utf-8"))["expires"])
            except (OSError, ValueError, KeyError, TypeError):
                try:
                    expires = folder.stat().st_mtime + 86400
                except OSError:
                    continue
            if expires < now:
                shutil.rmtree(folder, ignore_errors=True)
                removed += 1
        return removed


def store_for(settings) -> GeneratedStore:
    return GeneratedStore(settings.GENERATED_DIR, settings.GENERATED_RETENTION_DAYS, settings.GENERATED_MAX_BYTES)
