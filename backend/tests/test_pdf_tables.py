"""Estrazione delle tabelle dai PDF: celle e non righe di testo (che mescolano le colonne)."""
from __future__ import annotations

import pytest

from app.services import pdf_parser
from app.services.chunker import PageText, chunk_pages
from app.services.pdf_parser import TABLE_CELL_SEP, extract_pdf_pages, render_table

HEADER = ["Data", "Materia", "Argomento Specifico", "Task/Obiettivo"]
ROWS = [
    HEADER,
    ["25/09/2026", "Analisi (Bootcamp Basi)", "Pratica: Scomposizioni e Prodotti Notevoli. Teoria: Regole algebriche.",
     "Calcolare quadrato e cubo di binomio."],
    ["26/09/2026", "Fisica", "Pratica: Cinematica.", "Risolvere problemi di moto accelerato."],
]


# ------------------------------------------------------------------ render_table (puro)

def test_render_table_prefixes_each_cell_with_its_header():
    lines = render_table(ROWS).split("\n")
    assert len(lines) == 2
    assert lines[0].startswith("Data: 25/09/2026" + TABLE_CELL_SEP + "Materia: Analisi (Bootcamp Basi)")
    assert "Task/Obiettivo: Risolvere problemi di moto accelerato." in lines[1]


def test_render_table_joins_wrapped_cell_lines_and_skips_empty_cells_and_rows():
    out = render_table([["A", "B", "C"], ["uno\ndue", None, "tre"], [None, "", ""], ["", "x", ""]])
    assert out.split("\n") == ["A: uno due | C: tre", "B: x"]


@pytest.mark.parametrize(
    "rows",
    [[], [["solo", "intestazione"]], [["a"], ["b"], ["c"]], [["A", "B"], [None, None]]],
)
def test_render_table_rejects_things_that_are_not_tables(rows):
    assert render_table(rows) == ""


def test_render_table_cell_without_header_keeps_value():
    assert render_table([["A", ""], ["1", "2"]]) == "A: 1 | 2"


# ------------------------------------------------------------------ chunker

def test_chunker_never_cuts_a_table_row():
    rows = [HEADER] + [
        [f"{d:02d}/09/2026", "Analisi", "Pratica: Disequazioni di secondo grado. Teoria: Studio del segno.",
         "Impostare la parabola. Verificare i risultati interni ed esterni."]
        for d in range(1, 21)
    ]
    table = render_table(rows)
    chunks = chunk_pages([PageText(1, table)], size=450, overlap=100)
    assert len(chunks) > 3
    for line in table.split("\n"):
        assert any(line in c.text for c in chunks), f"riga spezzata: {line}"


def test_chunker_prose_with_a_pipe_in_only_some_lines_is_not_a_table():
    from app.services.chunker import _is_line_structured

    long_line = "Questa è una riga di prosa abbastanza lunga da superare la soglia delle righe corte."
    assert not _is_line_structured(f"{long_line}\n{long_line} A | B\n{long_line}")
    assert _is_line_structured("A: 1 | B: 2\nA: 3 | B: 4")


# ------------------------------------------------------------------ PDF reali (reportlab)

def _table_pdf(path, with_grid=True, title="Cronoprogramma settembre", tail="Nota finale sul piano."):
    pytest.importorskip("reportlab")
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    style = getSampleStyleSheet()["Normal"]
    data = [[Paragraph(c, style) for c in row] for row in ROWS]
    table = Table(data, colWidths=[80, 100, 160, 150])
    if with_grid:
        table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    SimpleDocTemplate(str(path), pagesize=A4).build(
        [Paragraph(title, style), Spacer(1, 12), table, Spacer(1, 12), Paragraph(tail, style)]
    )
    return path


def test_real_pdf_table_rows_keep_columns_together_and_order(tmp_path):
    text = extract_pdf_pages(str(_table_pdf(tmp_path / "t.pdf"))).pages[0].text
    assert text.index("Cronoprogramma") < text.index("Data: 25/09/2026") < text.index("Nota finale")
    first = next(line for line in text.split("\n") if line.startswith("Data: 25/09/2026"))
    assert "Materia: Analisi (Bootcamp Basi)" in first and "Task/Obiettivo: Calcolare quadrato" in first
    assert "Data: 26/09/2026" in text and "Materia: Fisica" in text


def test_real_pdf_first_row_search_chunk_contains_whole_first_day(tmp_path):
    pages = extract_pdf_pages(str(_table_pdf(tmp_path / "t.pdf"))).pages
    chunks = chunk_pages(pages, size=1000, overlap=150)
    day = [c for c in chunks if "Data: 25/09/2026" in c.text][0]
    assert "Calcolare quadrato e cubo" in day.text and "Analisi (Bootcamp Basi)" in day.text


def test_pdf_without_tables_is_extracted_as_before():
    from tests.pdf_factory import sample_pdf
    import pdfplumber, io

    pdf_bytes = sample_pdf()
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        expected = [p.extract_text() for p in pdf.pages]
        got = [pdf_parser.extract_page_text(p) for p in pdf.pages]
    assert got == expected


def test_table_detection_failure_falls_back_to_plain_text(tmp_path, monkeypatch):
    path = _table_pdf(tmp_path / "t.pdf")

    def boom(self, *a, **k):
        raise RuntimeError("find_tables rotto")

    monkeypatch.setattr("pdfplumber.page.Page.find_tables", boom)
    text = extract_pdf_pages(str(path)).pages[0].text
    assert "Cronoprogramma" in text and "25/09/2026" in text  # niente tabella, ma niente pagina persa


def test_table_rendering_failure_falls_back_to_plain_text(tmp_path, monkeypatch):
    path = _table_pdf(tmp_path / "t.pdf")
    monkeypatch.setattr(pdf_parser, "render_table", lambda rows: (_ for _ in ()).throw(ValueError("x")))
    text = extract_pdf_pages(str(path)).pages[0].text
    assert "Fisica" in text and "Nota finale" in text
