"""
Encoder sparse BM25-like per la ricerca ibrida di JARVIS 2.2.

Produce vettori sparse compatibili con la collection Qdrant configurata con
`Modifier.IDF`: il client invia solo la parte "term frequency" (saturata con la
formula BM25), mentre l'IDF viene calcolato dal server sull'intera collection.

Scelte progettuali:
- nessuna dipendenza esterna (niente fastembed/torch: hardware limitato, 16GB RAM);
- tokenizzazione accent-insensitive (il corpus è italiano: "perché" == "perche");
- nessuna stop-word list: l'IDF lato server abbassa da solo il peso dei termini
  ubiqui, e termini corti come "x", "n", "2" sono significativi nelle formule;
- hashing stabile dei termini su 32 bit (blake2b, NON il hash() di Python che è
  salato per processo e romperebbe la ricerca dopo un riavvio).
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter

from qdrant_client import models

# Parametri BM25 standard. AVG_DOC_TOKENS approssima la lunghezza media di un chunk
# (i chunk hanno dimensione quasi uniforme, quindi una costante è sufficiente).
BM25_K1 = 1.2
BM25_B = 0.75
AVG_DOC_TOKENS = 200.0

_MAX_TOKEN_LENGTH = 64
_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def _normalize(text: str) -> str:
    """Minuscolo + rimozione dei segni diacritici (NFKD → scarta i combining marks)."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def tokenize(text: str) -> list[str]:
    """Spezza il testo in token alfanumerici normalizzati."""
    return [t[:_MAX_TOKEN_LENGTH] for t in _TOKEN_RE.findall(_normalize(text))]


def token_index(token: str) -> int:
    """Indice sparse (u32) stabile e deterministico per un token."""
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=4).digest()
    return int.from_bytes(digest, "big")


def _to_sparse_vector(weights: dict[int, float]) -> models.SparseVector:
    indices = sorted(weights)
    return models.SparseVector(indices=indices, values=[weights[i] for i in indices])


def encode_document(text: str) -> models.SparseVector:
    """
    Vettore sparse per un chunk da indicizzare.

    Peso di ogni termine = TF saturato BM25:
        tf * (k1 + 1) / (tf + k1 * (1 - b + b * len / avg_len))
    In caso di collisione di hash tra termini diversi i pesi vengono sommati.
    """
    tokens = tokenize(text)
    if not tokens:
        return models.SparseVector(indices=[], values=[])

    length_norm = 1.0 - BM25_B + BM25_B * (len(tokens) / AVG_DOC_TOKENS)
    weights: dict[int, float] = {}
    for token, tf in Counter(tokens).items():
        weight = tf * (BM25_K1 + 1.0) / (tf + BM25_K1 * length_norm)
        idx = token_index(token)
        weights[idx] = weights.get(idx, 0.0) + weight
    return _to_sparse_vector(weights)


def encode_query(text: str) -> models.SparseVector:
    """Vettore sparse per una query: peso 1.0 per ogni termine distinto."""
    weights: dict[int, float] = {}
    for token in set(tokenize(text)):
        weights[token_index(token)] = 1.0
    return _to_sparse_vector(weights)
