"""Test di modelli Fase 2 e migrazione additiva delle colonne (database.py)."""
import sqlite3

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlmodel import SQLModel

from app.database import apply_schema_migrations
from app.models import database_models as dm
from app.models.schemas import DocumentResponse

pytestmark = pytest.mark.asyncio


# Schema di chat_sessions come creato dalla Fase 1 (senza session_memory).
_PHASE1_CHAT_SESSIONS_DDL = """
CREATE TABLE chat_sessions (
    id VARCHAR NOT NULL PRIMARY KEY,
    user_id VARCHAR NOT NULL,
    title VARCHAR(255) NOT NULL,
    is_pinned BOOLEAN NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
)
"""


def _make_phase1_db(path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(_PHASE1_CHAT_SESSIONS_DDL)
    conn.execute(
        "INSERT INTO chat_sessions VALUES "
        "('c1', 'u1', 'Vecchia chat', 0, '2026-01-01 10:00:00', '2026-01-01 10:00:00')"
    )
    conn.commit()
    conn.close()


@pytest_asyncio.fixture
async def phase1_engine(tmp_path):
    db_file = tmp_path / "phase1.db"
    _make_phase1_db(db_file)
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def fresh_engine(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fresh.db'}")
    yield engine
    await engine.dispose()


# Colonne aggiunte a chat_sessions dal compattatore della memoria (Blocco 2.5).
DOCUMENT_ANALYSIS_COLUMNS = ["documents.analysis", "documents.analysis_model", "documents.analysis_at"]
DOCUMENT_VISION_COLUMNS = ["documents.ingest_mode"]  # Fase 4
DOCUMENT_WORKSPACE_COLUMNS = ["documents.source_kind", "documents.source_path", "documents.source_mtime_ns"]  # Studio: file del workspace

CHAT_COMPACTOR_COLUMNS = [
    "chat_sessions.memory_message_count",
    "chat_sessions.memory_last_status",
    "chat_sessions.memory_last_detail",
    "chat_sessions.memory_last_at",
    "chat_sessions.memory_failures",
    "chat_sessions.selected_doc_ids",
]


async def _columns(engine, table: str) -> set[str]:
    async with engine.connect() as conn:
        rows = (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()
    return {row[1] for row in rows}


async def test_migration_adds_session_memory_to_phase1_database(phase1_engine):
    assert "session_memory" not in await _columns(phase1_engine, "chat_sessions")

    async with phase1_engine.begin() as conn:
        added = await apply_schema_migrations(conn)
    assert added == ["chat_sessions.session_memory", *CHAT_COMPACTOR_COLUMNS]
    assert "session_memory" in await _columns(phase1_engine, "chat_sessions")

    # La riga esistente riceve il default '{}' (NOT NULL rispettato).
    async with phase1_engine.connect() as conn:
        value = (await conn.execute(text("SELECT session_memory FROM chat_sessions"))).scalar_one()
    assert value == "{}"


async def test_migration_is_idempotent(phase1_engine):
    async with phase1_engine.begin() as conn:
        assert await apply_schema_migrations(conn) == ["chat_sessions.session_memory", *CHAT_COMPACTOR_COLUMNS]
    async with phase1_engine.begin() as conn:
        assert await apply_schema_migrations(conn) == []


async def test_full_init_sequence_on_phase1_database_keeps_data(phase1_engine):
    """create_all (aggiunge solo 'documents') + migrazione, come in init_db()."""
    async with phase1_engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
        await apply_schema_migrations(conn)

    assert "documents" in {
        row[0]
        async for row in _table_names(phase1_engine)
    }
    assert "session_memory" in await _columns(phase1_engine, "chat_sessions")
    async with phase1_engine.connect() as conn:
        title = (await conn.execute(text("SELECT title FROM chat_sessions WHERE id='c1'"))).scalar_one()
    assert title == "Vecchia chat"


async def _table_names(engine):
    async with engine.connect() as conn:
        rows = (await conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))).fetchall()
    for row in rows:
        yield row


async def test_migration_noop_on_fresh_database(fresh_engine):
    async with fresh_engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
        assert await apply_schema_migrations(conn) == []


async def test_chat_session_defaults_to_empty_json_memory(fresh_engine):
    async with fresh_engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(fresh_engine, expire_on_commit=False) as session:
        user = dm.User(username="tester", hashed_password="x")
        session.add(user)
        await session.commit()
        chat = dm.ChatSession(user_id=user.id)
        session.add(chat)
        await session.commit()
        await session.refresh(chat)
        assert chat.session_memory == "{}"


async def test_document_model_defaults_and_response_schema(fresh_engine):
    async with fresh_engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(fresh_engine, expire_on_commit=False) as session:
        user = dm.User(username="tester", hashed_password="x")
        session.add(user)
        await session.commit()
        doc = dm.Document(
            user_id=user.id,
            filename="analisi1.pdf",
            stored_path="data/uploads/abc.pdf",
            content_hash="a" * 64,
            corso="Analisi 1",
            anno="2024/2025",
        )
        session.add(doc)
        await session.commit()
        await session.refresh(doc)

    assert doc.status == dm.DOC_STATUS_PROCESSING
    assert doc.doc_type == "altro"
    assert doc.chunk_count == 0
    assert doc.status in dm.DOC_STATUSES

    response = DocumentResponse.model_validate(doc)
    assert response.filename == "analisi1.pdf"
    assert response.anno == "2024/2025"
    assert response.professore is None


# Schema di `documents` come lo creava il Blocco 2.2 (modello cloud), senza embedding_model.
_PHASE2_CLOUD_DOCUMENTS_DDL = """
CREATE TABLE documents (
    id VARCHAR NOT NULL PRIMARY KEY, user_id VARCHAR NOT NULL, filename VARCHAR(255) NOT NULL,
    stored_path VARCHAR(512) NOT NULL, file_size INTEGER NOT NULL, mime_type VARCHAR(127) NOT NULL,
    content_hash VARCHAR(64) NOT NULL, doc_type VARCHAR(16) NOT NULL, corso VARCHAR(255),
    professore VARCHAR(255), anno VARCHAR(32), argomento VARCHAR(255), status VARCHAR(16) NOT NULL,
    status_detail VARCHAR(1000), page_count INTEGER NOT NULL, chunk_count INTEGER NOT NULL,
    created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
)
"""


def _make_cloud_phase2_db(path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(_PHASE1_CHAT_SESSIONS_DDL.replace("updated_at DATETIME NOT NULL", "updated_at DATETIME NOT NULL, session_memory TEXT NOT NULL DEFAULT '{}'"))
    conn.execute(_PHASE2_CLOUD_DOCUMENTS_DDL)
    now = "2026-09-30 20:00:00"
    rows = [("d1", "indexed", 16), ("d2", "failed", 0), ("d3", "indexed", 656)]
    for doc_id, status, chunks in rows:
        conn.execute(
            "INSERT INTO documents VALUES (?, 'u1', ?, '/x.pdf', 10, 'application/pdf', ?, 'appunti', 'analisi', "
            "NULL, NULL, NULL, ?, NULL, 8, ?, ?, ?)",
            (doc_id, f"{doc_id}.pdf", f"hash-{doc_id}", status, chunks, now, now),
        )
    conn.commit()
    conn.close()


async def test_migration_adds_embedding_model_to_a_cloud_era_documents_table(tmp_path):
    db_file = tmp_path / "cloud.db"
    _make_cloud_phase2_db(db_file)
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    try:
        assert "embedding_model" not in await _columns(engine, "documents")
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)
            added = await apply_schema_migrations(conn)
        assert added == ["documents.embedding_model", *CHAT_COMPACTOR_COLUMNS, *DOCUMENT_ANALYSIS_COLUMNS, *DOCUMENT_VISION_COLUMNS, *DOCUMENT_WORKSPACE_COLUMNS]
        assert "embedding_model" in await _columns(engine, "documents")
        async with engine.connect() as conn:
            rows = (await conn.execute(text("SELECT id, status, embedding_model FROM documents ORDER BY id"))).fetchall()
        assert [tuple(r) for r in rows] == [("d1", "indexed", None), ("d2", "failed", None), ("d3", "indexed", None)]
    finally:
        await engine.dispose()


async def test_documents_indexed_with_the_cloud_model_become_stale_after_migration(tmp_path):
    """Il percorso reale del passaggio a Gemma: migrazione colonna → avvio → documenti 'stale'."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.services.ingestion import mark_stale_documents

    db_file = tmp_path / "cloud2.db"
    _make_cloud_phase2_db(db_file)
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)
            await apply_schema_migrations(conn)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        assert await mark_stale_documents(factory, "google/embeddinggemma-300m") == 2   # d1 e d3
        async with factory() as session:
            statuses = {d.id: d.status for d in (await session.execute(
                __import__("sqlalchemy").select(dm.Document))).scalars()}
        assert statuses == {"d1": "stale", "d2": "failed", "d3": "stale"}              # il failed resta failed
    finally:
        await engine.dispose()
