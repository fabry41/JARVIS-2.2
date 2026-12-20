"""Test dell'orchestratore di ingestione (app/services/ingestion.py)."""
import asyncio

import pytest
import pytest_asyncio
from qdrant_client import models

from app.models import database_models as dm
from app.services import sparse
from app.services.embeddings import EmbeddingError
from app.services.ingestion import ingest_document
from tests.pdf_factory import make_pdf, sample_pdf
from tests.phase2_support import (  # noqa: F401
    create_document,
    create_user,
    db_engine,
    fake_embedder,
    get_document,
    qdrant_store,
    run_ingestion,
    session_factory,
    test_settings,
)

pytestmark = pytest.mark.asyncio


async def _ingest(doc, *, session_factory, qdrant_store, fake_embedder, test_settings):
    return await run_ingestion(
        ingest_document,
        doc_id=doc.id,
        session_factory=session_factory,
        store=qdrant_store,
        embedder=fake_embedder,
        settings=test_settings,
    )


@pytest_asyncio.fixture
async def user(session_factory):
    return await create_user(session_factory)


async def test_successful_ingestion_indexes_chunks_and_marks_document(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    doc = await create_document(
        session_factory, tmp_path, sample_pdf(), user.id,
        corso="Analisi 1", professore="Rossi", anno="2024/2025", argomento="Derivate",
        doc_type="appunti",
    )
    events = await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                           fake_embedder=fake_embedder, test_settings=test_settings)

    final = await get_document(session_factory, doc.id)
    assert final.status == dm.DOC_STATUS_INDEXED
    assert final.page_count == 3
    assert final.chunk_count >= 3  # almeno un chunk per pagina
    assert final.status_detail is None
    assert await qdrant_store.count_document_chunks(doc.id) == final.chunk_count

    assert events[-1]["event"] == "done"
    assert events[-1]["document"]["status"] == "indexed"
    assert events[-1]["document"]["chunk_count"] == final.chunk_count


async def test_indexed_payload_carries_page_and_metadata_for_citations(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    doc = await create_document(
        session_factory, tmp_path, sample_pdf(), user.id,
        corso="Analisi 1", professore="Rossi", anno="2024/2025", argomento="Derivate",
        doc_type="appunti", filename="analisi.pdf",
    )
    await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                  fake_embedder=fake_embedder, test_settings=test_settings)

    points, _ = await qdrant_store.client.scroll(qdrant_store.collection, with_payload=True, limit=50)
    assert {p.payload["pagina"] for p in points} == {1, 2, 3}
    for p in points:
        assert p.payload["doc_id"] == doc.id
        assert p.payload["corso"] == "Analisi 1"
        assert p.payload["professore"] == "Rossi"
        assert p.payload["anno"] == "2024/2025"
        assert p.payload["argomento"] == "Derivate"
        assert p.payload["doc_type"] == "appunti"
        assert p.payload["filename"] == "analisi.pdf"
        assert p.payload["text"].strip()


async def test_exact_term_is_retrievable_from_the_right_page_via_sparse(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    doc = await create_document(session_factory, tmp_path, sample_pdf(), user.id)
    await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                  fake_embedder=fake_embedder, test_settings=test_settings)
    result = await qdrant_store.client.query_points(
        qdrant_store.collection, query=sparse.encode_query("pitagora"),
        using="sparse", limit=3, with_payload=True,
    )
    assert result.points[0].payload["pagina"] == 2


async def test_progress_events_cover_all_stages_with_monotonic_percent(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    doc = await create_document(session_factory, tmp_path, sample_pdf(), user.id)
    events = await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                           fake_embedder=fake_embedder, test_settings=test_settings)
    progress = [e for e in events if e["event"] == "progress"]
    stages = [e["stage"] for e in progress]
    assert stages[0] == "analyzing"
    assert {"analyzing", "extracting", "embedding", "indexing"} <= set(stages)
    order = {"analyzing": 0, "extracting": 1, "embedding": 2, "indexing": 3}
    assert [order[s] for s in stages] == sorted(order[s] for s in stages)
    percents = [e["percent"] for e in progress]
    assert percents == sorted(percents)
    assert 0 < percents[0] and percents[-1] < 100
    assert all(e["document_id"] == doc.id for e in events)


async def test_scanned_pdf_ends_in_ocr_error_without_touching_qdrant(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    doc = await create_document(session_factory, tmp_path, make_pdf([[], []]), user.id)
    events = await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                           fake_embedder=fake_embedder, test_settings=test_settings)
    final = await get_document(session_factory, doc.id)
    assert final.status == dm.DOC_STATUS_OCR_ERROR
    assert "OCR" in final.status_detail
    assert events[-1]["event"] == "error" and events[-1]["status"] == "ocr_error"
    assert fake_embedder.calls == []
    assert not await qdrant_store.client.collection_exists(qdrant_store.collection)


async def test_corrupted_pdf_ends_in_corrupted_status(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    doc = await create_document(session_factory, tmp_path, b"%PDF-1.4\nrotto del tutto", user.id)
    events = await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                           fake_embedder=fake_embedder, test_settings=test_settings)
    assert (await get_document(session_factory, doc.id)).status == dm.DOC_STATUS_CORRUPTED
    assert events[-1]["status"] == "corrupted"


async def test_missing_file_ends_in_failed_status(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    doc = await create_document(session_factory, tmp_path, sample_pdf(), user.id)
    import os
    os.remove(doc.stored_path)
    await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                  fake_embedder=fake_embedder, test_settings=test_settings)
    final = await get_document(session_factory, doc.id)
    assert final.status == dm.DOC_STATUS_FAILED
    assert "non trovato" in final.status_detail


async def test_embedding_failure_marks_failed_and_leaves_no_chunks(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    fake_embedder.error = EmbeddingError("OmniRoute ha rifiutato la API key")
    doc = await create_document(session_factory, tmp_path, sample_pdf(), user.id)
    events = await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                           fake_embedder=fake_embedder, test_settings=test_settings)
    final = await get_document(session_factory, doc.id)
    assert final.status == dm.DOC_STATUS_FAILED
    assert "API key" in final.status_detail
    assert final.page_count == 3  # l'estrazione era riuscita
    assert events[-1]["event"] == "error"
    if await qdrant_store.client.collection_exists(qdrant_store.collection):
        assert await qdrant_store.count_document_chunks(doc.id) == 0


async def test_qdrant_failure_after_embedding_cleans_up_and_marks_failed(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings, monkeypatch
):
    original = qdrant_store.upsert_chunks

    async def half_then_boom(chunks):
        await original(chunks[:1])  # qualche punto viene scritto, poi il crash
        raise ConnectionError("qdrant caduto")

    monkeypatch.setattr(qdrant_store, "upsert_chunks", half_then_boom)
    doc = await create_document(session_factory, tmp_path, sample_pdf(), user.id)
    events = await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                           fake_embedder=fake_embedder, test_settings=test_settings)
    final = await get_document(session_factory, doc.id)
    assert final.status == dm.DOC_STATUS_FAILED
    assert "Qdrant" in final.status_detail
    assert await qdrant_store.count_points() == 0  # punti parziali rimossi
    assert events[-1]["event"] == "error"


async def test_unexpected_exception_never_leaves_document_in_processing(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    fake_embedder.error = RuntimeError("bug imprevisto")
    doc = await create_document(session_factory, tmp_path, sample_pdf(), user.id)
    events = await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                           fake_embedder=fake_embedder, test_settings=test_settings)
    final = await get_document(session_factory, doc.id)
    assert final.status == dm.DOC_STATUS_FAILED
    assert "RuntimeError" in final.status_detail
    assert events[-1]["event"] == "error"


async def test_reingestion_does_not_duplicate_chunks(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    doc = await create_document(session_factory, tmp_path, sample_pdf(), user.id)
    kwargs = dict(session_factory=session_factory, qdrant_store=qdrant_store,
                  fake_embedder=fake_embedder, test_settings=test_settings)
    await _ingest(doc, **kwargs)
    first = await qdrant_store.count_document_chunks(doc.id)
    await _ingest(doc, **kwargs)
    assert await qdrant_store.count_document_chunks(doc.id) == first


async def test_unknown_document_id_is_ignored_silently(
    session_factory, qdrant_store, fake_embedder, test_settings
):
    events = await run_ingestion(
        ingest_document, doc_id="non-esiste", session_factory=session_factory,
        store=qdrant_store, embedder=fake_embedder, settings=test_settings,
    )
    assert events == []


async def test_document_deleted_during_embedding_leaves_no_orphan_chunks(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    doc = await create_document(session_factory, tmp_path, sample_pdf(), user.id)

    async def delete_row_mid_flight():
        async with session_factory() as session:
            row = await session.get(dm.Document, doc.id)
            await session.delete(row)
            await session.commit()

    fake_embedder.before_embed = delete_row_mid_flight
    events = await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                           fake_embedder=fake_embedder, test_settings=test_settings)
    assert await get_document(session_factory, doc.id) is None
    assert await qdrant_store.count_points() == 0
    assert not any(e["event"] == "done" for e in events)


async def test_cancelled_task_marks_document_failed_and_propagates_cancellation(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    doc = await create_document(session_factory, tmp_path, sample_pdf(), user.id)
    started = asyncio.Event()

    async def hang():
        started.set()
        await asyncio.Event().wait()

    fake_embedder.before_embed = hang
    task = asyncio.create_task(
        ingest_document(
            doc_id=doc.id, session_factory=session_factory, store=qdrant_store,
            embedder=fake_embedder, settings=test_settings, emit=lambda e: None,
        )
    )
    await asyncio.wait_for(started.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    final = await get_document(session_factory, doc.id)
    assert final.status == dm.DOC_STATUS_FAILED
    assert "interrotta" in final.status_detail


async def test_partially_unreadable_pdf_is_indexed_with_warning_detail(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings, monkeypatch
):
    from app.services import ingestion
    from app.services.chunker import PageText
    from app.services.pdf_parser import ParsedPdf

    monkeypatch.setattr(
        ingestion, "extract_document_pages",
        lambda path: ParsedPdf(pages=[PageText(1, "Testo leggibile della pagina uno.")], page_count=3, failed_pages=2),
    )
    doc = await create_document(session_factory, tmp_path, sample_pdf(), user.id)
    await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                  fake_embedder=fake_embedder, test_settings=test_settings)
    final = await get_document(session_factory, doc.id)
    assert final.status == dm.DOC_STATUS_INDEXED
    assert "2 pagine" in final.status_detail


async def test_fail_interrupted_documents_unblocks_only_processing_ones(
    tmp_path, user, session_factory
):
    from app.services.ingestion import INTERRUPTED_DETAIL, fail_interrupted_documents

    plan = [("processing", 0), ("processing", 0), ("indexed", 7), ("failed", 0), ("ocr_error", 0)]
    docs = []
    for i, (status, chunks) in enumerate(plan):
        docs.append(
            await create_document(
                session_factory, tmp_path, make_pdf([[f"documento numero {i} di prova"]]), user.id,
                status=status, chunk_count=chunks,
            )
        )

    assert await fail_interrupted_documents(session_factory) == 2

    after = [await get_document(session_factory, d.id) for d in docs]
    assert [d.status for d in after] == ["failed", "failed", "indexed", "failed", "ocr_error"]
    assert after[0].status_detail == INTERRUPTED_DETAIL == after[1].status_detail
    assert "riavvio" in INTERRUPTED_DETAIL and "Ricarica" in INTERRUPTED_DETAIL
    assert after[2].status_detail is None and after[2].chunk_count == 7  # indicizzato: intatto
    assert after[4].status == "ocr_error"  # un errore già classificato non viene sovrascritto
    assert after[0].updated_at >= docs[0].updated_at


async def test_fail_interrupted_documents_is_idempotent_and_safe_when_empty(
    tmp_path, user, session_factory
):
    from app.services.ingestion import fail_interrupted_documents

    assert await fail_interrupted_documents(session_factory) == 0  # nessun documento
    await create_document(session_factory, tmp_path, sample_pdf(), user.id, status="processing")
    assert await fail_interrupted_documents(session_factory) == 1
    assert await fail_interrupted_documents(session_factory) == 0


# ============================================================ cache, ripresa, modello e documenti obsoleti

def many_chunk_pdf(pages: int = 6) -> bytes:
    """PDF con una frase diversa per pagina: un chunk per pagina, tutti distinti."""
    return make_pdf([[f"Pagina numero {i} con contenuto distinto sull'argomento {i * 7}."] for i in range(1, pages + 1)])


async def _cache_rows(session_factory) -> int:
    from sqlalchemy import func, select
    async with session_factory() as session:
        return (await session.execute(select(func.count()).select_from(dm.EmbeddingCacheEntry))).scalar_one()


async def test_successful_ingestion_fills_the_embedding_cache(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    doc = await create_document(session_factory, tmp_path, many_chunk_pdf(), user.id)
    await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                  fake_embedder=fake_embedder, test_settings=test_settings)
    final = await get_document(session_factory, doc.id)
    assert final.status == dm.DOC_STATUS_INDEXED
    assert await _cache_rows(session_factory) == final.chunk_count == 6


async def test_same_content_uploaded_again_costs_zero_embeddings(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    kwargs = dict(session_factory=session_factory, qdrant_store=qdrant_store,
                  fake_embedder=fake_embedder, test_settings=test_settings)
    first = await create_document(session_factory, tmp_path, many_chunk_pdf(), user.id)
    await _ingest(first, **kwargs)
    fake_embedder.calls.clear()

    second = await create_document(session_factory, tmp_path, many_chunk_pdf(), user.id, filename="copia.pdf")
    events = await _ingest(second, **kwargs)

    assert fake_embedder.calls == []                                   # nessuna chiamata al provider
    assert (await get_document(session_factory, second.id)).status == dm.DOC_STATUS_INDEXED
    assert any("già calcolati" in e.get("message", "") for e in events if e["event"] == "progress")
    assert await qdrant_store.count_document_chunks(second.id) == 6


async def test_failed_ingestion_keeps_computed_embeddings_and_retry_resumes(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    """Il bug reale: un fallimento a 288/357 buttava via tutto. Ora il ritentativo riprende."""
    settings = test_settings.model_copy(update={"EMBEDDING_BATCH_SIZE": 2})
    kwargs = dict(session_factory=session_factory, qdrant_store=qdrant_store,
                  fake_embedder=fake_embedder, test_settings=settings)
    fake_embedder.fail_on_call = 3   # lotti da 2: i primi due riescono (4 testi), il terzo fallisce

    doc = await create_document(session_factory, tmp_path, many_chunk_pdf(), user.id)
    events = await _ingest(doc, **kwargs)

    failed = await get_document(session_factory, doc.id)
    assert failed.status == dm.DOC_STATUS_FAILED
    assert "restano salvati" in failed.status_detail and "riprenderà" in failed.status_detail
    assert events[-1]["event"] == "error"
    assert await _cache_rows(session_factory) == 4                      # il lavoro fatto non è perso

    # nuovo tentativo: stesso contenuto, nuovo documento
    fake_embedder.fail_on_call = None
    first_run_texts = list(fake_embedder.embedded_texts)
    fake_embedder.calls.clear()
    retry = await create_document(session_factory, tmp_path, many_chunk_pdf(), user.id, filename="ritento.pdf")
    await _ingest(retry, **kwargs)

    assert (await get_document(session_factory, retry.id)).status == dm.DOC_STATUS_INDEXED
    assert len(fake_embedder.embedded_texts) == 2                       # solo i 2 mancanti, non 6
    assert not set(fake_embedder.embedded_texts) & set(first_run_texts[:4])


async def test_chunks_with_identical_text_are_embedded_only_once(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    pdf = make_pdf([["Testo identico ripetuto su ogni pagina del documento."]] * 4)
    doc = await create_document(session_factory, tmp_path, pdf, user.id)
    await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                  fake_embedder=fake_embedder, test_settings=test_settings)
    final = await get_document(session_factory, doc.id)
    assert final.chunk_count == 4                                       # 4 chunk da indicizzare...
    assert len(fake_embedder.embedded_texts) == 1                       # ...ma un solo embedding da pagare
    assert await qdrant_store.count_document_chunks(doc.id) == 4


async def test_changing_model_does_not_reuse_cached_vectors(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    kwargs = dict(session_factory=session_factory, qdrant_store=qdrant_store, fake_embedder=fake_embedder)
    a = await create_document(session_factory, tmp_path, many_chunk_pdf(3), user.id)
    await _ingest(a, test_settings=test_settings, **kwargs)
    fake_embedder.calls.clear()

    other_model = test_settings.model_copy(update={"EMBEDDING_MODEL": "altro/modello"})
    b = await create_document(session_factory, tmp_path, many_chunk_pdf(3), user.id, filename="b.pdf")
    await _ingest(b, test_settings=other_model, **kwargs)
    assert len(fake_embedder.embedded_texts) == 3                       # cache miss: modello diverso




async def test_indexed_document_records_the_embedding_model_and_chunks_carry_the_user_id(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    doc = await create_document(session_factory, tmp_path, many_chunk_pdf(3), user.id)
    events = await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                           fake_embedder=fake_embedder, test_settings=test_settings)
    final = await get_document(session_factory, doc.id)
    assert final.embedding_model == "test/fake-8"
    assert events[-1]["document"]["embedding_model"] == "test/fake-8"

    points, _ = await qdrant_store.client.scroll(qdrant_store.collection, with_payload=True, limit=20)
    assert points and all(p.payload["user_id"] == user.id for p in points)  # la ricerca isola per utente


async def test_failed_ingestion_does_not_record_an_embedding_model(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    fake_embedder.error = EmbeddingError("modello non caricabile")
    doc = await create_document(session_factory, tmp_path, many_chunk_pdf(2), user.id)
    await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                  fake_embedder=fake_embedder, test_settings=test_settings)
    assert (await get_document(session_factory, doc.id)).embedding_model is None


async def test_cache_key_uses_the_embedder_namespace_so_prefix_or_model_changes_never_reuse_vectors(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    kwargs = dict(session_factory=session_factory, qdrant_store=qdrant_store, test_settings=test_settings)
    fake_embedder.cache_namespace = "modello-A|prefisso-1"
    a = await create_document(session_factory, tmp_path, many_chunk_pdf(3), user.id)
    await _ingest(a, fake_embedder=fake_embedder, **kwargs)
    assert len(fake_embedder.embedded_texts) == 3

    fake_embedder.calls.clear()
    b = await create_document(session_factory, tmp_path, many_chunk_pdf(3), user.id, filename="b.pdf")
    await _ingest(b, fake_embedder=fake_embedder, **kwargs)
    assert fake_embedder.embedded_texts == []                      # stesso namespace: tutto dalla cache

    fake_embedder.cache_namespace = "modello-A|prefisso-2"          # cambia il prefisso documento
    c = await create_document(session_factory, tmp_path, many_chunk_pdf(3), user.id, filename="c.pdf")
    await _ingest(c, fake_embedder=fake_embedder, **kwargs)
    assert len(fake_embedder.embedded_texts) == 3                  # namespace diverso: si ricalcola


async def test_mark_stale_documents_only_touches_indexed_documents_of_other_models(
    tmp_path, user, session_factory
):
    from app.services.ingestion import STALE_DETAIL, mark_stale_documents

    plan = [("indexed", None), ("indexed", "gemini/gemini-embedding-2"), ("indexed", "test/fake-8"),
            ("failed", None), ("ocr_error", "altro"), ("processing", None)]
    docs = [await create_document(session_factory, tmp_path, make_pdf([[f"documento {i} di prova"]]), user.id,
                                  status=st, embedding_model=model)
            for i, (st, model) in enumerate(plan)]

    assert await mark_stale_documents(session_factory, "test/fake-8") == 2

    after = [await get_document(session_factory, d.id) for d in docs]
    assert [d.status for d in after] == ["stale", "stale", "indexed", "failed", "ocr_error", "processing"]
    assert after[0].status_detail == STALE_DETAIL == after[1].status_detail
    assert "reindex" in STALE_DETAIL
    assert after[2].status_detail is None                            # già col modello giusto: intatto
    assert await mark_stale_documents(session_factory, "test/fake-8") == 0   # idempotente


async def test_reingesting_a_stale_document_makes_it_indexed_with_the_current_model(
    tmp_path, user, session_factory, qdrant_store, fake_embedder, test_settings
):
    doc = await create_document(session_factory, tmp_path, many_chunk_pdf(3), user.id,
                                status="stale", embedding_model="vecchio/modello", status_detail="obsoleto")
    await _ingest(doc, session_factory=session_factory, qdrant_store=qdrant_store,
                  fake_embedder=fake_embedder, test_settings=test_settings)
    final = await get_document(session_factory, doc.id)
    assert (final.status, final.embedding_model, final.status_detail) == ("indexed", "test/fake-8", None)
    assert await qdrant_store.count_document_chunks(doc.id) == 3
