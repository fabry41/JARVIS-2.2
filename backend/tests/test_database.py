"""
Test dei modelli SQLModel e della persistenza base su database in-memory.
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.database_models import ChatMessage, ChatSession, User


async def test_create_user_chat_and_message(test_engine):
    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async with session_factory() as session:
        user = User(username="mario.rossi", hashed_password="hash_fittizio")
        session.add(user)
        await session.commit()
        await session.refresh(user)

        chat = ChatSession(user_id=user.id, title="Analisi Matematica I")
        session.add(chat)
        await session.commit()
        await session.refresh(chat)

        message = ChatMessage(chat_id=chat.id, role="user", content="Spiegami il teorema di Bolzano")
        session.add(message)
        await session.commit()
        await session.refresh(message)

        assert user.id is not None
        assert chat.user_id == user.id
        assert chat.is_pinned is False
        assert message.chat_id == chat.id
        assert message.role == "user"


async def test_username_uniqueness_is_enforced(test_engine):
    from sqlalchemy.exc import IntegrityError

    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async with session_factory() as session:
        session.add(User(username="duplicato", hashed_password="a"))
        await session.commit()

        session.add(User(username="duplicato", hashed_password="b"))
        try:
            await session.commit()
            raised = False
        except IntegrityError:
            raised = True
            await session.rollback()

        assert raised, "Un secondo utente con lo stesso username non dovrebbe essere permesso"