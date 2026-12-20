"""Snapshot della cartella di lavoro, differenze e diario delle applicazioni (Blocco 8.2)."""
from __future__ import annotations

import os

import pytest

from app.services import snapshots as sn
from app.services.snapshots import SnapshotError, SnapshotStore


@pytest.fixture
def wd(tmp_path):
    root = tmp_path / "wd"
    (root / "backend/app").mkdir(parents=True)
    (root / "backend/app/a.py").write_text("x = 1\ny = 2\n")
    (root / "b.txt").write_text("ciao\n")
    return root


@pytest.fixture
def store(tmp_path):
    return SnapshotStore(str(tmp_path / "snaps"), keep=5)


def test_take_lists_files_with_hashes_and_dedups_blobs(store, wd, tmp_path):
    m1 = store.take("c1", str(wd), "uno")
    m2 = store.take("c1", str(wd), "due")
    assert m1["id"] == "s0001" and m2["id"] == "s0002"
    assert set(m1["files"]) == {"backend/app/a.py", "b.txt"}
    assert m1["files"]["b.txt"]["sha256"] == sn.sha256_bytes(b"ciao\n") and m1["files"]["b.txt"]["bytes"] == 5
    blobs = [n for _, _, fs in os.walk(tmp_path / "snaps/c1/blobs") for n in fs]
    assert len(blobs) == 2                                              # stesso contenuto in due snapshot = un solo file
    assert [s["id"] for s in store.list_snapshots("c1")] == ["s0001", "s0002"]
    assert store.get_blob("c1", m1["files"]["b.txt"]["sha256"]) == b"ciao\n"


def test_symlinks_skipped_dirs_and_limits_are_not_followed(store, wd, tmp_path):
    secret = tmp_path / "segreto.txt"
    secret.write_text("top secret")
    os.symlink(secret, wd / "link.txt")
    os.symlink(tmp_path, wd / "linkdir")
    (wd / "node_modules/x").mkdir(parents=True)
    (wd / "node_modules/x/i.js").write_text("1")
    (wd / "grande.bin").write_bytes(b"z" * 5000)
    m = store.take("c1", str(wd), max_file_bytes=1000)
    assert set(m["files"]) == {"backend/app/a.py", "b.txt"}
    assert any(s["path"] == "grande.bin" and "più grande" in s["reason"] for s in m["skipped"])
    assert "top secret" not in str(m) and all("segreto" not in p for p in m["files"])
    m2 = store.take("c1", str(wd), max_files=1)
    assert len(m2["files"]) == 1 and any("oltre il tetto" in s["reason"] for s in m2["skipped"])


def test_only_limits_the_snapshot_to_named_files(store, wd):
    m = store.take("c1", str(wd), only={"b.txt"})
    assert set(m["files"]) == {"b.txt"}


def test_resolve_since_latest_baseline_and_ids(store, wd):
    store.take("c1", str(wd), "base")
    (wd / "nuovo.py").write_text("n = 1\n")
    store.take("c1", str(wd), "dopo")
    assert store.resolve_since("c1", "latest", None)["id"] == "s0002"
    assert store.resolve_since("c1", "baseline", "b.txt")["id"] == "s0001"
    assert store.resolve_since("c1", "baseline", "nuovo.py")["id"] == "s0002"      # il più vecchio che lo contiene
    assert store.resolve_since("c1", "s0001", None)["label"] == "base"
    for bad in ("s9999", "../../etc", "x1", ""):
        with pytest.raises(SnapshotError):
            store.resolve_since("c-vuota" if bad == "" else "c1", bad, None)


def test_no_snapshot_yet_is_a_clean_error(store):
    with pytest.raises(SnapshotError) as e:
        store.resolve_since("nuova", "latest", None)
    assert e.value.code == "no_snapshot"


def test_prune_keeps_the_latest_and_removes_orphan_blobs(store, wd, tmp_path):
    for i in range(8):
        (wd / "b.txt").write_text(f"v{i}\n")
        store.take("c1", str(wd), f"v{i}")
    ids = [s["id"] for s in store.list_snapshots("c1")]
    assert ids == ["s0004", "s0005", "s0006", "s0007", "s0008"]
    blobs = {n for _, _, fs in os.walk(tmp_path / "snaps/c1/blobs") for n in fs}
    assert sn.sha256_bytes(b"v0\n") not in blobs and sn.sha256_bytes(b"v7\n") in blobs


def test_blob_tamper_is_detected_and_invalid_hash_refused(store, wd, tmp_path):
    m = store.take("c1", str(wd))
    sha = m["files"]["b.txt"]["sha256"]
    open(tmp_path / "snaps/c1/blobs" / sha[:2] / sha, "wb").write(b"alterato")
    with pytest.raises(SnapshotError) as e:
        store.get_blob("c1", sha)
    assert e.value.code == "blob_corrupt"
    with pytest.raises(SnapshotError):
        store.get_blob("c1", "../../x")
    with pytest.raises(SnapshotError):
        store.get_blob("c1", "0" * 64)


def test_chat_key_cannot_escape_the_store(store):
    for key in ("..", "../x", "a/b", ""):
        with pytest.raises(SnapshotError):
            store.list_snapshots(key)


def test_read_rel_is_exact_missing_none_and_refuses_symlinks(wd, tmp_path):
    assert sn.read_rel(str(wd), "backend/app/a.py", 1000) == b"x = 1\ny = 2\n"
    assert sn.read_rel(str(wd), "manca.py", 1000) is None
    os.symlink(tmp_path, wd / "ld")
    (tmp_path / "s.txt").write_text("fuori")
    os.symlink(tmp_path / "s.txt", wd / "l.txt")
    assert sn.read_rel(str(wd), "ld/s.txt", 1000) is None and sn.read_rel(str(wd), "l.txt", 1000) is None
    with pytest.raises(SnapshotError):
        sn.read_rel(str(wd), "../x", 1000)
    with pytest.raises(SnapshotError):
        sn.read_rel(str(wd), "b.txt", 2)                               # oltre il limite


def test_unified_diff_counts_lines_and_handles_new_deleted_binary_and_truncation():
    d = sn.unified_diff(b"a\nb\nc\n", b"a\nB\nc\nd\n", "f.py")
    assert d["changed"] and d["added"] == 2 and d["removed"] == 1
    assert "--- a/f.py" in d["text"] and "+++ b/f.py" in d["text"] and "-b\n" in d["text"] and "+B\n" in d["text"]
    assert sn.unified_diff(b"x\n", b"x\n", "f")["changed"] is False
    new = sn.unified_diff(None, b"uno\n", "n.py")
    assert "--- /dev/null" in new["text"] and new["added"] == 1 and new["removed"] == 0
    gone = sn.unified_diff(b"uno\n", None, "n.py")
    assert "+++ /dev/null" in gone["text"] and gone["removed"] == 1
    assert sn.unified_diff(b"\x00\x01", b"\x00\x02", "i.bin")["binary"] is True
    big = sn.unified_diff(b"", ("riga\n" * 5000).encode(), "g", max_chars=500)
    assert big["truncated"] and len(big["text"]) < 600 and big["added"] == 5000
    nl = sn.unified_diff(b"a", b"b", "f")
    assert "Nessun a capo" in nl["text"]


def test_apply_journal_roundtrip_ids_and_undone_mark(store):
    r1 = store.record_apply("c1", {"target": "/p/a.py", "status": "applied", "before_sha": "a" * 64, "after_sha": "b" * 64})
    r2 = store.record_apply("c1", {"target": "/p/b.py", "status": "applied", "before_sha": None, "after_sha": "c" * 64})
    assert (r1["id"], r2["id"]) == ("a0001", "a0002") and r1["undone_ts"] is None
    store.mark_undone("c1", "a0001")
    assert store.get_apply("c1", "a0001")["undone_ts"] and store.get_apply("c1", "a0002")["undone_ts"] is None
    assert [a["id"] for a in store.list_applies("c1")] == ["a0001", "a0002"]
    for bad in ("a9999", "s0001", "../x"):
        with pytest.raises(SnapshotError):
            store.get_apply("c1", bad)
    assert store.list_applies("altra") == []
