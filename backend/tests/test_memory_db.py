"""Database separato della memoria (Fase 6): creazione, idempotenza, impostazioni, registrazione nell'app."""
import pytest
from pydantic import ValidationError
from sqlalchemy import inspect

from app.core.config import Settings
from app.memory_db import init_memory_db, make_memory_engine


async def test_init_creates_missing_folder_and_tables_and_is_idempotent(tmp_path):
    path = tmp_path / "nuova" / "cartella" / "users_memory.db"
    engine = make_memory_engine(f"sqlite+aiosqlite:///{path}")
    try:
        await init_memory_db(engine)
        await init_memory_db(engine)
        assert path.is_file()
        async with engine.connect() as conn:
            tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
        assert tables == {"memory_items", "memory_events", "reflection_state"}
    finally:
        await engine.dispose()


def test_memory_settings_defaults_and_validation(monkeypatch):
    for name in ("USER_MEMORY_DATABASE_URL", "USER_MEMORY_MAX_ITEMS", "USER_MEMORY_MAX_ITEM_CHARS"):
        monkeypatch.delenv(name, raising=False)
    s = Settings(_env_file=None)
    assert s.USER_MEMORY_DATABASE_URL == "sqlite+aiosqlite:///./data/users_memory.db"
    assert (s.USER_MEMORY_MAX_ITEMS, s.USER_MEMORY_MAX_ITEM_CHARS) == (300, 500)
    for field in ("USER_MEMORY_MAX_ITEMS", "USER_MEMORY_MAX_ITEM_CHARS"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **{field: 0})


def test_memory_router_is_registered_in_the_app():
    from app.main import app

    paths = {(m, r.path) for r in app.routes if hasattr(r, "methods") for m in r.methods}
    for expected in (("GET", "/memory"), ("POST", "/memory"), ("GET", "/memory/events"), ("PUT", "/memory/{item_id}"),
                     ("DELETE", "/memory/{item_id}"), ("POST", "/memory/{item_id}/approve"), ("POST", "/memory/{item_id}/reject")):
        assert expected in paths


async def test_lifespan_initialises_the_memory_database(monkeypatch, tmp_path):
    """Il lifespan chiama init_memory_db: se fallisce, JARVIS parte comunque (errore solo nel log)."""
    import app.main as main

    calls = []

    async def fake_init():
        calls.append("init")
        raise RuntimeError("disco pieno")

    async def noop(*a, **k):
        return None

    monkeypatch.setattr(main, "init_memory_db", fake_init)
    monkeypatch.setattr(main, "init_db", noop)
    monkeypatch.setattr(main, "fail_interrupted_documents", noop)
    monkeypatch.setattr(main, "mark_stale_documents", noop)
    monkeypatch.setattr(main, "bootstrap_qdrant", noop)
    monkeypatch.setattr(main, "close_memory_db", noop)
    monkeypatch.setattr(main, "close_db", noop)
    monkeypatch.setattr(main, "shutdown_qdrant_store", noop)
    monkeypatch.setattr(main, "shutdown_tool_runtime", noop)
    monkeypatch.setattr(main.agent, "shutdown_agent_runs", noop)
    monkeypatch.setattr(main, "get_tool_runtime", lambda: None)

    class FakeEmbedder:
        async def warmup(self): return None

    monkeypatch.setattr(main, "get_embedder", lambda: FakeEmbedder())
    monkeypatch.setattr(main, "get_reranker", lambda: None)
    async with main.lifespan(main.app):
        pass
    assert calls == ["init"]
