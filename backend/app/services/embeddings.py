"""
Embedding locale con fastembed (ONNX Runtime su CPU): nessuna quota, nessuna rete dopo il
primo download del modello, nessun dato che esce dal PC.

Punti di progetto:
- il modello si carica una volta sola, in un thread (al primo uso scarica ~1 GB da internet
  in EMBEDDING_CACHE_DIR, che è un volume persistente) e può essere preriscaldato all'avvio;
- il calcolo gira in un thread (ONNX è CPU-bound): il server resta reattivo;
- un lock serializza i calcoli: la CPU è una sola, e le richieste di ricerca (1 testo)
  aspettano al massimo un lotto di ingestione (EMBEDDING_BATCH_SIZE testi, pochi secondi);
- i prefissi di query/documento vengono aggiunti QUI, secondo il registro dei modelli:
  `fastembed` non li aggiunge (query_embed/passage_embed chiamano semplicemente embed);
- ogni vettore è validato: dimensione uguale a quella del modello, valori finiti. Una
  dimensione diversa NON viene troncata in silenzio.
"""
from __future__ import annotations

import asyncio
import math
import os
import shutil
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.config import get_settings
from app.core.logging_config import get_logger
from app.services.embedding_models import EmbeddingSpec, chunk_size_warning

logger = get_logger("embeddings")

ProgressCallback = Callable[[int, int], None]
ModelFactory = Callable[[], Any]  # restituisce un oggetto con .embed(testi, batch_size=...) → array


class EmbeddingError(RuntimeError):
    """Errore nel calcolo degli embedding. `retryable` indica se riprovare più tardi ha senso."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


ORT_EXTERNAL_DATA_MARKER = "escapes model directory"


def is_external_data_error(exc: BaseException) -> bool:
    """True per l'errore di ONNX Runtime >= 1.30 sui file di dati esterni raggiunti via symlink."""
    return ORT_EXTERNAL_DATA_MARKER in str(exc)


def materialize_symlinks(cache_dir: str | Path) -> int:
    """Sostituisce con file veri i symlink degli snapshot Hugging Face nella cache.

    `huggingface_hub` salva i file in `blobs/<xx>/<hash>` e negli snapshot mette dei symlink.
    ONNX Runtime >= 1.30 risolve il symlink di `model.onnx` e pretende che il file dei pesi
    `model.onnx_data` stia nella stessa cartella *reale*: con i blob suddivisi in sotto-cartelle
    diverse fallisce con "External data path escapes model directory".

    Qui il blob viene SPOSTATO al posto del symlink (stesso volume: nessuna copia, nessun
    raddoppio dei ~1,2 GB, nessun nuovo download). Se più symlink puntano allo stesso blob, i
    successivi ricevono una copia. Restituisce il numero di file sostituiti.
    """
    root = Path(cache_dir)
    replaced = 0
    moved_to: dict[Path, Path] = {}
    for snapshots in root.glob("models--*/snapshots"):
        for link in sorted(snapshots.rglob("*")):
            if not link.is_symlink():
                continue
            try:
                target = Path(os.path.realpath(link))
            except OSError:
                continue
            source = target if target.is_file() else moved_to.get(target)
            if source is None or not source.is_file():
                continue  # symlink rotto e nessun'altra copia da cui ripartire
            if target.is_file():
                try:
                    link.unlink()
                    os.replace(target, link)  # sposta il blob al posto del link
                except OSError:
                    # volumi diversi o permessi: ripiego su copia, ripristinando il link se fallisce
                    if not link.exists() and not link.is_symlink():
                        os.symlink(os.path.relpath(target, link.parent), link)
                    tmp = link.with_name(link.name + ".tmp")
                    shutil.copy2(target, tmp)
                    link.unlink()
                    os.replace(tmp, link)
                moved_to[target] = link
            else:
                tmp = link.with_name(link.name + ".tmp")
                shutil.copy2(source, tmp)
                link.unlink()
                os.replace(tmp, link)
            replaced += 1
    return replaced


def fastembed_factory(spec: EmbeddingSpec, cache_dir: str, threads: int) -> ModelFactory:
    """Costruisce la funzione che carica (e se serve scarica) il modello con fastembed.

    Ordine: 1) se la cache esiste, carica da disco senza rete; 2) altrimenti scarica.
    In entrambi i casi, se ONNX Runtime rifiuta i file di dati esterni (symlink della cache
    Hugging Face), i symlink vengono sostituiti da file veri e il caricamento si ripete da disco.
    """

    def build() -> Any:
        from fastembed import TextEmbedding  # import pigro: costoso e non serve nei test

        root = Path(cache_dir)
        root.mkdir(parents=True, exist_ok=True)

        def load(local_only: bool) -> Any:
            return TextEmbedding(
                model_name=spec.name,
                cache_dir=cache_dir,
                threads=threads or None,
                local_files_only=local_only,
            )

        def load_repairing(local_only: bool) -> Any:
            try:
                return load(local_only)
            except Exception as exc:  # noqa: BLE001
                if not is_external_data_error(exc):
                    raise
                replaced = materialize_symlinks(root)
                if replaced == 0:
                    raise
                logger.warning(
                    "ONNX Runtime ha rifiutato i symlink della cache: %d file resi reali, riprovo "
                    "il caricamento da disco.",
                    replaced,
                )
                return load(True)

        if any(root.glob("models--*")):
            try:
                return load_repairing(True)
            except Exception as exc:  # noqa: BLE001 — cache incompleta: ripiego sul download
                logger.info("Cache locale non utilizzabile (%s): provo a scaricare il modello.", exc)
        return load_repairing(False)

    return build


def describe_load_error(spec: EmbeddingSpec, cache_dir: str, exc: BaseException) -> tuple[str, bool]:
    """Messaggio italiano per un errore di caricamento e se ha senso riprovare."""
    detail = f"{type(exc).__name__}: {exc}"
    if is_external_data_error(exc):
        return (
            f"Il modello '{spec.name}' è stato scaricato ma ONNX Runtime rifiuta i file dei pesi "
            f"in {cache_dir} ({detail}). La riparazione automatica non è riuscita: elimina la "
            f"cartella 'models--*' del modello in {cache_dir} e riavvia per riscaricarlo.",
            False,
        )
    low = detail.lower()
    network = isinstance(exc, (ConnectionError, TimeoutError)) or any(
        key in low
        for key in ("connection", "timed out", "timeout", "offline", "resolve", "huggingface.co", "http")
    )
    if network:
        return (
            f"Impossibile scaricare il modello '{spec.name}' ({detail}). Il primo avvio richiede "
            f"internet per scaricarlo in {cache_dir}: controlla la connessione.",
            True,
        )
    if isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:
        return (f"Spazio su disco insufficiente per il modello '{spec.name}' in {cache_dir} ({detail}).", False)
    return (f"Impossibile caricare il modello '{spec.name}' ({detail}).", True)


class LocalEmbedder:
    def __init__(
        self,
        spec: EmbeddingSpec,
        *,
        cache_dir: str = "./data/models",
        threads: int = 0,
        batch_size: int = 8,
        model_factory: ModelFactory | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size deve essere >= 1")
        self.spec = spec
        self.cache_dir = cache_dir
        self.batch_size = batch_size
        self._factory = model_factory or fastembed_factory(spec, cache_dir, threads)
        self._model: Any | None = None
        self._load_lock = asyncio.Lock()
        self._compute_lock = asyncio.Lock()

    # ------------------------------------------------------------------ identità

    @property
    def dim(self) -> int:
        return self.spec.dim

    @property
    def cache_namespace(self) -> str:
        """Identifica i vettori in cache: cambiando modello o prefisso la cache non si riusa."""
        return f"{self.spec.name}|{self.spec.passage_prefix}"

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    # ------------------------------------------------------------------ caricamento

    async def warmup(self) -> None:
        """Carica (ed eventualmente scarica) il modello in anticipo."""
        await self._ensure_loaded()

    async def _ensure_loaded(self) -> Any:
        if self._model is not None:
            return self._model
        async with self._load_lock:
            if self._model is not None:
                return self._model
            logger.info("Caricamento del modello di embedding '%s'…", self.spec.name)
            try:
                model = await asyncio.to_thread(self._factory)
            except EmbeddingError:
                raise
            except ImportError as exc:
                raise EmbeddingError(
                    "La libreria fastembed non è installata nell'immagine: esegui "
                    "'docker compose build backend'."
                ) from exc
            except Exception as exc:  # noqa: BLE001 — download, disco, formato ONNX…
                message, retryable = describe_load_error(self.spec, self.cache_dir, exc)
                raise EmbeddingError(message, retryable=retryable) from exc
            self._model = model
            logger.info("Modello di embedding '%s' pronto (%d dimensioni).", self.spec.name, self.spec.dim)
            return model

    # ------------------------------------------------------------------ calcolo

    def _embed_sync(self, texts: list[str], prefix: str) -> list[list[float]]:
        model = self._model
        assert model is not None
        prepared = [prefix + t for t in texts] if prefix else list(texts)
        vectors: list[list[float]] = []
        for raw in model.embed(prepared, batch_size=self.batch_size):
            vector = raw.tolist() if hasattr(raw, "tolist") else list(raw)
            vectors.append([float(x) for x in vector])
        return vectors

    def _validate(self, vectors: list[list[float]], expected: int) -> None:
        if len(vectors) != expected:
            raise EmbeddingError(f"Il modello ha restituito {len(vectors)} vettori per {expected} testi.")
        for vector in vectors:
            if len(vector) != self.spec.dim:
                raise EmbeddingError(
                    f"Il modello '{self.spec.name}' ha restituito vettori da {len(vector)} dimensioni "
                    f"invece di {self.spec.dim}: la configurazione non coincide con il modello."
                )
            if not all(math.isfinite(x) for x in vector):
                raise EmbeddingError("Il modello ha restituito valori non numerici o non finiti.")

    async def _run(self, texts: list[str], prefix: str) -> list[list[float]]:
        await self._ensure_loaded()
        async with self._compute_lock:
            try:
                vectors = await asyncio.to_thread(self._embed_sync, texts, prefix)
            except EmbeddingError:
                raise
            except Exception as exc:  # noqa: BLE001
                hint = ""
                low = f"{type(exc).__name__} {exc}".lower()
                if isinstance(exc, MemoryError) or "alloc" in low or "memory" in low:
                    hint = " Memoria insufficiente: riduci EMBEDDING_BATCH_SIZE o aumenta la RAM di Docker."
                raise EmbeddingError(
                    f"Errore durante il calcolo degli embedding ({type(exc).__name__}: {exc}).{hint}"
                ) from exc
        self._validate(vectors, len(texts))
        return vectors

    # ------------------------------------------------------------------ API pubblica

    async def embed_texts(
        self, texts: list[str], progress: ProgressCallback | None = None
    ) -> list[list[float]]:
        """Embedding di porzioni di documento (con il prefisso 'documento' del modello)."""
        if not texts:
            return []
        if any(not t or not t.strip() for t in texts):
            raise ValueError("Impossibile calcolare l'embedding di un testo vuoto.")
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            vectors.extend(
                await self._run(texts[start : start + self.batch_size], self.spec.passage_prefix)
            )
            if progress is not None:
                progress(len(vectors), len(texts))
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        """Embedding di una domanda di ricerca (con il prefisso 'query' del modello)."""
        if not text or not text.strip():
            raise ValueError("Impossibile calcolare l'embedding di una query vuota.")
        return (await self._run([text], self.spec.query_prefix))[0]


@lru_cache
def get_embedder() -> LocalEmbedder:
    """Singleton lazy configurato da Settings. Usabile come dependency FastAPI."""
    settings = get_settings()
    spec = settings.embedding_spec
    warning = chunk_size_warning(spec, settings.CHUNK_SIZE_CHARS)
    if warning:
        logger.warning(warning)
    return LocalEmbedder(
        spec,
        cache_dir=settings.EMBEDDING_CACHE_DIR,
        threads=settings.EMBEDDING_THREADS,
        batch_size=settings.EMBEDDING_BATCH_SIZE,
    )
