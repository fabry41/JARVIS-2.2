"""Test del chunker gerarchico (app/services/chunker.py)."""
import random

import pytest

from app.services.chunker import PageText, chunk_pages, clean_text


def _sentences(n: int, seed: int = 0, words_per: tuple[int, int] = (6, 14)) -> str:
    rnd = random.Random(seed)
    vocab = "derivata funzione limite integrale teorema continuità variazione istantanea".split()
    out = []
    for i in range(n):
        body = " ".join(rnd.choice(vocab) for _ in range(rnd.randint(*words_per)))
        out.append(f"Frase{i} {body}.")
    return " ".join(out)


def test_short_page_yields_single_chunk_with_page_number():
    chunks = chunk_pages([PageText(3, "La derivata misura la variazione istantanea.")], 1000, 150)
    assert len(chunks) == 1
    assert chunks[0].pagina == 3
    assert chunks[0].index == 0
    assert chunks[0].text == "La derivata misura la variazione istantanea."


def test_indices_progressive_across_pages_and_pages_preserved():
    pages = [PageText(1, _sentences(20, 1)), PageText(2, _sentences(20, 2)), PageText(5, _sentences(3, 3))]
    chunks = chunk_pages(pages, 300, 50)
    assert [c.index for c in chunks] == list(range(len(chunks)))
    assert [c.pagina for c in chunks] == sorted(c.pagina for c in chunks)
    assert {c.pagina for c in chunks} == {1, 2, 5}


def test_blank_and_tiny_pages_are_skipped():
    pages = [PageText(1, "   \n \n"), PageText(2, "42"), PageText(3, "Contenuto utile della pagina tre.")]
    chunks = chunk_pages(pages, 1000, 150)
    assert [c.pagina for c in chunks] == [3]
    assert chunks[0].index == 0


@pytest.mark.parametrize("size,overlap", [(200, 0), (300, 50), (500, 100), (1000, 150)])
def test_no_chunk_exceeds_size_and_no_word_is_lost(size, overlap):
    text = "\n\n".join(_sentences(12, seed=s) for s in range(5))
    chunks = chunk_pages([PageText(1, text)], size, overlap)
    assert chunks
    assert all(len(c.text) <= size for c in chunks)
    joined_words = set(" ".join(c.text for c in chunks).split())
    assert set(text.split()) <= joined_words


def test_chunks_never_cross_page_boundaries():
    pages = [PageText(1, "ALFA " * 100), PageText(2, "BETA " * 100)]
    chunks = chunk_pages(pages, 300, 50)
    for c in chunks:
        assert ("ALFA" in c.text) != ("BETA" in c.text)
        assert ("ALFA" in c.text) == (c.pagina == 1)


def test_short_paragraphs_are_packed_and_keep_blank_line_separator():
    text = "Primo paragrafo breve sulla derivata.\n\nSecondo paragrafo breve sul limite."
    chunks = chunk_pages([PageText(1, text)], 1000, 150)
    assert len(chunks) == 1
    assert "derivata.\n\nSecondo" in chunks[0].text


def test_oversize_sentence_without_punctuation_is_split_on_word_boundaries():
    text = " ".join(f"parola{i}" for i in range(200))  # nessun punto, ~1600 caratteri
    chunks = chunk_pages([PageText(1, text)], 300, 50)
    assert len(chunks) > 1
    assert all(len(c.text) <= 300 for c in chunks)
    for c in chunks:
        assert all(w.startswith("parola") for w in c.text.split())  # nessuna parola tagliata


def test_giant_single_token_is_hard_split_without_losing_characters():
    token = "a1" * 1750  # 3500 caratteri senza spazi
    chunks = chunk_pages([PageText(1, token)], 300, 50)
    assert all(len(c.text) <= 300 for c in chunks)
    assert "".join(c.text for c in chunks) == token


def _shared_suffix_prefix(a: str, b: str) -> int:
    for k in range(min(len(a), len(b)), 0, -1):
        if a.endswith(b[:k]):
            return k
    return 0


def test_overlap_between_consecutive_chunks_respects_limit():
    text = " ".join(f"Questa e la frase numero {i:03d} di prova." for i in range(60))
    chunks = chunk_pages([PageText(1, text)], 300, 100)
    assert len(chunks) > 3
    overlaps = [_shared_suffix_prefix(a.text, b.text) for a, b in zip(chunks, chunks[1:])]
    assert all(o <= 100 for o in overlaps)
    assert any(o > 0 for o in overlaps)
    # l'overlap è a confini di frase: il chunk successivo inizia con "Questa"
    assert all(c.text.startswith("Questa") for c in chunks)


def test_zero_overlap_produces_disjoint_chunks():
    text = " ".join(f"Questa e la frase numero {i:03d} di prova." for i in range(60))
    chunks = chunk_pages([PageText(1, text)], 300, 0)
    assert all(_shared_suffix_prefix(a.text, b.text) == 0 for a, b in zip(chunks, chunks[1:]))
    numbers = [int(w) for c in chunks for w in c.text.split() if w.isdigit()]
    assert numbers == list(range(60))  # ogni frase compare esattamente una volta, in ordine


def test_hyphenated_line_break_is_rejoined_only_before_lowercase():
    assert "derivata" in clean_text("la deri-\nvata della funzione")
    assert "Nord-\nEst" in clean_text("la zona Nord-\nEst del paese")


def test_nul_characters_and_soft_hyphens_are_removed():
    assert clean_text("ab\x00c\u00addef") == "abcdef"


def test_line_structured_block_keeps_newlines():
    slide = "Titolo slide\n• primo punto importante\n• secondo punto importante\n• terzo punto importante"
    chunks = chunk_pages([PageText(1, slide)], 1000, 150)
    assert chunks[0].text == slide


def test_prose_block_with_hard_wrapped_lines_is_reflowed():
    line = "questa è una riga di testo abbastanza lunga da sembrare prosa vera"
    text = f"{line}\n{line}\n{line}"
    chunks = chunk_pages([PageText(1, text)], 1000, 150)
    assert "\n" not in chunks[0].text


def test_chunking_is_deterministic():
    pages = [PageText(1, _sentences(30, 7)), PageText(2, _sentences(30, 8))]
    assert chunk_pages(pages, 300, 50) == chunk_pages(pages, 300, 50)


def test_invalid_parameters_raise():
    with pytest.raises(ValueError):
        chunk_pages([PageText(1, "x")], size=100, overlap=0)
    with pytest.raises(ValueError):
        chunk_pages([PageText(1, "x")], size=400, overlap=200)


def test_overlap_works_inside_multi_sentence_paragraphs():
    """
    Regressione: quando gli atomi erano paragrafi interi (> finestra di overlap) l'overlap
    tra chunk risultava sempre 0 su testo in prosa. Gli atomi devono essere frasi.
    """
    # Paragrafi tutti DIVERSI (~150 caratteri ciascuno): con paragrafi identici la fine di un
    # chunk coinciderebbe per ripetizione con l'inizio del successivo e falserebbe la misura.
    text = "\n\n".join(
        " ".join(f"Frase {p}.{i} breve sul tema." for i in range(6)) for p in range(8)
    )
    chunks = chunk_pages([PageText(1, text)], 300, 100)
    assert len(chunks) > 2
    overlaps = [_shared_suffix_prefix(a.text, b.text) for a, b in zip(chunks, chunks[1:])]
    assert any(o > 0 for o in overlaps)
    assert all(o <= 100 for o in overlaps)
