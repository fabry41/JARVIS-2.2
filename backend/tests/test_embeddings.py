"""Test dell'embedder locale (app/services/embeddings.py) con un modello finto: nessun download."""
import asyncio
import time

import numpy as np
import pytest

from app.services.embedding_models import EmbeddingSpec
from app.services.embeddings import EmbeddingError, LocalEmbedder, fastembed_factory
from tests.phase2_support import fake_vector

pytestmark = pytest.mark.asyncio

DIM = 8
SPEC = EmbeddingSpec("test/fake", DIM, query_prefix="Q: ", passage_prefix="P: ", max_tokens=512)
NO_PREFIX = EmbeddingSpec("test/plain", DIM, "", "", 512)


class FakeModel:
    """Imita TextEmbedding.embed(): restituisce array numpy, uno per testo."""

    def __init__(self, dim=DIM, sleep=0.0, as_numpy=True):
        self.dim, self.sleep, self.as_numpy = dim, sleep, as_numpy
        self.seen: list[list[str]] = []
        self.batch_sizes: list[int | None] = []
        self.in_flight = 0
        self.max_in_flight = 0

    def embed(self, texts, batch_size=None):
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            self.seen.append(list(texts))
            self.batch_sizes.append(batch_size)
            if self.sleep:
                time.sleep(self.sleep)
            for t in texts:
                v = fake_vector(t, self.dim)
                yield np.array(v, dtype=np.float32) if self.as_numpy else v
        finally:
            self.in_flight -= 1


def make(model=None, spec=SPEC, batch_size=3, **kw) -> tuple[LocalEmbedder, FakeModel]:
    model = model or FakeModel()
    return LocalEmbedder(spec, batch_size=batch_size, model_factory=lambda: model, **kw), model


async def test_passages_get_the_passage_prefix_and_queries_the_query_prefix():
    emb, model = make()
    await emb.embed_texts(["ciao"])
    await emb.embed_query("domanda")
    assert model.seen == [["P: ciao"], ["Q: domanda"]]


async def test_no_prefix_is_added_when_the_model_does_not_use_one():
    emb, model = make(spec=NO_PREFIX)
    await emb.embed_texts(["ciao"])
    await emb.embed_query("domanda")
    assert model.seen == [["ciao"], ["domanda"]]


async def test_vectors_follow_input_order_and_are_plain_python_floats():
    emb, _ = make()
    texts = [f"testo {i}" for i in range(8)]
    vectors = await emb.embed_texts(texts)
    assert vectors == [pytest.approx([float(x) for x in np.float32(fake_vector("P: " + t))]) for t in texts]
    assert all(type(x) is float for v in vectors for x in v)


async def test_python_lists_are_accepted_as_well_as_numpy_arrays():
    emb, _ = make(FakeModel(as_numpy=False))
    assert len(await emb.embed_texts(["a", "b"])) == 2


async def test_texts_are_split_in_batches_with_progress_and_batch_size_is_passed_to_the_model():
    emb, model = make(batch_size=3)
    progress: list[tuple[int, int]] = []
    await emb.embed_texts([f"t{i}" for i in range(8)], progress=lambda d, t: progress.append((d, t)))
    assert [len(call) for call in model.seen] == [3, 3, 2]
    assert progress == [(3, 8), (6, 8), (8, 8)]
    assert set(model.batch_sizes) == {3}


async def test_empty_input_and_blank_texts():
    emb, model = make()
    assert await emb.embed_texts([]) == []
    for bad in ("", "   ", "\n"):
        with pytest.raises(ValueError):
            await emb.embed_texts(["ok", bad])
        with pytest.raises(ValueError):
            await emb.embed_query(bad)
    assert model.seen == []


# ---------------------------------------------------------------- caricamento

async def test_model_is_loaded_lazily_and_only_once_even_with_concurrent_first_calls():
    calls = {"n": 0}

    def factory():
        calls["n"] += 1
        time.sleep(0.05)
        return FakeModel()

    emb = LocalEmbedder(SPEC, model_factory=factory)
    assert not emb.is_loaded and calls["n"] == 0
    await asyncio.gather(emb.embed_texts(["a"]), emb.embed_query("b"), emb.warmup())
    assert emb.is_loaded and calls["n"] == 1


async def test_warmup_loads_the_model_without_embedding_anything():
    emb, model = make()
    await emb.warmup()
    assert emb.is_loaded and model.seen == []


async def test_load_failure_is_a_clear_retryable_error_and_the_next_call_retries():
    state = {"n": 0}

    def flaky():
        state["n"] += 1
        if state["n"] == 1:
            raise ConnectionError("huggingface.co irraggiungibile")
        return FakeModel()

    emb = LocalEmbedder(SPEC, cache_dir="/dati/modelli", model_factory=flaky)
    with pytest.raises(EmbeddingError) as exc:
        await emb.embed_texts(["a"])
    assert exc.value.retryable is True
    assert "test/fake" in str(exc.value) and "/dati/modelli" in str(exc.value) and "internet" in str(exc.value)
    assert not emb.is_loaded
    assert len(await emb.embed_texts(["a"])) == 1       # il tentativo successivo riesce
    assert state["n"] == 2


async def test_missing_fastembed_library_points_to_rebuilding_the_image():
    def no_lib():
        raise ImportError("No module named 'fastembed'")

    with pytest.raises(EmbeddingError) as exc:
        await LocalEmbedder(SPEC, model_factory=no_lib).embed_texts(["a"])
    assert "docker compose build backend" in str(exc.value)


async def test_default_factory_builds_fastembed_with_cache_dir_and_threads(monkeypatch, tmp_path):
    import fastembed

    captured: dict = {}

    class Recorder:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(fastembed, "TextEmbedding", Recorder)
    target = tmp_path / "modelli" / "annidata"
    model = fastembed_factory(SPEC, str(target), threads=6)()
    assert isinstance(model, Recorder)
    assert captured == {
            "model_name": "test/fake",
            "cache_dir": str(target),
            "threads": 6,
            "local_files_only": False,  # cache vuota: primo avvio, scarica
        }
    assert target.is_dir()                               # la cartella dei pesi viene creata
    captured.clear()
    fastembed_factory(SPEC, str(target), threads=0)()
    assert captured["threads"] is None                   # 0 = automatico


# ---------------------------------------------------------------- validazione dei vettori

async def test_wrong_dimension_is_rejected_not_truncated():
    emb, _ = make(FakeModel(dim=DIM * 2))
    with pytest.raises(EmbeddingError) as exc:
        await emb.embed_texts(["a"])
    assert str(DIM * 2) in str(exc.value) and str(DIM) in str(exc.value)


async def test_missing_vectors_and_non_finite_values_are_rejected():
    class Short(FakeModel):
        def embed(self, texts, batch_size=None):
            return super().embed(texts[:-1], batch_size)

    class Nan(FakeModel):
        def embed(self, texts, batch_size=None):
            for _ in texts:
                yield np.array([np.nan] * DIM, dtype=np.float32)

    with pytest.raises(EmbeddingError):
        await make(Short())[0].embed_texts(["a", "b"])
    with pytest.raises(EmbeddingError):
        await make(Nan())[0].embed_texts(["a"])


async def test_model_exceptions_become_embedding_errors_with_a_memory_hint():
    class Broken(FakeModel):
        def __init__(self, exc):
            super().__init__()
            self.exc = exc

        def embed(self, texts, batch_size=None):
            raise self.exc

    with pytest.raises(EmbeddingError) as mem:
        await make(Broken(MemoryError()))[0].embed_texts(["a"])
    assert "EMBEDDING_BATCH_SIZE" in str(mem.value)
    with pytest.raises(EmbeddingError) as alloc:
        await make(Broken(RuntimeError("onnxruntime: bad_alloc")))[0].embed_texts(["a"])
    assert "Memoria insufficiente" in str(alloc.value)
    with pytest.raises(EmbeddingError) as other:
        await make(Broken(ValueError("tensore non valido")))[0].embed_texts(["a"])
    assert "tensore non valido" in str(other.value) and "Memoria" not in str(other.value)


# ---------------------------------------------------------------- concorrenza

async def test_computation_does_not_block_the_event_loop():
    emb, _ = make(FakeModel(sleep=0.3), batch_size=1)
    await emb.warmup()
    ticks = {"n": 0}

    async def ticker():
        while True:
            await asyncio.sleep(0.01)
            ticks["n"] += 1

    task = asyncio.create_task(ticker())
    await emb.embed_texts(["a"])                         # 0,3 s di calcolo bloccante nel thread
    task.cancel()
    assert ticks["n"] >= 10                              # il loop ha continuato a girare


async def test_concurrent_calls_never_run_the_model_in_parallel():
    emb, model = make(FakeModel(sleep=0.05), batch_size=1)
    await asyncio.gather(emb.embed_texts(["a", "b", "c"]), emb.embed_texts(["d", "e"]), emb.embed_query("f"))
    assert model.max_in_flight == 1


async def test_a_search_query_does_not_wait_for_a_whole_ingestion_only_for_one_batch():
    emb, _ = make(FakeModel(sleep=0.1), batch_size=2)
    await emb.warmup()
    done: list[str] = []

    async def ingest():
        await emb.embed_texts([f"t{i}" for i in range(10)])   # 5 lotti da ~0,1 s
        done.append("ingestione")

    async def search():
        await asyncio.sleep(0.12)                          # arriva durante l'ingestione
        await emb.embed_query("domanda")
        done.append("ricerca")

    await asyncio.gather(ingest(), search())
    assert done == ["ricerca", "ingestione"]


# ---------------------------------------------------------------- identità

async def test_cache_namespace_changes_with_model_and_with_the_document_prefix():
    a = LocalEmbedder(SPEC, model_factory=FakeModel).cache_namespace
    b = LocalEmbedder(EmbeddingSpec("test/fake", DIM, "Q: ", "P2: ", 512), model_factory=FakeModel).cache_namespace
    c = LocalEmbedder(EmbeddingSpec("test/altro", DIM, "Q: ", "P: ", 512), model_factory=FakeModel).cache_namespace
    assert len({a, b, c}) == 3 and "test/fake" in a and "P: " in a


async def test_constructor_validates_batch_size_and_exposes_dim():
    with pytest.raises(ValueError):
        LocalEmbedder(SPEC, batch_size=0, model_factory=FakeModel)
    assert LocalEmbedder(SPEC, model_factory=FakeModel).dim == DIM


async def test_get_embedder_is_built_from_settings_and_cached(monkeypatch):
    from app.core.config import Settings
    from app.services import embeddings

    s = Settings(EMBEDDING_MODEL="intfloat/multilingual-e5-large", EMBEDDING_BATCH_SIZE=5, EMBEDDING_THREADS=3,
                 EMBEDDING_CACHE_DIR="/cache/pesi", EMBEDDING_DIM=None)
    monkeypatch.setattr(embeddings, "get_settings", lambda: s)
    embeddings.get_embedder.cache_clear()
    try:
        emb = embeddings.get_embedder()
        assert (emb.spec.name, emb.dim, emb.batch_size, emb.cache_dir) == (
            "intfloat/multilingual-e5-large", 1024, 5, "/cache/pesi")
        assert embeddings.get_embedder() is emb
    finally:
        embeddings.get_embedder.cache_clear()
