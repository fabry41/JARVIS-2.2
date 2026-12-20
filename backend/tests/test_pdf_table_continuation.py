"""Tabelle che continuano nella pagina dopo senza ripetere l'intestazione (es. un cronoprogramma lungo)."""
from __future__ import annotations

import pytest

from app.services.chunker import chunk_pages
from app.services.pdf_parser import TABLE_CELL_SEP, TableContext, extract_pdf_pages, render_table
from tests.pdf_factory import make_table_pdf

HEADER = ["Data", "Materia", "Argomento", "Task"]


def day(d, materia="Analisi", arg="Pratica: limiti.", task="Risolvere esercizi."):
    return [f"{d:02d}/09/2026", materia, arg, task]


# ------------------------------------------------------------------ render_table con contesto

def test_continuation_table_without_header_inherits_the_previous_one():
    ctx = TableContext()
    first = render_table([HEADER, day(25), day(26)], ctx)
    second = render_table([day(27, "Fisica"), day(28)], ctx)
    assert first.split("\n")[0].startswith("Data: 25/09/2026")
    assert second.split("\n")[0].startswith("Data: 27/09/2026" + TABLE_CELL_SEP + "Materia: Fisica")
    assert len(second.split("\n")) == 2                       # la prima riga NON è stata mangiata come intestazione
    assert ctx.header == HEADER                               # e l'intestazione resta disponibile per la pagina dopo


def test_the_first_data_row_is_never_used_as_header_labels():
    ctx = TableContext(header=HEADER)
    out = render_table([day(30), day(1)], ctx)
    assert "30/09/2026:" not in out and "Data: 30/09/2026" in out


def test_single_row_continuation_is_kept():
    ctx = TableContext(header=HEADER)
    assert render_table([day(30)], ctx).startswith("Data: 30/09/2026")
    assert render_table([day(30)]) == ""                       # senza intestazione ereditata una riga sola non è una tabella


def test_repeated_header_on_the_next_page_is_still_a_header():
    ctx = TableContext(header=HEADER)
    out = render_table([HEADER, day(30)], ctx)
    assert out == "Data: 30/09/2026 | Materia: Analisi | Argomento: Pratica: limiti. | Task: Risolvere esercizi."
    assert ctx.header == HEADER


def test_a_new_header_replaces_the_old_one():
    ctx = TableContext(header=HEADER)
    render_table([["Nome", "Voto", "Esito", "Note"], ["Mario", "30", "ok", "-"]], ctx)
    assert ctx.header == ["Nome", "Voto", "Esito", "Note"]


def test_header_with_different_column_count_is_not_inherited():
    ctx = TableContext(header=HEADER)
    out = render_table([["25/09/2026", "Analisi", "x"], ["26/09/2026", "Fisica", "y"]], ctx)   # 3 colonne
    assert "Data:" not in out and out.split("\n")[0] == "25/09/2026 | Analisi | x"
    assert ctx.header is None


def test_table_with_data_first_row_and_no_known_header_gets_no_labels_instead_of_wrong_ones():
    out = render_table([day(25), day(26), day(27)])
    assert out.split("\n")[0] == "25/09/2026 | Analisi | Pratica: limiti. | Risolvere esercizi."
    assert len(out.split("\n")) == 3


def test_year_headers_are_still_headers():
    out = render_table([["Voce", "2023", "2024"], ["Ricavi", "100", "120"], ["Costi", "80", "90"]])
    assert out.split("\n") == ["Voce: Ricavi | 2023: 100 | 2024: 120", "Voce: Costi | 2023: 80 | 2024: 90"]


def test_numeric_first_row_is_data_only_when_a_text_header_is_inherited():
    ctx = TableContext(header=["Codice", "Quantità"])
    assert render_table([["12", "5"], ["13", "7"]], ctx).split("\n")[0] == "Codice: 12 | Quantità: 5"
    assert render_table([["12", "5"], ["13", "7"]]).split("\n")[0] == "12: 13 | 5: 7"        # senza contesto: comportamento di prima


def test_text_only_tables_keep_the_old_behaviour():
    out = render_table([["Nome", "Ruolo"], ["Ada", "Matematica"]], TableContext(header=["Nome", "Ruolo"]))
    assert out == "Nome: Ada | Ruolo: Matematica"


# ------------------------------------------------------------------ PDF veri

def _pdf(tmp_path, pages):
    path = tmp_path / "crono.pdf"
    path.write_bytes(make_table_pdf(pages))
    return str(path)


def test_real_pdf_pages_after_the_first_are_labelled_correctly(tmp_path):
    pages = [[HEADER, day(25), day(26)], [day(27, "Fisica"), day(28)], [day(29), day(30)]]
    parsed = extract_pdf_pages(_pdf(tmp_path, pages)).pages
    assert [p.pagina for p in parsed] == [1, 2, 3]
    page2 = parsed[1].text.split("\n")
    assert page2[0].startswith("Data: 27/09/2026 | Materia: Fisica") and len(page2) == 2
    assert parsed[2].text.split("\n")[0].startswith("Data: 29/09/2026")
    assert "27/09/2026:" not in parsed[1].text and "29/09/2026:" not in parsed[2].text


def test_real_pdf_every_day_is_findable_and_chunks_keep_the_date_with_its_content(tmp_path):
    pages = [[HEADER, day(25), day(26)], [day(27, "Fisica", "Pratica: dinamica."), day(28)]]
    chunks = chunk_pages(extract_pdf_pages(_pdf(tmp_path, pages)).pages, size=300, overlap=0)
    target = next(c for c in chunks if "Data: 27/09/2026" in c.text)
    assert "Materia: Fisica" in target.text and "Pratica: dinamica." in target.text and target.pagina == 2


def test_a_page_without_tables_breaks_the_continuity(tmp_path):
    from tests.pdf_factory import make_pdf
    ctx = TableContext()
    parsed = extract_pdf_pages(_pdf(tmp_path, [[HEADER, day(25), day(26)]]))
    assert parsed.pages[0].text.startswith("Data: 25/09/2026")
    # il contesto si azzera quando una pagina non ha tabelle
    import io
    import pdfplumber
    from app.services.pdf_parser import extract_page_text
    ctx.header = HEADER
    with pdfplumber.open(io.BytesIO(make_pdf([["Solo testo senza tabelle."]]))) as pdf:
        extract_page_text(pdf.pages[0], ctx)
    assert ctx.header is None
