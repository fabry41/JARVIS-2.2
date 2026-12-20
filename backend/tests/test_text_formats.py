"""Supporto a .txt, .md e .docx: parser, pagine virtuali, errori e upload."""
import io
import zipfile

import pytest

from app.services.document_parser import extract_document_pages
from app.services.pdf_parser import PdfCorruptedError, PdfEncryptedError, PdfNoTextError
from app.services.text_parser import decode_text, paginate
from tests.phase2_support import (  # noqa: F401
    api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings, upload,
)

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def docx_bytes(body_xml: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document {W}><w:body>{body_xml}</w:body></w:document>')
    return buf.getvalue()


def para(text, style=None, numbered=False):
    props = ""
    if style or numbered:
        props = "<w:pPr>" + (f'<w:pStyle w:val="{style}"/>' if style else "") + ("<w:numPr/>" if numbered else "") + "</w:pPr>"
    return f"<w:p>{props}<w:r><w:t>{text}</w:t></w:r></w:p>"


def cell(text):
    return f"<w:tc>{para(text)}</w:tc>"


def row(*cells):
    return "<w:tr>" + "".join(cell(c) for c in cells) + "</w:tr>"


def write(tmp_path, name, data):
    p = tmp_path / name
    p.write_bytes(data if isinstance(data, bytes) else data.encode())
    return str(p)


# ------------------------------------------------------------------ testo semplice

def test_txt_is_read_and_split_into_virtual_pages(tmp_path):
    text = "\n\n".join(f"Paragrafo {i} " + "parola " * 120 for i in range(20))
    parsed = extract_document_pages(write(tmp_path, "a.txt", text))
    assert parsed.page_count == len(parsed.pages) > 1
    assert [p.pagina for p in parsed.pages] == list(range(1, len(parsed.pages) + 1))
    assert all(len(p.text) < 5000 for p in parsed.pages)
    assert "Paragrafo 0" in parsed.pages[0].text and "Paragrafo 19" in parsed.pages[-1].text


def test_short_txt_is_a_single_page(tmp_path):
    parsed = extract_document_pages(write(tmp_path, "a.txt", "Una riga.\n\nUn'altra."))
    assert parsed.page_count == 1


def test_markdown_breaks_before_a_heading_once_the_page_is_half_full():
    blocks = ["x" * 2000, "# Titolo", "y" * 100]
    pages = paginate(blocks, target=3500)
    assert len(pages) == 2 and pages[1].text.startswith("# Titolo")
    assert len(paginate(["x" * 500, "# Titolo", "y" * 100], target=3500)) == 1


def test_encodings_utf8_bom_and_windows_1252():
    assert decode_text("perché".encode("utf-8-sig")) == "perché"
    assert decode_text("perché".encode("cp1252")) == "perché"


def test_binary_file_with_txt_extension_is_corrupted(tmp_path):
    with pytest.raises(PdfCorruptedError):
        extract_document_pages(write(tmp_path, "a.txt", b"abc\x00\x01\x02"))


def test_blank_text_has_no_text(tmp_path):
    with pytest.raises(PdfNoTextError):
        extract_document_pages(write(tmp_path, "a.md", "  \n\n \n"))


# ------------------------------------------------------------------ docx

def test_docx_headings_lists_and_table(tmp_path):
    body = (
        para("Relazione", "Title") + para("Obiettivi", "Heading1") + para("Primo punto", numbered=True)
        + para("Testo normale.")
        + "<w:tbl>" + row("Porta", "Servizio") + row("8000", "backend") + row("3000", "frontend") + "</w:tbl>"
    )
    parsed = extract_document_pages(write(tmp_path, "a.docx", docx_bytes(body)))
    text = parsed.pages[0].text
    assert "# Relazione" in text and "## Obiettivi" in text and "- Primo punto" in text and "Testo normale." in text
    assert "Porta: 8000 | Servizio: backend" in text and "Porta: 3000 | Servizio: frontend" in text


def test_docx_ignores_deleted_text_and_keeps_inserted(tmp_path):
    body = (
        '<w:p><w:r><w:t>Resta</w:t></w:r><w:del><w:r><w:delText>cancellato</w:delText></w:r></w:del>'
        '<w:ins><w:r><w:t> aggiunto</w:t></w:r></w:ins></w:p>'
    )
    text = extract_document_pages(write(tmp_path, "a.docx", docx_bytes(body))).pages[0].text
    assert text == "Resta aggiunto"


def test_docx_content_controls_are_read(tmp_path):
    body = f"<w:sdt><w:sdtContent>{para('Dentro un controllo')}</w:sdtContent></w:sdt>"
    assert "Dentro un controllo" in extract_document_pages(write(tmp_path, "a.docx", docx_bytes(body))).pages[0].text


def test_docx_without_text(tmp_path):
    with pytest.raises(PdfNoTextError):
        extract_document_pages(write(tmp_path, "a.docx", docx_bytes("<w:p/>")))


def test_docx_not_a_zip_and_missing_document_xml_are_corrupted(tmp_path):
    with pytest.raises(PdfCorruptedError):
        extract_document_pages(write(tmp_path, "a.docx", b"PK\x03\x04 non uno zip"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("altro.xml", "<a/>")
    with pytest.raises(PdfCorruptedError):
        extract_document_pages(write(tmp_path, "b.docx", buf.getvalue()))


def test_ole_file_is_reported_as_password_or_old_format(tmp_path):
    with pytest.raises(PdfEncryptedError):
        extract_document_pages(write(tmp_path, "a.docx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 50))


# ------------------------------------------------------------------ upload


@pytest.mark.asyncio
async def test_upload_txt_md_docx_are_indexed_with_their_mime_and_extension(api):
    cases = [
        ("note.txt", b"Il router usa la porta 8080.\n\nIl backend la 8000.", "text/plain"),
        ("note.md", b"# Titolo\n\nTesto del file markdown.", "text/markdown"),
        ("rel.docx", docx_bytes(para("Contenuto del documento Word.")),
         "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ]
    for name, data, mime in cases:
        resp = await upload(api, data, filename=name)
        assert resp.status_code == 200, (name, resp.text)
    docs = (await api.client.get("/documents")).json()
    by_name = {d["filename"]: d for d in docs}
    assert {n for n, _, _ in cases} == set(by_name)
    for name, _, mime in cases:
        assert by_name[name]["status"] == "indexed" and by_name[name]["mime_type"] == mime


@pytest.mark.asyncio
async def test_upload_rejects_unsupported_extension_and_mismatched_content(api):
    assert (await upload(api, b"x", filename="a.exe")).status_code == 415
    assert (await upload(api, b"non uno zip", filename="a.docx")).status_code == 415
    assert (await upload(api, b"ab\x00cd", filename="a.txt")).status_code == 415
