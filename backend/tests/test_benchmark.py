"""Test dello strumento di benchmark (app/tools/benchmark_embeddings.py), con embedder finto."""
import pytest

from app.tools import benchmark_embeddings as bench

pytestmark = pytest.mark.asyncio


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class TimedEmbedder:
    """Fa avanzare l'orologio simulato in base alla velocità del 'modello' per ogni batch size."""

    def __init__(self, clock, rates, load=2.5, query_s=0.04):
        self.clock, self.rates, self.load, self.query_s = clock, rates, load, query_s
        self.batch_size = 8
        self.loaded = False

    async def warmup(self):
        self.clock.now += self.load
        self.loaded = True

    async def embed_texts(self, texts, progress=None):
        self.clock.now += len(texts) / self.rates[self.batch_size]
        return [[0.0]] * len(texts)

    async def embed_query(self, text):
        self.clock.now += self.query_s
        return [0.0]


async def test_make_chunks_is_deterministic_realistic_and_of_the_requested_size():
    a, b = bench.make_chunks(5, 1000), bench.make_chunks(5, 1000)
    assert a == b and len(set(a)) == 5                       # deterministico e tutti diversi
    assert all(1000 <= len(c) <= 1010 for c in a)
    assert len(bench.make_chunks(3, 400)[0]) < 420


async def test_run_benchmark_measures_load_throughput_per_batch_size_and_query_latency():
    clock = FakeClock()
    emb = TimedEmbedder(clock, {1: 2.0, 8: 5.0, 16: 4.0})
    result = await bench.run_benchmark(emb, model="test/m", dim=8, chunks=bench.make_chunks(40, 200),
                                       batch_sizes=[1, 8, 16], queries=10, clock=clock)
    assert emb.loaded and result.load_seconds == pytest.approx(2.5)
    assert result.per_batch_size == {1: pytest.approx(2.0), 8: pytest.approx(5.0), 16: pytest.approx(4.0)}
    assert result.best_throughput == pytest.approx(5.0)
    assert result.query_ms_median == pytest.approx(40.0) and result.query_ms_p95 == pytest.approx(40.0)
    assert emb.batch_size == 8                                # il batch size originale viene ripristinato


async def test_time_estimate_follows_the_best_throughput():
    r = bench.BenchmarkResult("m", 8, 1.0, per_batch_size={8: 5.0})
    assert r.minutes_for(1000) == pytest.approx(1000 / 5.0 / 60)
    assert r.minutes_for(7000) == pytest.approx(7000 / 5.0 / 60)
    assert bench.BenchmarkResult("m", 8, 1.0).minutes_for(1000) == float("inf")


async def test_report_contains_every_figure_a_person_needs_to_decide():
    r = bench.BenchmarkResult("google/embeddinggemma-300m", 768, 12.3, per_batch_size={1: 1.5, 8: 2.5},
                              query_ms_median=180.0, query_ms_p95=260.0, peak_rss_mb=3456.0)
    text = bench.format_report(r, chunk_chars=1000, cpu_count=16)
    for expected in ("google/embeddinggemma-300m", "768 dimensioni", "12.3 s", "CPU logiche: 16", "1.50", "2.50",
                     "mediana 180 ms", "p95 260 ms", "3456 MB", "1.000 porzioni ≈ 7 min", "7.000 porzioni ≈ 47 min"):
        assert expected in text, expected


async def test_peak_memory_is_reported_in_megabytes_on_linux():
    value = bench.peak_rss_mb()
    assert value is None or 10 < value < 100_000


async def test_cli_runs_with_a_substituted_embedder_and_warns_when_chunks_exceed_the_model_window(monkeypatch, capsys):
    from app.services import embeddings

    clock_state = {"t": 0.0}

    class CliFake(TimedEmbedder):
        def __init__(self, spec, cache_dir=None, threads=0, batch_size=8):
            super().__init__(FakeClock(), {1: 3.0, 8: 6.0, 16: 6.0})
            self.batch_size = batch_size

    monkeypatch.setattr(embeddings, "LocalEmbedder", CliFake)
    monkeypatch.setattr(bench, "time", type("T", (), {"perf_counter": staticmethod(lambda: clock_state["t"])}))
    import asyncio

    argv = ["--model", "sentence-transformers/paraphrase-multilingual-mpnet-base-v2",
            "--chunks", "12", "--chunk-chars", "1000", "--batch-sizes", "1,8"]
    # main() usa asyncio.run: come in un vero processo, deve girare fuori da un event loop attivo.
    assert await asyncio.to_thread(bench.main, argv) == 0
    out = capsys.readouterr().out
    assert "Modello: sentence-transformers/paraphrase-multilingual-mpnet-base-v2" in out
    assert "ATTENZIONE" in out and "422 caratteri" in out    # 1000 > finestra di 128 token


async def test_cli_rejects_an_unknown_model_with_the_list_of_supported_ones():
    with pytest.raises(ValueError) as exc:
        bench.main(["--model", "boh/sconosciuto"])
    assert "google/embeddinggemma-300m" in str(exc.value)
