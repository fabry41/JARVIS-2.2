"""
Ricerca nelle chat: ignora maiuscole e accenti («perche» trova «perché»), più parole = tutte presenti nello stesso
testo (titolo o singolo messaggio). Pura: niente database.
"""
from __future__ import annotations

import re
import unicodedata

MIN_QUERY_CHARS = 2
MAX_QUERY_CHARS = 200
MAX_TERMS = 8
SNIPPET_BEFORE = 50
SNIPPET_AFTER = 90


def _fold_char(ch: str) -> str:
    base = "".join(c for c in unicodedata.normalize("NFD", ch) if not unicodedata.combining(c)).casefold()
    return base[:1] if base else ch.lower()


def fold(text: str) -> str:
    """Minuscolo senza accenti, UN carattere per carattere (le posizioni coincidono con il testo originale)."""
    return "".join(_fold_char(ch) for ch in text)


def parse_query(q: str) -> list[str]:
    """Parole da cercare (già «fold»), senza duplicati; vuoto se la ricerca è troppo corta."""
    q = (q or "").strip()[:MAX_QUERY_CHARS]
    terms: list[str] = []
    for w in re.split(r"\s+", q):
        f = fold(w)
        if f and f not in terms:
            terms.append(f)
    terms = terms[:MAX_TERMS]
    if not terms or sum(len(t) for t in terms) < MIN_QUERY_CHARS:
        return []
    return terms


def matches(text: str, terms: list[str]) -> bool:
    if not terms:
        return False
    f = fold(text)
    return all(t in f for t in terms)


def snippet(text: str, terms: list[str]) -> str:
    """Frammento attorno alla prima parola trovata, su una riga, con «…» dove il testo è tagliato."""
    f = fold(text)
    pos = min((i for i in (f.find(t) for t in terms) if i >= 0), default=0)
    start = max(0, pos - SNIPPET_BEFORE)
    end = min(len(text), pos + SNIPPET_AFTER)
    piece = re.sub(r"\s+", " ", text[start:end]).strip()
    return ("…" if start > 0 else "") + piece + ("…" if end < len(text) else "")
