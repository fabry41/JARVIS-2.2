"""Blocco 8.1: parser deterministico dei blocchi di codice di un handoff e verifica del manifest."""
import hashlib
import json

import pytest

from app.services import handoff_blocks as hb


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def doc(*parts: str) -> str:
    return "".join(parts)


def test_label_before_the_fence_gives_the_path_and_content_is_identical():
    body = "def f():\n    return 1  \n\n\tx = 2\n"          # spazi finali, riga vuota e tab devono restare
    m = hb.parse(f"Intro\n\n**FILE: backend/app/main.py**\n```python\n{body}```\nFine\n")
    (b,) = m.files
    assert b.path == "backend/app/main.py" and b.language == "python" and b.path_source == "before"
    assert b.content == body and b.sha256 == sha(body) and b.lines == 4
    assert (b.start_line, b.end_line) == (4, 9)


@pytest.mark.parametrize("label", [
    "### backend/app/main.py", "`backend/app/main.py`", "File: backend/app/main.py", "**backend/app/main.py**",
    "FILE: `backend/app/main.py`", "NUOVO: backend/app/main.py", "backend/app/main.py:",
])
def test_label_styles_before_the_fence(label):
    (b,) = hb.parse(f"{label}\n```python\nx=1\n```\n").files
    assert b.path == "backend/app/main.py"


@pytest.mark.parametrize("info", [
    "python path=backend/a.py", 'python title="backend/a.py"', "python file='backend/a.py'", "backend/a.py",
])
def test_path_in_the_fence_info(info):
    (b,) = hb.parse(f"```{info}\nx=1\n```\n").files
    assert b.path == "backend/a.py" and b.path_source == "fence"


@pytest.mark.parametrize("first", ["# path: backend/a.py", "// backend/a.py", "<!-- backend/a.py -->", "-- file: backend/a.py", "/* backend/a.py */"])
def test_path_from_the_first_comment_line_inside(first):
    (b,) = hb.parse(f"```text\n{first}\nx=1\n```\n").files
    assert b.path == "backend/a.py" and b.path_source == "inside"
    assert b.content.startswith(first)                       # il commento resta nel contenuto: nulla viene tolto


def test_plain_comment_is_not_taken_for_a_path():
    (b,) = hb.parse("```python\n# questo serve a calcolare il totale\nx=1\n```\n").files
    assert b.path is None and any("nessun percorso" in w for w in b.warnings) and not b.extractable


def test_block_without_path_is_kept_and_reported_never_guessed():
    m = hb.parse("Ecco:\n```python\nprint(1)\n```\n")
    (b,) = m.files
    assert b.path is None and m.public()["without_path"] == 1 and m.public()["extractable"] == 0


@pytest.mark.parametrize("bad", ["/etc/passwd", "../x.py", "a/../../x.py", "C:\\Windows\\x.py", "~/x.py", "a\x07b.py"])
def test_unsafe_paths_are_flagged_and_not_extractable(bad):
    (b,) = hb.parse(f"```python path={bad}\nx=1\n```\n").files
    assert b.path is None and b.unsafe and not b.extractable


def test_path_is_normalized():
    assert hb.safe_relative_path("./a//b\\c.py") == ("a/b/c.py", None)
    assert hb.safe_relative_path("") == (None, "percorso vuoto")


def test_longer_outer_fence_keeps_inner_fences_in_the_content():
    inner = "# Titolo\n```python\nx=1\n```\n"
    m = hb.parse(f"FILE: docs/guida.md\n````markdown\n{inner}````\n")
    (b,) = m.files
    assert b.content == inner and b.path == "docs/guida.md" and b.closed


def test_tilde_fence_and_crlf_are_preserved_byte_for_byte():
    body = "a = 1\r\nb = 2\r\n"
    (b,) = hb.parse(f"FILE: x.py\r\n~~~python\r\n{body}~~~\r\n").files
    assert b.content == body and b.path == "x.py"


def test_unclosed_fence_is_flagged_and_not_extractable():
    (b,) = hb.parse("FILE: x.py\n```python\nx=1\ny=2\n").files
    assert not b.closed and not b.extractable and any("non si chiude" in w for w in b.warnings)


def test_duplicate_paths_are_marked_and_the_last_version_wins_on_select():
    m = hb.parse("FILE: x.py\n```python\nv=1\n```\nFILE: x.py\n```python\nv=2\n```\n")
    first, second = m.files
    assert second.duplicate_of == first.index and first.duplicate_of is None
    chosen, errors = hb.select(m, paths=["x.py"])
    assert errors == [] and [b.content for b in chosen] == ["v=2\n"]


def test_select_by_index_unknown_and_unsafe():
    m = hb.parse("FILE: a.py\n```python\n1\n```\nFILE: b.py\n```python\n2\n```\n")
    chosen, errors = hb.select(m, paths=["zzz.py", "../x"], indices=[1, 9, 1])
    assert [b.path for b in chosen] == ["b.py"]
    assert len(errors) == 3


def test_inline_backticks_are_not_a_fence():
    assert hb.parse("usa ```x``` nel testo\n").blocks == []


def _handoff(files: dict[str, str], manifest_overrides=None) -> str:
    entries = [{"path": p, "sha256": sha(c), "lines": c.count("\n")} for p, c in files.items()]
    if manifest_overrides:
        entries = manifest_overrides(entries)
    out = "```jarvis-manifest\n" + json.dumps({"version": 1, "files": entries}) + "\n```\n"
    for p, c in files.items():
        out += f"\nFILE: {p}\n```python\n{c}```\n"
    return out


def test_indices_count_only_files_not_the_manifest():
    m = hb.parse(_handoff({"a.py": "x\n", "b.py": "y\n"}))
    assert [b.index for b in m.files] == [0, 1] and [b.index for b in m.blocks if b.language == hb.MANIFEST_LANG] == [-1]


def test_manifest_ok_when_everything_matches():
    m = hb.parse(_handoff({"a.py": "x=1\n", "b/c.py": "y=2\nz=3\n"}))
    assert m.manifest.present and m.manifest.ok and m.manifest.matched == 2 and m.manifest.problems == []
    assert [b.path for b in m.files] == ["a.py", "b/c.py"]            # il manifest non è un file


def test_manifest_detects_changed_content_missing_and_extra_files():
    def tweak(entries):
        entries[0]["sha256"] = "0" * 64
        entries.append({"path": "ghost.py", "sha256": "1" * 64, "lines": 1})
        return entries[:2] + entries[2:]
    m = hb.parse(_handoff({"a.py": "x=1\n", "b.py": "y=2\n"}, tweak))
    text = " | ".join(m.manifest.problems)
    assert not m.manifest.ok
    assert "a.py" in text and "hash" in text
    assert "ghost.py" in text and "non trovato" in text
    assert m.manifest.matched == 1                                        # b.py combacia


def test_manifest_detects_undeclared_block():
    base = _handoff({"a.py": "x=1\n"}) + "\nFILE: extra.py\n```python\nz=1\n```\n"
    m = hb.parse(base)
    assert not m.manifest.ok and any("extra.py" in p and "non dichiarato" in p for p in m.manifest.problems)


def test_manifest_tolerates_missing_trailing_newline_in_the_hash():
    c = "x=1\n"
    entries = lambda e: [{"path": "a.py", "sha256": sha(c.rstrip("\n")), "lines": 1}]
    assert hb.parse(_handoff({"a.py": c}, entries)).manifest.ok


def test_manifest_with_wrong_line_count_and_invalid_json():
    m = hb.parse(_handoff({"a.py": "x=1\n"}, lambda e: [{**e[0], "lines": 7}]))
    assert not m.manifest.ok and any("righe" in p for p in m.manifest.problems)
    bad = hb.parse("```jarvis-manifest\n{non json\n```\n")
    assert bad.manifest.present and not bad.manifest.ok and bad.manifest.error


def test_no_manifest_means_not_present_and_no_verdict():
    m = hb.parse("FILE: a.py\n```python\nx\n```\n")
    assert m.manifest.present is False and m.public()["manifest"]["ok"] is False


def test_block_limit_adds_a_warning():
    text = "".join(f"FILE: f{i}.py\n```python\nx\n```\n" for i in range(hb.MAX_BLOCKS + 3))
    m = hb.parse(text)
    assert len(m.blocks) == hb.MAX_BLOCKS and any("Troppi blocchi" in w for w in m.warnings)


def test_empty_and_plain_text():
    assert hb.parse("").blocks == [] and hb.parse("solo testo\nnessun codice\n").files == []


def test_manifest_checks_the_last_version_when_a_file_appears_twice():
    old, new = "v=1\n", "v=2\n"
    manifest = json.dumps({"version": 1, "files": [{"path": "x.py", "sha256": sha(new), "lines": 1}]})
    text = f"```jarvis-manifest\n{manifest}\n```\nFILE: x.py\n```python\n{old}```\nFILE: x.py\n```python\n{new}```\n"
    assert hb.parse(text).manifest.ok


# ------------------------------------------------- formato reale degli handoff: «### `percorso` — TAG» + 5 backtick

REAL = (
    "## 9. Architettura dei file\n\n```\njarvis-2.2/\n├── backend/\n```\n\n"
    "### `backend/Dockerfile` — MODIFICATO\n\n`````dockerfile\nFROM python:3.12-slim\n`````\n\n"
    "### `docker-compose.yml` — INVARIATO\n\n`````yaml\nservices: {}\n`````\n\n"
    "### `frontend/src/lib/api.ts` — NUOVO\n\n`````typescript\nexport const x = 1;\n`````\n"
)


def test_real_handoff_format_gives_paths_and_exact_content():
    m = hb.parse(REAL)
    paths = [b.path for b in m.files]
    assert paths == [None, "backend/Dockerfile", "docker-compose.yml", "frontend/src/lib/api.ts"]
    assert [b.language for b in m.files] == ["", "dockerfile", "yaml", "typescript"]
    assert m.files[1].content == "FROM python:3.12-slim\n" and m.files[1].path_source == "before"
    assert m.files[0].extractable is False                      # l'albero dei file non ha un percorso: resta senza


@pytest.mark.parametrize("label", [
    "### `a/b.py` — NUOVO", "### `a/b.py` - MODIFICATO", "**`a/b.py`** (NUOVO)", "- `a/b.py`", "`a/b.py`:", "### `a/b.py`",
    "NUOVO: `a/b.py`",
])
def test_backticked_labels_with_status_tails(label):
    (b,) = hb.parse(f"{label}\n\n```python\nx\n```\n").files
    assert b.path == "a/b.py"


@pytest.mark.parametrize("line", [
    "Esegui `ls -la`:",                                    # comando con spazio: non è un percorso
    "Come si vede in `config.py` il valore è letto da .env",  # frase: dopo il percorso c'è altro testo
    "vedi `config.py` e poi `main.py`:",                   # due tratti
    "vedi `config.py`:", "### `config.py` è letto da .env", "`ls -la`:", "- `a/b.py` che poi usiamo ovunque nel progetto intero",
])
def test_sentences_with_inline_code_are_not_labels(line):
    (b,) = hb.parse(f"{line}\n```python\nx\n```\n").files
    assert b.path is None


def test_compact_view_is_small_and_helps_identify_unlabeled_blocks():
    m = hb.parse(REAL)
    c = m.compact()
    first, second = c["blocks"][0], c["blocks"][1]
    assert "path" not in first and first["heading"].startswith("## 9.") and first["first_line"] == "jarvis-2.2/"
    assert second["path"] == "backend/Dockerfile" and "heading" not in second and "warnings" not in second
    assert c["without_path"] == 1 and "note" in c and "names" in c["note"]
    assert "closed" not in second and "unsafe" not in second and "duplicate_of" not in second


def test_compact_keeps_real_warnings_but_not_the_generic_missing_path_one():
    c = hb.parse("```python\nx\n```\nFILE: u.py\n```python\nnon chiuso\n").compact()
    assert "warnings" not in c["blocks"][0]
    assert c["blocks"][1]["closed"] is False and any("non si chiude" in w for w in c["blocks"][1]["warnings"])
