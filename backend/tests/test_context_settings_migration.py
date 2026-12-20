"""Impostazioni del contesto e migrazione della colonna chat_messages.sources."""
import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.database import COLUMN_MIGRATIONS, apply_schema_migrations

pytestmark = pytest.mark.asyncio

FIELDS = ("CONTEXT_LAST_MESSAGES", "CONTEXT_HISTORY_MAX_CHARS", "CONTEXT_DOC_TOP_K", "MEMORY_MAX_CHARS")


async def test_context_settings_have_sane_defaults():
    s = Settings(EMBEDDING_DIM=None)
    assert (s.CONTEXT_LAST_MESSAGES, s.CONTEXT_DOC_TOP_K, s.MEMORY_MAX_CHARS) == (30, 15, 6000)
    assert s.CONTEXT_HISTORY_MAX_CHARS == 60000


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("bad", [0, -1])
async def test_context_settings_must_be_positive(field, bad):
    with pytest.raises(ValidationError):
        Settings(EMBEDDING_DIM=None, **{field: bad})
    assert getattr(Settings(EMBEDDING_DIM=None, **{field: 1}), field) == 1


async def test_sources_column_is_in_the_migration_list():
    assert ("chat_messages", "sources", "TEXT") in COLUMN_MIGRATIONS
    assert any(t == "chat_sessions" and c == "session_memory" for t, c, _ in COLUMN_MIGRATIONS)


async def test_migration_adds_sources_to_an_old_chat_messages_table_without_losing_rows(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE chat_messages (id VARCHAR PRIMARY KEY, chat_id VARCHAR, role VARCHAR, content TEXT, created_at DATETIME)"))
        await conn.execute(text("INSERT INTO chat_messages VALUES ('m1','c1','user','ciao','2026-01-01')"))
        added = await apply_schema_migrations(conn)
        assert "chat_messages.sources" in added
        row = (await conn.execute(text("SELECT content, sources FROM chat_messages"))).one()
        assert tuple(row) == ("ciao", None)
        assert "chat_messages.sources" not in await apply_schema_migrations(conn)      # idempotente
    await engine.dispose()


@pytest.mark.parametrize("field", ["SEARCH_MIN_SIMILARITY", "SEARCH_RELATIVE_MARGIN"])
@pytest.mark.parametrize("bad", [-0.1, 1.5])
async def test_similarity_settings_must_be_between_0_and_1(field, bad):
    with pytest.raises(ValidationError, match=field):
        Settings(EMBEDDING_DIM=None, **{field: bad})
    assert Settings(EMBEDDING_DIM=None, **{field: 0.5}).__getattribute__(field) == 0.5


async def test_relative_margin_default():
    assert Settings(EMBEDDING_DIM=None).SEARCH_RELATIVE_MARGIN == 0.06
