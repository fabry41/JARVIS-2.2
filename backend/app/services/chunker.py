"""
Chunking gerarchico dei documenti per il RAG di JARVIS 2.2.

Strategia (gerarchia: paragrafo → frase → parola → caratteri):
1. Il testo di ogni pagina viene pulito (NUL, sillabazione a fine riga, spazi).
2. Ogni pagina è divisa in blocchi (paragrafi, separati da righe vuote). Un blocco
   "a righe corte" (elenchi puntati, slide, codice: lunghezza media riga < 50) mantiene
   gli a-capo; un blocco di prosa viene riflusso su una riga.
3. I blocchi sono scomposti in "atomi" (frasi per la prosa, righe per i blocchi a righe
   corte; una frase troppo lunga diventa parole, una parola enorme — es. stringa
   base64 — fette di caratteri). Gli atomi sono impacchettati in ordine fino a `size`
   caratteri: i chunk finiscono sempre a fine frase e i paragrafi restano visibili nel
   testo grazie al separatore "\n\n".
4. Tra chunk consecutivi della stessa pagina c'è un overlap di al più `overlap`
   caratteri, costruito con atomi interi (mai parole tagliate a metà). L'overlap è
   possibile proprio perché gli atomi sono frasi e non paragrafi interi.

Un chunk NON attraversa mai i confini di pagina: così ogni chunk ha un numero di pagina
esatto, necessario alle citazioni (source grounding). Una pagina breve (tipica di una
slide) produce quindi un solo chunk.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Chunk con meno caratteri alfanumerici di così (numeri di pagina, intestazioni isolate)
# non portano informazione utile alla ricerca e vengono scartati.
MIN_CHUNK_ALNUM = 10

# Un blocco è "a righe corte" se la lunghezza media delle sue righe è sotto questa soglia.
_SHORT_LINE_AVG = 50

_HYPHEN_BREAK_RE = re.compile(r"(\w)-\n(?=[a-zà-öø-ÿ])")
_BLOCK_SPLIT_RE = re.compile(r"\n[ \t]*\n+")
_HSPACE_RE = re.compile(r"[ \t\u00a0]+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?;:])\s+(?=[A-ZÀ-ÖØ-Þ0-9\"«“(\[])")


@dataclass(frozen=True)
class PageText:
    pagina: int  # 1-based
    text: str


@dataclass(frozen=True)
class Chunk:
    index: int  # 0-based, progressivo sull'intero documento
    pagina: int  # 1-based
    text: str


@dataclass(frozen=True)
class _Atom:
    text: str
    sep: str  # separatore da inserire PRIMA di questo atomo (se non è il primo del chunk)


def clean_text(raw: str) -> str:
    """Normalizza il testo grezzo estratto dal PDF."""
    text = raw.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00ad", "")  # trattino morbido
    text = _HYPHEN_BREAK_RE.sub(r"\1", text)  # "deri-\nvata" → "derivata"
    lines = [_HSPACE_RE.sub(" ", line).strip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def _is_line_structured(block: str) -> bool:
    lines = [ln for ln in block.split("\n") if ln.strip()]
    # Blocco di tabella (righe "Colonna: valore | Colonna: valore"): una riga = un atomo, anche
    # se lunga, così una riga di tabella non viene spezzata a metà frase.
    if lines and all(" |" in ln for ln in lines):
        return True
    if len(lines) < 2:
        return False
    return sum(len(ln) for ln in lines) / len(lines) < _SHORT_LINE_AVG


def _split_long_text(text: str, size: int) -> list[str]:
    """Spezza un testo più lungo di `size` a confini di parola (o di caratteri se serve)."""
    pieces: list[str] = []
    current = ""
    for word in text.split():
        if len(word) > size:
            if current:
                pieces.append(current)
                current = ""
            pieces.extend(word[i : i + size] for i in range(0, len(word), size))
            continue
        candidate = word if not current else f"{current} {word}"
        if len(candidate) > size:
            pieces.append(current)
            current = word
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces


def _block_to_atoms(block: str, size: int, first_sep: str) -> list[_Atom]:
    """Trasforma un blocco in atomi di lunghezza <= size (paragrafo → frasi → parole)."""
    structured = _is_line_structured(block)
    if structured:
        units = [ln for ln in block.split("\n") if ln.strip()]
        inner_sep = "\n"
    else:
        flowed = " ".join(block.split())
        units = _SENTENCE_SPLIT_RE.split(flowed)
        inner_sep = " "

    atoms: list[_Atom] = []
    for unit in units:
        unit = unit.strip()
        if not unit:
            continue
        sep = first_sep if not atoms else inner_sep
        if len(unit) <= size:
            atoms.append(_Atom(unit, sep))
            continue
        for piece in _split_long_text(unit, size):
            atoms.append(_Atom(piece, first_sep if not atoms else " "))
    return atoms


def _join(atoms: list[_Atom]) -> str:
    return "".join((a.sep if i else "") + a.text for i, a in enumerate(atoms))


def _overlap_tail(atoms: list[_Atom], overlap: int) -> list[_Atom]:
    """Coda del chunk appena emesso (unità intere, <= overlap caratteri) da riportare nel prossimo."""
    if overlap <= 0:
        return []
    tail: list[_Atom] = []
    total = 0
    for atom in reversed(atoms):
        cost = len(atom.text) + (len(atom.sep) if tail else 0)
        if total + cost > overlap:
            break
        tail.insert(0, atom)
        total += cost
    return tail


def _pack_page(text: str, size: int, overlap: int) -> list[str]:
    atoms: list[_Atom] = []
    for block in _BLOCK_SPLIT_RE.split(text):
        if block.strip():
            atoms.extend(_block_to_atoms(block, size, "\n\n"))

    chunks: list[str] = []
    current: list[_Atom] = []
    new_atoms = 0  # atomi aggiunti dopo l'ultimo flush (esclusa la coda di overlap)

    for atom in atoms:
        if current and len(_join(current + [atom])) > size:
            chunks.append(_join(current))
            current = _overlap_tail(current, overlap)
            new_atoms = 0
            if current and len(_join(current + [atom])) > size:
                current = []  # la coda non ci sta insieme al nuovo atomo: niente overlap
        current.append(atom)
        new_atoms += 1

    if current and new_atoms > 0:
        chunks.append(_join(current))
    return chunks


def _alnum_count(text: str) -> int:
    return sum(1 for ch in text if ch.isalnum())


def chunk_pages(pages: list[PageText], size: int = 1000, overlap: int = 150) -> list[Chunk]:
    """
    Divide le pagine in chunk. Gli indici sono progressivi sull'intero documento e
    deterministici: lo stesso input produce sempre gli stessi chunk e gli stessi indici.
    """
    if size < 200:
        raise ValueError("size deve essere >= 200")
    if not 0 <= overlap < size // 2:
        raise ValueError("overlap deve essere >= 0 e minore di metà di size")

    chunks: list[Chunk] = []
    for page in pages:
        cleaned = clean_text(page.text)
        if not cleaned:
            continue
        for piece in _pack_page(cleaned, size, overlap):
            if _alnum_count(piece) < MIN_CHUNK_ALNUM:
                continue
            chunks.append(Chunk(index=len(chunks), pagina=page.pagina, text=piece))
    return chunks
