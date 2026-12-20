"""Accettazione della Fase 4 (ingestione visiva cloud-assisted): dall'immagine al passaggio citato e alla pagina mostrata.

Verifica l'intera catena con la visione e l'OCR simulati: estrazione → indicizzazione → ricerca → pagina giusta →
immagine della pagina servita (source grounding), più il percorso di «Rileggi con visione» fatto dal frontend con un
nuovo caricamento (nessun endpoint nuovo).
"""
import io

import pytest
from PIL import Image

from app.models import database_models as dm
from app.services import ocr, vision
from tests.phase2_support import api, parse_sse  # noqa: F401
from tests.phase2_support import (  # noqa: F401
    db_engine,
    fake_embedder,
    qdrant_store,
    session_factory,
    test_settings,
)
from tests.test_ocr import image_bytes, scan_pdf
from tests.test_vision import cfg, fake_ocr, fake_vision, post_vision  # noqa: F401

pytestmark = pytest.mark.asyncio

PAGES = [
    "## Pagina uno\n\nLa ricetta usa zafferano e riso carnaroli.",
    "## Pagina due\n\nIl giardino ospita ortensie blu e lavanda.",
    "## Pagina tre\n\nIl dolce richiede cardamomo e pistacchi.",
]


def big_png(width: int = 3000, height: int = 2000) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buf, format="PNG")
    return buf.getvalue()


async def search(api, query: str) -> list[dict]:
    resp = await api.client.post("/search", json={"query": query, "top_k": 5, "min_similarity": 0.0})
    assert resp.status_code == 200
    return resp.json()["results"]


# ------------------------------------------------------------------ accuratezza dell'estrazione e del grounding


async def test_vision_scan_is_searchable_and_the_hit_points_to_the_right_page(api, cfg, fake_vision):
    fake_vision["script"] = PAGES
    events = parse_sse((await post_vision(api, scan_pdf(3), filename="ricette.pdf", mime="application/pdf", consent="true")).text)
    assert events[-1]["event"] == "done" and events[-1]["document"]["page_count"] == 3
    doc_id = events[0]["document"]["id"]

    for word, page in (("zafferano", 1), ("ortensie", 2), ("cardamomo", 3)):
        hits = await search(api, word)
        assert hits, f"nessun risultato per «{word}»"
        top = hits[0]
        assert top["doc_id"] == doc_id and top["filename"] == "ricette.pdf"
        assert top["pagina"] == page and word in top["text"].lower()


async def test_every_page_of_a_vision_document_has_a_servable_image_for_grounding(api, cfg, fake_vision):
    fake_vision["script"] = PAGES
    events = parse_sse((await post_vision(api, scan_pdf(3), filename="ricette.pdf", mime="application/pdf", consent="true")).text)
    doc_id = events[0]["document"]["id"]
    for page in (1, 2, 3):
        resp = await api.client.get(f"/documents/{doc_id}/pages/{page}")
        assert resp.status_code == 200 and resp.headers["content-type"] == "image/png"
        assert resp.content.startswith(b"\x89PNG")
        assert "private" in resp.headers["cache-control"]
    assert (await api.client.get(f"/documents/{doc_id}/pages/4")).status_code == 404


async def test_standard_ocr_image_also_gets_a_page_image(api, cfg, fake_ocr, monkeypatch):
    """Una foto con testo letta con l'OCR locale: anche qui la fonte può mostrare la pagina."""
    monkeypatch.setattr(api.settings, "OCR_ENABLED", True)
    resp = await api.client.post("/upload", files={"file": ("foto.png", image_bytes("PNG"), "image/png")})
    events = parse_sse(resp.text)
    assert events[-1]["event"] == "done"
    doc_id = events[0]["document"]["id"]
    hits = await search(api, "teorema fondamentale")
    assert hits and hits[0]["doc_id"] == doc_id and hits[0]["pagina"] == 1
    page = await api.client.get(f"/documents/{doc_id}/pages/1")
    assert page.status_code == 200 and page.content.startswith(b"\x89PNG")


# ------------------------------------------------------------------ pagina intera (al posto del ritaglio)


async def test_page_image_is_the_whole_page_scaled_to_the_maximum_side(api, cfg, fake_vision):
    events = parse_sse((await post_vision(api, big_png(), consent="true")).text)
    doc_id = events[0]["document"]["id"]
    img = Image.open(ocr.page_image_path(cfg.UPLOAD_DIR, doc_id, 1))
    assert max(img.size) == ocr.PAGE_IMAGE_MAX_SIDE == 1600
    assert abs(img.size[0] / img.size[1] - 3000 / 2000) < 0.01  # proporzioni intatte: pagina intera, non un ritaglio
    served = Image.open(io.BytesIO((await api.client.get(f"/documents/{doc_id}/pages/1")).content))
    assert served.size == img.size


async def test_page_images_are_private_to_the_owner_and_removed_with_the_document(api, cfg, fake_vision):
    events = parse_sse((await post_vision(api, image_bytes("PNG"), consent="true")).text)
    doc_id = events[0]["document"]["id"]
    api.state["user"] = "altro"
    assert (await api.client.get(f"/documents/{doc_id}/pages/1")).status_code == 404
    api.state["user"] = "tester"
    assert (await api.client.get(f"/documents/{doc_id}/pages/1")).status_code == 200
    assert (await api.client.delete(f"/documents/{doc_id}")).status_code == 204
    assert (await api.client.get(f"/documents/{doc_id}/pages/1")).status_code == 404


# ------------------------------------------------------------------ foto senza testo e consenso


async def test_photo_without_text_gets_an_honest_message_not_an_omniroute_error(api, cfg, fake_vision):
    fake_vision["script"] = [""]
    events = parse_sse((await post_vision(api, image_bytes("PNG", text=" "), consent="true")).text)
    assert events[-1]["event"] == "error" and events[-1]["status"] == "ocr_error"
    message = events[-1]["message"]
    assert "OmniRoute" not in message and "Mostra al modello" in message


async def test_nothing_leaves_the_machine_without_consent_even_for_retries(api, cfg, fake_vision):
    resp = await post_vision(api, image_bytes("PNG"))
    assert resp.status_code == 400 and fake_vision["calls"] == []
    resp = await api.client.post("/upload", files={"file": ("a.png", image_bytes("PNG"), "image/png")})
    assert fake_vision["calls"] == []  # il caricamento normale non usa mai il cloud


# ------------------------------------------------------------------ «Rileggi con visione» = nuovo caricamento


async def test_reupload_with_vision_replaces_the_failed_ocr_attempt(api, cfg, fake_vision, monkeypatch):
    """Il frontend rilegge un «Errore OCR» ricaricando lo stesso file con la visione: il backend sostituisce il vecchio."""
    monkeypatch.setattr(api.settings, "OCR_ENABLED", False)
    data = image_bytes("PNG")
    first = parse_sse((await api.client.post("/upload", files={"file": ("lavagna.png", data, "image/png")})).text)
    assert first[-1]["event"] == "error" and first[-1]["status"] == "ocr_error"
    old_id = first[0]["document"]["id"]
    assert [d["status"] for d in (await api.client.get("/documents")).json()] == ["ocr_error"]

    second = parse_sse((await post_vision(api, data, filename="lavagna.png", consent="true")).text)
    assert second[-1]["event"] == "done"
    docs = (await api.client.get("/documents")).json()
    assert len(docs) == 1 and docs[0]["status"] == "indexed" and docs[0]["ingest_mode"] == "vision"
    assert docs[0]["id"] != old_id  # il tentativo fallito è stato sostituito, non duplicato
    assert old_id not in {d["id"] for d in docs}
    assert not ocr.pages_dir(cfg.UPLOAD_DIR, old_id).exists()


async def test_reupload_of_an_already_indexed_document_is_refused_not_duplicated(api, cfg, fake_vision):
    data = image_bytes("PNG")
    assert parse_sse((await post_vision(api, data, consent="true")).text)[-1]["event"] == "done"
    again = await post_vision(api, data, consent="true")
    assert again.status_code == 409
    assert len((await api.client.get("/documents")).json()) == 1
