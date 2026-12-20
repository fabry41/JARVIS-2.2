"""Test della visione cloud-assisted (Fase 4): app/services/vision.py, modalità vision del router, POST /upload/vision."""
import io
import os

import httpx
import pytest
from PIL import Image

from app.models import database_models as dm
from app.services import ocr, vision
from app.services.document_parser import extract_document_pages
from app.services.ingest_router import read_document
from app.services.ingestion import ingest_document
from app.services.pdf_parser import PdfCorruptedError, PdfNoTextError
from tests.phase2_support import (  # noqa: F401
    api,
    create_document,
    create_user,
    db_engine,
    fake_embedder,
    get_document,
    parse_sse,
    qdrant_store,
    run_ingestion,
    session_factory,
    test_settings,
)
from tests.test_ocr import image_bytes, mixed_pdf, scan_pdf, text_image

pytestmark = pytest.mark.asyncio


# ------------------------------------------------------------------ helpers


@pytest.fixture
def cfg(test_settings, monkeypatch):
    """Impostazioni con visione e immagini pagina attive (OCR spento: si riattiva dove serve)."""
    for key, value in {"VISION_ENABLED": True, "SAVE_PAGE_IMAGES": True}.items():
        monkeypatch.setattr(test_settings, key, value)
    return test_settings


@pytest.fixture
def fake_vision(monkeypatch):
    """Sostituisce la chiamata a OmniRoute. `script` = esiti in ordine (testo o eccezione); l'ultimo si ripete."""
    state = {"calls": [], "script": []}

    async def fake(jpeg, settings, *, client_factory=None):
        n = len(state["calls"])
        state["calls"].append(len(jpeg))
        script = state["script"]
        item = script[min(n, len(script) - 1)] if script else f"## Pagina {n + 1}\n\nAppunto manoscritto con $E=mc^2$ numero {n + 1}."
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(vision, "transcribe_image", fake)
    return state


@pytest.fixture
def fake_ocr(monkeypatch):
    calls = []

    def fake(img, langs, timeout):
        calls.append(langs)
        return f"Pagina {len(calls)} letta dall'OCR locale: il teorema fondamentale del calcolo."

    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "ocr_image", fake)
    return calls


def write(tmp_path, name: str, data: bytes) -> str:
    path = tmp_path / "uploads" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return str(path)


async def read(path, cfg, *, doc_id="doc1", scope="auto"):
    stages = []
    parsed = await read_document(
        extract_document_pages, path, doc_id=doc_id, settings=cfg,
        progress=lambda stage, message, percent: stages.append((stage, message, percent)),
        vision_mode=True, vision_scope=scope,
    )
    return parsed, stages


def mock_client(handler):
    return lambda: httpx.AsyncClient(
        base_url="http://omniroute.test", transport=httpx.MockTransport(handler),
    )


def ok_reply(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


JPEG = vision.prepare_image(text_image(), 800)


# ------------------------------------------------------------------ immagine → richiesta


def test_prepare_image_is_a_bounded_rgb_jpeg():
    big = Image.new("RGBA", (4000, 1000), (0, 0, 0, 0))  # trasparente: deve diventare sfondo bianco
    data = vision.prepare_image(big, 1000)
    out = Image.open(io.BytesIO(data))
    assert out.format == "JPEG" and out.mode == "RGB"
    assert max(out.size) == 1000
    assert out.getpixel((10, 10))[0] > 240  # bianco, non nero


def test_clean_transcription_strips_fences_and_the_empty_marker():
    assert vision.clean_transcription("```markdown\n# Titolo\n\ntesto\n```") == "# Titolo\n\ntesto"
    assert vision.clean_transcription("  # Titolo\n```python\nx=1\n```  ").startswith("# Titolo")  # blocco interno: intatto
    assert vision.clean_transcription(vision.EMPTY_MARKER) == ""
    assert vision.clean_transcription(f"\n{vision.EMPTY_MARKER}\n") == ""
    assert vision.clean_transcription("") == ""


# ------------------------------------------------------------------ chiamata a OmniRoute


async def test_transcribe_sends_the_image_as_data_uri_to_the_vision_router(cfg, monkeypatch):
    monkeypatch.setattr(cfg, "OMNIROUTE_API_KEY", "chiave-test")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return ok_reply("```markdown\n## Derivata\n\n$f'(x)=2x$\n```")

    factory = lambda: httpx.AsyncClient(  # noqa: E731
        base_url="http://omniroute.test", transport=httpx.MockTransport(handler),
        headers={"Authorization": "Bearer chiave-test"},
    )
    text = await vision.transcribe_image(JPEG, cfg, client_factory=factory)
    assert text == "## Derivata\n\n$f'(x)=2x$"
    body = seen["body"]
    assert seen["path"].endswith("/chat/completions")
    assert body["model"] == "jarvis-vision-router" and body["stream"] is False
    assert body["max_tokens"] == cfg.VISION_MAX_OUTPUT_TOKENS
    parts = body["messages"][1]["content"]
    assert parts[0]["type"] == "text"
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


async def test_default_client_authenticates_with_the_omniroute_key(cfg, monkeypatch):
    monkeypatch.setattr(cfg, "OMNIROUTE_API_KEY", "segreta")
    client = vision._default_client_factory(cfg)()
    try:
        assert client.headers["Authorization"] == "Bearer segreta"
        assert str(client.base_url).startswith(cfg.OMNIROUTE_BASE_URL)
    finally:
        await client.aclose()


async def test_transcribe_when_disabled_raises_unavailable(cfg, monkeypatch):
    monkeypatch.setattr(cfg, "VISION_ENABLED", False)
    with pytest.raises(vision.VisionUnavailableError, match="disattivata"):
        await vision.transcribe_image(JPEG, cfg, client_factory=mock_client(lambda r: ok_reply("x")))


@pytest.mark.parametrize(
    "status, body, needle",
    [(401, {"error": {"message": "bad key"}}, "chiave"), (403, {}, "chiave"),
     (404, {"error": "no such model"}, "non è disponibile"),
     (400, {"error": {"message": "unknown model jarvis-vision-router"}}, "non è disponibile")],
)
async def test_auth_and_missing_model_errors_are_unavailable(cfg, status, body, needle):
    with pytest.raises(vision.VisionUnavailableError, match=needle):
        await vision.transcribe_image(
            JPEG, cfg, client_factory=mock_client(lambda r: httpx.Response(status, json=body))
        )


async def test_transient_error_is_retried_once(cfg, monkeypatch):
    monkeypatch.setattr(vision, "RETRY_DELAY_S", 0)
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503, text="busy") if len(calls) == 1 else ok_reply("Testo")

    assert await vision.transcribe_image(JPEG, cfg, client_factory=mock_client(handler)) == "Testo"
    assert len(calls) == 2


async def test_persistent_server_error_is_a_page_error_not_unavailable(cfg, monkeypatch):
    monkeypatch.setattr(vision, "RETRY_DELAY_S", 0)
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(502, text="bad gateway")

    with pytest.raises(vision.VisionError, match="502") as info:
        await vision.transcribe_image(JPEG, cfg, client_factory=mock_client(handler))
    assert not isinstance(info.value, vision.VisionUnavailableError)
    assert len(calls) == 2


async def test_non_transient_client_error_is_not_retried(cfg):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(422, json={"error": {"message": "immagine non valida"}})

    with pytest.raises(vision.VisionError, match="immagine non valida"):
        await vision.transcribe_image(JPEG, cfg, client_factory=mock_client(handler))
    assert len(calls) == 1


async def test_unreachable_omniroute_is_unavailable_after_one_retry(cfg, monkeypatch):
    monkeypatch.setattr(vision, "RETRY_DELAY_S", 0)
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ConnectError("rifiutata")

    with pytest.raises(vision.VisionUnavailableError, match="non è raggiungibile"):
        await vision.transcribe_image(JPEG, cfg, client_factory=mock_client(handler))
    assert len(calls) == 2


async def test_timeout_is_a_page_error(cfg, monkeypatch):
    monkeypatch.setattr(vision, "RETRY_DELAY_S", 0)

    def handler(request):
        raise httpx.ReadTimeout("lento")

    with pytest.raises(vision.VisionError, match="non ha risposto") as info:
        await vision.transcribe_image(JPEG, cfg, client_factory=mock_client(handler))
    assert not isinstance(info.value, vision.VisionUnavailableError)


@pytest.mark.parametrize("response", [
    httpx.Response(200, text="non json"),
    httpx.Response(200, json={"choices": []}),
    httpx.Response(200, json={"choices": [{"message": {"content": None}}]}),
])
async def test_malformed_replies_are_page_errors(cfg, response):
    with pytest.raises(vision.VisionError):
        await vision.transcribe_image(JPEG, cfg, client_factory=mock_client(lambda r: response))


async def test_empty_page_marker_gives_empty_text(cfg):
    assert await vision.transcribe_image(JPEG, cfg, client_factory=mock_client(lambda r: ok_reply(vision.EMPTY_MARKER))) == ""


# ------------------------------------------------------------------ trascrizioni salvate


def test_transcription_cache_roundtrip(tmp_path):
    upload_dir = str(tmp_path / "uploads")
    assert vision.load_cached(upload_dir, "d", 1) is None and vision.cached_pages(upload_dir, "d") == []
    vision.save_cached(upload_dir, "d", 2, "## Due")
    vision.save_cached(upload_dir, "d", 10, "Dieci")
    assert vision.load_cached(upload_dir, "d", 2) == "## Due"
    assert vision.cached_pages(upload_dir, "d") == [2, 10]
    assert vision.cache_path(upload_dir, "d", 2).parent == tmp_path / "vision" / "d"  # accanto agli upload
    vision.remove_cache(upload_dir, "d")
    assert vision.cached_pages(upload_dir, "d") == []


# ------------------------------------------------------------------ router: immagini


async def test_vision_image_is_transcribed_cached_and_page_image_saved(cfg, fake_vision, tmp_path):
    path = write(tmp_path, "nota.png", image_bytes("PNG"))
    parsed, stages = await read(path, cfg)
    assert parsed.page_count == 1 and parsed.pages[0].pagina == 1
    assert "$E=mc^2$" in parsed.pages[0].text and parsed.notes == ()
    assert [s for s, _, _ in stages] == ["vision"]
    assert len(fake_vision["calls"]) == 1
    assert vision.load_cached(cfg.UPLOAD_DIR, "doc1", 1) == parsed.pages[0].text
    assert ocr.page_image_path(cfg.UPLOAD_DIR, "doc1", 1).is_file()  # serve al source grounding visivo


async def test_vision_image_reuses_the_cached_transcription(cfg, fake_vision, tmp_path):
    path = write(tmp_path, "nota.png", image_bytes("PNG"))
    first, _ = await read(path, cfg)
    second, stages = await read(path, cfg)
    assert second.pages[0].text == first.pages[0].text
    assert len(fake_vision["calls"]) == 1 and stages == []  # nessuna seconda chiamata al cloud


async def test_vision_image_falls_back_to_local_ocr_with_a_note(cfg, fake_vision, fake_ocr, monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "OCR_ENABLED", True)
    fake_vision["script"] = [vision.VisionError("HTTP 502")]
    parsed, stages = await read(write(tmp_path, "nota.png", image_bytes("PNG")), cfg)
    assert "OCR locale" in parsed.pages[0].text
    assert len(parsed.notes) == 1 and "HTTP 502" in parsed.notes[0]
    assert [s for s, _, _ in stages] == ["vision", "ocr"]
    assert vision.load_cached(cfg.UPLOAD_DIR, "doc1", 1) is None  # un fallimento non si mette in cache


async def test_vision_image_without_any_text_is_an_ocr_error_with_the_reason(cfg, fake_vision, tmp_path):
    fake_vision["script"] = [vision.VisionUnavailableError("OmniRoute non è raggiungibile")]
    with pytest.raises(PdfNoTextError, match="non è raggiungibile"):
        await read(write(tmp_path, "nota.png", image_bytes("PNG")), cfg)


async def test_vision_blank_image_says_no_text_found(cfg, fake_vision, tmp_path):
    fake_vision["script"] = [""]
    with pytest.raises(PdfNoTextError, match="non ha trovato testo") as info:
        await read(write(tmp_path, "vuota.png", image_bytes("PNG")), cfg)
    # Non è un guasto di OmniRoute: il messaggio non manda a controllarlo e indica la strada giusta per una foto.
    assert "OmniRoute" not in str(info.value) and "Mostra al modello" in str(info.value)


async def test_vision_outage_message_points_to_omniroute_not_to_the_photo_mode(cfg, fake_vision, tmp_path):
    fake_vision["script"] = [vision.VisionUnavailableError("OmniRoute non è raggiungibile.")]
    with pytest.raises(PdfNoTextError) as info:
        await read(write(tmp_path, "nota.png", image_bytes("PNG")), cfg)
    assert "router di visione" in str(info.value) and "Mostra al modello" not in str(info.value)


async def test_vision_blank_pdf_page_message_is_about_the_missing_text(cfg, fake_vision, tmp_path):
    fake_vision["script"] = [""]
    with pytest.raises(PdfNoTextError, match="nel PDF") as info:
        await read(write(tmp_path, "scan.pdf", scan_pdf(1)), cfg)
    assert "OmniRoute" not in str(info.value)


async def test_vision_malformed_image_is_corrupted(cfg, fake_vision, tmp_path):
    with pytest.raises(PdfCorruptedError):
        await read(write(tmp_path, "rotta.png", b"non e' un'immagine"), cfg)
    assert fake_vision["calls"] == []


# ------------------------------------------------------------------ router: PDF


async def test_vision_pdf_scan_every_page_goes_to_the_cloud_and_is_cached(cfg, fake_vision, tmp_path):
    path = write(tmp_path, "scan.pdf", scan_pdf(3))
    parsed, stages = await read(path, cfg)
    assert [p.pagina for p in parsed.pages] == [1, 2, 3] and parsed.failed_pages == 0
    assert len(fake_vision["calls"]) == 3
    assert [m for s, m, _ in stages if s == "vision"][0].endswith("pagina 1/3…")
    assert vision.cached_pages(cfg.UPLOAD_DIR, "doc1") == [1, 2, 3]
    assert all(ocr.page_image_path(cfg.UPLOAD_DIR, "doc1", n).is_file() for n in (1, 2, 3))
    # reindicizzazione: stesse pagine, zero chiamate in più
    again, _ = await read(path, cfg)
    assert [p.text for p in again.pages] == [p.text for p in parsed.pages]
    assert len(fake_vision["calls"]) == 3


async def test_vision_auto_scope_sends_only_pages_without_text(cfg, fake_vision, tmp_path):
    parsed, _ = await read(write(tmp_path, "misto.pdf", mixed_pdf(tmp_path)), cfg)
    assert len(fake_vision["calls"]) == 1  # solo la pagina scansionata
    texts = {p.pagina: p.text for p in parsed.pages}
    assert "Pitagora" in texts[1] and "manoscritto" in texts[2]


async def test_vision_all_scope_sends_every_page(cfg, fake_vision, tmp_path):
    parsed, _ = await read(write(tmp_path, "misto.pdf", mixed_pdf(tmp_path)), cfg, scope="all")
    assert len(fake_vision["calls"]) == 2 and len(parsed.pages) == 2


async def test_vision_page_cap_sends_the_first_pages_and_leaves_the_rest_to_local_ocr(
    cfg, fake_vision, fake_ocr, monkeypatch, tmp_path
):
    monkeypatch.setattr(cfg, "OCR_ENABLED", True)
    monkeypatch.setattr(cfg, "VISION_MAX_PAGES", 1)
    parsed, _ = await read(write(tmp_path, "scan.pdf", scan_pdf(3)), cfg)
    assert len(fake_vision["calls"]) == 1 and len(fake_ocr) == 2
    assert any("oltre il limite di 1" in n and "VISION_MAX_PAGES" in n for n in parsed.notes)
    assert parsed.failed_pages == 0 and len(parsed.pages) == 3


async def test_vision_page_cap_without_ocr_counts_the_unread_pages(cfg, fake_vision, monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "VISION_MAX_PAGES", 1)
    parsed, _ = await read(write(tmp_path, "scan.pdf", scan_pdf(3)), cfg)
    assert [p.pagina for p in parsed.pages] == [1] and parsed.failed_pages == 2


async def test_vision_unavailable_stops_calling_the_cloud_and_uses_local_ocr(
    cfg, fake_vision, fake_ocr, monkeypatch, tmp_path
):
    monkeypatch.setattr(cfg, "OCR_ENABLED", True)
    fake_vision["script"] = [vision.VisionUnavailableError("OmniRoute non è raggiungibile")]
    parsed, _ = await read(write(tmp_path, "scan.pdf", scan_pdf(3)), cfg)
    assert len(fake_vision["calls"]) == 1  # le altre pagine non insistono
    assert len(fake_ocr) == 3 and len(parsed.pages) == 3 and parsed.failed_pages == 0
    assert "non è raggiungibile" in parsed.notes[0] and "3 lette con l'OCR locale" in parsed.notes[0]


async def test_vision_gives_up_after_three_consecutive_page_failures(cfg, fake_vision, monkeypatch, tmp_path):
    fake_vision["script"] = [vision.VisionError("HTTP 500")]
    with pytest.raises(PdfNoTextError, match="HTTP 500"):
        await read(write(tmp_path, "scan.pdf", scan_pdf(5)), cfg)
    assert len(fake_vision["calls"]) == 3


async def test_vision_one_failed_page_does_not_stop_the_others(cfg, fake_vision, tmp_path):
    fake_vision["script"] = ["Prima pagina trascritta bene.", vision.VisionError("HTTP 500"), "Terza pagina trascritta bene."]
    parsed, _ = await read(write(tmp_path, "scan.pdf", scan_pdf(3)), cfg)
    assert [p.pagina for p in parsed.pages] == [1, 3] and parsed.failed_pages == 1
    assert "1 pagine" in parsed.notes[0] and "HTTP 500" in parsed.notes[0]


async def test_vision_without_page_images_setting_keeps_working(cfg, fake_vision, monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "SAVE_PAGE_IMAGES", False)
    parsed, _ = await read(write(tmp_path, "scan.pdf", scan_pdf(1)), cfg)
    assert len(parsed.pages) == 1
    assert not ocr.pages_dir(cfg.UPLOAD_DIR, "doc1").exists()


# ------------------------------------------------------------------ pipeline completa


async def test_ingest_document_in_vision_mode_indexes_and_reports_the_vision_stage(
    cfg, fake_vision, fake_embedder, qdrant_store, session_factory, tmp_path
):
    user = await create_user(session_factory)
    doc = await create_document(session_factory, tmp_path, scan_pdf(2), user.id, ingest_mode="vision")
    events = await run_ingestion(
        ingest_document, doc_id=doc.id, session_factory=session_factory, store=qdrant_store,
        embedder=fake_embedder, settings=cfg,
    )
    stages = [e["stage"] for e in events if e["event"] == "progress"]
    assert "vision" in stages and stages.index("vision") < stages.index("extracting") < stages.index("embedding")
    assert events[-1]["event"] == "done"
    stored = await get_document(session_factory, doc.id)
    assert stored.status == dm.DOC_STATUS_INDEXED and stored.ingest_mode == "vision" and stored.chunk_count > 0


async def test_standard_documents_never_touch_the_cloud(
    cfg, fake_vision, fake_embedder, qdrant_store, session_factory, tmp_path
):
    from tests.pdf_factory import sample_pdf

    user = await create_user(session_factory)
    doc = await create_document(session_factory, tmp_path, sample_pdf(), user.id)
    assert doc.ingest_mode == "standard"
    await run_ingestion(
        ingest_document, doc_id=doc.id, session_factory=session_factory, store=qdrant_store,
        embedder=fake_embedder, settings=cfg,
    )
    assert fake_vision["calls"] == []


async def test_vision_notes_end_up_in_the_document_detail(
    cfg, fake_vision, fake_ocr, fake_embedder, qdrant_store, session_factory, monkeypatch, tmp_path
):
    monkeypatch.setattr(cfg, "OCR_ENABLED", True)
    fake_vision["script"] = [vision.VisionUnavailableError("chiave rifiutata")]
    user = await create_user(session_factory)
    doc = await create_document(session_factory, tmp_path, scan_pdf(1), user.id, ingest_mode="vision")
    events = await run_ingestion(
        ingest_document, doc_id=doc.id, session_factory=session_factory, store=qdrant_store,
        embedder=fake_embedder, settings=cfg,
    )
    assert events[-1]["event"] == "done"
    assert "chiave rifiutata" in (await get_document(session_factory, doc.id)).status_detail


async def test_vision_failure_becomes_ocr_error_status(
    cfg, fake_vision, fake_embedder, qdrant_store, session_factory, tmp_path
):
    fake_vision["script"] = [vision.VisionUnavailableError("OmniRoute non è raggiungibile")]
    user = await create_user(session_factory)
    doc = await create_document(session_factory, tmp_path, scan_pdf(1), user.id, ingest_mode="vision")
    events = await run_ingestion(
        ingest_document, doc_id=doc.id, session_factory=session_factory, store=qdrant_store,
        embedder=fake_embedder, settings=cfg,
    )
    assert events[-1]["event"] == "error" and events[-1]["status"] == dm.DOC_STATUS_OCR_ERROR
    assert "non è raggiungibile" in events[-1]["message"]


# ------------------------------------------------------------------ API: POST /upload/vision


async def post_vision(api, data: bytes, *, filename="appunti.png", mime="image/png", **form):
    return await api.client.post("/upload/vision", files={"file": (filename, data, mime)}, data=form)


async def test_upload_vision_requires_explicit_consent(api, cfg, fake_vision):
    for form in ({}, {"consent": "false"}):
        resp = await post_vision(api, image_bytes("PNG"), **form)
        assert resp.status_code == 400 and "consenso" in resp.json()["message"]
    assert fake_vision["calls"] == []
    assert not os.path.isdir(api.settings.UPLOAD_DIR) or os.listdir(api.settings.UPLOAD_DIR) == []  # niente file salvati
    assert (await api.client.get("/documents")).json() == []  # né riga DB


async def test_upload_vision_rejects_bad_scope_disabled_vision_and_unsupported_formats(api, cfg, fake_vision, monkeypatch):
    resp = await post_vision(api, image_bytes("PNG"), consent="true", scope="tutto")
    assert resp.status_code == 422
    resp = await post_vision(api, b"PK\x03\x04docx", filename="a.docx", mime="application/zip", consent="true")
    assert resp.status_code == 415 and "immagini" in resp.json()["message"]
    resp = await post_vision(api, b"testo", filename="a.txt", mime="text/plain", consent="true")
    assert resp.status_code == 415
    resp = await post_vision(api, b"%PDF-1.4 finto", consent="true")  # estensione .png, contenuto PDF
    assert resp.status_code == 415
    monkeypatch.setattr(api.settings, "VISION_ENABLED", False)
    resp = await post_vision(api, image_bytes("PNG"), consent="true")
    assert resp.status_code == 503 and "VISION_ENABLED" in resp.json()["message"]
    assert fake_vision["calls"] == []


async def test_upload_vision_image_streams_the_vision_stage_and_indexes(api, cfg, fake_vision):
    resp = await post_vision(api, image_bytes("PNG"), consent="true", corso="Analisi")
    assert resp.status_code == 200
    events = parse_sse(resp.text)
    assert events[0]["event"] == "document_created"
    assert events[0]["document"]["ingest_mode"] == "vision" and events[0]["document"]["doc_type"] == "appunti"
    stages = [e["stage"] for e in events if e["event"] == "progress"]
    assert stages[0] == "analyzing" and "vision" in stages and stages[-1] == "indexing"
    assert events[-1]["event"] == "done" and events[-1]["document"]["status"] == "indexed"
    assert len(fake_vision["calls"]) == 1


async def test_upload_vision_pdf_scan_and_scope_is_forwarded(api, cfg, fake_vision, tmp_path):
    data = mixed_pdf(tmp_path)
    resp = await post_vision(api, data, filename="misto.pdf", mime="application/pdf", consent="true", scope="all")
    events = parse_sse(resp.text)
    assert events[-1]["event"] == "done" and len(fake_vision["calls"]) == 2  # "all": anche la pagina con testo


async def test_upload_vision_failure_reports_ocr_error_and_keeps_the_document_row(api, cfg, fake_vision):
    fake_vision["script"] = [vision.VisionUnavailableError("OmniRoute non è raggiungibile")]
    events = parse_sse((await post_vision(api, image_bytes("PNG"), consent="true")).text)
    assert events[-1]["event"] == "error" and events[-1]["status"] == "ocr_error"
    assert "OmniRoute" in events[-1]["message"]


async def test_deleting_a_vision_document_removes_transcriptions_and_page_images(api, cfg, fake_vision):
    events = parse_sse((await post_vision(api, image_bytes("PNG"), consent="true")).text)
    doc_id = events[0]["document"]["id"]
    assert vision.cached_pages(cfg.UPLOAD_DIR, doc_id) == [1] and ocr.page_image_path(cfg.UPLOAD_DIR, doc_id, 1).is_file()
    assert (await api.client.delete(f"/documents/{doc_id}")).status_code == 204
    assert vision.cached_pages(cfg.UPLOAD_DIR, doc_id) == []
    assert not ocr.pages_dir(cfg.UPLOAD_DIR, doc_id).exists()


async def test_reindexing_a_vision_document_does_not_call_the_cloud_again(api, cfg, fake_vision):
    events = parse_sse((await post_vision(api, scan_pdf(2), filename="s.pdf", mime="application/pdf", consent="true")).text)
    doc_id = events[0]["document"]["id"]
    assert len(fake_vision["calls"]) == 2
    resp = await api.client.post(f"/documents/{doc_id}/reindex")
    assert parse_sse(resp.text)[-1]["event"] == "done"
    assert len(fake_vision["calls"]) == 2  # trascrizioni riusate


async def test_duplicate_of_an_indexed_standard_document_suggests_reloading_with_vision(api, cfg, fake_vision):
    from tests.pdf_factory import sample_pdf

    data = sample_pdf()
    first = await api.client.post("/upload", files={"file": ("a.pdf", data, "application/pdf")})
    assert parse_sse(first.text)[-1]["event"] == "done"
    second = await post_vision(api, data, filename="a.pdf", mime="application/pdf", consent="true")
    assert second.status_code == 409 and "visione" in second.json()["message"]
    assert fake_vision["calls"] == []


async def test_failed_standard_attempt_is_replaced_by_the_vision_upload(api, cfg, fake_vision):
    data = image_bytes("PNG")
    first = parse_sse((await api.client.post("/upload", files={"file": ("a.png", data, "image/png")})).text)
    assert first[-1]["event"] == "error"  # OCR spento nei test: il tentativo standard fallisce
    second = parse_sse((await post_vision(api, data, consent="true")).text)
    assert second[-1]["event"] == "done"
    assert [d["ingest_mode"] for d in (await api.client.get("/documents")).json()] == ["vision"]


async def test_documents_list_exposes_ingest_mode(api, cfg, fake_vision):
    await post_vision(api, image_bytes("PNG"), consent="true")
    listing = (await api.client.get("/documents")).json()
    assert [d["ingest_mode"] for d in listing] == ["vision"]
