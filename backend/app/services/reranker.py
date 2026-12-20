"""
Reranker locale (cross-encoder) con fastembed: rilegge domanda e passaggio INSIEME.

Perché serve: il coseno tra embedding è un confronto "a distanza" e con EmbeddingGemma i valori
sono bassi e vicini (passaggi pertinenti 0.36-0.58, fuori tema fino a 0.35): nessuna soglia
separa bene i due gruppi. Un cross-encoder dà un punteggio molto più netto. Si usa solo sui
pochi candidati restituiti dalla ricerca ibrida, non su tutta la collezione.

Punti di progetto (come per gli embedding):
- OPT-IN: senza RERANKER_MODEL non si scarica né si carica nulla e la ricerca resta com'è;
- il modello si carica una volta sola, in un thread, dalla stessa cache dei modelli;
- il calcolo gira in un thread e un lock lo serializza (CPU unica);
- fastembed restituisce i punteggi GREZZI (logit, anche negativi): qui si normalizzano in 0..1
  con la sigmoide, così sono leggibili e confrontabili con una soglia;
- un guasto del reranker non blocca mai la chat: chi lo usa ripiega sull'ordine della ricerca ibrida.
"""
from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.config import get_settings
from app.core.logging_config import get_logger
from app.services.embeddings import is_external_data_error, materialize_symlinks

logger = get_logger("reranker")

ModelFactory = Callable[[], Any]  # restituisce un oggetto con .rerank(query, documenti, batch_size=...) → punteggi

# Modelli supportati da fastembed (verificati da un test di contratto con list_supported_models()).
SUPPORTED_RERANKERS: dict[str, str] = {
    "jinaai/jina-reranker-v2-base-multilingual": "Multilingue (italiano incluso), finestra 1K token, ~1.1 GB. Consigliato.",
    "BAAI/bge-reranker-base": "Cinese/inglese, ~1 GB: più debole sull'italiano.",
    "Xenova/ms-marco-MiniLM-L-12-v2": "Solo inglese, ~120 MB, molto veloce.",
    "Xenova/ms-marco-MiniLM-L-6-v2": "Solo inglese, ~80 MB, il più veloce.",
}

MAX_CHARS_PER_PASSAGE = 3000  # oltre, il cross-encoder tronca comunque (finestra di ~1K token)


class RerankerError(RuntimeError):
    pass


def sigmoid(x: float) -> float:
    """Logit → 0..1, senza overflow."""
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


def fastembed_reranker_factory(model_name: str, cache_dir: str, threads: int) -> ModelFactory:
    """Carica il cross-encoder: prima dalla cache su disco (senza rete), altrimenti scarica."""

    def build() -> Any:
        from fastembed.rerank.cross_encoder import TextCrossEncoder  # import pigro

        root = Path(cache_dir)
        root.mkdir(parents=True, exist_ok=True)

        def load(local_only: bool) -> Any:
            return TextCrossEncoder(
                model_name=model_name,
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
                logger.warning("ONNX Runtime ha rifiutato i symlink della cache: %d file resi reali, riprovo.", replaced)
                return load(True)

        if any(root.glob("models--*")):
            try:
                return load_repairing(True)
            except Exception as exc:  # noqa: BLE001 — cache incompleta: ripiego sul download
                logger.info("Cache locale del reranker non utilizzabile (%s): provo a scaricare.", exc)
        return load_repairing(False)

    return build


def describe_load_error(model_name: str, cache_dir: str, exc: BaseException) -> str:
    detail = f"{type(exc).__name__}: {exc}"
    if is_external_data_error(exc):
        return (
            f"ONNX Runtime rifiuta i file dei pesi del reranker '{model_name}' in {cache_dir} ({detail}). "
            "Elimina la cartella 'models--*' di quel modello e riavvia per riscaricarlo."
        )
    low = detail.lower()
    if isinstance(exc, (ConnectionError, TimeoutError)) or any(
        k in low for k in ("connection", "timed out", "timeout", "offline", "resolve", "huggingface.co", "http")
    ):
        return (
            f"Impossibile scaricare il reranker '{model_name}' ({detail}). Il primo avvio richiede internet "
            f"per scaricarlo in {cache_dir}."
        )
    if isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:
        return f"Spazio su disco insufficiente per il reranker '{model_name}' in {cache_dir} ({detail})."
    return f"Impossibile caricare il reranker '{model_name}' ({detail})."


class LocalReranker:
    def __init__(
        self,
        model_name: str,
        *,
        cache_dir: str = "./data/models",
        threads: int = 0,
        batch_size: int = 8,
        model_factory: ModelFactory | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size deve essere >= 1")
        self.model_name = model_name
        self.cache_dir = cache_dir
        self.batch_size = batch_size
        self._factory = model_factory or fastembed_reranker_factory(model_name, cache_dir, threads)
        self._model: Any | None = None
        self._load_lock = asyncio.Lock()
        self._compute_lock = asyncio.Lock()

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    async def warmup(self) -> None:
        await self._ensure_loaded()

    async def _ensure_loaded(self) -> Any:
        if self._model is not None:
            return self._model
        async with self._load_lock:
            if self._model is not None:
                return self._model
            logger.info("Caricamento del reranker '%s'…", self.model_name)
            try:
                model = await asyncio.to_thread(self._factory)
            except RerankerError:
                raise
            except ImportError as exc:
                raise RerankerError("La libreria fastembed non è installata nell'immagine.") from exc
            except Exception as exc:  # noqa: BLE001 — download, disco, formato ONNX…
                raise RerankerError(describe_load_error(self.model_name, self.cache_dir, exc)) from exc
            self._model = model
            logger.info("Reranker '%s' pronto.", self.model_name)
            return model

    def _score_sync(self, query: str, texts: list[str]) -> list[float]:
        model = self._model
        assert model is not None
        prepared = [t[:MAX_CHARS_PER_PASSAGE] for t in texts]
        return [float(s) for s in model.rerank(query, prepared, batch_size=self.batch_size)]

    async def score(self, query: str, texts: list[str]) -> list[float]:
        """Punteggio di pertinenza 0..1 di ogni testo rispetto alla domanda (stesso ordine di `texts`)."""
        if not texts:
            return []
        if not query or not query.strip():
            raise ValueError("Impossibile valutare la pertinenza di una domanda vuota.")
        await self._ensure_loaded()
        async with self._compute_lock:
            try:
                raw = await asyncio.to_thread(self._score_sync, query, texts)
            except Exception as exc:  # noqa: BLE001
                raise RerankerError(f"Errore durante il reranking ({type(exc).__name__}: {exc}).") from exc
        if len(raw) != len(texts):
            raise RerankerError(f"Il reranker ha restituito {len(raw)} punteggi per {len(texts)} testi.")
        if not all(math.isfinite(x) for x in raw):
            raise RerankerError("Il reranker ha restituito punteggi non numerici o non finiti.")
        return [sigmoid(x) for x in raw]


@lru_cache
def get_reranker() -> LocalReranker | None:
    """Singleton lazy; None se RERANKER_MODEL è vuoto (funzione disattivata)."""
    settings = get_settings()
    if not settings.RERANKER_MODEL:
        return None
    return LocalReranker(
        settings.RERANKER_MODEL,
        cache_dir=settings.EMBEDDING_CACHE_DIR,
        threads=settings.EMBEDDING_THREADS,
        batch_size=settings.RERANKER_BATCH_SIZE,
    )
