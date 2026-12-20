"""Test di settings Fase 2 e del lifespan con bootstrap Qdrant non bloccante."""
import asyncio

import pytest
from pydantic import ValidationError
from qdrant_client import AsyncQdrantClient

from app.core.config import Settings
from app.core.ws_log_broadcaster import broadcaster
from app.services.qdrant_store import QdrantStore


@pytest.fixture
def isolated_broadcaster(monkeypatch):
    """
    Il LogBroadcaster di Fase 1 è un singleton con una asyncio.Queue che si lega al
    primo event loop che la usa; pytest-asyncio crea un loop per test, quindi ogni
    test che esegue il lifespan riceve una coda nuova.
    """
    monkeypatch.setattr(broadcaster, "_queue", asyncio.Queue(maxsize=500))


@pytest.fixture(autouse=True)
def hermetic_startup(monkeypatch):
    """
    Il lifespan ora marca i documenti 'stale' sul database configurato e preriscalda il modello
    di embedding (download di ~1 GB): nei test non deve mai toccare né il DB vero né la rete.
    """
    from app import main

    class _NoopEmbedder:
        async def warmup(self) -> None:
            return None

    async def _no_stale(factory, model) -> int:
        return 0

    monkeypatch.setattr(main, "mark_stale_documents", _no_stale)
    monkeypatch.setattr(main, "get_embedder", lambda: _NoopEmbedder())
    monkeypatch.setattr(main, "get_reranker", lambda: None)  # opt-in: nei test non si carica mai


def test_settings_phase2_defaults():
    s = Settings()
    assert s.QDRANT_COLLECTION == "jarvis_documents"
    assert s.EMBEDDING_MODEL == "google/embeddinggemma-300m"
    assert s.embedding_dim == 768
    assert s.qdrant_collection_name == "jarvis_documents__google-embeddinggemma-300m"
    assert s.EMBEDDING_BATCH_SIZE == 8 and s.EMBEDDING_THREADS == 0
    assert s.UPLOAD_DIR


def test_embedding_dim_override_must_match_the_model():
    with pytest.raises(ValidationError):
        Settings(EMBEDDING_DIM=0)


def test_ensure_runtime_directories_creates_upload_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    upload_dir = tmp_path / "data" / "uploads"
    s = Settings(UPLOAD_DIR=str(upload_dir), DATABASE_URL=f"sqlite+aiosqlite:///{tmp_path}/d/j.db")
    s.ensure_runtime_directories()
    assert upload_dir.is_dir()
    assert (tmp_path / "logs").is_dir()
    s.ensure_runtime_directories()  # idempotente


@pytest.mark.asyncio
async def test_lifespan_bootstraps_collection_in_background_and_shuts_down(
    monkeypatch, isolated_broadcaster
):
    from app import main

    client = AsyncQdrantClient(":memory:")
    store = QdrantStore(client, "lifespan_test", 4)

    async def _noop() -> None:
        return None

    async def _no_recovery(factory) -> int:
        return 0  # ermetico: mai toccare il database configurato (in produzione è quello vero)

    monkeypatch.setattr(main, "init_db", _noop)
    monkeypatch.setattr(main, "close_db", _noop)
    monkeypatch.setattr(main, "fail_interrupted_documents", _no_recovery)
    monkeypatch.setattr(main, "get_qdrant_store", lambda: store)

    async with main.lifespan(main.app):
        # Il bootstrap è un task: lasciamo al loop il tempo di completarlo.
        for _ in range(50):
            if await client.collection_exists("lifespan_test"):
                break
            await asyncio.sleep(0.02)
        assert await client.collection_exists("lifespan_test")

    await client.close()


@pytest.mark.asyncio
async def test_lifespan_starts_even_when_qdrant_is_unreachable(monkeypatch, isolated_broadcaster):
    """Qdrant giù → il backend si avvia comunque e chiude senza errori."""
    from app import main

    class _DownStore:
        collection = "down"

        async def ensure_collection(self):
            raise ConnectionError("qdrant spento")

    async def _noop() -> None:
        return None

    async def _fast_bootstrap(store):
        # Stessa funzione reale ma senza attese tra i tentativi.
        return await real_bootstrap(store, attempts=2, delay_seconds=0)

    async def _no_recovery(factory) -> int:
        return 0

    real_bootstrap = main.bootstrap_qdrant
    monkeypatch.setattr(main, "init_db", _noop)
    monkeypatch.setattr(main, "close_db", _noop)
    monkeypatch.setattr(main, "fail_interrupted_documents", _no_recovery)
    monkeypatch.setattr(main, "get_qdrant_store", lambda: _DownStore())
    monkeypatch.setattr(main, "bootstrap_qdrant", _fast_bootstrap)

    async with main.lifespan(main.app):
        await asyncio.sleep(0.05)  # l'app è "up" nonostante Qdrant spento


@pytest.mark.asyncio
async def test_lifespan_recovers_interrupted_documents_right_after_init_db(monkeypatch, isolated_broadcaster):
    from app import main

    order: list[str] = []

    async def fake_init_db() -> None:
        order.append("init_db")

    async def fake_recover(factory) -> int:
        order.append("recover")
        assert factory is main.async_session_factory
        return 2

    async def _noop() -> None:
        return None

    client = AsyncQdrantClient(":memory:")
    monkeypatch.setattr(main, "init_db", fake_init_db)
    monkeypatch.setattr(main, "close_db", _noop)
    monkeypatch.setattr(main, "fail_interrupted_documents", fake_recover)
    monkeypatch.setattr(main, "get_qdrant_store", lambda: QdrantStore(client, "rec_test", 4))

    async with main.lifespan(main.app):
        assert order == ["init_db", "recover"]  # dopo le tabelle, prima di servire richieste
    await client.close()


@pytest.mark.asyncio
async def test_lifespan_starts_even_if_recovery_fails(monkeypatch, isolated_broadcaster):
    from app import main

    async def _noop() -> None:
        return None

    async def broken_recover(factory) -> int:
        raise RuntimeError("database non disponibile")

    client = AsyncQdrantClient(":memory:")
    monkeypatch.setattr(main, "init_db", _noop)
    monkeypatch.setattr(main, "close_db", _noop)
    monkeypatch.setattr(main, "fail_interrupted_documents", broken_recover)
    monkeypatch.setattr(main, "get_qdrant_store", lambda: QdrantStore(client, "rec_test2", 4))

    async with main.lifespan(main.app):  # non solleva
        await asyncio.sleep(0.05)
    await client.close()


@pytest.mark.asyncio
async def test_lifespan_marks_stale_documents_after_recovery_using_the_active_model(monkeypatch, isolated_broadcaster):
    from app import main

    order: list[str] = []

    async def fake_init_db() -> None:
        order.append("init_db")

    async def fake_recover(factory) -> int:
        order.append("recover")
        return 0

    async def fake_stale(factory, model) -> int:
        order.append(f"stale:{model}")
        assert factory is main.async_session_factory
        return 3

    async def _noop() -> None:
        return None

    client = AsyncQdrantClient(":memory:")
    monkeypatch.setattr(main, "init_db", fake_init_db)
    monkeypatch.setattr(main, "close_db", _noop)
    monkeypatch.setattr(main, "fail_interrupted_documents", fake_recover)
    monkeypatch.setattr(main, "mark_stale_documents", fake_stale)
    monkeypatch.setattr(main, "get_qdrant_store", lambda: QdrantStore(client, "stale_test", 4))

    async with main.lifespan(main.app):
        assert order == ["init_db", "recover", f"stale:{main.settings.EMBEDDING_MODEL}"]
    await client.close()


@pytest.mark.asyncio
async def test_lifespan_starts_even_if_stale_check_fails(monkeypatch, isolated_broadcaster):
    from app import main

    async def _noop() -> None:
        return None

    async def broken(factory, model) -> int:
        raise RuntimeError("database non disponibile")

    client = AsyncQdrantClient(":memory:")
    monkeypatch.setattr(main, "init_db", _noop)
    monkeypatch.setattr(main, "close_db", _noop)
    monkeypatch.setattr(main, "fail_interrupted_documents", lambda f: _noop_int())
    monkeypatch.setattr(main, "mark_stale_documents", broken)
    monkeypatch.setattr(main, "get_qdrant_store", lambda: QdrantStore(client, "stale_test2", 4))

    async with main.lifespan(main.app):  # non solleva
        await asyncio.sleep(0.05)
    await client.close()


async def _noop_int() -> int:
    return 0


@pytest.mark.asyncio
async def test_lifespan_warms_up_the_embedding_model_in_background(monkeypatch, isolated_broadcaster):
    from app import main

    warmed = asyncio.Event()

    class _Embedder:
        async def warmup(self) -> None:
            warmed.set()

    async def _noop() -> None:
        return None

    client = AsyncQdrantClient(":memory:")
    monkeypatch.setattr(main, "init_db", _noop)
    monkeypatch.setattr(main, "close_db", _noop)
    monkeypatch.setattr(main, "fail_interrupted_documents", lambda f: _noop_int())
    monkeypatch.setattr(main, "get_embedder", lambda: _Embedder())
    monkeypatch.setattr(main, "get_qdrant_store", lambda: QdrantStore(client, "warm_test", 4))

    async with main.lifespan(main.app):
        await asyncio.wait_for(warmed.wait(), timeout=5)
    await client.close()


@pytest.mark.asyncio
async def test_lifespan_survives_a_failed_warmup_and_cancels_a_slow_one_on_shutdown(monkeypatch, isolated_broadcaster):
    from app import main

    async def _noop() -> None:
        return None

    class _Failing:
        async def warmup(self) -> None:
            raise RuntimeError("download fallito")

    class _Slow:
        started = asyncio.Event()
        cancelled = False

        async def warmup(self) -> None:
            _Slow.started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                _Slow.cancelled = True
                raise

    client = AsyncQdrantClient(":memory:")
    for factory in (lambda: _Failing(), lambda: _Slow()):
        monkeypatch.setattr(main, "init_db", _noop)
        monkeypatch.setattr(main, "close_db", _noop)
        monkeypatch.setattr(main, "fail_interrupted_documents", lambda f: _noop_int())
        monkeypatch.setattr(main, "get_embedder", factory)
        monkeypatch.setattr(main, "get_qdrant_store", lambda: QdrantStore(client, "warm_test2", 4))
        monkeypatch.setattr(main.broadcaster, "_queue", asyncio.Queue(maxsize=500))
        async with main.lifespan(main.app):
            await asyncio.sleep(0.05)
    assert _Slow.cancelled is True            # il preriscaldamento lento viene annullato allo spegnimento
    await client.close()
