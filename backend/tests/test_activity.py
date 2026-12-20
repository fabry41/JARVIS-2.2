"""Attività della risposta salvata col messaggio (rotta + eventi dell'agente) e taglio della cronologia (modifica/rigenera)."""
import json

import pytest
from sqlalchemy import select

from app.models import database_models as dm
from app.services import activity
from tests.test_agent_api import (  # noqa: F401
    FakeLlm, ag, api, db_engine, fake_embedder, qdrant_store, session_factory, tc, test_settings,
)
from tests.test_auto_chat import au, auto  # noqa: F401
from tests.test_chat_memory_api import make_chat



ROUTE = {"stream": "agui", "route": "agent", "confidence": 0.9, "reasons": ["x"], "source": "heuristic", "suggested": None,
         "degraded_reason": None, "allowed_tools": ["a"], "scores": {"agent": 1}}


def ev(kind, seq, **kw):
    return {"event": kind, "run_id": "r", "seq": seq, **kw}


# ------------------------------------------------------------------------------------------- unità

def test_dump_keeps_route_and_actions_but_not_thoughts_or_final_text():
    raw = activity.dump_activity(ROUTE, [ev("reasoning", 1, content="ragiono"), ev("message", 2, content="ciao"), ev("action_success", 3, action_id="a")])
    data = activity.load_activity(raw)
    assert [e["event"] for e in data["events"]] == ["action_success"]
    assert data["route"] == {k: ROUTE[k] for k in ("stream", "route", "confidence", "reasons", "source", "suggested", "degraded_reason")}
    assert "allowed_tools" not in data["route"] and "scores" not in data["route"]


def test_nothing_to_keep_is_none():
    assert activity.dump_activity(None, []) is None
    assert activity.dump_activity({"route": 3}, [ev("message", 1)]) is None


def test_over_the_cap_drops_artifacts_first_then_events_but_never_the_route():
    big = ev("artifact", 2, artifact={"x": "y" * 5000})
    small = ev("action_success", 1, action_id="a")
    raw = activity.dump_activity(ROUTE, [small, big], max_bytes=2000)
    data = activity.load_activity(raw)
    assert [e["event"] for e in data["events"]] == ["action_success"] and data["truncated"] is True
    raw = activity.dump_activity(ROUTE, [ev("action_success", 1, blob="z" * 5000)], max_bytes=2000)
    data = activity.load_activity(raw)
    assert data["events"] == [] and data["route"]["route"] == "agent"
    assert len(raw.encode()) < 2000


@pytest.mark.parametrize("raw", [None, "", "non json", "[]", "3", json.dumps({"events": "no"}), json.dumps({"events": [3, {"x": 1}]})])
def test_load_is_tolerant(raw):
    assert activity.load_activity(raw) is None


# ------------------------------------------------------------------------------------------- end-to-end

async def history(au, chat_id):
    return (await au.api.client.get(f"/chats/{chat_id}")).json()["messages"]


@pytest.mark.asyncio
async def test_direct_answer_keeps_its_route_after_reload(au):
    au.state.llm = FakeLlm([])
    stream, _ = await auto({"message": "ciao"})
    msgs = await history(au, stream.headers["x-chat-id"])
    assert msgs[0]["activity"] is None  # il messaggio dell'utente non ha attività
    act = msgs[1]["activity"]
    assert act["route"]["route"] == "direct" and act["route"]["stream"] == "completions" and act["events"] == []


@pytest.mark.asyncio
async def test_agent_run_keeps_actions_and_artifacts_after_reload(au):
    au.state.llm = FakeLlm([tc("fs_list_roots"), "Fatto."])
    stream, events = await auto({"message": "leggi il file config.py nel progetto"})
    msgs = await history(au, stream.headers["x-chat-id"])
    act = msgs[1]["activity"]
    assert act["route"]["route"] == "agent" and act["route"]["stream"] == "agui"
    kinds = [e["event"] for e in act["events"]]
    assert "action_proposed" in kinds and "action_success" in kinds and "run_started" in kinds
    assert not {"reasoning", "message", "text_delta"} & set(kinds)


# ------------------------------------------------------------------------------------------- taglio

async def seed(api, n=4):
    chat = await make_chat(api)
    async with api.factory() as s:
        for i in range(n):
            s.add(dm.ChatMessage(chat_id=chat.id, role="user" if i % 2 == 0 else "assistant", content=f"m{i}"))
        await s.commit()
    return chat


async def contents(api, chat_id):
    async with api.factory() as s:
        rows = (await s.execute(select(dm.ChatMessage).where(dm.ChatMessage.chat_id == chat_id))).scalars().all()
    return sorted(r.content for r in rows)


@pytest.mark.asyncio
async def test_truncate_keeps_the_first_n_and_checks_what_it_replaces(api):
    chat = await seed(api)
    r = await api.client.post(f"/chats/{chat.id}/truncate", json={"keep": 2, "expect_role": "user", "expect_content": "m2"})
    assert r.status_code == 200 and r.json() == {"kept": 2, "deleted": 2}
    assert await contents(api, chat.id) == ["m0", "m1"]


@pytest.mark.asyncio
async def test_truncate_refuses_when_the_client_is_out_of_sync(api):
    chat = await seed(api)
    for body in ({"keep": 2, "expect_content": "altro"}, {"keep": 2, "expect_role": "assistant"}, {"keep": 9}):
        r = await api.client.post(f"/chats/{chat.id}/truncate", json=body)
        assert r.status_code == 409, body
    assert len(await contents(api, chat.id)) == 4  # nulla è stato toccato


@pytest.mark.asyncio
async def test_truncate_is_scoped_to_the_owner_and_resets_memory_counter(api):
    chat = await seed(api)
    async with api.factory() as s:
        c = await s.get(dm.ChatSession, chat.id)
        c.memory_message_count = 4
        s.add(c)
        await s.commit()
    assert (await api.client.post("/chats/inesistente/truncate", json={"keep": 0})).status_code == 404
    await api.client.post(f"/chats/{chat.id}/truncate", json={"keep": 1})
    async with api.factory() as s:
        assert (await s.get(dm.ChatSession, chat.id)).memory_message_count == 1
