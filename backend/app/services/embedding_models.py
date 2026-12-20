"""
Registro dei modelli di embedding locali supportati da JARVIS 2.2.

Ogni modello richiede una configurazione precisa che NON si può dedurre: la dimensione dei
vettori (fissa la collection Qdrant) e i prefissi di query/documento. `fastembed` non li
aggiunge da solo (`query_embed` e `passage_embed` chiamano semplicemente `embed`), e senza
prefissi i modelli E5 ed EmbeddingGemma peggiorano in silenzio. Per questo i modelli noti
stanno in un registro; un modello fuori registro è ammesso solo con EMBEDDING_DIM esplicito
e senza prefissi.

I nomi e le dimensioni sono verificati contro `TextEmbedding.list_supported_models()` da un
test di contratto (non richiede scaricare i pesi).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Rapporto approssimativo caratteri/token osservato su testo italiano (~277 token per
# ~1000 caratteri con il tokenizer di Gemini; per altri tokenizer è simile).
_CHARS_PER_TOKEN = 3.3


@dataclass(frozen=True)
class EmbeddingSpec:
    name: str
    dim: int
    query_prefix: str
    passage_prefix: str
    max_tokens: int  # finestra su cui il modello è stato addestrato / che accetta
    note: str = ""

    @property
    def max_chunk_chars_hint(self) -> int:
        """Lunghezza di chunk oltre la quale il modello leggerebbe solo una parte del testo."""
        return int(self.max_tokens * _CHARS_PER_TOKEN)


SUPPORTED_MODELS: dict[str, EmbeddingSpec] = {
    spec.name: spec
    for spec in (
        EmbeddingSpec(
            name="google/embeddinggemma-300m",
            dim=768,
            query_prefix="task: search result | query: ",
            passage_prefix="title: none | text: ",
            max_tokens=2048,
            note="Multilingue (100+ lingue), addestrato per il retrieval. ONNX ~1.2 GB. "
            "Licenza Gemma (uso personale ok). Picco di RAM da misurare.",
        ),
        EmbeddingSpec(
            name="intfloat/multilingual-e5-large",
            dim=1024,
            query_prefix="query: ",
            passage_prefix="passage: ",
            max_tokens=512,
            note="Multilingue, addestrato per il retrieval. ONNX ~2.2 GB, il più lento su CPU. Licenza MIT.",
        ),
        EmbeddingSpec(
            name="sentence-transformers/paraphrase-multilingual-mpnet-base-v2",
            dim=768,
            query_prefix="",
            passage_prefix="",
            max_tokens=128,
            note="Addestrato per la similarità tra frasi, finestra di soli 128 token: "
            "richiede chunk di ~400 caratteri o meno.",
        ),
        EmbeddingSpec(
            name="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
            dim=384,
            query_prefix="",
            passage_prefix="",
            max_tokens=128,
            note="Il più leggero e veloce (ONNX quantizzato ~0.2 GB), finestra di 128 token: "
            "richiede chunk di ~400 caratteri o meno.",
        ),
    )
}

DEFAULT_MODEL = "google/embeddinggemma-300m"


def get_spec(model: str, dim_override: int | None = None) -> EmbeddingSpec:
    """
    Spec di un modello: dal registro se noto; altrimenti serve `dim_override` e il modello
    viene usato senza prefissi. Con un modello noto, un `dim_override` diverso è un errore.
    """
    known = SUPPORTED_MODELS.get(model)
    if known is not None:
        if dim_override is not None and dim_override != known.dim:
            raise ValueError(
                f"EMBEDDING_DIM={dim_override} non coincide con il modello '{model}' "
                f"({known.dim} dimensioni). Rimuovi EMBEDDING_DIM dal .env: viene dedotto dal modello."
            )
        return known
    if dim_override is None:
        supported = ", ".join(SUPPORTED_MODELS)
        raise ValueError(
            f"Modello di embedding '{model}' non nel registro. Modelli supportati: {supported}. "
            "Per un modello diverso imposta anche EMBEDDING_DIM (verranno usati senza prefissi)."
        )
    return EmbeddingSpec(name=model, dim=dim_override, query_prefix="", passage_prefix="", max_tokens=512)


def collection_name(base: str, model: str) -> str:
    """
    Nome della collection Qdrant per un modello. Cambiare modello cambia collection: i
    vettori di modelli diversi non sono confrontabili e mescolarli darebbe risultati sbagliati
    senza alcun errore (anche a parità di dimensione, es. 768 di Gemini e di Gemma).
    """
    slug = re.sub(r"[^a-z0-9]+", "-", model.lower()).strip("-")
    return f"{base}__{slug}"


def chunk_size_warning(spec: EmbeddingSpec, chunk_size_chars: int) -> str | None:
    """
    Messaggio di avviso se i chunk sono più lunghi di ciò che il modello legge: la parte oltre
    la finestra non entra nel vettore denso (resta cercabile solo via BM25). None se va bene.
    """
    hint = spec.max_chunk_chars_hint
    if chunk_size_chars <= hint:
        return None
    return (
        f"CHUNK_SIZE_CHARS={chunk_size_chars} supera ciò che il modello '{spec.name}' legge "
        f"(~{hint} caratteri, {spec.max_tokens} token): la parte oltre la finestra non entra nel "
        "vettore denso. Riduci CHUNK_SIZE_CHARS o scegli un modello con finestra più ampia."
    )
