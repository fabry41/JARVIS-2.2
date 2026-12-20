"""Test della cache persistente degli embedding (app/services/embedding_cache.py)."""
import pytest

from app.services.embedding_cache import get_cached, put_cached, text_key
from tests.phase2_support import db_engine, session_factory  # noqa: F401

pytestmark = pytest.mark.asyncio


async def test_text_key_depends_on_model_dim_and_text_and_is_stable():
    base = text_key("m", 8, "ciao")
    assert base == text_key("m", 8, "ciao") and len(base) == 64
    assert base != text_key("altro", 8, "ciao")
    assert base != text_key("m", 16, "ciao")
    assert base != text_key("m", 8, "ciao ")
    assert text_key("a", 12, "x") != text_key("a1", 2, "x")      # il separatore evita ambiguità


async def test_put_then_get_roundtrips_vectors_as_float32(session_factory):
    vec = [0.1, -0.25, 3.5, 0.0, 1e-3, -7.0, 0.333333, 2.0]
    await put_cached(session_factory, {"k1": vec}, model="m", dim=8)
    got = await get_cached(session_factory, ["k1", "assente"], dim=8)
    assert list(got) == ["k1"]
    assert got["k1"] == pytest.approx(vec, rel=1e-6)


async def test_put_does_not_overwrite_existing_key_and_is_idempotent(session_factory):
    await put_cached(session_factory, {"k": [1.0] * 4}, model="m", dim=4)
    await put_cached(session_factory, {"k": [9.0] * 4}, model="m", dim=4)
    assert (await get_cached(session_factory, ["k"], dim=4))["k"] == [1.0] * 4


async def test_get_ignores_entries_with_a_different_dimension(session_factory):
    await put_cached(session_factory, {"k": [1.0] * 4}, model="m", dim=4)
    assert await get_cached(session_factory, ["k"], dim=8) == {}


async def test_put_skips_vectors_whose_length_does_not_match_dim(session_factory):
    await put_cached(session_factory, {"ok": [1.0] * 4, "storto": [1.0] * 3}, model="m", dim=4)
    assert list(await get_cached(session_factory, ["ok", "storto"], dim=4)) == ["ok"]


async def test_get_and_put_handle_more_keys_than_a_single_sql_batch(session_factory):
    entries = {f"k{i}": [float(i)] * 4 for i in range(1234)}
    await put_cached(session_factory, entries, model="m", dim=4)
    got = await get_cached(session_factory, list(entries), dim=4)
    assert len(got) == 1234 and got["k1000"] == [1000.0] * 4


async def test_empty_inputs_are_noops(session_factory):
    await put_cached(session_factory, {}, model="m", dim=4)
    assert await get_cached(session_factory, [], dim=4) == {}
