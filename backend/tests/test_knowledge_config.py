"""Impostazioni del grafo (Fase 7.1) e cablaggio nell'app."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_defaults_are_the_documented_ones():
    s = Settings(_env_file=None)
    assert s.KNOWLEDGE_ENABLED is True
    assert s.KNOWLEDGE_DATABASE_URL == "sqlite+aiosqlite:///./data/knowledge_graph.db"
    assert (s.KG_EXTRACT_MODEL, s.KG_SEGMENT_CHARS, s.KG_EXTRACT_CONCURRENCY, s.KG_MAX_CONCURRENT_JOBS) == ("jarvis-worker", 6000, 2, 1)
    assert (s.KG_MAX_SEGMENTS_PER_SOURCE, s.KG_MAX_FAILED_RATIO, s.KG_CACHE_MAX_ENTRIES) == (400, 0.25, 20000)


@pytest.mark.parametrize("name", [
    "KG_EXTRACT_TIMEOUT_S", "KG_EXTRACT_MAX_OUTPUT_TOKENS", "KG_EXTRACT_CONCURRENCY", "KG_SEGMENT_CHARS",
    "KG_MAX_SEGMENTS_PER_SOURCE", "KG_MAX_ENTITIES_PER_SEGMENT", "KG_MAX_RELATIONS_PER_SEGMENT",
    "KG_MAX_CONCURRENT_JOBS", "KG_CACHE_MAX_ENTRIES", "KG_WORKSPACE_MAX_FILES", "KG_WORKSPACE_MAX_FILE_BYTES",
    "KG_WORKSPACE_MAX_DEPTH",
])
def test_integer_settings_must_be_at_least_one(name):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{name: 0})


def test_workspace_defaults():
    s = Settings(_env_file=None)
    assert (s.KG_WORKSPACE_MAX_FILES, s.KG_WORKSPACE_MAX_FILE_BYTES, s.KG_WORKSPACE_MAX_DEPTH) == (200, 300000, 12)


@pytest.mark.parametrize("value", [-0.1, 1.1])
def test_failed_ratio_must_be_between_zero_and_one(value):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, KG_MAX_FAILED_RATIO=value)


def test_graph_router_and_lifecycle_are_wired_into_the_app():
    from app.main import app

    paths = {route.path for route in app.routes}
    for path in ("/knowledge/status", "/knowledge/estimate", "/knowledge/index", "/knowledge/sources",
                 "/knowledge/sources/{source_id}", "/knowledge/sources/{source_id}/cancel", "/knowledge/entities"):
        assert path in paths, path


def test_knowledge_tables_live_in_their_own_metadata():
    from sqlmodel import SQLModel

    from app.models.knowledge_models import KnowledgeBase

    assert {"kg_sources", "kg_segments", "kg_entities", "kg_entity_mentions", "kg_relations", "kg_relation_mentions", "kg_cache"} == set(KnowledgeBase.metadata.tables)
    assert not any(t.startswith("kg_") for t in SQLModel.metadata.tables)


async def test_init_is_idempotent_and_creates_the_file(tmp_path):
    from app.knowledge_db import init_knowledge_db, make_knowledge_engine

    target = tmp_path / "sub" / "knowledge_graph.db"
    engine = make_knowledge_engine(f"sqlite+aiosqlite:///{target}")
    try:
        await init_knowledge_db(engine)
        await init_knowledge_db(engine)
        assert target.exists()
    finally:
        await engine.dispose()


# ------------------------------------------------------------------------------------------- lifespan

import asyncio  # noqa: E402

from qdrant_client import AsyncQdrantClient  # noqa: E402

from app.core.ws_log_broadcaster import broadcaster  # noqa: E402
from app.services.qdrant_store import QdrantStore  # noqa: E402


@pytest.fixture
def lifespan_env(monkeypatch):
    """Lifespan ermetico: niente DB veri, niente download, niente rete; registra le chiamate del grafo."""
    from app import main

    calls: list[str] = []

    async def noop(*a, **k):
        return 0

    class _Embedder:
        async def warmup(self) -> None:
            return None

    async def init_knowledge() -> None:
        calls.append("init_knowledge")

    async def recover(factory) -> int:
        calls.append("recover")
        assert factory is main.knowledge_session_factory
        return 2

    async def shutdown_jobs() -> None:
        calls.append("shutdown_jobs")

    async def close_knowledge() -> None:
        calls.append("close_knowledge")

    client = AsyncQdrantClient(":memory:")
    monkeypatch.setattr(broadcaster, "_queue", asyncio.Queue(maxsize=500))
    for name in ("init_db", "close_db", "init_memory_db", "close_memory_db", "fail_interrupted_documents", "mark_stale_documents"):
        monkeypatch.setattr(main, name, noop)
    monkeypatch.setattr(main, "get_embedder", lambda: _Embedder())
    monkeypatch.setattr(main, "get_reranker", lambda: None)
    monkeypatch.setattr(main, "get_qdrant_store", lambda: QdrantStore(client, "kg_lifespan", 4))
    monkeypatch.setattr(main, "init_knowledge_db", init_knowledge)
    monkeypatch.setattr(main.kg_indexer, "recover_interrupted", recover)
    monkeypatch.setattr(main.kg_indexer, "shutdown_jobs", shutdown_jobs)
    monkeypatch.setattr(main, "close_knowledge_db", close_knowledge)
    yield SimpleNamespace(main=main, calls=calls)


from types import SimpleNamespace  # noqa: E402


async def test_lifespan_initializes_recovers_and_shuts_down_the_graph(lifespan_env):
    async with lifespan_env.main.lifespan(lifespan_env.main.app):
        assert lifespan_env.calls == ["init_knowledge", "recover"]
    assert lifespan_env.calls == ["init_knowledge", "recover", "shutdown_jobs", "close_knowledge"]


async def test_lifespan_starts_even_if_the_graph_database_fails(lifespan_env, monkeypatch):
    async def broken() -> None:
        raise RuntimeError("disco di sola lettura")

    monkeypatch.setattr(lifespan_env.main, "init_knowledge_db", broken)
    async with lifespan_env.main.lifespan(lifespan_env.main.app):
        assert lifespan_env.calls == []  # nessun recover su un database non inizializzato


async def test_lifespan_skips_the_graph_when_disabled(lifespan_env, monkeypatch):
    monkeypatch.setattr(lifespan_env.main.settings, "KNOWLEDGE_ENABLED", False)
    async with lifespan_env.main.lifespan(lifespan_env.main.app):
        assert lifespan_env.calls == []
