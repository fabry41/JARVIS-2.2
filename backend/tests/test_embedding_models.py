"""Test del registro dei modelli (app/services/embedding_models.py) e della configurazione derivata."""
import inspect

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.services.embedding_models import (
    DEFAULT_MODEL,
    SUPPORTED_MODELS,
    chunk_size_warning,
    collection_name,
    get_spec,
)

pytestmark = pytest.mark.asyncio

GEMMA = "google/embeddinggemma-300m"
MPNET = "sentence-transformers/paraphrase-multilingual-mpnet-base-v2"
E5 = "intfloat/multilingual-e5-large"


async def test_default_model_is_embeddinggemma_with_the_documented_prompts():
    assert DEFAULT_MODEL == GEMMA == Settings().EMBEDDING_MODEL
    spec = get_spec(GEMMA)
    assert spec.dim == 768
    assert spec.query_prefix == "task: search result | query: "
    assert spec.passage_prefix == "title: none | text: "


async def test_e5_requires_query_and_passage_prefixes_and_paraphrase_models_use_none():
    assert (get_spec(E5).query_prefix, get_spec(E5).passage_prefix) == ("query: ", "passage: ")
    for name in (MPNET, "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"):
        assert (get_spec(name).query_prefix, get_spec(name).passage_prefix) == ("", "")


async def test_every_registered_model_matches_the_real_fastembed_catalog():
    """Test di contratto: nomi e dimensioni coincidono con TextEmbedding.list_supported_models()."""
    fastembed = pytest.importorskip("fastembed")
    catalog = {m["model"]: m for m in fastembed.TextEmbedding.list_supported_models()}
    for name, spec in SUPPORTED_MODELS.items():
        assert name in catalog, f"{name} non è più nel catalogo di fastembed"
        assert catalog[name]["dim"] == spec.dim, f"dimensione di {name} cambiata in fastembed"


async def test_fastembed_api_used_by_the_factory_still_exists():
    """Test di contratto sull'API: se fastembed cambia firma lo si scopre qui, non in produzione."""
    fastembed = pytest.importorskip("fastembed")
    init_params = inspect.signature(fastembed.TextEmbedding.__init__).parameters
    assert {"model_name", "cache_dir", "threads"} <= set(init_params)
    assert "batch_size" in inspect.signature(fastembed.TextEmbedding.embed).parameters


async def test_get_spec_rejects_a_conflicting_dimension_for_known_models():
    with pytest.raises(ValueError) as exc:
        get_spec(GEMMA, 1024)
    assert "768" in str(exc.value) and "EMBEDDING_DIM" in str(exc.value)
    assert get_spec(GEMMA, 768).dim == 768


async def test_unknown_model_needs_explicit_dim_and_gets_no_prefixes():
    with pytest.raises(ValueError) as exc:
        get_spec("boh/sconosciuto")
    assert GEMMA in str(exc.value)  # l'errore elenca i modelli supportati
    spec = get_spec("boh/sconosciuto", 64)
    assert (spec.dim, spec.query_prefix, spec.passage_prefix) == (64, "", "")


async def test_collection_name_is_per_model_even_with_same_dimension():
    assert get_spec(GEMMA).dim == get_spec(MPNET).dim == 768
    assert collection_name("jarvis_documents", GEMMA) != collection_name("jarvis_documents", MPNET)
    assert collection_name("jarvis_documents", GEMMA) == "jarvis_documents__google-embeddinggemma-300m"
    assert collection_name("x", "A/B_c.d") == "x__a-b-c-d"


async def test_chunk_size_warning_matches_the_models_reading_window():
    assert chunk_size_warning(get_spec(GEMMA), 1000) is None
    assert chunk_size_warning(get_spec(E5), 1000) is None
    msg = chunk_size_warning(get_spec(MPNET), 1000)
    assert msg and "128 token" in msg and MPNET in msg
    assert chunk_size_warning(get_spec(MPNET), 400) is None
    assert get_spec(MPNET).max_chunk_chars_hint < 500 < get_spec(GEMMA).max_chunk_chars_hint


async def test_settings_derive_dimension_and_collection_from_the_model():
    s = Settings(EMBEDDING_MODEL=GEMMA, EMBEDDING_DIM=None)  # esplicito: ignora il .env di chi esegue i test
    assert (s.embedding_dim, s.qdrant_collection_name) == (768, "jarvis_documents__google-embeddinggemma-300m")
    e5 = Settings(EMBEDDING_MODEL=E5, EMBEDDING_DIM=None)
    assert e5.embedding_dim == 1024 and e5.qdrant_collection_name.endswith("intfloat-multilingual-e5-large")


async def test_settings_accept_the_old_env_value_if_it_matches_and_reject_it_otherwise():
    assert Settings(EMBEDDING_DIM=768).embedding_dim == 768      # il .env di Giovanni con Gemma
    with pytest.raises(ValidationError) as exc:
        Settings(EMBEDDING_MODEL=E5, EMBEDDING_DIM=768)          # modello cambiato, EMBEDDING_DIM vecchio
    assert "Rimuovi EMBEDDING_DIM" in str(exc.value)


async def test_settings_reject_typos_in_the_model_name():
    with pytest.raises(ValidationError) as exc:
        Settings(EMBEDDING_MODEL="google/embeddinggema-300m", EMBEDDING_DIM=None)
    assert "non nel registro" in str(exc.value)


@pytest.mark.parametrize("field,value", [("EMBEDDING_BATCH_SIZE", 0), ("EMBEDDING_THREADS", -1)])
async def test_settings_validate_local_embedding_parameters(field, value):
    with pytest.raises(ValidationError):
        Settings(**{field: value})


async def test_obsolete_cloud_settings_in_an_old_env_file_are_ignored():
    s = Settings(EMBEDDING_RPM_LIMIT=100, EMBEDDING_DAILY_LIMIT=1000, OMNIROUTE_API_KEY="x")
    assert not hasattr(s, "EMBEDDING_RPM_LIMIT")
