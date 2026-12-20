"""
Fixture condivise per la suite di test di JARVIS 2.2.

Ogni test riceve un database SQLite in-memory isolato: nessun test
scrive mai su backend/data/jarvis.db.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel

import app.database as database_module
from app.main import app


@pytest.fixture(autouse=True)
def _no_real_decision_calls(tmp_path, monkeypatch):
    """Nessun test chiama Google: niente chiave dall'ambiente (nel container arriva dal .env) e registro in cartella temporanea."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("DECISION_LOG_FILE", str(tmp_path / "decision-test" / "events.jsonl"))


@pytest.fixture(autouse=True)
def _isolated_snapshot_dir(tmp_path, monkeypatch):
    """Gli snapshot di ogni test stanno in una cartella temporanea: mai in backend/data/snapshots."""
    monkeypatch.setenv("SNAPSHOT_DIR", str(tmp_path / "snapshots-test"))
    monkeypatch.setenv("DIGEST_DIR", str(tmp_path / "digests-test"))


@pytest_asyncio.fixture
async def test_engine():
    """Crea un engine SQLite in-memory isolato, con tutte le tabelle già create."""
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        from app.models import database_models  # noqa: F401  (registra i modelli nel metadata)

        await conn.run_sync(SQLModel.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def override_get_session(test_engine):
    """Sovrascrive la dependency get_session dell'app per usare il DB in-memory di test."""
    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def _get_session_override() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[database_module.get_session] = _get_session_override
    yield
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def client(override_get_session) -> AsyncGenerator[AsyncClient, None]:
    """Client HTTP asincrono che interroga l'app FastAPI in-process (nessun server reale, niente lifespan)."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac
