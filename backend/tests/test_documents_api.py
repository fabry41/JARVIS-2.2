"""Test degli endpoint /upload e /documents (app/api/documents.py)."""
import json
import os
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.api import documents as documents_api
from app.core.dependencies import require_auth
from app.database import get_session
from app.main import app
from app.models import database_models as dm
from app.services.embeddings import EmbeddingError, get_embedder
from app.services.qdrant_store import get_qdrant_store
from tests.pdf_factory import make_pdf, sample_pdf
from tests.phase2_support import (  # noqa: F401
    api,
    create_document,
    create_user,
    db_engine,
    fake_embedder,
    parse_sse,
    qdrant_store,
    session_factory,
    test_settings,
    upload,
    uploaded_files,
)

pytestmark = pytest.mark.asyncio


# ------------------------------------------------------------------ upload: successo

async def test_upload_streams_progress_and_ends_with_indexed_document(api):
    resp = await upload(api, corso="Analisi 1", professore="Rossi", anno="2024/2025",
                        argomento="Derivate", doc_type="appunti")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(resp.text)

    assert events[0]["event"] == "document_created"
    assert events[0]["document"]["status"] == "processing"
    assert events[0]["document"]["filename"] == "dispensa.pdf"
    stages = [e["stage"] for e in events if e["event"] == "progress"]
    assert {"analyzing", "extracting", "embedding", "indexing"} <= set(stages)
    assert events[-1]["event"] == "done"

    doc = events[-1]["document"]
    assert doc["status"] == "indexed"
    assert doc["page_count"] == 3
    assert doc["chunk_count"] >= 3
    assert (doc["corso"], doc["professore"], doc["anno"], doc["argomento"], doc["doc_type"]) == (
        "Analisi 1", "Rossi", "2024/2025", "Derivate", "appunti")
    assert await api.store.count_document_chunks(doc["id"]) == doc["chunk_count"]
    assert uploaded_files(api) == [f"{doc['id']}.pdf"]


async def test_uploaded_document_appears_in_list_and_detail(api):
    events = parse_sse((await upload(api)).text)
    doc_id = events[-1]["document"]["id"]

    listing = (await api.client.get("/documents")).json()
    assert [d["id"] for d in listing] == [doc_id]
    detail = (await api.client.get(f"/documents/{doc_id}")).json()
    assert detail["status"] == "indexed" and detail["file_size"] > 0
    assert "stored_path" not in detail and "content_hash" not in detail  # niente dettagli interni


async def test_optional_metadata_blank_values_become_null(api):
    events = parse_sse((await upload(api, corso="   ", professore="")).text)
    doc = events[-1]["document"]
    assert doc["corso"] is None and doc["professore"] is None
    assert doc["doc_type"] == "altro"


async def test_filename_path_components_are_stripped(api):
    events = parse_sse((await upload(api, filename="../../etc/passwd.pdf")).text)
    assert events[0]["document"]["filename"] == "passwd.pdf"
    assert all(f.endswith(".pdf") and "/" not in f for f in uploaded_files(api))


# ------------------------------------------------------------------ upload: stati di errore nello stream

async def test_scanned_pdf_streams_ocr_error_and_is_listed_with_badge_status(api):
    events = parse_sse((await upload(api, make_pdf([[], []]))).text)
    assert events[-1]["event"] == "error"
    assert events[-1]["status"] == "ocr_error"
    listing = (await api.client.get("/documents", params={"status": "ocr_error"})).json()
    assert len(listing) == 1 and listing[0]["status_detail"]


async def test_corrupted_pdf_streams_corrupted_status(api):
    events = parse_sse((await upload(api, b"%PDF-1.4\nrotto")).text)
    assert events[-1]["status"] == "corrupted"


async def test_embedding_failure_streams_failed_and_no_chunks_remain(api):
    api.embedder.error = EmbeddingError("OmniRoute non raggiungibile")
    events = parse_sse((await upload(api)).text)
    assert events[-1]["status"] == "failed"
    assert "OmniRoute" in events[-1]["message"]
    # l'errore avviene prima di toccare Qdrant: la collection può non esistere affatto
    if await api.store.client.collection_exists(api.store.collection):
        assert await api.store.count_points() == 0


# ------------------------------------------------------------------ upload: validazione

async def test_non_pdf_extension_is_rejected_with_415_and_nothing_stored(api):
    resp = await upload(api, b"ciao", filename="appunti.exe")
    assert resp.status_code == 415
    assert uploaded_files(api) == []


async def test_pdf_extension_with_non_pdf_content_is_rejected_and_file_removed(api):
    resp = await upload(api, b"Questo e solo testo, non un PDF")
    assert resp.status_code == 415
    assert uploaded_files(api) == []
    assert (await api.client.get("/documents")).json() == []


async def test_empty_file_is_rejected_with_400(api):
    resp = await upload(api, b"")
    assert resp.status_code == 400
    assert uploaded_files(api) == []


async def test_oversize_file_is_rejected_with_413_and_partial_file_removed(api):
    big = b"%PDF-1.4\n" + b"x" * (1024 * 1024 + 10)  # limite di test: 1 MB
    resp = await upload(api, big)
    assert resp.status_code == 413
    assert "1 MB" in resp.json()["message"]
    assert uploaded_files(api) == []


async def test_invalid_doc_type_is_rejected_with_422(api):
    resp = await upload(api, doc_type="romanzo")
    assert resp.status_code == 422
    assert uploaded_files(api) == []


async def test_overlong_metadata_is_rejected_with_422(api):
    resp = await upload(api, corso="x" * 300)
    assert resp.status_code == 422


# ------------------------------------------------------------------ deduplicazione

async def test_duplicate_upload_is_rejected_with_409_and_not_stored_twice(api):
    first = parse_sse((await upload(api)).text)
    resp = await upload(api, filename="copia.pdf")
    assert resp.status_code == 409
    assert first[-1]["document"]["id"] in str(resp.json())
    assert "già stato caricato" in resp.json()["message"]
    assert len(uploaded_files(api)) == 1
    assert len((await api.client.get("/documents")).json()) == 1


async def _user_id(api, username: str = "tester") -> str:
    async with api.factory() as session:
        return (await session.execute(select(dm.User).where(dm.User.username == username))).scalars().one().id


async def test_upload_of_a_file_still_processing_gets_a_409_that_says_so(api, tmp_path):
    stuck = await create_document(api.factory, tmp_path, sample_pdf(), await _user_id(api), status="processing")
    resp = await upload(api)
    assert resp.status_code == 409
    assert "in elaborazione" in resp.json()["message"]
    assert stuck.id in resp.json()["message"]


async def test_document_stuck_in_processing_after_a_restart_can_be_reuploaded(api, tmp_path):
    """
    Scenario reale: il backend viene riavviato durante un'ingestione lunga. La riga resta
    'processing' e la deduplica bloccherebbe per sempre il nuovo caricamento. Il recupero
    all'avvio la porta a 'failed' e il ricaricamento la sostituisce.
    """
    from app.services.ingestion import fail_interrupted_documents

    stuck = await create_document(api.factory, tmp_path, sample_pdf(), await _user_id(api), status="processing")
    assert (await upload(api)).status_code == 409  # bloccato, come prima del riavvio

    assert await fail_interrupted_documents(api.factory) == 1  # ciò che fa il lifespan all'avvio

    events = parse_sse((await upload(api)).text)
    assert events[-1]["event"] == "done"
    listing = (await api.client.get("/documents")).json()
    assert len(listing) == 1 and listing[0]["id"] != stuck.id  # il documento orfano è stato sostituito
    assert uploaded_files(api) == [f"{listing[0]['id']}.pdf"]  # e il suo file rimosso


async def test_failed_upload_is_replaced_by_a_retry_of_the_same_file(api):
    scan = make_pdf([[], []])
    first = parse_sse((await upload(api, scan)).text)
    assert first[-1]["status"] == "ocr_error"
    second = parse_sse((await upload(api, scan)).text)  # stesso contenuto: niente 409
    assert second[0]["event"] == "document_created"
    listing = (await api.client.get("/documents")).json()
    assert len(listing) == 1 and listing[0]["id"] == second[0]["document"]["id"]
    assert len(uploaded_files(api)) == 1  # il file del tentativo fallito è stato rimosso


async def test_same_file_can_be_uploaded_by_different_users(api):
    parse_sse((await upload(api)).text)
    api.state["user"] = "altro"
    resp = await upload(api)
    assert resp.status_code == 200
    assert parse_sse(resp.text)[-1]["event"] == "done"


# ------------------------------------------------------------------ lista, ricerca, isolamento

async def test_list_search_filters_and_ordering(api):
    a = parse_sse((await upload(api, make_pdf([["Analisi matematica uno"]]), filename="analisi.pdf",
                                corso="Analisi 1", doc_type="appunti")).text)[-1]["document"]
    b = parse_sse((await upload(api, make_pdf([["Fisica generale due"]]), filename="fisica.pdf",
                                corso="Fisica", professore="Bianchi", doc_type="slide")).text)[-1]["document"]

    ids = lambda r: [d["id"] for d in r.json()]
    assert ids(await api.client.get("/documents")) == [b["id"], a["id"]]  # più recente prima
    assert ids(await api.client.get("/documents", params={"q": "analisi"})) == [a["id"]]
    assert ids(await api.client.get("/documents", params={"q": "BIANCHI"})) == [b["id"]]
    assert ids(await api.client.get("/documents", params={"doc_type": "slide"})) == [b["id"]]
    assert ids(await api.client.get("/documents", params={"status": "indexed"})) == [b["id"], a["id"]]
    assert ids(await api.client.get("/documents", params={"q": "inesistente"})) == []


async def test_search_treats_percent_and_underscore_literally(api):
    parse_sse((await upload(api, corso="Analisi 1")).text)
    assert (await api.client.get("/documents", params={"q": "%"})).json() == []
    assert (await api.client.get("/documents", params={"q": "_"})).json() == []


async def test_list_rejects_invalid_status_and_type_filters(api):
    assert (await api.client.get("/documents", params={"status": "boh"})).status_code == 422
    assert (await api.client.get("/documents", params={"doc_type": "boh"})).status_code == 422


async def test_users_cannot_see_or_delete_each_others_documents(api):
    doc_id = parse_sse((await upload(api)).text)[-1]["document"]["id"]
    api.state["user"] = "altro"
    assert (await api.client.get("/documents")).json() == []
    assert (await api.client.get(f"/documents/{doc_id}")).status_code == 404
    assert (await api.client.delete(f"/documents/{doc_id}")).status_code == 404
    api.state["user"] = "tester"
    assert (await api.client.get(f"/documents/{doc_id}")).status_code == 200
    assert await api.store.count_document_chunks(doc_id) > 0  # nulla è stato toccato


async def test_get_unknown_document_returns_404(api):
    assert (await api.client.get("/documents/non-esiste")).status_code == 404


# ------------------------------------------------------------------ cancellazione

async def test_delete_removes_row_file_and_chunks(api):
    doc = parse_sse((await upload(api)).text)[-1]["document"]
    resp = await api.client.delete(f"/documents/{doc['id']}")
    assert resp.status_code == 204 and resp.content == b""
    assert (await api.client.get(f"/documents/{doc['id']}")).status_code == 404
    assert uploaded_files(api) == []
    assert await api.store.count_points() == 0
    assert (await upload(api)).status_code == 200  # dopo la cancellazione il file si ricarica


async def test_delete_keeps_other_documents_intact(api):
    a = parse_sse((await upload(api, make_pdf([["Primo documento di prova"]]))).text)[-1]["document"]
    b = parse_sse((await upload(api, make_pdf([["Secondo documento di prova"]]))).text)[-1]["document"]
    assert (await api.client.delete(f"/documents/{a['id']}")).status_code == 204
    assert await api.store.count_document_chunks(b["id"]) == b["chunk_count"]
    assert len(uploaded_files(api)) == 1


async def test_delete_fails_with_503_and_keeps_document_when_qdrant_is_down(api, monkeypatch):
    doc = parse_sse((await upload(api)).text)[-1]["document"]

    async def down(doc_id):
        raise ConnectionError("qdrant spento")

    monkeypatch.setattr(api.store, "delete_document", down)
    resp = await api.client.delete(f"/documents/{doc['id']}")
    assert resp.status_code == 503
    assert (await api.client.get(f"/documents/{doc['id']}")).status_code == 200  # riga intatta
    assert len(uploaded_files(api)) == 1  # file intatto


# ------------------------------------------------------------------ autenticazione

@pytest.mark.parametrize("method,path", [
    ("GET", "/documents"), ("GET", "/documents/x"), ("DELETE", "/documents/x"), ("POST", "/upload"),
])
async def test_all_endpoints_require_authentication(method, path):
    app.dependency_overrides.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.request(method, path)
    assert resp.status_code in (401, 403)


# ------------------------------------------------------------------ modello di embedding e reindicizzazione

async def _stale_document(api, tmp_path, pdf=None, *, user="tester", status="stale", **fields):
    from tests.pdf_factory import sample_pdf as _sample

    return await create_document(
        api.factory, tmp_path, pdf or _sample(), await _user_id(api, user), status=status,
        embedding_model=fields.pop("embedding_model", "gemini/gemini-embedding-2"), **fields,
    )


async def _wait_for(api, doc_ids, status, timeout=10.0):
    import asyncio

    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        current = {d["id"]: d["status"] for d in (await api.client.get("/documents")).json()}
        if all(current.get(i) == status for i in doc_ids):
            return current
        assert asyncio.get_running_loop().time() < deadline, f"stati: {current}"
        await asyncio.sleep(0.02)


async def test_upload_records_the_embedding_model_in_the_response_and_detail(api):
    events = parse_sse((await upload(api)).text)
    assert events[-1]["document"]["embedding_model"] == "test/fake-8"
    detail = (await api.client.get(f"/documents/{events[-1]['document']['id']}")).json()
    assert detail["embedding_model"] == "test/fake-8"


async def test_stale_documents_can_be_filtered_in_the_list(api, tmp_path):
    stale = await _stale_document(api, tmp_path)
    parse_sse((await upload(api, make_pdf([["Un altro documento già col modello giusto"]]))).text)
    ids = [d["id"] for d in (await api.client.get("/documents", params={"status": "stale"})).json()]
    assert ids == [stale.id]


async def test_reindex_a_stale_document_streams_progress_and_ends_indexed_with_the_new_model(api, tmp_path):
    stale = await _stale_document(api, tmp_path, status_detail="obsoleto")
    resp = await api.client.post(f"/documents/{stale.id}/reindex")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(resp.text)

    assert events[0]["event"] == "reindex_started"
    assert events[0]["document"]["status"] == "processing" and events[0]["document"]["status_detail"] is None
    assert {"analyzing", "extracting", "embedding", "indexing"} <= {e["stage"] for e in events if e["event"] == "progress"}
    done = events[-1]
    assert done["event"] == "done" and done["document"]["status"] == "indexed"
    assert done["document"]["embedding_model"] == "test/fake-8"
    assert await api.store.count_document_chunks(stale.id) == done["document"]["chunk_count"]


async def test_reindex_works_on_failed_documents_and_never_duplicates_chunks_of_indexed_ones(api, tmp_path):
    failed = await _stale_document(api, tmp_path, status="failed", embedding_model=None)
    assert parse_sse((await api.client.post(f"/documents/{failed.id}/reindex")).text)[-1]["event"] == "done"

    first = await api.store.count_document_chunks(failed.id)
    again = parse_sse((await api.client.post(f"/documents/{failed.id}/reindex")).text)   # già indexed: forzato
    assert again[-1]["event"] == "done"
    assert await api.store.count_document_chunks(failed.id) == first


async def test_reindex_of_a_processing_document_is_a_409(api, tmp_path):
    busy = await _stale_document(api, tmp_path, status="processing")
    resp = await api.client.post(f"/documents/{busy.id}/reindex")
    assert resp.status_code == 409 and "in elaborazione" in resp.json()["message"]


async def test_reindex_unknown_or_foreign_document_is_a_404(api, tmp_path):
    assert (await api.client.post("/documents/non-esiste/reindex")).status_code == 404
    foreign = await _stale_document(api, tmp_path, user="altro")
    assert (await api.client.post(f"/documents/{foreign.id}/reindex")).status_code == 404
    assert (await api.client.get(f"/documents/{foreign.id}")).status_code == 404


async def test_reindex_with_a_missing_original_file_ends_failed_with_a_clear_message(api, tmp_path):
    stale = await _stale_document(api, tmp_path)
    os.remove(stale.stored_path)
    events = parse_sse((await api.client.post(f"/documents/{stale.id}/reindex")).text)
    assert events[-1]["event"] == "error" and events[-1]["status"] == "failed"
    assert "non trovato" in events[-1]["message"]


async def test_bulk_reindex_processes_only_my_stale_documents_in_the_background(api, tmp_path):
    a = await _stale_document(api, tmp_path, make_pdf([["Primo documento da reindicizzare"]]))
    b = await _stale_document(api, tmp_path, make_pdf([["Secondo documento da reindicizzare"]]))
    done_already = parse_sse((await upload(api, make_pdf([["Documento già col modello giusto"]]))).text)[-1]["document"]
    failed = await _stale_document(api, tmp_path, make_pdf([["Documento fallito"]]), status="failed")
    foreign = await _stale_document(api, tmp_path, make_pdf([["Documento di un altro utente"]]), user="altro")
    api.embedder.calls.clear()

    resp = await api.client.post("/documents/reindex")
    assert resp.status_code == 202
    body = resp.json()
    assert body["queued"] == 2 and set(body["document_ids"]) == {a.id, b.id}

    await _wait_for(api, [a.id, b.id], "indexed")
    assert len(api.embedder.embedded_texts) == 2                      # solo i due stale
    statuses = {d["id"]: d["status"] for d in (await api.client.get("/documents")).json()}
    assert statuses[done_already["id"]] == "indexed" and statuses[failed.id] == "failed"
    async with api.factory() as session:                              # il documento dell'altro utente è intatto
        assert (await session.get(dm.Document, foreign.id)).status == "stale"


async def test_bulk_reindex_with_nothing_to_do_returns_zero_and_starts_nothing(api):
    resp = await api.client.post("/documents/reindex")
    assert resp.status_code == 202 and resp.json() == {"queued": 0, "document_ids": []}
    assert api.embedder.calls == []


async def test_bulk_reindex_embeds_documents_one_after_the_other(api, tmp_path):
    ids = [(await _stale_document(api, tmp_path, make_pdf([[f"Documento numero {i} da reindicizzare"]]))).id for i in range(3)]
    order: list[str] = []
    real = api.embedder.embed_texts

    async def tracking(texts, progress=None):
        order.append("inizio")
        out = await real(texts, progress)
        order.append("fine")
        return out

    api.embedder.embed_texts = tracking
    await api.client.post("/documents/reindex")
    await _wait_for(api, ids, "indexed")
    assert order == ["inizio", "fine"] * 3                            # mai due calcoli sovrapposti


@pytest.mark.parametrize("method,path", [("POST", "/documents/reindex"), ("POST", "/documents/x/reindex"), ("POST", "/search")])
async def test_new_endpoints_require_authentication(method, path):
    app.dependency_overrides.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.request(method, path, json={"query": "x"} if path == "/search" else None)
    assert resp.status_code in (401, 403)


async def test_same_name_with_different_content_is_numbered(api):
    a = parse_sse((await upload(api, make_pdf([["alfa uno due tre"]] * 2), filename="dispensa.pdf")).text)
    b = parse_sse((await upload(api, make_pdf([["beta quattro cinque"]] * 2), filename="dispensa.pdf")).text)
    c = parse_sse((await upload(api, make_pdf([["gamma sei sette"]] * 2), filename="dispensa.pdf")).text)
    names = [e[-1]["document"]["filename"] for e in (a, b, c)]
    assert names == ["dispensa.pdf", "dispensa (1).pdf", "dispensa (2).pdf"]


def test_numbered_names_keep_the_extension_and_the_length_limit():
    assert documents_api._numbered("a.tar.gz", 2) == "a.tar (2).gz"
    assert documents_api._numbered("senzaestensione", 1) == "senzaestensione (1)"
    long = ("x" * 300)[:250] + ".pdf"
    assert len(documents_api._numbered(long, 12)) <= 255 and documents_api._numbered(long, 12).endswith(" (12).pdf")
