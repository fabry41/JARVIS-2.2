"""Test di OCR, router di ingestione e immagini pagina (Fase 3): app/services/ocr.py, ingest_router.py."""
import io
import subprocess
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from PIL import Image, ImageDraw, ImageFont

from app.models import database_models as dm
from app.services import ocr
from app.services.document_parser import extract_document_pages
from app.services.ingest_router import read_document
from app.services.ingestion import ingest_document
from app.services.pdf_parser import PdfCorruptedError, PdfNoTextError
from tests.pdf_factory import make_pdf, sample_pdf
from tests.phase2_support import (  # noqa: F401
    api,
    create_document,
    create_user,
    db_engine,
    fake_embedder,
    get_document,
    parse_sse,
    qdrant_store,
    run_ingestion,
    session_factory,
    test_settings,
)

pytestmark = pytest.mark.asyncio

needs_tesseract = pytest.mark.skipif(not ocr.available(), reason="Tesseract non installato")
OCR_TEXT = "Hello world derivative theorem"


# ------------------------------------------------------------------ helpers

def text_image(text: str = OCR_TEXT, size=(1100, 220)) -> Image.Image:
    img = Image.new("RGB", size, "white")
    ImageDraw.Draw(img).text((30, 60), text, fill="black", font=ImageFont.load_default(size=64))
    return img


def image_bytes(fmt: str = "PNG", text: str = OCR_TEXT) -> bytes:
    buf = io.BytesIO()
    text_image(text).save(buf, format=fmt)
    return buf.getvalue()


def scan_pdf(pages: int = 1, text: str = OCR_TEXT) -> bytes:
    """PDF fatto solo di immagini (nessun testo estraibile), come una scansione."""
    imgs = [text_image(text) for _ in range(pages)]
    buf = io.BytesIO()
    imgs[0].save(buf, format="PDF", save_all=True, append_images=imgs[1:])
    return buf.getvalue()


def mixed_pdf(tmp_path: Path) -> bytes:
    """Pagina 1 testuale + pagina 2 scansionata."""
    a = tmp_path / "a.pdf"
    b = tmp_path / "b.pdf"
    a.write_bytes(make_pdf([["Il teorema di Pitagora lega i lati di un triangolo rettangolo."]]))
    b.write_bytes(scan_pdf(1))
    out = pdfium.PdfDocument.new()
    src_a, src_b = pdfium.PdfDocument(str(a)), pdfium.PdfDocument(str(b))
    out.import_pages(src_a)
    out.import_pages(src_b)
    buf = io.BytesIO()
    out.save(buf)
    for doc in (out, src_a, src_b):
        doc.close()
    return buf.getvalue()


@pytest.fixture
def cfg(test_settings, monkeypatch):
    """Impostazioni di test con OCR e immagini pagina attivi (di base i test li tengono spenti)."""
    for key, value in {"OCR_ENABLED": True, "SAVE_PAGE_IMAGES": True, "OCR_LANGS": "eng"}.items():
        monkeypatch.setattr(test_settings, key, value)
    return test_settings


@pytest.fixture
def fake_ocr(monkeypatch):
    """Sostituisce Tesseract: ritorna un testo diverso a ogni pagina e conta le chiamate."""
    calls = []

    def fake(img, langs, timeout):
        calls.append(langs)
        return f"Pagina {len(calls)} riconosciuta con l'OCR: il teorema fondamentale del calcolo."

    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "ocr_image", fake)
    return calls


def write(tmp_path, name: str, data: bytes) -> str:
    path = tmp_path / "uploads" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return str(path)


async def read(path, cfg, doc_id="doc1"):
    stages = []
    parsed = await read_document(
        extract_document_pages, path, doc_id=doc_id, settings=cfg,
        progress=lambda stage, message, percent: stages.append((stage, message, percent)),
    )
    return parsed, stages


# ------------------------------------------------------------------ Tesseract (CLI)

def test_ocr_image_calls_tesseract_with_stdin_stdout(monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"], seen["kwargs"] = cmd, kwargs
        return subprocess.CompletedProcess(cmd, 0, stdout="  testo letto \n".encode(), stderr=b"")

    monkeypatch.setattr(ocr, "tesseract_path", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert ocr.ocr_image(text_image(), "ita+eng", 30) == "testo letto"
    assert seen["cmd"] == ["/usr/bin/tesseract", "stdin", "stdout", "-l", "ita+eng", "--psm", "3"]
    assert seen["kwargs"]["timeout"] == 30
    assert seen["kwargs"]["input"].startswith(b"\x89PNG")


def test_ocr_image_errors_are_classified(monkeypatch):
    monkeypatch.setattr(ocr, "tesseract_path", lambda: "/usr/bin/tesseract")

    def timeout(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(ocr.OcrError, match="secondi"):
        ocr.ocr_image(text_image(), "eng", 1)

    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"Failed loading language 'ita'\n")
    )
    with pytest.raises(ocr.OcrError, match="Failed loading language"):
        ocr.ocr_image(text_image(), "ita", 1)

    monkeypatch.setattr(ocr, "tesseract_path", lambda: None)
    with pytest.raises(ocr.OcrUnavailableError):
        ocr.ocr_image(text_image(), "eng", 1)


@needs_tesseract
def test_real_tesseract_reads_an_image():
    text = ocr.ocr_image(text_image(), "eng", 60).lower()
    assert "hello" in text and "world" in text


# ------------------------------------------------------------------ router: PDF

async def test_text_pdf_never_calls_ocr(tmp_path, cfg, fake_ocr):
    parsed, stages = await read(write(tmp_path, "t.pdf", sample_pdf()), cfg)
    assert fake_ocr == []
    assert parsed.page_count == 3 and [p.pagina for p in parsed.pages] == [1, 2, 3]
    assert "ocr" not in {s for s, _, _ in stages}


async def test_scanned_pdf_is_read_with_ocr(tmp_path, cfg, fake_ocr):
    parsed, stages = await read(write(tmp_path, "s.pdf", scan_pdf(2)), cfg)
    assert [p.pagina for p in parsed.pages] == [1, 2]
    assert "riconosciuta con l'OCR" in parsed.pages[0].text
    assert parsed.page_count == 2 and parsed.failed_pages == 0
    ocr_msgs = [m for s, m, _ in stages if s == "ocr"]
    assert ocr_msgs == ["OCR pagina 1/2…", "OCR pagina 2/2…"]
    assert all(6 <= p <= 24 for _, _, p in stages)


async def test_mixed_pdf_only_ocrs_the_scanned_page(tmp_path, cfg, fake_ocr):
    parsed, _ = await read(write(tmp_path, "m.pdf", mixed_pdf(tmp_path)), cfg)
    assert len(fake_ocr) == 1  # solo la pagina 2
    assert "Pitagora" in parsed.pages[0].text and parsed.pages[0].pagina == 1
    assert parsed.pages[1].pagina == 2 and "OCR" in parsed.pages[1].text


@needs_tesseract
async def test_scanned_pdf_with_real_tesseract(tmp_path, cfg):
    parsed, _ = await read(write(tmp_path, "s.pdf", scan_pdf(1)), cfg)
    assert "hello" in parsed.pages[0].text.lower()


async def test_scan_without_tesseract_explains_how_to_fix(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: False)
    with pytest.raises(PdfNoTextError, match="docker compose up -d --build backend"):
        await read(write(tmp_path, "s.pdf", scan_pdf()), cfg)


async def test_text_pdf_still_works_without_tesseract(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: False)
    parsed, _ = await read(write(tmp_path, "t.pdf", sample_pdf()), cfg)
    assert parsed.page_count == 3


async def test_scan_with_ocr_disabled(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(cfg, "OCR_ENABLED", False)
    with pytest.raises(PdfNoTextError, match="OCR_ENABLED=false"):
        await read(write(tmp_path, "s.pdf", scan_pdf()), cfg)


async def test_ocr_that_finds_nothing_is_an_ocr_error(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "ocr_image", lambda img, langs, timeout: "  ")
    with pytest.raises(PdfNoTextError, match="neppure con l'OCR"):
        await read(write(tmp_path, "s.pdf", scan_pdf()), cfg)


async def test_failing_page_is_counted_not_fatal(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: True)
    state = {"n": 0}

    def flaky(img, langs, timeout):
        state["n"] += 1
        if state["n"] == 1:
            raise ocr.OcrError("timeout")
        return "Seconda pagina letta correttamente dall'OCR."

    monkeypatch.setattr(ocr, "ocr_image", flaky)
    parsed, _ = await read(write(tmp_path, "s.pdf", scan_pdf(2)), cfg)
    assert [p.pagina for p in parsed.pages] == [2]
    assert parsed.failed_pages == 1 and parsed.page_count == 2


async def test_all_pages_failing_reports_ocr_failure(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: True)

    def always(img, langs, timeout):
        raise ocr.OcrError("boom")

    monkeypatch.setattr(ocr, "ocr_image", always)
    with pytest.raises(PdfNoTextError, match="non è riuscito a leggere nessuna pagina"):
        await read(write(tmp_path, "s.pdf", scan_pdf(2)), cfg)


async def test_ocr_page_cap_skips_and_counts_the_rest(tmp_path, cfg, fake_ocr, monkeypatch):
    monkeypatch.setattr(cfg, "OCR_MAX_PAGES", 2)
    parsed, _ = await read(write(tmp_path, "s.pdf", scan_pdf(4)), cfg)
    assert len(fake_ocr) == 2 and [p.pagina for p in parsed.pages] == [1, 2]
    assert parsed.page_count == 4 and parsed.failed_pages == 2


async def test_corrupted_pdf_still_maps_to_corrupted(tmp_path, cfg, fake_ocr):
    with pytest.raises(PdfCorruptedError):
        await read(write(tmp_path, "x.pdf", b"%PDF-1.4 non e' un pdf"), cfg)


# ------------------------------------------------------------------ immagini pagina

async def test_page_images_are_saved_next_to_uploads_and_replaced(tmp_path, cfg, fake_ocr):
    path = write(tmp_path, "t.pdf", sample_pdf())
    await read(path, cfg, doc_id="docA")
    folder = tmp_path / "pages" / "docA"
    assert sorted(p.name for p in folder.iterdir()) == ["1.png", "2.png", "3.png"]
    assert max(Image.open(folder / "1.png").size) <= 1600
    assert sorted(p.name for p in (tmp_path / "uploads").iterdir()) == ["t.pdf"]  # uploads resta pulita

    (folder / "9.png").write_bytes(b"vecchia")
    await read(path, cfg, doc_id="docA")  # reindicizzazione: niente immagini orfane
    assert sorted(p.name for p in folder.iterdir()) == ["1.png", "2.png", "3.png"]


async def test_ocr_pages_are_saved_too(tmp_path, cfg, fake_ocr):
    await read(write(tmp_path, "s.pdf", scan_pdf(2)), cfg, doc_id="docS")
    assert sorted(p.name for p in (tmp_path / "pages" / "docS").iterdir()) == ["1.png", "2.png"]


async def test_page_images_cap(tmp_path, cfg, fake_ocr, monkeypatch):
    monkeypatch.setattr(cfg, "PAGE_IMAGES_MAX_PAGES", 2)
    await read(write(tmp_path, "t.pdf", sample_pdf()), cfg, doc_id="docC")
    assert sorted(p.name for p in (tmp_path / "pages" / "docC").iterdir()) == ["1.png", "2.png"]


async def test_no_images_when_saving_is_off(tmp_path, cfg, fake_ocr, monkeypatch):
    monkeypatch.setattr(cfg, "SAVE_PAGE_IMAGES", False)
    await read(write(tmp_path, "t.pdf", sample_pdf()), cfg, doc_id="docN")
    assert not (tmp_path / "pages").exists()


# ------------------------------------------------------------------ router: immagini

@pytest.mark.parametrize("name,fmt", [("a.png", "PNG"), ("a.jpg", "JPEG"), ("a.jpeg", "JPEG"), ("a.webp", "WEBP")])
async def test_images_are_read_with_ocr(tmp_path, cfg, fake_ocr, name, fmt):
    parsed, stages = await read(write(tmp_path, name, image_bytes(fmt)), cfg, doc_id="img")
    assert parsed.page_count == 1 and parsed.pages[0].pagina == 1
    assert "OCR" in parsed.pages[0].text
    assert (tmp_path / "pages" / "img" / "1.png").is_file()
    assert [s for s, _, _ in stages] == ["ocr"]


@needs_tesseract
async def test_image_with_real_tesseract(tmp_path, cfg):
    parsed, _ = await read(write(tmp_path, "a.png", image_bytes()), cfg)
    assert "hello" in parsed.pages[0].text.lower()


async def test_blank_image_is_an_ocr_error(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "ocr_image", lambda img, langs, timeout: "")
    with pytest.raises(PdfNoTextError, match="Nessun testo riconosciuto"):
        await read(write(tmp_path, "a.png", image_bytes()), cfg)


async def test_corrupted_image_is_corrupted(tmp_path, cfg, fake_ocr):
    with pytest.raises(PdfCorruptedError, match="immagine"):
        await read(write(tmp_path, "a.png", b"\x89PNG\r\n\x1a\n spazzatura"), cfg)


async def test_image_without_tesseract_or_with_ocr_off(tmp_path, cfg, monkeypatch):
    path = write(tmp_path, "a.png", image_bytes())
    monkeypatch.setattr(ocr, "available", lambda: False)
    with pytest.raises(PdfNoTextError, match="docker compose"):
        await read(path, cfg)
    monkeypatch.setattr(cfg, "OCR_ENABLED", False)
    with pytest.raises(PdfNoTextError, match="OCR_ENABLED"):
        await read(path, cfg)


def test_plain_dispatcher_does_not_read_images(tmp_path):
    with pytest.raises(PdfNoTextError):
        extract_document_pages(write(tmp_path, "a.png", image_bytes()))


# ------------------------------------------------------------------ ingestione e API

async def test_scanned_pdf_ingestion_end_to_end(tmp_path, cfg, fake_ocr, session_factory, qdrant_store, fake_embedder):
    user = await create_user(session_factory)
    doc = await create_document(session_factory, tmp_path, scan_pdf(2), user.id)
    events = await run_ingestion(
        ingest_document, doc_id=doc.id, session_factory=session_factory,
        store=qdrant_store, embedder=fake_embedder, settings=cfg,
    )
    final = await get_document(session_factory, doc.id)
    assert final.status == dm.DOC_STATUS_INDEXED and final.page_count == 2
    assert "ocr" in {e["stage"] for e in events if e["event"] == "progress"}


async def test_scan_without_ocr_ends_in_ocr_error(tmp_path, test_settings, session_factory, qdrant_store, fake_embedder):
    user = await create_user(session_factory)
    doc = await create_document(session_factory, tmp_path, scan_pdf(), user.id)
    await run_ingestion(
        ingest_document, doc_id=doc.id, session_factory=session_factory,
        store=qdrant_store, embedder=fake_embedder, settings=test_settings,
    )
    final = await get_document(session_factory, doc.id)
    assert final.status == dm.DOC_STATUS_OCR_ERROR and "OCR_ENABLED=false" in final.status_detail


async def _upload(api, name: str, data: bytes, mime: str):
    return await api.client.post("/upload", files={"file": (name, data, mime)})


async def test_api_scanned_pdf_and_page_endpoint(api, fake_ocr, monkeypatch):
    for key, value in {"OCR_ENABLED": True, "SAVE_PAGE_IMAGES": True}.items():
        monkeypatch.setattr(api.settings, key, value)
    events = parse_sse((await _upload(api, "scan.pdf", scan_pdf(2), "application/pdf")).text)
    doc = events[-1]["document"]
    assert events[-1]["event"] == "done" and doc["status"] == "indexed"

    ok = await api.client.get(f"/documents/{doc['id']}/pages/1")
    assert ok.status_code == 200 and ok.headers["content-type"] == "image/png"
    assert ok.content.startswith(b"\x89PNG")
    assert (await api.client.get(f"/documents/{doc['id']}/pages/9")).status_code == 404
    assert (await api.client.get(f"/documents/{doc['id']}/pages/0")).status_code == 422
    assert (await api.client.get("/documents/inesistente/pages/1")).status_code == 404

    api.state["user"] = "altro"
    assert (await api.client.get(f"/documents/{doc['id']}/pages/1")).status_code == 404
    api.state["user"] = "tester"

    assert (await api.client.delete(f"/documents/{doc['id']}")).status_code == 204
    assert not (Path(api.settings.UPLOAD_DIR).parent / "pages" / doc["id"]).exists()


@pytest.mark.parametrize("name,fmt,mime", [("foto.png", "PNG", "image/png"), ("foto.jpg", "JPEG", "image/jpeg"), ("foto.webp", "WEBP", "image/webp")])
async def test_api_accepts_images(api, fake_ocr, monkeypatch, name, fmt, mime):
    monkeypatch.setattr(api.settings, "OCR_ENABLED", True)
    events = parse_sse((await _upload(api, name, image_bytes(fmt), mime)).text)
    assert events[-1]["event"] == "done"
    assert events[-1]["document"]["status"] == "indexed"
    assert events[-1]["document"]["mime_type"] == mime or events[-1]["document"].get("mime_type") is None


async def test_api_rejects_image_with_wrong_content(api):
    resp = await _upload(api, "finta.png", b"%PDF-1.4 non e' un'immagine", "image/png")
    assert resp.status_code == 415
    resp = await _upload(api, "finta.jpg", image_bytes("PNG"), "image/jpeg")
    assert resp.status_code == 415


async def test_api_scan_without_ocr_reports_ocr_error(api):
    events = parse_sse((await _upload(api, "scan.pdf", scan_pdf(), "application/pdf")).text)
    assert events[-1]["event"] == "error" and events[-1]["status"] == "ocr_error"
    assert "OCR_ENABLED=false" in events[-1]["message"]


def test_ocr_renders_at_300_dpi_by_default(tmp_path, test_settings):
    """A4 (595x842 pt) a 300 DPI = 2480x3508 px: il rendering a 72 DPI darebbe 595x842 e Tesseract leggerebbe male."""
    assert test_settings.OCR_DPI >= 300
    path = tmp_path / "a4.pdf"
    path.write_bytes(sample_pdf())
    pdf = ocr.open_pdf(str(path))
    try:
        img = ocr.render_page(pdf, 0, test_settings.OCR_DPI)
    finally:
        pdf.close()
    assert img.size[0] >= 2480 and img.size[1] >= 3508
