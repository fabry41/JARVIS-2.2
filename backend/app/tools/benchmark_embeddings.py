"""
Misura un modello di embedding locale SUL TUO HARDWARE.

    docker compose exec backend python -m app.tools.benchmark_embeddings
    docker compose exec backend python -m app.tools.benchmark_embeddings --model intfloat/multilingual-e5-large

Esegui UN modello per volta (un processo per modello): il picco di RAM è per processo e
confrontare modelli nello stesso processo falserebbe il dato. Al primo avvio di un modello
il download (~0.2-2 GB) non è incluso nel tempo di caricamento misurato dopo la prima volta.

Misura: tempo di caricamento, porzioni/secondo per diversi EMBEDDING_BATCH_SIZE, latenza di
una domanda di ricerca, picco di RAM; stima il tempo per 1.000 e 7.000 porzioni.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import random
import statistics
import sys
import time
from dataclasses import dataclass, field
from typing import Protocol

_VOCAB = (
    "derivata integrale funzione limite teorema dimostrazione matrice autovalore algoritmo complessità "
    "ricorsione grafo albero nodo vettore spazio dimensione base ortogonale sistema equazione soluzione "
    "probabilità variabile aleatoria distribuzione media varianza crittografia chiave cifratura protocollo "
    "sicurezza rete pacchetto indirizzo trasmissione memoria processo thread scheduler sincronizzazione "
    "esempio quindi infatti pertanto supponiamo consideriamo allora risulta vale implica segue dove "
    "ogni esiste sia tale che con per tra del della delle degli nel nella sulla di e è non si"
).split()


class _Embedder(Protocol):
    batch_size: int

    async def warmup(self) -> None: ...
    async def embed_texts(self, texts: list[str], progress=None) -> list[list[float]]: ...
    async def embed_query(self, text: str) -> list[float]: ...


@dataclass
class BenchmarkResult:
    model: str
    dim: int
    load_seconds: float
    per_batch_size: dict[int, float] = field(default_factory=dict)  # batch → porzioni/secondo
    query_ms_median: float = 0.0
    query_ms_p95: float = 0.0
    peak_rss_mb: float | None = None

    @property
    def best_throughput(self) -> float:
        return max(self.per_batch_size.values()) if self.per_batch_size else 0.0

    def minutes_for(self, chunks: int) -> float:
        return chunks / self.best_throughput / 60 if self.best_throughput > 0 else float("inf")


def make_chunks(count: int, chars: int, seed: int = 7) -> list[str]:
    """Porzioni di testo italiano 'accademico' sintetico, lunghe circa `chars` caratteri."""
    rnd = random.Random(seed)
    chunks = []
    for i in range(count):
        words: list[str] = []
        length = 0
        while length < chars:
            w = rnd.choice(_VOCAB)
            words.append(w)
            length += len(w) + 1
        chunks.append(f"[{i}] " + " ".join(words)[:chars])
    return chunks


def peak_rss_mb() -> float | None:
    try:
        import resource

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024  # KB su Linux → MB
    except Exception:  # noqa: BLE001 — piattaforme senza `resource`
        return None


async def run_benchmark(
    embedder: _Embedder,
    *,
    model: str,
    dim: int,
    chunks: list[str],
    batch_sizes: list[int],
    queries: int = 10,
    clock=time.perf_counter,
) -> BenchmarkResult:
    t0 = clock()
    await embedder.warmup()
    result = BenchmarkResult(model=model, dim=dim, load_seconds=clock() - t0)

    await embedder.embed_texts(chunks[: min(4, len(chunks))])  # riscaldamento (allocazioni, cache)

    original = embedder.batch_size
    for batch in batch_sizes:
        embedder.batch_size = batch
        t0 = clock()
        await embedder.embed_texts(chunks)
        elapsed = clock() - t0
        result.per_batch_size[batch] = len(chunks) / elapsed if elapsed > 0 else float("inf")
    embedder.batch_size = original

    latencies = []
    for i in range(queries):
        t0 = clock()
        await embedder.embed_query(f"come si dimostra il teorema numero {i} sulla derivata di una funzione?")
        latencies.append((clock() - t0) * 1000)
    result.query_ms_median = statistics.median(latencies)
    result.query_ms_p95 = sorted(latencies)[max(0, int(len(latencies) * 0.95) - 1)]
    result.peak_rss_mb = peak_rss_mb()
    return result


def format_report(result: BenchmarkResult, *, chunk_chars: int, cpu_count: int | None) -> str:
    lines = [
        f"Modello: {result.model}  ({result.dim} dimensioni)",
        f"CPU logiche: {cpu_count}   porzioni da ~{chunk_chars} caratteri",
        f"Caricamento modello: {result.load_seconds:.1f} s",
        "",
        "EMBEDDING_BATCH_SIZE  porzioni/secondo",
    ]
    for batch, rate in sorted(result.per_batch_size.items()):
        lines.append(f"{batch:>20}  {rate:>10.2f}")
    lines += [
        "",
        f"Domanda di ricerca: mediana {result.query_ms_median:.0f} ms, p95 {result.query_ms_p95:.0f} ms",
    ]
    if result.peak_rss_mb is not None:
        lines.append(f"Picco di RAM del processo: {result.peak_rss_mb:.0f} MB")
    lines += [
        "",
        f"Stima ingestione: 1.000 porzioni ≈ {result.minutes_for(1000):.0f} min, "
        f"7.000 porzioni ≈ {result.minutes_for(7000):.0f} min",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    from app.core.config import get_settings
    from app.services.embedding_models import get_spec
    from app.services.embeddings import LocalEmbedder

    settings = get_settings()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", default=settings.EMBEDDING_MODEL)
    parser.add_argument("--chunks", type=int, default=48, help="numero di porzioni da calcolare")
    parser.add_argument("--chunk-chars", type=int, default=settings.CHUNK_SIZE_CHARS)
    parser.add_argument("--batch-sizes", default="1,8,16")
    args = parser.parse_args(argv)

    spec = get_spec(args.model, None)
    embedder = LocalEmbedder(
        spec,
        cache_dir=settings.EMBEDDING_CACHE_DIR,
        threads=settings.EMBEDDING_THREADS,
        batch_size=settings.EMBEDDING_BATCH_SIZE,
    )
    print(f"Carico {spec.name} (al primo uso scarica il modello in {settings.EMBEDDING_CACHE_DIR})…", flush=True)
    result = asyncio.run(
        run_benchmark(
            embedder,
            model=spec.name,
            dim=spec.dim,
            chunks=make_chunks(args.chunks, args.chunk_chars),
            batch_sizes=[int(b) for b in args.batch_sizes.split(",")],
        )
    )
    print()
    print(format_report(result, chunk_chars=args.chunk_chars, cpu_count=os.cpu_count()))
    if args.chunk_chars > spec.max_chunk_chars_hint:
        print(
            f"\nATTENZIONE: il modello legge ~{spec.max_chunk_chars_hint} caratteri ({spec.max_tokens} token) "
            f"ma le porzioni sono da {args.chunk_chars}: la parte oltre la finestra non entra nel vettore."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
