"""
Database SQLite separato del grafo della conoscenza (Fase 7): `knowledge_graph.db`.

Stesso schema di `memory_db.py`: engine e `MetaData` propri, quindi `init_db()` del database principale non crea
queste tabelle e il grafo si può salvare, azzerare o ricostruire da solo (un solo file in `data/`).

Perché SQLite e non Qdrant o un file di grafo in memoria (NetworkX/JSON): il grafo di un singolo utente sta in
poche decine di MB, serve cancellare o reindicizzare UNA fonte in modo transazionale (cancellazione per `source_id`,
nessun nodo orfano) e non deve occupare RAM a riposo (16 GB condivisi con embedding, Qdrant e il resto). Gli
embedding delle entità per la ricerca semantica arrivano nel Blocco 7.3, in Qdrant.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings
from app.core.logging_config import get_logger
from app.models.knowledge_models import KnowledgeBase

logger = get_logger("knowledge_db")

settings = get_settings()


def make_knowledge_engine(url: str) -> AsyncEngine:
    """Engine async per il database del grafo (usato anche dai test con un file temporaneo)."""
    connect_args: dict = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine = create_async_engine(url, connect_args=connect_args)
    if url.startswith("sqlite"):
        # WAL: le letture dell'API (stato, avanzamento) non aspettano le scritture del job di indicizzazione.
        @event.listens_for(engine.sync_engine, "connect")
        def _pragmas(dbapi_connection, _record) -> None:  # pragma: no cover - eseguito dal driver
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
                cursor.execute("PRAGMA busy_timeout=15000")
            finally:
                cursor.close()

    return engine


def make_knowledge_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)


def _sqlite_file(url: str) -> Path | None:
    if not url.startswith("sqlite"):
        return None
    raw = url.split("///", 1)[-1]
    return Path(raw) if raw and raw != ":memory:" else None


knowledge_engine: AsyncEngine = make_knowledge_engine(settings.KNOWLEDGE_DATABASE_URL)
knowledge_session_factory = make_knowledge_session_factory(knowledge_engine)


# Migrazioni additive per database creati da versioni precedenti (stessa regola di app/database.py: solo colonne
# NULLABLE oppure NOT NULL con DEFAULT costante). Ogni voce è (tabella, colonna, definizione SQL).
KNOWLEDGE_COLUMN_MIGRATIONS: list[tuple[str, str, str]] = []


async def apply_knowledge_migrations(conn: AsyncConnection) -> list[str]:
    """Aggiunge le colonne mancanti di KNOWLEDGE_COLUMN_MIGRATIONS (idempotente). Restituisce «tabella.colonna»."""
    if conn.dialect.name != "sqlite":
        logger.warning("Migrazioni leggere del grafo supportate solo su SQLite (dialetto: %s).", conn.dialect.name)
        return []
    added: list[str] = []
    for table, column, ddl in KNOWLEDGE_COLUMN_MIGRATIONS:
        existing = {row[1] for row in (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()}
        if not existing or column in existing:
            continue
        await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
        added.append(f"{table}.{column}")
        logger.info("Migrazione DB grafo: aggiunta colonna %s.%s", table, column)
    return added


async def init_knowledge_db(engine: AsyncEngine | None = None) -> None:
    """Crea la cartella e le tabelle mancanti e applica le migrazioni additive (idempotente)."""
    target = engine or knowledge_engine
    path = _sqlite_file(str(target.url)) if target.url.drivername.startswith("sqlite") else None
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
    async with target.begin() as conn:
        await conn.run_sync(KnowledgeBase.metadata.create_all)
        await apply_knowledge_migrations(conn)
    logger.info("Database del grafo inizializzato (%s)", target.url.render_as_string(hide_password=True))


async def close_knowledge_db() -> None:
    await knowledge_engine.dispose()
    logger.info("Connessioni al database del grafo chiuse.")


async def get_knowledge_session() -> AsyncGenerator[AsyncSession, None]:
    """Dependency FastAPI: una AsyncSession sul database del grafo, con rollback su errore."""
    async with knowledge_session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


def get_knowledge_session_factory() -> async_sessionmaker[AsyncSession]:
    """Dependency FastAPI per i task in background (che non possono usare la sessione della richiesta)."""
    return knowledge_session_factory
