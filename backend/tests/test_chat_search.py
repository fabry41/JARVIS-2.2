"""Ricerca nelle chat: logica pura (accenti, più parole, anteprima) e GET /chats/search."""
import datetime as dt

import pytest
from sqlalchemy import select

from app.models import database_models as dm
from app.services import chat_search as cs
from tests.phase2_support import (  # noqa: F401
    api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings,
)




def test_fold_ignores_case_and_accents_and_keeps_length():
    assert cs.fold("Perché è già così, ÈÉ ñ") == "perche e gia cosi, ee n"
    assert len(cs.fold("ÀÈÌÒÙ")) == 5


def test_parse_query():
    assert cs.parse_query("  Perché   perché Docker ") == ["perche", "docker"]
    assert cs.parse_query("a") == [] and cs.parse_query("   ") == [] and cs.parse_query("") == []
    assert cs.parse_query("ab") == ["ab"]
    assert len(cs.parse_query(" ".join(f"parola{i}" for i in range(20)))) == cs.MAX_TERMS


def test_matches_needs_all_terms():
    assert cs.matches("Il Kill Switch del Terminale", ["kill", "terminale"])
    assert not cs.matches("Il Kill Switch", ["kill", "terminale"])
    assert not cs.matches("x", [])


def test_snippet_is_one_line_trimmed_around_the_match():
    text = "inizio " * 30 + "il CUORE del discorso\n\n   continua " + "fine " * 40
    sn = cs.snippet(text, ["cuore"])
    assert "CUORE" in sn and "\n" not in sn and sn.startswith("…") and sn.endswith("…")
    assert len(sn) < 170
    assert cs.snippet("breve testo", ["breve"]) == "breve testo"


async def _chat(api, title, msgs, minutes=0, user="tester", pinned=False):
    async with api.factory() as s:
        u = (await s.execute(select(dm.User).where(dm.User.username == user))).scalars().one()
        now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(minutes=minutes)
        chat = dm.ChatSession(user_id=u.id, title=title, is_pinned=pinned, updated_at=now)
        s.add(chat)
        await s.flush()
        for i, (role, content) in enumerate(msgs):
            s.add(dm.ChatMessage(chat_id=chat.id, role=role, content=content, created_at=now + dt.timedelta(seconds=i)))
        await s.commit()
        return chat.id


async def search(api, q, **kw):
    r = await api.client.get("/chats/search", params={"q": q, **kw})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_search_finds_title_and_messages_ignoring_accents(api):
    a = await _chat(api, "Processi RAM", [("user", "quali processi usano più memoria?"), ("assistant", "Il processo vmmemWSL è il primo")], 5)
    b = await _chat(api, "Ricetta della nonna", [("user", "dimmi la ricetta della pasta")], 3)
    c = await _chat(api, "Altro", [("user", "niente di rilevante")], 1)
    hits = await search(api, "PIU memoria")
    assert [h["id"] for h in hits] == [a] and hits[0]["title_match"] is False and hits[0]["match_count"] == 1
    assert "memoria" in hits[0]["snippet"] and hits[0]["snippet_role"] == "user" and hits[0]["message_id"]
    assert [h["id"] for h in await search(api, "ricetta")] == [b]                     # titolo e messaggio
    assert (await search(api, "ricetta"))[0]["title_match"] is True
    assert await search(api, "zzzz-inesistente") == [] and c not in [h["id"] for h in await search(api, "pasta")]


@pytest.mark.asyncio
async def test_search_orders_by_recency_counts_matches_and_uses_the_newest_snippet(api):
    old = await _chat(api, "Vecchia", [("user", "docker compose up"), ("assistant", "docker è partito"), ("user", "ok docker ora")], 60)
    new = await _chat(api, "Nuova", [("user", "un docker qualsiasi")], 1)
    hits = await search(api, "docker")
    assert [h["id"] for h in hits] == [new, old]
    assert hits[1]["match_count"] == 3 and "ok docker ora" in hits[1]["snippet"]


@pytest.mark.asyncio
async def test_search_multiple_words_must_be_in_the_same_message(api):
    a = await _chat(api, "A", [("user", "kill switch attivo"), ("assistant", "terminale bloccato")])
    b = await _chat(api, "B", [("user", "kill switch del terminale")])
    assert [h["id"] for h in await search(api, "kill terminale")] == [b]


@pytest.mark.asyncio
async def test_search_short_query_limit_and_isolation(api):
    for i in range(5):
        await _chat(api, f"Chat {i}", [("user", "parola comune")], i)
    assert await search(api, "p") == [] and await search(api, "  ") == []
    assert len(await search(api, "comune", limit=3)) == 3
    r = await api.client.get("/chats/search", params={"q": "comune", "limit": 0})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_search_never_returns_other_users_chats(api):
    await _chat(api, "Segreta", [("user", "contenuto riservato")], user="altro")
    mine = await _chat(api, "Mia", [("user", "contenuto mio")])
    assert [h["id"] for h in await search(api, "contenuto")] == [mine]


@pytest.mark.asyncio
async def test_search_route_is_not_shadowed_by_chat_id(api):
    r = await api.client.get("/chats/search", params={"q": "x"})
    assert r.status_code == 200 and r.json() == []
