"""Fonti workspace (Fase 7.2): scansione con allowlist, lettura sicura, segmentazione per righe, analisi con hash."""
from __future__ import annotations

import os

import pytest

from app.services import kg_extract, kg_indexer, kg_store, kg_workspace
from app.services.kg_indexer import SourceError
from app.services.tool_policy import ToolPolicy
from tests.knowledge_support import fake_llm, kg_engine, kg_factory, kg_settings  # noqa: F401
from tests.phase2_support import test_settings  # noqa: F401

OWNER = "tester"


@pytest.fixture
def ws(tmp_path):
    root = tmp_path / "progetto"
    root.mkdir()
    return root


@pytest.fixture
def policy(tmp_path, ws):
    pol = ToolPolicy(tmp_path / "policy.json", protected_paths=[])
    pol.add_root(str(ws))
    return pol


def write(path, text="contenuto di prova\n", mode="w"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8"})) as fh:
        fh.write(text)
    return path


# ------------------------------------------------------------------------------- segment_lines

def test_segment_lines_groups_lines_and_labels_them():
    text = "\n".join(f"riga numero {i:02d} con del testo" for i in range(1, 21))
    segs = kg_extract.segment_lines(text, 150)
    assert len(segs) > 2
    assert all(len(s.text) <= 150 for s in segs)
    assert segs[0].label.startswith("righe 1–")
    assert [s.idx for s in segs] == list(range(len(segs)))
    assert "\n".join(s.text for s in segs) == text      # nessuna perdita, nessun duplicato


def test_segment_lines_single_line_label_and_long_line_split():
    (one,) = kg_extract.segment_lines("ciao", 100)
    assert one.label == "riga 1"
    parts = kg_extract.segment_lines("x" * 450, 200)
    assert len(parts) == 3 and all(p.label == "riga 1" for p in parts)
    assert "".join(p.text for p in parts) == "x" * 450


def test_segment_lines_skips_blank_only_segments():
    assert kg_extract.segment_lines("\n\n   \n", 100) == []
    segs = kg_extract.segment_lines("a\n" + "\n" * 300 + "b", 100)
    assert [s.text.strip() for s in segs if s.text.strip()] == ["a", "b"]
    assert all(s.text.strip() for s in segs)


# ------------------------------------------------------------------------------------------ scan

def test_scan_lists_text_and_code_files_only(policy, ws, kg_settings):
    write(ws / "README.md"); write(ws / "src" / "main.py"); write(ws / "src" / "ui" / "app.tsx")
    write(ws / "logo.png", b"\x89PNG\r\n", "wb"); write(ws / "Dockerfile")
    found = kg_workspace.scan(policy, str(ws), kg_settings)
    names = sorted(os.path.relpath(f.path, ws) for f in found.files)
    assert names == ["Dockerfile", "README.md", "src/main.py", "src/ui/app.tsx"]
    assert found.skipped == {kg_workspace.R_EXT: 1} and found.is_dir and not found.truncated
    assert found.root == os.path.realpath(ws)


def test_scan_never_returns_sensitive_files_or_ignored_folders(policy, ws, kg_settings):
    write(ws / ".env", "SECRET=1\n"); write(ws / ".env.example", "A=1\n"); write(ws / "id_rsa", "key"); write(ws / "cert.pem", "x")
    write(ws / ".ssh" / "config", "Host x"); write(ws / ".git" / "config", "[core]")
    write(ws / "node_modules" / "lib" / "i.js", "x"); write(ws / "__pycache__" / "m.py", "x"); write(ws / "ok.py")
    found = kg_workspace.scan(policy, str(ws), kg_settings)
    names = sorted(os.path.relpath(f.path, ws) for f in found.files)
    assert names == [".env.example", "ok.py"]
    assert found.skipped[kg_workspace.R_SENSITIVE] >= 4
    assert found.skipped[kg_workspace.R_IGNORED] == 2


def test_scan_does_not_follow_symlinks(policy, ws, tmp_path, kg_settings):
    outside = tmp_path / "fuori"
    write(outside / "segreto.txt", "dati")
    write(ws / "ok.py")
    os.symlink(outside, ws / "link_dir")
    os.symlink(outside / "segreto.txt", ws / "link_file.txt")
    found = kg_workspace.scan(policy, str(ws), kg_settings)
    assert [os.path.basename(f.path) for f in found.files] == ["ok.py"]
    assert found.skipped[kg_workspace.R_SYMLINK] == 2


def test_scan_caps_files_size_and_depth(policy, ws, kg_settings):
    for i in range(5):
        write(ws / f"f{i}.py")
    write(ws / "a_grande.py", "x" * 500)
    write(ws / "a_vuoto.py", "")
    deep = ws
    for level in range(4):
        deep = deep / f"d{level}"
    write(deep / "fondo.py")
    small = kg_settings.model_copy(update={"KG_WORKSPACE_MAX_FILES": 3, "KG_WORKSPACE_MAX_FILE_BYTES": 100, "KG_WORKSPACE_MAX_DEPTH": 2})
    found = kg_workspace.scan(policy, str(ws), small)
    assert len(found.files) == 3 and found.truncated
    assert found.skipped[kg_workspace.R_LARGE] == 1 and found.too_large == [os.path.join(os.path.realpath(ws), "a_grande.py")]
    assert found.skipped[kg_workspace.R_EMPTY] == 1
    full = kg_workspace.scan(policy, str(ws), small.model_copy(update={"KG_WORKSPACE_MAX_FILES": 50}))
    assert not full.truncated and kg_workspace.R_DEEP in full.skipped and all("fondo" not in f.path for f in full.files)


@pytest.mark.parametrize("raw,status", [
    ("/etc", 403), ("/", 403), ("relativo/percorso", 422), ("C:\\Users\\x", 422), ("", 422),
])
def test_scan_outside_allowlist_or_invalid_is_refused(policy, kg_settings, raw, status):
    with pytest.raises(SourceError) as info:
        kg_workspace.scan(policy, raw, kg_settings)
    assert info.value.status == status


def test_scan_refuses_parent_traversal_and_sibling_with_same_prefix(policy, ws, tmp_path, kg_settings):
    sibling = tmp_path / "progetto-segreto"
    write(sibling / "a.py")
    for raw in (str(ws / ".." / "progetto-segreto"), str(sibling), str(ws / ".." / ".." / "etc")):
        with pytest.raises(SourceError) as info:
            kg_workspace.scan(policy, raw, kg_settings)
        assert info.value.status == 403, raw


def test_scan_with_empty_allowlist_refuses_everything(tmp_path, ws, kg_settings):
    empty = ToolPolicy(tmp_path / "vuota.json", protected_paths=[])
    with pytest.raises(SourceError) as info:
        kg_workspace.scan(empty, str(ws), kg_settings)
    assert info.value.status == 403 and "Nessuna cartella" in info.value.message


def test_scan_refuses_a_sensitive_path_inside_the_root(policy, ws, kg_settings):
    write(ws / ".ssh" / "known_hosts", "x")
    with pytest.raises(SourceError) as info:
        kg_workspace.scan(policy, str(ws / ".ssh" / "known_hosts"), kg_settings)
    assert info.value.status == 403
    write(ws / ".env", "S=1")
    with pytest.raises(SourceError) as info:
        kg_workspace.scan(policy, str(ws / ".env"), kg_settings)
    assert info.value.status == 403


def test_scan_single_file_rules(policy, ws, kg_settings):
    write(ws / "nota.md", "# Titolo\n"); write(ws / "foto.png", b"x", "wb"); write(ws / "vuoto.md", "")
    ok = kg_workspace.scan(policy, str(ws / "nota.md"), kg_settings)
    assert not ok.is_dir and [os.path.basename(f.path) for f in ok.files] == ["nota.md"]
    with pytest.raises(SourceError) as info:
        kg_workspace.scan(policy, str(ws / "foto.png"), kg_settings)
    assert info.value.status == 422 and "estensione non supportata" in info.value.message and ".py" in info.value.message
    with pytest.raises(SourceError) as info:
        kg_workspace.scan(policy, str(ws / "vuoto.md"), kg_settings)
    assert "vuoto" in info.value.message
    with pytest.raises(SourceError) as info:
        kg_workspace.scan(policy, str(ws / "non_esiste.md"), kg_settings)
    assert info.value.status == 404


# ------------------------------------------------------------------------------------------- read

def test_read_text_normalizes_newlines_and_bom(policy, ws, kg_settings):
    write(ws / "a.txt", b"\xef\xbb\xbfuno\r\ndue\rtre\n", "wb")
    assert kg_workspace.read_text(policy, str(ws / "a.txt"), kg_settings) == "uno\ndue\ntre\n"


def test_read_text_rejects_binary_oversized_and_blank(policy, ws, kg_settings):
    write(ws / "b.py", b"abc\x00def", "wb"); write(ws / "grande.py", "x" * 400); write(ws / "bianco.py", "  \n \n")
    small = kg_settings.model_copy(update={"KG_WORKSPACE_MAX_FILE_BYTES": 100})
    with pytest.raises(SourceError) as info:
        kg_workspace.read_text(policy, str(ws / "b.py"), kg_settings)
    assert info.value.status == 422
    with pytest.raises(SourceError) as info:
        kg_workspace.read_text(policy, str(ws / "grande.py"), small)
    assert info.value.status == 413
    with pytest.raises(SourceError) as info:
        kg_workspace.read_text(policy, str(ws / "bianco.py"), kg_settings)
    assert "vuoto" in info.value.message


def test_read_text_refuses_outside_allowlist_and_symlinks(policy, ws, tmp_path, kg_settings):
    write(tmp_path / "fuori.txt", "dato")
    os.symlink(tmp_path / "fuori.txt", ws / "l.txt")
    for target in (tmp_path / "fuori.txt", ws / "l.txt"):
        with pytest.raises(SourceError) as info:
            kg_workspace.read_text(policy, str(target), kg_settings)
        assert info.value.status == 403, target


def test_line_ending_changes_alone_do_not_change_the_hash(policy, ws, kg_settings):
    write(ws / "a.txt", b"uno\ndue\n", "wb"); write(ws / "b.txt", b"uno\r\ndue\r\n", "wb")
    a = kg_workspace.content_hash(kg_workspace.read_text(policy, str(ws / "a.txt"), kg_settings))
    b = kg_workspace.content_hash(kg_workspace.read_text(policy, str(ws / "b.txt"), kg_settings))
    assert a == b


def test_title_is_root_name_plus_relative_path():
    assert kg_workspace.title_for("/w/Jarvis-2.2/backend/app/main.py", "/w/Jarvis-2.2") == "Jarvis-2.2/backend/app/main.py"


# --------------------------------------------------------------------------------------- analyze

async def index_file(kg_factory, policy, path, settings, owner=OWNER):
    """Indicizza un file davvero (con l'OmniRoute finto) e restituisce la fonte."""
    plan = await kg_workspace.prepare_file(policy, path, settings, kg_factory)
    key = kg_indexer.job_key(owner, "workspace", plan.ref)
    assert kg_indexer.claim(key, settings) is None
    async with kg_factory() as db:
        source = await kg_store.begin_indexing(db, owner=owner, kind="workspace", ref=plan.ref, title=plan.title, model="m", segments_total=len(plan.segments), consent_max_calls=50)
    await kg_indexer.run_job(source_id=source.id, key=key, plan=plan, settings=settings, factory=kg_factory, max_calls=50)
    async with kg_factory() as db:
        return await kg_store.get_source(db, owner, source.id)


@pytest.fixture(autouse=True)
def clean_registry():
    kg_indexer._TASKS.clear(); kg_indexer._CLAIMED.clear(); kg_indexer._ALIAS.clear()
    yield
    kg_indexer._TASKS.clear(); kg_indexer._CLAIMED.clear(); kg_indexer._ALIAS.clear()


async def test_analyze_new_files_report_cost_and_segments(policy, ws, kg_factory, kg_settings):
    write(ws / "a.py", "def a():\n    pass\n"); write(ws / "b.md", "# B\ntesto\n")
    result = await kg_workspace.analyze(policy, str(ws), kg_settings, kg_factory, OWNER)
    assert sorted(f.state for f in result.files) == ["new", "new"]
    assert [f.calls for f in result.files] == [1, 1] and all(f.cached_segments == 0 for f in result.files)
    totals = result.totals(kg_settings)
    assert (totals["calls_estimate"], totals["segments"], totals["max_calls_suggested"]) == (2, 2, 3)
    assert totals["tokens_in_estimate"] > 0 and result.missing == []


async def test_unchanged_file_costs_zero_and_changed_file_pays_only_the_new_segments(policy, ws, kg_factory, kg_settings, fake_llm):
    lines = [f"riga {i:03d} " + "testo " * 8 for i in range(40)]            # ~ 5 segmenti da 300 caratteri
    path = write(ws / "grande.py", "\n".join(lines) + "\n")
    first = await index_file(kg_factory, policy, str(path), kg_settings)
    assert first.status == "ready"
    segments_first = first.segments_total
    assert segments_first >= 4 and first.llm_calls == segments_first
    same = await kg_workspace.analyze(policy, str(ws), kg_settings, kg_factory, OWNER)
    (f,) = same.files
    assert (f.state, f.calls, f.tokens_in) == ("unchanged", 0, 0) and same.to_index == []
    assert same.totals(kg_settings)["calls_estimate"] == 0

    lines[-1] = "ULTIMA riga cambiata " + "x " * 20                          # cambia solo la coda
    write(path, "\n".join(lines) + "\n")
    changed = await kg_workspace.analyze(policy, str(ws), kg_settings, kg_factory, OWNER)
    (g,) = changed.files
    assert g.state == "changed" and g.source_id == first.id
    assert 1 <= g.calls < segments_first and g.cached_segments == g.segments - g.calls


async def test_analysis_with_only_line_endings_changed_stays_unchanged(policy, ws, kg_factory, kg_settings, fake_llm):
    path = write(ws / "a.py", b"uno\ndue\n", "wb")
    await index_file(kg_factory, policy, str(path), kg_settings)
    write(path, b"uno\r\ndue\r\n", "wb")
    (f,) = (await kg_workspace.analyze(policy, str(ws), kg_settings, kg_factory, OWNER)).files
    assert f.state == "unchanged"


async def test_incomplete_file_is_retried(policy, ws, kg_factory, kg_settings, fake_llm):
    import httpx

    from tests.knowledge_support import ok_response

    settings = kg_settings.model_copy(update={"KG_EXTRACT_CONCURRENCY": 1, "KG_MAX_FAILED_RATIO": 0.5})
    path = write(ws / "g.py", "\n".join(f"riga {i:03d} " + "testo " * 8 for i in range(40)) + "\n")
    # l'ultimo segmento risponde sempre male (anche al nuovo tentativo di riparazione)
    fake_llm.script = lambda n, p: ok_response("non json") if "riga 039" in p["messages"][1]["content"] else None
    source = await index_file(kg_factory, policy, str(path), settings)
    assert source.status == "ready" and source.segments_failed == 1
    (f,) = (await kg_workspace.analyze(policy, str(ws), settings, kg_factory, OWNER)).files
    assert f.state == "incomplete" and f.calls == 1                         # solo il segmento mancante


async def test_analyze_reports_missing_files_inside_the_folder_only(policy, ws, tmp_path, kg_factory, kg_settings, fake_llm):
    gone, kept = write(ws / "sparito.py"), write(ws / "resta.py")
    await index_file(kg_factory, policy, str(gone), kg_settings)
    await index_file(kg_factory, policy, str(kept), kg_settings)
    sub = write(ws / "sotto" / "x.py")
    await index_file(kg_factory, policy, str(sub), kg_settings)
    os.remove(gone)
    whole = await kg_workspace.analyze(policy, str(ws), kg_settings, kg_factory, OWNER)
    assert whole.missing == [os.path.join(os.path.realpath(ws), "sparito.py")]
    only_sub = await kg_workspace.analyze(policy, str(ws / "sotto"), kg_settings, kg_factory, OWNER)
    assert only_sub.missing == []                                           # il file sparito è fuori da quella sottocartella


async def test_analyze_skips_unreadable_files_in_a_folder_but_fails_for_a_single_file(policy, ws, kg_factory, kg_settings):
    write(ws / "ok.py"); write(ws / "bin.py", b"a\x00b", "wb")
    result = await kg_workspace.analyze(policy, str(ws), kg_settings, kg_factory, OWNER)
    assert [os.path.basename(f.path) for f in result.files] == ["ok.py"]
    assert result.skipped[kg_workspace.R_UNREADABLE] == 1
    with pytest.raises(SourceError):
        await kg_workspace.analyze(policy, str(ws / "bin.py"), kg_settings, kg_factory, OWNER)


async def test_prepare_file_uses_the_cache_and_titles_with_the_root_name(policy, ws, kg_factory, kg_settings, fake_llm):
    path = write(ws / "src" / "a.py", "def a():\n    pass\n")
    await index_file(kg_factory, policy, str(path), kg_settings)
    plan = await kg_workspace.prepare_file(policy, str(path), kg_settings, kg_factory)
    assert plan.kind == "workspace" and plan.title == "progetto/src/a.py"
    assert sorted(plan.cached) == [s.idx for s in plan.segments]
