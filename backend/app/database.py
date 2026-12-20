"""
Setup del database SQLite di JARVIS 2.2 tramite SQLModel + SQLAlchemy async.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlmodel import SQLModel

from app.core.config import get_settings
from app.core.logging_config import get_logger

logger = get_logger("database")

settings = get_settings()
settings.ensure_runtime_directories()

_connect_args: dict = {}
if settings.DATABASE_URL.startswith("sqlite"):
    _connect_args = {"check_same_thread": False}

engine: AsyncEngine = create_async_engine(
    settings.DATABASE_URL,
    echo=(settings.ENVIRONMENT == "development" and settings.LOG_LEVEL == "DEBUG"),
    connect_args=_connect_args,
)

_async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)

# Alias pubblico: i task in background (es. ingestione documenti) non possono usare la
# sessione legata alla richiesta HTTP e devono aprire la propria.
async_session_factory = _async_session_factory


# Migrazioni additive di colonne per tabelle create da versioni precedenti.
# SQLModel.metadata.create_all crea solo le tabelle mancanti: non aggiunge colonne
# a tabelle già esistenti. Ogni voce è (tabella, colonna, definizione SQL).
# Regola: solo colonne NULLABLE oppure NOT NULL con DEFAULT costante (vincolo SQLite).
COLUMN_MIGRATIONS: list[tuple[str, str, str]] = [
    ("chat_sessions", "session_memory", "TEXT NOT NULL DEFAULT '{}'"),
    ("documents", "embedding_model", "VARCHAR(255)"),
    ("chat_messages", "sources", "TEXT"),
    ("chat_messages", "activity", "TEXT"),
    ("chat_sessions", "memory_message_count", "INTEGER NOT NULL DEFAULT 0"),
    ("chat_sessions", "memory_last_status", "VARCHAR(32)"),
    ("chat_sessions", "memory_last_detail", "VARCHAR(500)"),
    ("chat_sessions", "memory_last_at", "DATETIME"),
    ("chat_sessions", "memory_failures", "INTEGER NOT NULL DEFAULT 0"),
    ("chat_sessions", "selected_doc_ids", "TEXT"),
    ("documents", "analysis", "TEXT"),
    ("documents", "analysis_model", "VARCHAR(255)"),
    ("documents", "analysis_at", "DATETIME"),
    ("documents", "ingest_mode", "VARCHAR(16) NOT NULL DEFAULT 'standard'"),
    ("document_layers", "coverage", "TEXT"),
    ("analysis_cache", "coverage", "TEXT"),
    ("chat_messages", "images", "TEXT"),
    ("chat_messages", "image_model", "VARCHAR(255)"),
    ("documents", "source_kind", "VARCHAR(16)"),
    ("documents", "source_path", "VARCHAR(1024)"),
    ("documents", "source_mtime_ns", "BIGINT"),
]


async def apply_schema_migrations(conn: AsyncConnection) -> list[str]:
    """
    Aggiunge le colonne mancanti elencate in COLUMN_MIGRATIONS (idempotente).

    Restituisce l'elenco delle colonne aggiunte nel formato "tabella.colonna".
    Su database non-SQLite non fa nulla: lì serve un tool di migrazione dedicato.
    """
    if conn.dialect.name != "sqlite":
        logger.warning(
            "Migrazioni leggere supportate solo su SQLite (dialetto attuale: %s).",
            conn.dialect.name,
        )
        return []

    added: list[str] = []
    for table, column, ddl in COLUMN_MIGRATIONS:
        result = await conn.execute(text(f"PRAGMA table_info({table})"))
        existing_columns = {row[1] for row in result.fetchall()}
        if not existing_columns:
            # La tabella non esiste: create_all l'avrebbe creata con lo schema corrente.
            continue
        if column in existing_columns:
            continue
        await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
        added.append(f"{table}.{column}")
        logger.info("Migrazione DB: aggiunta colonna %s.%s", table, column)
    return added


async def init_db() -> None:
    """Crea le tabelle mancanti e applica le migrazioni additive di colonne."""
    from app.models import database_models  # noqa: F401  (registra i modelli nel metadata)

    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
        await apply_schema_migrations(conn)
    logger.info("Database inizializzato correttamente (%s)", settings.DATABASE_URL)


async def close_db() -> None:
    """Chiude in modo pulito il pool di connessioni al database allo shutdown."""
    await engine.dispose()
    logger.info("Connessioni al database chiuse.")


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Dependency FastAPI: fornisce una AsyncSession per richiesta, con rollback su errore."""
    async with _async_session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
