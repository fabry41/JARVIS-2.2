"""Policy dei tool (Blocco 5.1): allowlist, canonicalizzazione, file sensibili, kill switch, persistenza."""
import json
import os

import pytest

from app.services import tool_policy
from app.services.tool_policy import (
    DEFAULT_BLOCKED,
    PathDenied,
    PolicyError,
    ToolPolicy,
    is_sensitive_name,
    is_within,
)


@pytest.fixture
def home(tmp_path):
    """Layout: <tmp>/jarvis (cartella interna protetta) e <tmp>/ws (area di lavoro dell'utente)."""
    (tmp_path / "jarvis" / "data").mkdir(parents=True)
    ws = tmp_path / "ws"
    (ws / "proj" / "src").mkdir(parents=True)
    (ws / "proj" / "README.md").write_text("ciao", encoding="utf-8")
    (ws / "proj" / "src" / "main.py").write_text("print(1)", encoding="utf-8")
    (ws / "proj-evil").mkdir()
    (ws / "proj-evil" / "secret.txt").write_text("no", encoding="utf-8")
    (ws / "outside").mkdir()
    (ws / "outside" / "private.txt").write_text("fuori", encoding="utf-8")
    return tmp_path


def make_policy(home, name="policy.json"):
    return ToolPolicy(home / "jarvis" / "data" / name, protected_paths=[home / "jarvis"])


@pytest.fixture
def policy(home):
    p = make_policy(home)
    p.add_root(str(home / "ws" / "proj"))
    return p


def denied_code(policy, raw):
    with pytest.raises(PathDenied) as info:
        policy.resolve(raw)
    return info.value.code


# ------------------------------------------------------------------------------------------- helpers puri

def test_is_within_compares_components_not_string_prefixes():
    assert is_within("/a/b", "/a/b")
    assert is_within("/a/b/c", "/a/b")
    assert not is_within("/a/bc", "/a/b")  # attacco classico: prefisso di stringa uguale, cartella diversa
    assert not is_within("/a", "/a/b")


@pytest.mark.parametrize("name", [
    ".env", ".ENV", ".env.local", ".env.production", "prod.env", ".ssh", ".aws", ".gnupg", ".git", ".netrc",
    ".git-credentials", "id_rsa", "id_ed25519", "id_ecdsa", "server.pem", "tls.key", "wallet.kdbx",
    "credentials", "credentials.json",
])
def test_sensitive_names_are_recognised(name):
    assert is_sensitive_name(name)


@pytest.mark.parametrize("name", [
    "README.md", "main.py", ".gitignore", ".github", ".env.example", ".env.sample", ".env.template",
    "id_rsa.pub", "keyboard.txt", "environment.md", "monkey.py",
])
def test_ordinary_names_are_not_sensitive(name):
    assert not is_sensitive_name(name)


# --------------------------------------------------------------------------------------- aggiunta radici

def test_add_root_stores_the_canonical_path_and_is_idempotent(home):
    policy = make_policy(home)
    via_symlink = home / "link-to-proj"
    os.symlink(home / "ws" / "proj", via_symlink)
    root, created = policy.add_root(str(via_symlink))
    assert created is True
    assert root.path == os.path.realpath(home / "ws" / "proj")  # salva il percorso reale, non il link
    again, created_again = policy.add_root(str(home / "ws" / "proj") + "/")
    assert created_again is False
    assert again == root
    assert len(policy.snapshot()["allowlist"]) == 1


@pytest.mark.parametrize("raw,fragment", [
    ("", "vuoto"),
    ("   ", "vuoto"),
    ("relativo/dir", "assoluto"),
    ("C:\\Users\\Giovanni\\Desktop", "Windows"),
    ("C:/Users/Giovanni", "Windows"),
    ("/ws\\proj", "Windows"),
    ("/ws/pro\x00j", "nullo"),
])
def test_add_root_rejects_malformed_paths(home, raw, fragment):
    with pytest.raises(PolicyError, match=fragment):
        make_policy(home).add_root(raw)


def test_add_root_rejects_non_string(home):
    with pytest.raises(PolicyError):
        make_policy(home).add_root(123)  # type: ignore[arg-type]


def test_add_root_requires_an_existing_directory(home):
    policy = make_policy(home)
    with pytest.raises(PolicyError, match="non esiste"):
        policy.add_root(str(home / "ws" / "inesistente"))
    with pytest.raises(PolicyError, match="non esiste"):  # un file non è una cartella
        policy.add_root(str(home / "ws" / "proj" / "README.md"))


@pytest.mark.parametrize("raw", ["/", "/tmp", "/etc", "/usr", "/var"])
def test_add_root_rejects_broad_and_system_directories(home, raw):
    with pytest.raises(PolicyError):
        make_policy(home).add_root(raw)


@pytest.mark.parametrize("path", [
    "/home", "/mnt", "/mnt/c", "/mnt/d", "/media", "/etc/ssh", "/usr/local/bin", "/root",
    "/mnt/c/Windows", "/mnt/c/Windows/System32", "/mnt/c/Program Files/App", "/mnt/c/ProgramData",
])
def test_root_safety_blocks_broad_system_and_windows_directories(home, path):
    with pytest.raises(PolicyError):
        make_policy(home)._check_root_safety(path)


def test_root_safety_allows_a_normal_project_folder(home):
    make_policy(home)._check_root_safety("/workspace/progetto")
    make_policy(home)._check_root_safety("/mnt/c/Users/Giovanni/Desktop/progetti")


def test_add_root_rejects_jarvis_internal_directories_in_every_relation(home):
    policy = make_policy(home)
    with pytest.raises(PolicyError, match="interne"):
        policy.add_root(str(home / "jarvis"))  # coincide con la cartella protetta
    with pytest.raises(PolicyError, match="interne"):
        policy.add_root(str(home / "jarvis" / "data"))  # ci sta dentro (database, log)
    protected_inside = ToolPolicy(home / "ws" / "p.json", protected_paths=[home / "ws" / "proj"])
    with pytest.raises(PolicyError, match="interne"):
        protected_inside.add_root(str(home / "ws"))  # la contiene


def test_add_root_rejects_paths_through_sensitive_folders(home):
    hidden = home / "ws" / ".ssh" / "keys"
    hidden.mkdir(parents=True)
    with pytest.raises(PolicyError, match="sensibile"):
        make_policy(home).add_root(str(hidden))


def test_add_root_enforces_the_maximum_number_of_roots(home, monkeypatch):
    monkeypatch.setattr(tool_policy, "MAX_ROOTS", 2)
    policy = make_policy(home)
    policy.add_root(str(home / "ws" / "proj"))
    policy.add_root(str(home / "ws" / "outside"))
    with pytest.raises(PolicyError, match="già 2"):
        policy.add_root(str(home / "ws" / "proj-evil"))


def test_remove_root_accepts_stored_or_typed_path(home):
    policy = make_policy(home)
    real = os.path.realpath(home / "ws" / "proj")
    link = home / "lnk"
    os.symlink(real, link)
    policy.add_root(str(link))
    assert policy.remove_root(str(link)) is True  # percorso digitato (symlink) → risolto
    assert policy.snapshot()["allowlist"] == []
    policy.add_root(real)
    assert policy.remove_root(real) is True
    assert policy.remove_root(real) is False  # già rimossa
    assert policy.remove_root("") is False


# ------------------------------------------------------------------------------------ risoluzione percorsi

def test_resolve_accepts_the_root_and_paths_inside_it(policy, home):
    proj = os.path.realpath(home / "ws" / "proj")
    assert policy.resolve(proj).real == proj
    assert policy.resolve(proj).root == proj
    inner = policy.resolve(proj + "/src/main.py")
    assert inner.real == proj + "/src/main.py"
    assert inner.root == proj


def test_resolve_normalises_dotdot_that_stays_inside(policy, home):
    proj = os.path.realpath(home / "ws" / "proj")
    assert policy.resolve(proj + "/src/../README.md").real == proj + "/README.md"


@pytest.mark.parametrize("suffix", [
    "/../outside/private.txt",  # esce dalla radice con ..
    "/src/../../outside/private.txt",
    "/../proj-evil/secret.txt",  # cartella sorella con lo stesso prefisso di stringa
    "/../../jarvis/data",
])
def test_resolve_denies_traversal_outside_the_root(policy, home, suffix):
    assert denied_code(policy, str(home / "ws" / "proj") + suffix) == "outside_allowlist"


def test_resolve_denies_the_sibling_directory_sharing_a_string_prefix(policy, home):
    assert denied_code(policy, str(home / "ws" / "proj-evil" / "secret.txt")) == "outside_allowlist"


def test_resolve_denies_a_symlinked_file_pointing_outside(policy, home):
    link = home / "ws" / "proj" / "leak.txt"
    os.symlink(home / "ws" / "outside" / "private.txt", link)
    assert denied_code(policy, str(link)) == "outside_allowlist"


def test_resolve_denies_a_symlinked_directory_pointing_outside(policy, home):
    link = home / "ws" / "proj" / "portal"
    os.symlink(home / "ws" / "outside", link)
    assert denied_code(policy, str(link / "private.txt")) == "outside_allowlist"
    assert denied_code(policy, str(link)) == "outside_allowlist"


def test_resolve_denies_a_symlink_to_a_system_file(policy, home):
    link = home / "ws" / "proj" / "passwd"
    os.symlink("/etc/passwd", link)
    assert denied_code(policy, str(link)) == "outside_allowlist"


def test_resolve_allows_a_symlink_that_stays_inside_the_root(policy, home):
    proj = os.path.realpath(home / "ws" / "proj")
    os.symlink(home / "ws" / "proj" / "README.md", home / "ws" / "proj" / "alias.md")
    assert policy.resolve(proj + "/alias.md").real == proj + "/README.md"


@pytest.mark.parametrize("raw", ["relativo.txt", "./x", "~/x", "", "   ", "C:\\x", "/a\x00b"])
def test_resolve_rejects_malformed_paths(policy, raw):
    assert denied_code(policy, raw) == "path_invalid"


def test_resolve_rejects_non_string_input(policy):
    assert denied_code(policy, None) == "path_invalid"
    assert denied_code(policy, ["/etc/passwd"]) == "path_invalid"


def test_resolve_denies_everything_when_no_root_is_authorised(home):
    policy = make_policy(home)
    assert denied_code(policy, str(home / "ws" / "proj")) == "outside_allowlist"


@pytest.mark.parametrize("rel", ["/.env", "/.git/config", "/certs/server.pem", "/.ssh/id_rsa", "/a/.aws/credentials"])
def test_resolve_denies_sensitive_names_even_inside_a_root(policy, home, rel):
    proj = os.path.realpath(home / "ws" / "proj")
    assert denied_code(policy, proj + rel) == "sensitive_path"


def test_resolve_allows_env_example(policy, home):
    proj = os.path.realpath(home / "ws" / "proj")
    assert policy.resolve(proj + "/.env.example").real == proj + "/.env.example"


def test_a_root_that_became_a_symlink_is_deactivated(home):
    policy = make_policy(home)
    real = home / "ws" / "proj"
    policy.add_root(str(real))
    stored = policy.snapshot()["allowlist"][0]["path"]
    os.rename(real, home / "ws" / "proj-moved")
    os.symlink(home / "ws" / "outside", real)  # il percorso autorizzato ora punta altrove
    snap = policy.snapshot()["allowlist"][0]
    assert snap["status"] == "changed"
    assert policy.active_roots() == []
    assert denied_code(policy, stored + "/private.txt") == "outside_allowlist"


def test_a_missing_root_is_reported_and_inactive(home):
    policy = make_policy(home)
    target = home / "ws" / "temp"
    target.mkdir()
    policy.add_root(str(target))
    target.rmdir()
    assert policy.snapshot()["allowlist"][0]["status"] == "missing"
    assert policy.active_roots() == []


def test_verify_resolved_applies_the_same_rules_to_canonical_paths(policy, home):
    proj = os.path.realpath(home / "ws" / "proj")
    policy.verify_resolved(proj + "/README.md")
    with pytest.raises(PathDenied):
        policy.verify_resolved(os.path.realpath(home / "ws" / "outside" / "private.txt"))
    with pytest.raises(PathDenied) as info:
        policy.verify_resolved(proj + "/.env")
    assert info.value.code == "sensitive_path"


# -------------------------------------------------------------------------------------------- kill switch

def test_defaults_block_only_the_terminal(home):
    snap = make_policy(home).snapshot()
    assert snap["kill_switches"] == {"terminal": True, "filesystem": False, "external": False, "knowledge": False, "host_terminal": True}
    assert DEFAULT_BLOCKED["terminal"] is True


def test_set_blocked_roundtrip_and_unknown_category(home):
    policy = make_policy(home)
    policy.set_blocked("filesystem", True)
    policy.set_blocked("terminal", False)
    assert policy.is_blocked("filesystem") is True
    assert policy.is_blocked("terminal") is False
    assert policy.is_blocked("categoria-inventata") is True  # fail-closed
    with pytest.raises(PolicyError, match="sconosciuta"):
        policy.set_blocked("categoria-inventata", False)


def test_state_survives_a_restart(home):
    first = make_policy(home)
    first.add_root(str(home / "ws" / "proj"))
    first.set_blocked("external", True)
    first.set_blocked("terminal", False)
    second = make_policy(home)  # nuovo processo: rilegge il file
    snap = second.snapshot()
    assert snap["kill_switches"] == {"terminal": False, "filesystem": False, "external": True, "knowledge": False, "host_terminal": True}
    assert [r["path"] for r in snap["allowlist"]] == [os.path.realpath(home / "ws" / "proj")]
    assert snap["allowlist"][0]["added_at"]  # data di autorizzazione conservata


# --------------------------------------------------------------------------- file di stato: errori, fail-closed

def state_file(home):
    return home / "jarvis" / "data" / "policy.json"


def test_corrupt_state_file_falls_back_to_safe_defaults_and_is_quarantined(home):
    path = state_file(home)
    path.write_text("{non è json", encoding="utf-8")
    policy = make_policy(home)
    assert policy.snapshot()["kill_switches"]["terminal"] is True
    assert policy.snapshot()["allowlist"] == []
    assert not path.exists()  # non viene riutilizzato né sovrascritto...
    quarantined = list(path.parent.glob("policy.json.corrupt-*"))
    assert len(quarantined) == 1
    assert quarantined[0].read_text(encoding="utf-8") == "{non è json"  # ...ma conservato intatto


def test_unknown_version_is_treated_as_corrupt(home):
    state_file(home).write_text(json.dumps({"version": 99, "kill_switches": {}, "allowlist": []}), encoding="utf-8")
    policy = make_policy(home)
    assert policy.snapshot()["allowlist"] == []
    assert len(list(state_file(home).parent.glob("policy.json.corrupt-*"))) == 1


def test_policy_file_written_before_7_3_keeps_knowledge_unblocked_and_other_values(home):
    state_file(home).write_text(
        json.dumps({"version": 1, "kill_switches": {"terminal": False, "filesystem": True, "external": False}, "allowlist": []}),
        encoding="utf-8",
    )
    policy = make_policy(home)
    assert policy.snapshot()["kill_switches"] == {"terminal": False, "filesystem": True, "external": False, "knowledge": False, "host_terminal": True}
    assert policy.is_blocked("knowledge") is False
    policy.set_blocked("knowledge", True)
    assert make_policy(home).is_blocked("knowledge") is True          # ora il file ha la chiave e viene rispettata


def test_non_boolean_knowledge_switch_is_read_as_blocked(home):
    state_file(home).write_text(json.dumps({"version": 1, "kill_switches": {"knowledge": "si"}, "allowlist": []}), encoding="utf-8")
    assert make_policy(home).is_blocked("knowledge") is True


def test_non_boolean_kill_switch_is_read_as_blocked(home):
    state_file(home).write_text(
        json.dumps({"version": 1, "kill_switches": {"filesystem": "no", "external": 0, "terminal": False}, "allowlist": []}),
        encoding="utf-8",
    )
    snap = make_policy(home).snapshot()["kill_switches"]
    assert snap["filesystem"] is True  # valore manomesso → bloccato
    assert snap["external"] is True
    assert snap["terminal"] is False  # un booleano valido viene rispettato


def test_hand_edited_unsafe_roots_are_dropped_on_load(home):
    good = os.path.realpath(home / "ws" / "proj")
    state_file(home).write_text(
        json.dumps({
            "version": 1,
            "kill_switches": {},
            "allowlist": [
                {"path": "/", "added_at": "x"},
                {"path": "/etc", "added_at": "x"},
                {"path": str(home / "jarvis" / "data"), "added_at": "x"},
                {"path": "relativo", "added_at": "x"},
                {"path": 42},
                "stringa",
                {"path": good, "added_at": "2026-01-01T00:00:00+00:00"},
                {"path": good, "added_at": "doppione"},
            ],
        }),
        encoding="utf-8",
    )
    roots = make_policy(home).snapshot()["allowlist"]
    assert [r["path"] for r in roots] == [good]
    assert roots[0]["added_at"] == "2026-01-01T00:00:00+00:00"


def test_failed_save_rolls_back_memory_and_leaves_no_partial_file(home, monkeypatch):
    policy = make_policy(home)
    policy.set_blocked("filesystem", True)  # stato salvato valido
    before = state_file(home).read_text(encoding="utf-8")

    def boom(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tool_policy.os, "replace", boom)
    with pytest.raises(PolicyError, match="salvare"):
        policy.set_blocked("filesystem", False)
    with pytest.raises(PolicyError, match="salvare"):
        policy.add_root(str(home / "ws" / "proj"))
    assert policy.is_blocked("filesystem") is True  # la memoria non diverge dal disco
    assert policy.snapshot()["allowlist"] == []
    assert state_file(home).read_text(encoding="utf-8") == before
    assert not list(state_file(home).parent.glob("*.tmp"))  # nessun file temporaneo residuo
