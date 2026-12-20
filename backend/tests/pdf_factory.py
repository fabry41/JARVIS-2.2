"""
Generatore di PDF minimali per i test, senza dipendenze esterne (niente reportlab):
serve a far girare la suite anche nel container di produzione.
"""
from __future__ import annotations


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(pages: list[list[str]]) -> bytes:
    """
    Costruisce un PDF con una pagina per elemento di `pages`; ogni pagina è una lista di
    righe di testo (lista vuota = pagina senza testo, come una scansione). Solo caratteri
    latin-1 (font Helvetica standard, WinAnsiEncoding).
    """
    objects: dict[int, bytes] = {}
    n_pages = len(pages)
    font_id = 3 + 2 * n_pages
    page_ids = [3 + 2 * i for i in range(n_pages)]

    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[2] = f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode()

    for i, lines in enumerate(pages):
        page_id, content_id = 3 + 2 * i, 4 + 2 * i
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Contents {content_id} 0 R /Resources << /Font << /F1 {font_id} 0 R >> >> >>"
        ).encode()
        ops = ["BT", "/F1 11 Tf", "14 TL", "50 790 Td"]
        for line in lines:
            ops.append(f"({_escape(line)}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        objects[content_id] = b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"

    objects[font_id] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"

    return _write_pdf(objects)


def _write_pdf(objects: dict[int, bytes]) -> bytes:
    out = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for obj_id in sorted(objects):
        offsets[obj_id] = len(out)
        out += b"%d 0 obj\n" % obj_id + objects[obj_id] + b"\nendobj\n"
    xref_pos = len(out)
    size = max(objects) + 1
    out += b"xref\n0 %d\n0000000000 65535 f \n" % size
    for obj_id in range(1, size):
        out += b"%010d 00000 n \n" % offsets[obj_id]
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, xref_pos)
    return bytes(out)


def make_table_pdf(pages: list[list[list[str]]], col_widths: tuple[int, ...] = (80, 70, 170, 170)) -> bytes:
    """
    PDF con una tabella a griglia (linee di bordo, quindi rilevabile da pdfplumber) per pagina:
    `pages[i]` sono le righe della tabella della pagina i, ciascuna una lista di celle di una riga.
    Una pagina con meno righe/colonne del solito si ottiene passando liste più corte. Serve a
    riprodurre le tabelle che continuano nella pagina dopo SENZA ripetere l'intestazione.
    """
    objects: dict[int, bytes] = {}
    n = len(pages)
    font_id = 3 + 2 * n
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[2] = f"<< /Type /Pages /Kids [{' '.join(f'{3 + 2 * i} 0 R' for i in range(n))}] /Count {n} >>".encode()
    x0, top, row_h = 40, 780, 24
    xs = [x0]
    for w in col_widths:
        xs.append(xs[-1] + w)
    for i, rows in enumerate(pages):
        page_id, content_id = 3 + 2 * i, 4 + 2 * i
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {content_id} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>"
        ).encode()
        ops = ["0.5 w"]
        bottom = top - row_h * len(rows)
        for r in range(len(rows) + 1):
            y = top - r * row_h
            ops.append(f"{xs[0]} {y} m {xs[-1]} {y} l S")
        for x in xs:
            ops.append(f"{x} {top} m {x} {bottom} l S")
        for r, row in enumerate(rows):
            for c, cell in enumerate(row):
                ops.append(f"BT /F1 8 Tf {xs[c] + 3} {top - r * row_h - 15} Td ({_escape(cell)}) Tj ET")
        stream = "\n".join(ops).encode("latin-1")
        objects[content_id] = b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
    objects[font_id] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    return _write_pdf(objects)


def sample_pdf() -> bytes:
    """PDF di 3 pagine con testo italiano riconoscibile."""
    return make_pdf(
        [
            ["La derivata misura la variazione istantanea di una funzione.",
             "Il limite del rapporto incrementale definisce la derivata."],
            ["Il teorema di Pitagora lega i lati di un triangolo rettangolo.",
             "In ogni triangolo rettangolo il quadrato dell'ipotenusa e la somma dei quadrati."],
            ["L'integrale definito calcola l'area sotto una curva.",
             "Il teorema fondamentale collega derivata e integrale."],
        ]
    )
