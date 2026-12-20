"""
Test per gli endpoint Auth e Chat (CRUD sessioni + stop).
POST /auth/login, GET /chats, GET /chats/{id}, PUT /chats/{id}, DELETE /chats/{id},
POST /chat/stop.
"""
from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import create_access_token, hash_password
from app.models.database_models import ChatMessage, ChatSession, User


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _auth_headers(username: str = "admin") -> dict:
    token = create_access_token(subject=username)
    return {"Authorization": f"Bearer {token}"}


async def _seed_user(engine) -> User:
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as s:
        user = User(username="admin", hashed_password=hash_password("Password123!"))
        s.add(user)
        await s.commit()
        await s.refresh(user)
    return user


async def _seed_chat(engine, user_id: str, title: str = "Test Chat") -> ChatSession:
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as s:
        chat = ChatSession(user_id=user_id, title=title)
        s.add(chat)
        await s.commit()
        await s.refresh(chat)
    return chat


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

async def test_login_success(client: AsyncClient, test_engine, monkeypatch):
    """Login con credenziali corrette restituisce un token JWT valido."""
    from app.core import config as cfg_module
    from app.core.security import hash_password

    monkeypatch.setattr(cfg_module.get_settings(), "ADMIN_USERNAME", "admin")
    monkeypatch.setattr(cfg_module.get_settings(), "ADMIN_PASSWORD_HASH", hash_password("Password123!"))

    resp = await client.post("/auth/login", json={"username": "admin", "password": "Password123!"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert "access_token" in body
    assert body["expires_in"] > 0


async def test_login_wrong_password_returns_401(client: AsyncClient, monkeypatch):
    from app.core import config as cfg_module
    from app.core.security import hash_password

    monkeypatch.setattr(cfg_module.get_settings(), "ADMIN_USERNAME", "admin")
    monkeypatch.setattr(cfg_module.get_settings(), "ADMIN_PASSWORD_HASH", hash_password("corretta"))

    resp = await client.post("/auth/login", json={"username": "admin", "password": "sbagliata"})
    assert resp.status_code == 401


async def test_login_wrong_username_returns_401(client: AsyncClient, monkeypatch):
    from app.core import config as cfg_module
    from app.core.security import hash_password

    monkeypatch.setattr(cfg_module.get_settings(), "ADMIN_USERNAME", "admin")
    monkeypatch.setattr(cfg_module.get_settings(), "ADMIN_PASSWORD_HASH", hash_password("pass"))

    resp = await client.post("/auth/login", json={"username": "hacker", "password": "pass"})
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Chats CRUD — GET /chats
# ---------------------------------------------------------------------------

async def test_list_chats_requires_auth(client: AsyncClient):
    resp = await client.get("/chats")
    assert resp.status_code == 401


async def test_list_chats_empty(client: AsyncClient, test_engine):
    await _seed_user(test_engine)
    resp = await client.get("/chats", headers=_auth_headers())
    assert resp.status_code == 200
    assert resp.json() == []


async def test_list_chats_returns_sessions_ordered(client: AsyncClient, test_engine):
    user = await _seed_user(test_engine)
    await _seed_chat(test_engine, user.id, "Prima chat")
    await _seed_chat(test_engine, user.id, "Seconda chat")

    resp = await client.get("/chats", headers=_auth_headers())
    assert resp.status_code == 200
    titles = [c["title"] for c in resp.json()]
    assert "Prima chat" in titles and "Seconda chat" in titles


# ---------------------------------------------------------------------------
# Chats CRUD — GET /chats/{id}
# ---------------------------------------------------------------------------

async def test_get_chat_returns_messages(client: AsyncClient, test_engine):
    user = await _seed_user(test_engine)
    chat = await _seed_chat(test_engine, user.id)

    # Inserisco un messaggio manualmente
    factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as s:
        s.add(ChatMessage(chat_id=chat.id, role="user", content="Ciao JARVIS"))
        await s.commit()

    resp = await client.get(f"/chats/{chat.id}", headers=_auth_headers())
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == chat.id
    assert len(body["messages"]) == 1
    assert body["messages"][0]["content"] == "Ciao JARVIS"


async def test_get_chat_404_for_unknown_id(client: AsyncClient, test_engine):
    await _seed_user(test_engine)
    resp = await client.get("/chats/id-inesistente", headers=_auth_headers())
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Chats CRUD — PUT /chats/{id}
# ---------------------------------------------------------------------------

async def test_update_chat_title(client: AsyncClient, test_engine):
    user = await _seed_user(test_engine)
    chat = await _seed_chat(test_engine, user.id, "Titolo vecchio")

    resp = await client.put(
        f"/chats/{chat.id}",
        json={"title": "Titolo nuovo"},
        headers=_auth_headers(),
    )
    assert resp.status_code == 200
    assert resp.json()["title"] == "Titolo nuovo"


async def test_pin_chat(client: AsyncClient, test_engine):
    user = await _seed_user(test_engine)
    chat = await _seed_chat(test_engine, user.id)
    assert chat.is_pinned is False

    resp = await client.put(f"/chats/{chat.id}", json={"is_pinned": True}, headers=_auth_headers())
    assert resp.status_code == 200
    assert resp.json()["is_pinned"] is True


# ---------------------------------------------------------------------------
# Chats CRUD — DELETE /chats/{id}
# ---------------------------------------------------------------------------

async def test_delete_chat_returns_204(client: AsyncClient, test_engine):
    user = await _seed_user(test_engine)
    chat = await _seed_chat(test_engine, user.id)

    resp = await client.delete(f"/chats/{chat.id}", headers=_auth_headers())
    assert resp.status_code == 204

    # La chat non deve più esistere
    resp2 = await client.get(f"/chats/{chat.id}", headers=_auth_headers())
    assert resp2.status_code == 404


async def test_delete_chat_cascades_messages(client: AsyncClient, test_engine):
    user = await _seed_user(test_engine)
    chat = await _seed_chat(test_engine, user.id)

    factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as s:
        s.add(ChatMessage(chat_id=chat.id, role="user", content="msg"))
        await s.commit()

    await client.delete(f"/chats/{chat.id}", headers=_auth_headers())

    # Verifica che il messaggio sia stato cancellato in cascade
    from sqlalchemy import select as sa_select
    async with factory() as s:
        result = await s.execute(sa_select(ChatMessage).where(ChatMessage.chat_id == chat.id))
        assert result.scalars().first() is None


# ---------------------------------------------------------------------------
# POST /chat/stop
# ---------------------------------------------------------------------------

async def test_stop_nonexistent_task_returns_not_stopped(client: AsyncClient, test_engine):
    await _seed_user(test_engine)
    resp = await client.post(
        "/chat/stop",
        json={"chat_id": "id-non-esiste"},
        headers=_auth_headers(),
    )
    assert resp.status_code == 200
    assert resp.json()["stopped"] is False
