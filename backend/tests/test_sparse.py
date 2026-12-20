"""Test dell'encoder sparse BM25-like (app/services/sparse.py)."""
import hashlib

from app.services import sparse


def test_tokenize_lowercase_and_accent_insensitive():
    assert sparse.tokenize("Perché la DERIVATA è utile?") == ["perche", "la", "derivata", "e", "utile"]


def test_tokenize_keeps_short_formula_tokens():
    assert sparse.tokenize("x^2 + 2x = O(n log n)") == ["x", "2", "2x", "o", "n", "log", "n"]


def test_tokenize_truncates_very_long_tokens():
    tokens = sparse.tokenize("a" * 500)
    assert len(tokens) == 1
    assert len(tokens[0]) == 64


def test_tokenize_empty_and_punctuation_only():
    assert sparse.tokenize("") == []
    assert sparse.tokenize("... ;;; !!!") == []


def test_token_index_is_stable_and_matches_blake2b():
    """Guardia contro l'uso accidentale di hash() di Python (salato per processo)."""
    expected = int.from_bytes(hashlib.blake2b(b"derivata", digest_size=4).digest(), "big")
    assert sparse.token_index("derivata") == expected
    assert sparse.token_index("derivata") == sparse.token_index("derivata")
    assert 0 <= sparse.token_index("derivata") <= 0xFFFFFFFF


def test_encode_document_indices_sorted_unique_and_positive_weights():
    vec = sparse.encode_document("derivata integrale derivata limite limite limite")
    assert vec.indices == sorted(set(vec.indices))
    assert len(vec.indices) == 3
    assert len(vec.indices) == len(vec.values)
    assert all(v > 0 for v in vec.values)


def test_encode_document_tf_saturates():
    """Più occorrenze pesano di più, ma in modo sub-lineare (saturazione BM25)."""
    once = sparse.encode_document("alfa beta gamma")
    many = sparse.encode_document("alfa alfa alfa alfa alfa beta gamma")
    idx = sparse.token_index("alfa")
    w_once = dict(zip(once.indices, once.values))[idx]
    w_many = dict(zip(many.indices, many.values))[idx]
    assert w_many > w_once
    assert w_many < 5 * w_once
    assert w_many < sparse.BM25_K1 + 1.0  # tetto asintotico della saturazione BM25


def test_encode_document_empty_text():
    vec = sparse.encode_document("")
    assert vec.indices == []
    assert vec.values == []


def test_encode_query_is_binary_and_deduplicated():
    vec = sparse.encode_query("derivata derivata Integrale")
    assert len(vec.indices) == 2
    assert vec.values == [1.0, 1.0]
    assert vec.indices == sorted(vec.indices)


def test_encode_query_empty():
    vec = sparse.encode_query("   ")
    assert vec.indices == []
    assert vec.values == []


def test_query_and_document_share_index_space():
    doc = sparse.encode_document("Teorema di Pitagora")
    query = sparse.encode_query("pitagora")
    assert set(query.indices) <= set(doc.indices)
