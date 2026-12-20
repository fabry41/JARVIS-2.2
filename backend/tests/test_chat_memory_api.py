"""GET/PUT /chats/{id}/memory e fonti nei messaggi di GET /chats/{id}."""
import json

import pytest
from sqlalchemy import select

from app.models import database_models as dm
from app.services.context import dump_sources, sources_from_hits
from tests.phase2_support import (  # noqa: F401
    api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings,
)
from tests.test_context import hit

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _settings(monkeypatch, test_settings):
    from app.api import chats as chats_api
    test_settings.MEMORY_MAX_CHARS = 600
    monkeypatch.setattr(chats_api, "get_settings", lambda: test_settings)


async def make_chat(api, username="tester", memory=None, title="Chat"):
    async with api.factory() as s:
        user = (await s.execute(select(dm.User).where(dm.User.username == username))).scalars().one()
        chat = dm.ChatSession(user_id=user.id, title=title)
        if memory is not None:
            chat.session_memory = memory
        s.add(chat)
        await s.commit()
        await s.refresh(chat)
        return chat


async def stored_memory(api, chat_id):
    async with api.factory() as s:
        return (await s.get(dm.ChatSession, chat_id)).session_memory


async def test_get_memory_of_a_new_chat_is_empty(api):
    chat = await make_chat(api)
    body = (await api.client.get(f"/chats/{chat.id}/memory")).json()
    assert body["chat_id"] == chat.id and body["max_chars"] == 600
    assert body["memory"] == {"obiettivo": "", "decisioni": [], "vincoli": [], "fatti": [], "da_fare": []}
    assert body["size_chars"] == len(json.dumps(body["memory"], ensure_ascii=False, separators=(",", ":")))


async def test_put_then_get_roundtrip_and_persistence(api):
    chat = await make_chat(api)
    payload = {"memory": {"obiettivo": "RAG", "decisioni": ["fastembed", "  fastembed ", ""], "vincoli": ["porta 8000"]}}
    put = await api.client.put(f"/chats/{chat.id}/memory", json=payload)
    assert put.status_code == 200 and put.json()["memory"]["decisioni"] == ["fastembed"]
    got = (await api.client.get(f"/chats/{chat.id}/memory")).json()
    assert got["memory"]["obiettivo"] == "RAG" and got["memory"]["vincoli"] == ["porta 8000"]
    assert json.loads(await stored_memory(api, chat.id))["decisioni"] == ["fastembed"]


async def test_put_replaces_the_whole_memory(api):
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/memory", json={"memory": {"fatti": ["a"], "da_fare": ["b"]}})
    await api.client.put(f"/chats/{chat.id}/memory", json={"memory": {"fatti": ["c"]}})
    got = (await api.client.get(f"/chats/{chat.id}/memory")).json()["memory"]
    assert got["fatti"] == ["c"] and got["da_fare"] == []


async def test_put_rejects_invalid_memory_and_keeps_the_old_one(api):
    chat = await make_chat(api)
    await api.client.put(f"/chats/{chat.id}/memory", json={"memory": {"fatti": ["originale"]}})
    for bad in ({"sezione_inventata": ["x"]}, {"fatti": "non lista"}, {"fatti": ["x" * 401]}):
        assert (await api.client.put(f"/chats/{chat.id}/memory", json={"memory": bad})).status_code == 422
    assert (await api.client.put(f"/chats/{chat.id}/memory", json={})).status_code == 422
    assert (await api.client.get(f"/chats/{chat.id}/memory")).json()["memory"]["fatti"] == ["originale"]


async def test_put_enforces_the_total_size_limit_with_a_clear_message(api):
    chat = await make_chat(api)
    big = {"memory": {"fatti": [f"voce numero {i} " + "y" * 60 for i in range(10)]}}      # > 600 caratteri
    resp = await api.client.put(f"/chats/{chat.id}/memory", json=big)
    assert resp.status_code == 422 and "massimo è 600" in resp.json()["message"]
    ok = {"memory": {"fatti": ["breve"]}}
    assert (await api.client.put(f"/chats/{chat.id}/memory", json=ok)).status_code == 200


async def test_memory_of_unknown_or_foreign_chats_is_404(api):
    assert (await api.client.get("/chats/non-esiste/memory")).status_code == 404
    assert (await api.client.put("/chats/non-esiste/memory", json={"memory": {}})).status_code == 404
    foreign = await make_chat(api, username="altro")
    assert (await api.client.get(f"/chats/{foreign.id}/memory")).status_code == 404
    assert (await api.client.put(f"/chats/{foreign.id}/memory", json={"memory": {"fatti": ["x"]}})).status_code == 404
    assert json.loads(await stored_memory(api, foreign.id)) == {}


async def test_broken_stored_blob_is_served_as_empty_memory(api):
    chat = await make_chat(api, memory="{rovinato")
    resp = await api.client.get(f"/chats/{chat.id}/memory")
    assert resp.status_code == 200 and resp.json()["memory"]["decisioni"] == []


async def test_editing_the_memory_does_not_reorder_the_chat_list(api):
    first = await make_chat(api, title="Prima")
    second = await make_chat(api, title="Seconda")
    before = [c["id"] for c in (await api.client.get("/chats")).json()]
    await api.client.put(f"/chats/{first.id}/memory", json={"memory": {"fatti": ["x"]}})
    after = [c["id"] for c in (await api.client.get("/chats")).json()]
    assert before == after


async def test_get_chat_returns_saved_sources_on_assistant_messages_only(api):
    chat = await make_chat(api)
    async with api.factory() as s:
        s.add(dm.ChatMessage(chat_id=chat.id, role="user", content="domanda"))
        s.add(dm.ChatMessage(chat_id=chat.id, role="assistant", content="risposta [1]",
                             sources=dump_sources(sources_from_hits([hit(1, "testo fonte")]))))
        s.add(dm.ChatMessage(chat_id=chat.id, role="assistant", content="vecchia", sources="{rovinato"))
        await s.commit()
    msgs = (await api.client.get(f"/chats/{chat.id}")).json()["messages"]
    by_content = {m["content"]: m for m in msgs}
    assert by_content["domanda"]["sources"] is None and by_content["vecchia"]["sources"] is None
    src = by_content["risposta [1]"]["sources"]
    assert src[0]["n"] == 1 and src[0]["filename"] == "f1.pdf" and src[0]["text"] == "testo fonte"
