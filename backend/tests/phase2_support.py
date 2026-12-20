"""
Fixture e helper condivisi dai test della Fase 2 (RAG documentale).

Importati esplicitamente dai file di test (`from tests.phase2_support import ...`) per non
toccare il conftest.py della Fase 1.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import uuid

import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel

from app.core.config import Settings
from app.models import database_models as dm
from app.services.embeddings import EmbeddingError
from app.services.qdrant_store import QdrantStore

TEST_DIM = 8


def fake_vector(text: str, dim: int = TEST_DIM) -> list[float]:
    """Vettore deterministico derivato dall'hash del testo (stesso testo → stesso vettore)."""
    digest = hashlib.sha256(text.encode()).digest()
    return [(b + 1) / 256 for b in digest[:dim]]


class FakeEmbedder:
    """Embedder deterministico senza modello: vettore derivato dall'hash del testo."""

    def __init__(self, dim: int = TEST_DIM, batch_size: int = 2) -> None:
        self.dim = dim
        self.batch_size = batch_size
        self.calls: list[list[str]] = []
        self.queries: list[str] = []
        self.error: Exception | None = None
        self.before_embed = None  # coroutine opzionale eseguita prima di ogni chiamata
        self.fail_on_call: int | None = None  # N: la N-esima chiamata (da 1) solleva un errore
        self.call_error: Exception | None = None

    @property
    def embedded_texts(self) -> list[str]:
        """Tutti i testi per cui è stato richiesto un embedding, nell'ordine."""
        return [t for call in self.calls for t in call]

    async def embed_texts(self, texts, progress=None):
        self.calls.append(list(texts))
        if self.fail_on_call is not None and len(self.calls) == self.fail_on_call:
            raise self.call_error or EmbeddingError("errore simulato alla chiamata %d" % len(self.calls))
        if self.before_embed is not None:
            await self.before_embed()
        if self.error is not None:
            raise self.error
        vectors = []
        for start in range(0, len(texts), self.batch_size):
            for text in texts[start : start + self.batch_size]:
                vectors.append(fake_vector(text, self.dim))
            if progress is not None:
                progress(min(start + self.batch_size, len(texts)), len(texts))
        return vectors

    async def embed_query(self, text):
        self.queries.append(text)
        if self.error is not None:
            raise self.error
        return fake_vector(text, self.dim)


@pytest_asyncio.fixture
async def db_engine(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
def session_factory(db_engine):
    return async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)


@pytest_asyncio.fixture
async def qdrant_store():
    client = AsyncQdrantClient(":memory:")
    store = QdrantStore(client, "test_documents", TEST_DIM)
    yield store
    await client.close()


@pytest.fixture
def fake_embedder():
    return FakeEmbedder()


@pytest.fixture
def test_settings(tmp_path):
    return Settings(
        UPLOAD_DIR=str(tmp_path / "uploads"),
        EMBEDDING_MODEL="test/fake-8",  # fuori registro: ammesso con EMBEDDING_DIM esplicito
        EMBEDDING_DIM=TEST_DIM,
        MAX_UPLOAD_MB=1,
        CHUNK_SIZE_CHARS=300,
        CHUNK_OVERLAP_CHARS=50,
        SEARCH_MIN_SIMILARITY=0.0,  # i test non dipendono dalla soglia messa nel .env di chi li esegue
        SEARCH_RELATIVE_MARGIN=0.0,
        MEMORY_COMPACT_ENABLED=False,  # nessun task in background che sopravviva al test (si riattiva dove serve)
        USER_MEMORY_INJECT=False,  # i test non leggono mai data/users_memory.db: chi vuole la memoria la attiva
        REFLECTION_ENABLED=False,  # idem per il Reflection Worker (e non tocca mai data/users_memory.db)
        RERANKER_MODEL="",  # i test non caricano mai un reranker vero, qualunque cosa ci sia nel .env
        RERANKER_MIN_SCORE=0.0,
        OCR_ENABLED=False,  # i test non lanciano mai Tesseract (si riattiva dove serve)
        SAVE_PAGE_IMAGES=False,
        KG_VECTORS_ENABLED=False,  # i test non toccano mai Qdrant/embedder veri per il grafo (si riattiva con finti)
        KNOWLEDGE_ENABLED=False,  # i test non toccano mai data/knowledge_graph.db (si riattiva dove serve)
        VISION_ENABLED=False,  # i test non chiamano mai il cloud (si riattiva dove serve, con un OmniRoute finto)
        GEMINI_API_KEY="",  # nessun test chiama Google (Decision 1: si riattiva dove serve, con un trasporto finto)
        DECISION_LOG_FILE=str(tmp_path / "decision-events.jsonl"),
        AGENT_BACKGROUND_ENABLED=False,  # i test storici assumono «stream chiuso = esecuzione annullata» (si riattiva in test_background_runs)
    )


async def create_user(session_factory, username: str = "tester") -> dm.User:
    async with session_factory() as session:
        user = dm.User(username=username, hashed_password="x")
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


async def create_document(
    session_factory,
    tmp_path,
    pdf_bytes: bytes,
    user_id: str,
    **fields,
) -> dm.Document:
    """Crea riga DB + file su disco per un documento in stato 'processing'."""
    doc_id = str(uuid.uuid4())
    uploads = tmp_path / "uploads"
    uploads.mkdir(exist_ok=True)
    path = os.fspath(uploads / f"{doc_id}.pdf")
    with open(path, "wb") as fh:
        fh.write(pdf_bytes)
    async with session_factory() as session:
        doc = dm.Document(
            id=doc_id,
            user_id=user_id,
            filename=fields.pop("filename", "dispensa.pdf"),
            stored_path=path,
            file_size=len(pdf_bytes),
            content_hash=hashlib.sha256(pdf_bytes).hexdigest(),
            **fields,
        )
        session.add(doc)
        await session.commit()
        await session.refresh(doc)
        return doc


async def get_document(session_factory, doc_id: str) -> dm.Document | None:
    async with session_factory() as session:
        return await session.get(dm.Document, doc_id)


async def run_ingestion(ingest_document, **kwargs) -> list[dict]:
    """Esegue l'ingestione raccogliendo gli eventi emessi."""
    events: list[dict] = []
    await ingest_document(emit=events.append, **kwargs)
    return events


# ---------------------------------------------------------------------------
# App FastAPI con dipendenze sostituite (usata dai test degli endpoint)
# ---------------------------------------------------------------------------

def parse_sse(text: str) -> list[dict]:
    import json

    return [json.loads(block[len("data: "):]) for block in text.split("\n\n") if block.startswith("data: ")]


@pytest_asyncio.fixture
async def api(session_factory, qdrant_store, fake_embedder, test_settings, monkeypatch):
    """Client HTTP sull'app reale, con DB di test, Qdrant in memoria e FakeEmbedder."""
    from types import SimpleNamespace

    import httpx

    from app.api import documents as documents_api
    from app.api import search as search_api
    from app.core.dependencies import require_auth
    from app.database import get_session
    from app.main import app
    from app.services.embeddings import get_embedder
    from app.services.qdrant_store import get_qdrant_store
    from app.services.reranker import get_reranker

    await create_user(session_factory, "tester")
    await create_user(session_factory, "altro")
    state = {"user": "tester"}

    async def override_session():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[require_auth] = lambda: state["user"]
    app.dependency_overrides[get_qdrant_store] = lambda: qdrant_store
    app.dependency_overrides[get_embedder] = lambda: fake_embedder
    app.dependency_overrides[get_reranker] = lambda: None
    app.dependency_overrides[documents_api.get_session_factory] = lambda: session_factory
    monkeypatch.setattr(documents_api, "get_settings", lambda: test_settings)
    monkeypatch.setattr(search_api, "get_settings", lambda: test_settings)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield SimpleNamespace(
            client=client, state=state, store=qdrant_store, embedder=fake_embedder,
            settings=test_settings, factory=session_factory,
        )
    app.dependency_overrides.clear()


async def upload(api, data: bytes = None, *, filename="dispensa.pdf", **form):
    from tests.pdf_factory import sample_pdf

    data = sample_pdf() if data is None else data
    return await api.client.post(
        "/upload", files={"file": (filename, data, "application/pdf")}, data=form
    )


def uploaded_files(api) -> list[str]:
    folder = api.settings.UPLOAD_DIR
    return sorted(os.listdir(folder)) if os.path.isdir(folder) else []


__all__ = [
    "api", "parse_sse", "upload", "uploaded_files",
    "FakeEmbedder", "fake_vector", "TEST_DIM", "db_engine", "session_factory", "qdrant_store",
    "fake_embedder", "test_settings", "create_user", "create_document",
    "get_document", "run_ingestion", "asyncio",
]
