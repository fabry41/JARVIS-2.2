"""Riparazione della cache Hugging Face per ONNX Runtime >= 1.30 (symlink dei dati esterni)."""
from __future__ import annotations

import os
import sys
import types
from pathlib import Path

import pytest

from app.services import embeddings
from app.services.embedding_models import get_spec
from app.services.embeddings import (
    EmbeddingError,
    LocalEmbedder,
    describe_load_error,
    fastembed_factory,
    is_external_data_error,
    materialize_symlinks,
)

ORT_MESSAGE = (
    "[ONNXRuntimeError] : 1 : FAIL : External data path validation failed for initializer: W. "
    "Error: External data path escapes model directory."
)


def make_sharded_cache(root: Path, files: dict[str, bytes]) -> Path:
    """Replica il layout di huggingface_hub: blobs/<xx>/<hash> + symlink negli snapshot."""
    repo = root / "models--org--model"
    snap = repo / "snapshots" / "rev1"
    snap.mkdir(parents=True)
    for index, (name, data) in enumerate(files.items()):
        blob = repo / "blobs" / f"{index:02x}" / f"hash{index}"
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(data)
        os.symlink(os.path.relpath(blob, snap), snap / name)
    return snap


def test_is_external_data_error():
    assert is_external_data_error(RuntimeError(ORT_MESSAGE))
    assert not is_external_data_error(RuntimeError("altro"))


def test_materialize_replaces_symlinks_with_real_files(tmp_path):
    snap = make_sharded_cache(tmp_path, {"model.onnx": b"AAA", "model.onnx_data": b"BBBB"})
    assert materialize_symlinks(tmp_path) == 2
    for name, data in (("model.onnx", b"AAA"), ("model.onnx_data", b"BBBB")):
        assert not (snap / name).is_symlink()
        assert (snap / name).read_bytes() == data


def test_materialize_moves_blob_without_duplicating(tmp_path):
    make_sharded_cache(tmp_path, {"model.onnx_data": b"X" * 1000})
    materialize_symlinks(tmp_path)
    blobs = [p for p in (tmp_path / "models--org--model" / "blobs").rglob("*") if p.is_file()]
    assert blobs == []  # spostato, non copiato


def test_materialize_is_idempotent(tmp_path):
    make_sharded_cache(tmp_path, {"model.onnx": b"A"})
    assert materialize_symlinks(tmp_path) == 1
    assert materialize_symlinks(tmp_path) == 0


def test_materialize_two_links_to_same_blob(tmp_path):
    repo = tmp_path / "models--org--model"
    snap = repo / "snapshots" / "r"
    snap.mkdir(parents=True)
    blob = repo / "blobs" / "ab" / "h"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"SAME")
    os.symlink(os.path.relpath(blob, snap), snap / "a.json")
    os.symlink(os.path.relpath(blob, snap), snap / "b.json")
    assert materialize_symlinks(tmp_path) == 2
    assert (snap / "a.json").read_bytes() == b"SAME" == (snap / "b.json").read_bytes()
    assert not (snap / "a.json").is_symlink() and not (snap / "b.json").is_symlink()


def test_materialize_skips_broken_links_and_empty_cache(tmp_path):
    assert materialize_symlinks(tmp_path / "non_esiste") == 0
    snap = tmp_path / "models--o--m" / "snapshots" / "r"
    snap.mkdir(parents=True)
    os.symlink("../../blobs/zz/nope", snap / "rotto.json")
    assert materialize_symlinks(tmp_path) == 0


def test_materialize_ignores_regular_files(tmp_path):
    snap = tmp_path / "models--o--m" / "snapshots" / "r"
    snap.mkdir(parents=True)
    (snap / "config.json").write_text("{}")
    assert materialize_symlinks(tmp_path) == 0


def test_materialize_touches_only_snapshots(tmp_path):
    (tmp_path / "altro").mkdir()
    os.symlink(str(tmp_path / "altro"), tmp_path / "link_fuori")
    make_sharded_cache(tmp_path, {"m.onnx": b"1"})
    materialize_symlinks(tmp_path)
    assert (tmp_path / "link_fuori").is_symlink()


# ------------------------------------------------------------------ factory con ORT vero

def _fake_fastembed(monkeypatch, behaviour):
    module = types.ModuleType("fastembed")
    module.TextEmbedding = behaviour
    monkeypatch.setitem(sys.modules, "fastembed", module)


def _build_onnx_with_external_data(directory: Path) -> None:
    np = pytest.importorskip("numpy")
    onnx = pytest.importorskip("onnx")
    pytest.importorskip("onnxruntime")
    from onnx import TensorProto, helper, numpy_helper

    w = numpy_helper.from_array(np.ones((4, 3), dtype="float32"), "W")
    graph = helper.make_graph(
        [helper.make_node("MatMul", ["x", "W"], ["y"])],
        "g",
        [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 4])],
        [helper.make_tensor_value_info("y", TensorProto.FLOAT, [1, 3])],
        [w],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
    model.ir_version = 9
    onnx.save_model(
        model, str(directory / "model.onnx"), save_as_external_data=True,
        all_tensors_to_one_file=True, location="model.onnx_data", size_threshold=0,
    )


def test_factory_repairs_real_onnxruntime_error(tmp_path, monkeypatch):
    """Riproduce l'errore reale di ORT sul layout sharded e verifica che la factory lo ripari."""
    ort = pytest.importorskip("onnxruntime")
    src = tmp_path / "src"
    src.mkdir()
    _build_onnx_with_external_data(src)
    cache = tmp_path / "cache"
    snap = make_sharded_cache(
        cache, {"model.onnx": (src / "model.onnx").read_bytes(), "model.onnx_data": (src / "model.onnx_data").read_bytes()}
    )
    calls: list[bool] = []

    class FakeTextEmbedding:
        def __init__(self, model_name, cache_dir, threads=None, local_files_only=False):
            calls.append(local_files_only)
            self.session = ort.InferenceSession(str(snap / "model.onnx"))

    _fake_fastembed(monkeypatch, FakeTextEmbedding)
    model = fastembed_factory(get_spec("google/embeddinggemma-300m"), str(cache), 0)()
    assert isinstance(model, FakeTextEmbedding)
    assert calls == [True, True]  # primo tentativo da disco, ripetuto dopo la riparazione: mai online
    assert not (snap / "model.onnx_data").is_symlink()


def test_factory_without_repair_would_fail_on_real_ort(tmp_path):
    """Guardia del test precedente: senza riparazione, ORT 1.30+ rifiuta davvero il layout."""
    ort = pytest.importorskip("onnxruntime")
    if tuple(int(x) for x in ort.__version__.split(".")[:2]) < (1, 30):
        pytest.skip("ONNX Runtime < 1.30 non applica la validazione")
    src = tmp_path / "src"
    src.mkdir()
    _build_onnx_with_external_data(src)
    snap = make_sharded_cache(
        tmp_path / "c", {"model.onnx": (src / "model.onnx").read_bytes(), "model.onnx_data": (src / "model.onnx_data").read_bytes()}
    )
    with pytest.raises(Exception) as info:
        ort.InferenceSession(str(snap / "model.onnx"))
    assert is_external_data_error(info.value)


def test_factory_downloads_when_cache_empty_then_repairs(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    calls: list[bool] = []

    class FakeTextEmbedding:
        def __init__(self, model_name, cache_dir, threads=None, local_files_only=False):
            calls.append(local_files_only)
            if not local_files_only:  # simula il download che crea la cache sharded
                make_sharded_cache(Path(cache_dir), {"model.onnx_data": b"D"})
                raise RuntimeError(ORT_MESSAGE)

    _fake_fastembed(monkeypatch, FakeTextEmbedding)
    assert isinstance(fastembed_factory(get_spec("google/embeddinggemma-300m"), str(cache), 0)(), FakeTextEmbedding)
    assert calls == [False, True]


def test_factory_falls_back_to_download_when_local_cache_unusable(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    (cache / "models--org--model" / "snapshots").mkdir(parents=True)
    calls: list[bool] = []

    class FakeTextEmbedding:
        def __init__(self, model_name, cache_dir, threads=None, local_files_only=False):
            calls.append(local_files_only)
            if local_files_only:
                raise ValueError("file mancanti")

    _fake_fastembed(monkeypatch, FakeTextEmbedding)
    fastembed_factory(get_spec("google/embeddinggemma-300m"), str(cache), 0)()
    assert calls == [True, False]


def test_factory_propagates_unrelated_errors(tmp_path, monkeypatch):
    class FakeTextEmbedding:
        def __init__(self, **kwargs):
            raise RuntimeError("boom")

    _fake_fastembed(monkeypatch, FakeTextEmbedding)
    with pytest.raises(RuntimeError, match="boom"):
        fastembed_factory(get_spec("google/embeddinggemma-300m"), str(tmp_path / "c"), 0)()


def test_factory_ort_error_without_symlinks_is_not_swallowed(tmp_path, monkeypatch):
    class FakeTextEmbedding:
        def __init__(self, **kwargs):
            raise RuntimeError(ORT_MESSAGE)

    _fake_fastembed(monkeypatch, FakeTextEmbedding)
    with pytest.raises(RuntimeError, match="escapes model directory"):
        fastembed_factory(get_spec("google/embeddinggemma-300m"), str(tmp_path / "c"), 0)()


# ------------------------------------------------------------------ messaggi di errore

SPEC = get_spec("google/embeddinggemma-300m")


def test_ort_error_message_does_not_blame_internet():
    message, retryable = describe_load_error(SPEC, "/cache", RuntimeError(ORT_MESSAGE))
    assert "internet" not in message.lower() and "connessione" not in message.lower()
    assert "ONNX Runtime" in message and retryable is False


def test_network_error_message_mentions_connection():
    message, retryable = describe_load_error(SPEC, "/cache", ConnectionError("Connection reset"))
    assert "connessione" in message and retryable is True


def test_disk_full_message():
    message, retryable = describe_load_error(SPEC, "/cache", OSError(28, "No space left on device"))
    assert "Spazio su disco" in message and retryable is False


def test_generic_error_message():
    message, retryable = describe_load_error(SPEC, "/cache", ValueError("formato"))
    assert "ValueError" in message and "internet" not in message.lower() and retryable is True


@pytest.mark.asyncio
async def test_embedder_wraps_ort_error_with_specific_message():
    def factory():
        raise RuntimeError(ORT_MESSAGE)

    embedder = LocalEmbedder(SPEC, cache_dir="/cache", model_factory=factory)
    with pytest.raises(EmbeddingError) as info:
        await embedder.embed_query("ciao")
    assert "ONNX Runtime" in str(info.value) and info.value.retryable is False
