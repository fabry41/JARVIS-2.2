"""Test del parser PDF (app/services/pdf_parser.py)."""
import pytest
from pdfminer.pdfdocument import PDFPasswordIncorrect

from app.services import pdf_parser
from app.services.pdf_parser import (
    PdfCorruptedError,
    PdfEncryptedError,
    PdfNoTextError,
    extract_pdf_pages,
)
from tests.pdf_factory import make_pdf, sample_pdf


def _write(tmp_path, data: bytes, name: str = "f.pdf") -> str:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def test_extracts_text_per_page_with_page_numbers(tmp_path):
    parsed = extract_pdf_pages(_write(tmp_path, sample_pdf()))
    assert parsed.page_count == 3
    assert [p.pagina for p in parsed.pages] == [1, 2, 3]
    assert "derivata" in parsed.pages[0].text
    assert "Pitagora" in parsed.pages[1].text
    assert "integrale" in parsed.pages[2].text
    assert parsed.failed_pages == 0


def test_pages_without_text_are_skipped_but_counted_in_page_count(tmp_path):
    data = make_pdf([["Testo della prima pagina"], [], ["Testo della terza pagina"]])
    parsed = extract_pdf_pages(_write(tmp_path, data))
    assert parsed.page_count == 3
    assert [p.pagina for p in parsed.pages] == [1, 3]


def test_pdf_with_only_image_pages_raises_no_text_error(tmp_path):
    with pytest.raises(PdfNoTextError) as exc:
        extract_pdf_pages(_write(tmp_path, make_pdf([[], []])))
    assert "OCR" in str(exc.value)


@pytest.mark.parametrize(
    "garbage",
    [
        b"%PDF-1.4\nquesto non e un pdf valido",
        b"%PDF-1.4\n" + b"\x00\x01\x02" * 50,
        b"",
        b"testo qualunque senza intestazione",
    ],
)
def test_malformed_files_raise_corrupted_error(tmp_path, garbage):
    with pytest.raises(PdfCorruptedError):
        extract_pdf_pages(_write(tmp_path, garbage))


def test_truncated_pdf_raises_corrupted_or_no_text_never_crashes(tmp_path):
    data = sample_pdf()
    with pytest.raises((PdfCorruptedError, PdfNoTextError)):
        extract_pdf_pages(_write(tmp_path, data[: len(data) // 3]))


def test_password_protected_pdf_raises_encrypted_error(tmp_path, monkeypatch):
    def fake_open(path):
        raise PDFPasswordIncorrect()

    monkeypatch.setattr(pdf_parser.pdfplumber, "open", fake_open)
    with pytest.raises(PdfEncryptedError) as exc:
        extract_pdf_pages(_write(tmp_path, sample_pdf()))
    assert isinstance(exc.value, PdfCorruptedError)  # mappa sul badge "File Corrotto"
    assert "password" in str(exc.value).lower()


def test_missing_file_propagates_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        extract_pdf_pages(str(tmp_path / "non_esiste.pdf"))


def test_single_page_failure_does_not_abort_extraction(tmp_path, monkeypatch):
    path = _write(tmp_path, sample_pdf())
    original_open = pdf_parser.pdfplumber.open

    def open_with_broken_page_two(p):
        pdf = original_open(p)
        page2 = pdf.pages[1]

        def boom(*args, **kwargs):
            raise ValueError("pagina illeggibile")

        page2.extract_text = boom
        return pdf

    monkeypatch.setattr(pdf_parser.pdfplumber, "open", open_with_broken_page_two)
    parsed = extract_pdf_pages(path)
    assert [p.pagina for p in parsed.pages] == [1, 3]
    assert parsed.failed_pages == 1
    assert parsed.page_count == 3


def test_all_pages_failing_is_reported_as_corrupted(tmp_path, monkeypatch):
    path = _write(tmp_path, make_pdf([["uno due tre"], ["quattro cinque sei"]]))
    original_open = pdf_parser.pdfplumber.open

    def open_all_broken(p):
        pdf = original_open(p)
        for page in pdf.pages:
            page.extract_text = lambda *a, **k: (_ for _ in ()).throw(ValueError("rotto"))
        return pdf

    monkeypatch.setattr(pdf_parser.pdfplumber, "open", open_all_broken)
    with pytest.raises(PdfCorruptedError):
        extract_pdf_pages(path)
