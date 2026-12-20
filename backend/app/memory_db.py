"""
Database SQLite separato della memoria operativa di JARVIS (Fase 6): `users_memory.db`.

È un database a parte, con il proprio engine e la propria `MetaData`: i modelli di questo file NON
finiscono in `SQLModel.metadata`, quindi `init_db()` del database principale non li crea e i backup
o il ripristino della memoria si possono fare da soli (un solo file in `data/`).
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings
from app.core.logging_config import get_logger
from app.models.memory_models import MemoryBase

logger = get_logger("memory_db")

settings = get_settings()


def make_memory_engine(url: str) -> AsyncEngine:
    """Engine async per il database della memoria (usato anche dai test con un file temporaneo)."""
    connect_args: dict = {"check_same_thread": False} if url.startswith("sqlite") else {}
    return create_async_engine(url, connect_args=connect_args)


def make_memory_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)


def _sqlite_file(url: str) -> Path | None:
    if not url.startswith("sqlite"):
        return None
    raw = url.split("///", 1)[-1]
    return Path(raw) if raw and raw != ":memory:" else None


memory_engine: AsyncEngine = make_memory_engine(settings.USER_MEMORY_DATABASE_URL)
memory_session_factory = make_memory_session_factory(memory_engine)


# Migrazioni additive per database creati da versioni precedenti (stessa regola di app/database.py: solo colonne
# NULLABLE oppure NOT NULL con DEFAULT costante). Ogni voce è (tabella, colonna, definizione SQL).
MEMORY_COLUMN_MIGRATIONS: list[tuple[str, str, str]] = [
    ("memory_items", "supersedes_id", "VARCHAR(36)"),  # Fase 6.2: proposte sostitutive del Reflection Worker
]


async def apply_memory_migrations(conn: AsyncConnection) -> list[str]:
    """Aggiunge le colonne mancanti di MEMORY_COLUMN_MIGRATIONS (idempotente). Restituisce «tabella.colonna» aggiunte."""
    if conn.dialect.name != "sqlite":
        logger.warning("Migrazioni leggere della memoria supportate solo su SQLite (dialetto: %s).", conn.dialect.name)
        return []
    added: list[str] = []
    for table, column, ddl in MEMORY_COLUMN_MIGRATIONS:
        existing = {row[1] for row in (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()}
        if not existing or column in existing:
            continue
        await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
        added.append(f"{table}.{column}")
        logger.info("Migrazione DB memoria: aggiunta colonna %s.%s", table, column)
    return added


async def init_memory_db(engine: AsyncEngine | None = None) -> None:
    """Crea la cartella e le tabelle mancanti e applica le migrazioni additive (idempotente)."""
    target = engine or memory_engine
    path = _sqlite_file(str(target.url)) if target.url.drivername.startswith("sqlite") else None
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
    async with target.begin() as conn:
        await conn.run_sync(MemoryBase.metadata.create_all)
        await apply_memory_migrations(conn)
    logger.info("Database della memoria inizializzato (%s)", target.url.render_as_string(hide_password=True))


async def close_memory_db() -> None:
    await memory_engine.dispose()
    logger.info("Connessioni al database della memoria chiuse.")


async def get_memory_session() -> AsyncGenerator[AsyncSession, None]:
    """Dependency FastAPI: una AsyncSession sul database della memoria, con rollback su errore."""
    async with memory_session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


def get_memory_session_factory() -> async_sessionmaker[AsyncSession]:
    """Dependency FastAPI per i task in background (che non possono usare la sessione della richiesta)."""
    return memory_session_factory
