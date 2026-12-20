"""Fixture condivise dai test della memoria operativa (Fase 6): database separato su file temporaneo."""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest_asyncio

from app.memory_db import init_memory_db, make_memory_engine, make_memory_session_factory

MAX_ITEMS = 5
MAX_CHARS = 120


@pytest_asyncio.fixture
async def memory_engine(tmp_path):
    engine = make_memory_engine(f"sqlite+aiosqlite:///{tmp_path / 'users_memory.db'}")
    await init_memory_db(engine)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def memory_factory(memory_engine):
    return make_memory_session_factory(memory_engine)


@pytest_asyncio.fixture
async def memory_api(memory_factory, monkeypatch):
    """Client HTTP sull'app reale con il database della memoria di test e limiti piccoli."""
    from app.api import memory as memory_api_module
    from app.core.config import Settings
    from app.core.dependencies import require_auth
    from app.main import app
    from app.memory_db import get_memory_session

    settings = Settings(USER_MEMORY_MAX_ITEMS=MAX_ITEMS, USER_MEMORY_MAX_ITEM_CHARS=MAX_CHARS)
    state = {"user": "tester"}

    async def override_session():
        async with memory_factory() as session:
            yield session

    app.dependency_overrides[get_memory_session] = override_session
    app.dependency_overrides[require_auth] = lambda: state["user"]
    monkeypatch.setattr(memory_api_module, "get_settings", lambda: settings)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield SimpleNamespace(client=client, state=state, factory=memory_factory, settings=settings)
    app.dependency_overrides.clear()
