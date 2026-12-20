"""FileSystem read-only dell'MCP locale e esecutore dei tool (Blocco 5.1)."""
import asyncio
import json
import os
import time

import pytest

from app.core.config import Settings
from app.services import fs_tools
from app.services.local_tools import SlidingWindowLimiter, ToolRuntime
from app.services.tool_audit import AuditWriteError, ToolAuditor
from app.services.tool_policy import PathDenied, ToolPolicy

pytestmark = pytest.mark.asyncio

SECRET_MARKER = "CONTENUTO-RISERVATO-XYZ"


def make_runtime(tmp_path, **overrides):
    settings = Settings(
        _env_file=None,
        TOOLS_POLICY_FILE=str(tmp_path / "jarvis" / "policy.json"),
        TOOL_AUDIT_LOG_FILE=str(tmp_path / "jarvis" / "tool_audit.log"),
        **overrides,
    )
    (tmp_path / "jarvis").mkdir(exist_ok=True)
    policy = ToolPolicy(settings.TOOLS_POLICY_FILE, protected_paths=[tmp_path / "jarvis"])
    return ToolRuntime(settings, policy=policy, auditor=ToolAuditor(settings.TOOL_AUDIT_LOG_FILE))


@pytest.fixture
def world(tmp_path):
    ws = tmp_path / "ws"
    proj = ws / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "README.md").write_text("# Progetto\nriga due\n", encoding="utf-8")
    (proj / "src" / "main.py").write_text("print('ciao')\n", encoding="utf-8")
    (proj / ".env").write_text(f"API_KEY={SECRET_MARKER}\n", encoding="utf-8")
    (proj / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    (proj / "deploy.pem").write_text(SECRET_MARKER, encoding="utf-8")
    (proj / ".git").mkdir()
    (proj / ".git" / "config").write_text(f"token={SECRET_MARKER}", encoding="utf-8")
    (proj / "blob.bin").write_bytes(b"\x89PNG\r\n\x00\x00dati")
    outside = ws / "outside"
    outside.mkdir()
    (outside / "private.txt").write_text(SECRET_MARKER, encoding="utf-8")
    rt = make_runtime(tmp_path)
    rt.policy.set_blocked("terminal", True)
    rt.policy.add_root(str(proj))
    yield rt, tmp_path, os.path.realpath(proj), outside
    rt.close()


async def call(rt, tool, **arguments):
    return await rt.call(tool, arguments, actor="admin", origin="test")


def audit_events(rt):
    return [json.loads(x) for x in rt.auditor.path.read_text(encoding="utf-8").splitlines()]


def last_event(rt):
    return audit_events(rt)[-1]


# ---------------------------------------------------------------------------------------------- catalogo

async def test_catalog_is_mcp_shaped_and_reports_blocked_state(world):
    rt, *_ = world
    tools = {t["name"]: t for t in rt.list_tools()}
    assert set(tools) == {"fs_list_roots", "fs_list_dir", "fs_read_file", "terminal_run", "host_terminal_run", "knowledge_search", "lightrag_search", "handoff_map", "handoff_extract", "source_read", "workdir_read", "workdir_snapshot", "workdir_diff", "workdir_restore", "workdir_recover", "original_apply", "original_undo", "digest_plan", "digest_run", "digest_read", "study_create", "file_create", "image_generate", "saved_tool_list", "saved_tool_run", "saved_tool_save"}
    read = tools["fs_read_file"]
    assert read["description"] and read["readOnly"] is True and read["blocked"] is False
    schema = read["inputSchema"]
    assert schema["type"] == "object" and "path" in schema["properties"] and schema["required"] == ["path"]
    assert schema["additionalProperties"] is False
    assert tools["terminal_run"]["blocked"] is True and tools["terminal_run"]["readOnly"] is False  # bloccato di default
    assert tools["terminal_run"]["mayRequireApproval"] is True and tools["fs_read_file"]["mayRequireApproval"] is False
    assert tools["terminal_run"]["inputSchema"]["properties"]["language"]["enum"] == ["bash", "python"]
    rt.policy.set_blocked("filesystem", True)
    blocked_now = {t["name"]: t["blocked"] for t in rt.list_tools()}
    assert blocked_now == {"fs_list_roots": True, "fs_list_dir": True, "fs_read_file": True, "terminal_run": True, "host_terminal_run": True, "knowledge_search": False, "lightrag_search": False,
                           "handoff_map": True, "handoff_extract": True, "source_read": False, "workdir_read": True,
                               "workdir_snapshot": True, "workdir_diff": True, "workdir_restore": True, "workdir_recover": True, "original_apply": True, "original_undo": True, "digest_plan": True, "digest_run": True, "digest_read": True, "study_create": False, "file_create": False, "image_generate": False, "saved_tool_list": False, "saved_tool_run": False, "saved_tool_save": False}
    search = tools["lightrag_search"]
    assert search["category"] == "knowledge" and search["readOnly"] is True and search["mayRequireApproval"] is False
    assert search["inputSchema"]["required"] == ["query"] and search["inputSchema"]["properties"]["mode"]["enum"] == ["hybrid", "local", "global"]
    rt.policy.set_blocked("knowledge", True)
    assert {t["name"]: t["blocked"] for t in rt.list_tools()}["lightrag_search"] is True


# ------------------------------------------------------------------------------------------- fs_list_roots

async def test_list_roots_returns_only_active_roots(world):
    rt, tmp, proj, _ = world
    res = await call(rt, "fs_list_roots")
    assert not res.is_error and res.data == {"roots": [proj]}


# -------------------------------------------------------------------------------------------- fs_read_file

async def test_read_file_returns_text_and_metadata(world):
    rt, _, proj, _ = world
    res = await call(rt, "fs_read_file", path=f"{proj}/README.md")
    assert not res.is_error
    assert res.data["content"] == "# Progetto\nriga due\n"
    assert res.data["size"] == len("# Progetto\nriga due\n".encode())
    assert res.data["eof"] is True and res.data["truncated"] is False
    assert res.data["next_offset"] == res.data["size"]
    assert res.audit_id and res.duration_ms >= 0


async def test_read_file_pages_through_multibyte_text_without_corruption(world):
    rt, _, proj, _ = world
    original = "àèì€😀ñ" * 40 + "fine"
    with open(f"{proj}/utf8.txt", "w", encoding="utf-8") as fh:
        fh.write(original)
    collected, offset, guard = "", 0, 0
    while True:
        res = await call(rt, "fs_read_file", path=f"{proj}/utf8.txt", offset=offset, max_bytes=7)
        assert not res.is_error
        assert "�" not in res.data["content"]  # nessun carattere spezzato a metà
        collected += res.data["content"]
        offset = res.data["next_offset"]
        guard += 1
        assert guard < 500
        if res.data["eof"]:
            break
    assert collected == original


async def test_read_file_makes_progress_even_with_max_bytes_below_one_character(world):
    rt, _, proj, _ = world
    with open(f"{proj}/emoji.txt", "w", encoding="utf-8") as fh:
        fh.write("😀")  # 4 byte
    res = await call(rt, "fs_read_file", path=f"{proj}/emoji.txt", max_bytes=2)
    assert not res.is_error and res.data["bytes_read"] == 2 and res.data["next_offset"] == 2  # niente loop infinito


async def test_read_file_respects_server_cap_over_requested_size(tmp_path):
    rt = make_runtime(tmp_path, FS_MAX_READ_BYTES=10)
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / "big.txt").write_text("0123456789" * 5, encoding="utf-8")
    rt.policy.add_root(str(proj))
    res = await call(rt, "fs_read_file", path=f"{os.path.realpath(proj)}/big.txt", max_bytes=1_000_000)
    assert res.data["bytes_read"] == 10 and res.data["truncated"] is True and res.data["next_offset"] == 10
    assert res.data["content"] == "0123456789"
    rt.close()


async def test_read_file_offset_past_the_end_is_empty_eof(world):
    rt, _, proj, _ = world
    res = await call(rt, "fs_read_file", path=f"{proj}/README.md", offset=10_000)
    assert not res.is_error and res.data["content"] == "" and res.data["eof"] is True


async def test_read_file_refuses_binary(world):
    rt, _, proj, _ = world
    res = await call(rt, "fs_read_file", path=f"{proj}/blob.bin")
    assert res.is_error and res.code == "binary_file" and res.data is None
    assert last_event(rt)["outcome"] == "error"


async def test_read_file_on_a_directory_and_on_a_missing_file(world):
    rt, _, proj, _ = world
    assert (await call(rt, "fs_read_file", path=f"{proj}/src")).code == "is_directory"
    missing = await call(rt, "fs_read_file", path=f"{proj}/nope.txt")
    assert missing.is_error and missing.code == "not_found"


async def test_read_file_refuses_fifo_without_hanging(world):
    rt, _, proj, _ = world
    os.mkfifo(f"{proj}/pipe")
    res = await asyncio.wait_for(call(rt, "fs_read_file", path=f"{proj}/pipe"), timeout=5)
    assert res.is_error and res.code == "not_regular_file"


# --------------------------------------------------------------------------------- sicurezza: percorsi vietati

@pytest.mark.parametrize("rel,code", [
    ("/.env", "sensitive_path"),
    ("/deploy.pem", "sensitive_path"),
    ("/.git/config", "sensitive_path"),
    ("/../outside/private.txt", "outside_allowlist"),
    ("/src/../../outside/private.txt", "outside_allowlist"),
])
async def test_forbidden_paths_are_denied_and_never_leak_content(world, rel, code):
    rt, _, proj, _ = world
    res = await call(rt, "fs_read_file", path=proj + rel)
    assert res.is_error and res.code == code and res.data is None
    assert SECRET_MARKER not in json.dumps(res.to_dict())
    event = last_event(rt)
    assert event["outcome"] == "denied" and event["code"] == code and event["tool"] == "fs_read_file"


async def test_absolute_system_files_and_unauthorised_folders_are_denied(world):
    rt, _, _, outside = world
    for target in ("/etc/passwd", "/proc/self/environ", f"{outside}/private.txt", "/"):
        res = await call(rt, "fs_read_file", path=target)
        assert res.is_error and res.code == "outside_allowlist", target
        assert SECRET_MARKER not in json.dumps(res.to_dict())


async def test_symlinks_cannot_escape_the_root(world):
    rt, _, proj, outside = world
    os.symlink(f"{outside}/private.txt", f"{proj}/leak.txt")
    os.symlink(outside, f"{proj}/portal")
    os.symlink("/etc/passwd", f"{proj}/passwd")
    for rel in ("/leak.txt", "/portal/private.txt", "/passwd"):
        res = await call(rt, "fs_read_file", path=proj + rel)
        assert res.is_error and res.code == "outside_allowlist", rel
        assert SECRET_MARKER not in json.dumps(res.to_dict())
    listing = await call(rt, "fs_list_dir", path=f"{proj}/portal")
    assert listing.is_error and listing.code == "outside_allowlist"


async def test_file_layer_refuses_to_follow_a_symlink_even_if_called_directly(world):
    rt, _, proj, outside = world
    link = f"{proj}/late"
    os.symlink(f"{outside}/private.txt", link)
    # Il livello file, anche chiamato direttamente col percorso NON risolto, rifiuta di seguire il collegamento.
    with pytest.raises(fs_tools.FsToolError) as info:
        fs_tools.read_text_file(link, offset=0, max_bytes=100, verify=lambda p: None)
    assert info.value.code == "symlink_refused"


async def test_file_layer_rechecks_the_real_path_of_the_opened_descriptor(world):
    rt, _, proj, outside = world
    seen = []

    def spy(path):
        seen.append(path)

    fs_tools.read_text_file(f"{proj}/README.md", offset=0, max_bytes=100, verify=spy)
    assert seen == [f"{proj}/README.md"]  # il percorso reale del fd è stato passato al controllo

    def reject(path):
        raise PathDenied("outside_allowlist", "fuori")

    with pytest.raises(PathDenied):
        fs_tools.read_text_file(f"{proj}/README.md", offset=0, max_bytes=100, verify=reject)
    with pytest.raises(PathDenied):
        fs_tools.list_directory(f"{proj}", max_entries=10, is_hidden=lambda n: False, verify=reject)


async def test_directory_symlink_is_refused_by_the_listing_layer(world):
    rt, _, proj, outside = world
    os.symlink(outside, f"{proj}/portal")
    with pytest.raises(fs_tools.FsToolError) as info:
        fs_tools.list_directory(f"{proj}/portal", max_entries=10, is_hidden=lambda n: False, verify=lambda p: None)
    assert info.value.code in {"symlink_refused", "not_a_directory"}


# ------------------------------------------------------------------------------------------- fs_list_dir

async def test_list_dir_orders_dirs_first_hides_sensitive_and_does_not_follow_links(world):
    rt, _, proj, outside = world
    os.symlink(outside, f"{proj}/portal")
    os.symlink(f"{proj}/README.md", f"{proj}/alias.md")
    res = await call(rt, "fs_list_dir", path=proj)
    assert not res.is_error
    names = [e["name"] for e in res.data["entries"]]
    assert names == ["src", ".env.example", "alias.md", "blob.bin", "portal", "README.md"]  # cartelle prima, poi A-Z
    kinds = {e["name"]: e["type"] for e in res.data["entries"]}
    assert kinds["src"] == "dir" and kinds["README.md"] == "file" and kinds["blob.bin"] == "file"
    assert kinds["portal"] == "symlink" and kinds["alias.md"] == "symlink"  # elencati, mai seguiti
    for hidden in (".env", "deploy.pem", ".git"):
        assert hidden not in kinds
    assert ".env.example" in kinds  # il modello di configurazione è visibile
    assert res.data["hidden"] == 3
    assert next(e for e in res.data["entries"] if e["name"] == "README.md")["size"] == len("# Progetto\nriga due\n".encode())
    assert res.data["truncated"] is False and res.data["total"] == len(kinds)
    assert SECRET_MARKER not in json.dumps(res.to_dict())


async def test_list_dir_truncates_at_the_configured_limit(tmp_path):
    rt = make_runtime(tmp_path, FS_MAX_LIST_ENTRIES=3)
    proj = tmp_path / "p"
    proj.mkdir()
    for i in range(8):
        (proj / f"f{i}.txt").write_text("x", encoding="utf-8")
    rt.policy.add_root(str(proj))
    res = await call(rt, "fs_list_dir", path=str(os.path.realpath(proj)))
    assert len(res.data["entries"]) == 3 and res.data["total"] == 8 and res.data["truncated"] is True
    assert [e["name"] for e in res.data["entries"]] == ["f0.txt", "f1.txt", "f2.txt"]
    rt.close()


async def test_list_dir_on_a_file_and_on_a_missing_path(world):
    rt, _, proj, _ = world
    assert (await call(rt, "fs_list_dir", path=f"{proj}/README.md")).code == "not_a_directory"
    assert (await call(rt, "fs_list_dir", path=f"{proj}/nope")).code == "not_found"


async def test_list_dir_with_non_utf8_filename_stays_serialisable(world):
    rt, _, proj, _ = world
    with open(os.path.join(os.fsencode(proj), b"\xff\xfe-strano.txt"), "w"):
        pass
    res = await call(rt, "fs_list_dir", path=proj)
    assert not res.is_error
    json.dumps(res.to_dict(), ensure_ascii=False).encode("utf-8")  # non solleva


# --------------------------------------------------------------------------------------------- kill switch

async def test_kill_switch_blocks_immediately_and_is_audited(world):
    rt, _, proj, _ = world
    assert not (await call(rt, "fs_read_file", path=f"{proj}/README.md")).is_error
    rt.policy.set_blocked("filesystem", True)
    for tool, args in (("fs_read_file", {"path": f"{proj}/README.md"}), ("fs_list_dir", {"path": proj}), ("fs_list_roots", {})):
        res = await call(rt, tool, **args)
        assert res.is_error and res.code == "tool_blocked" and res.data is None
        assert last_event(rt)["outcome"] == "blocked" and last_event(rt)["tool"] == tool
    rt.policy.set_blocked("filesystem", False)
    assert not (await call(rt, "fs_read_file", path=f"{proj}/README.md")).is_error


async def test_other_kill_switches_do_not_block_the_filesystem(world):
    rt, _, proj, _ = world
    rt.policy.set_blocked("terminal", True)
    rt.policy.set_blocked("external", True)
    assert not (await call(rt, "fs_list_dir", path=proj)).is_error


# ---------------------------------------------------------------------------------------- argomenti, limiti

async def test_unknown_tool_and_invalid_arguments_are_rejected_and_audited(world):
    rt, _, proj, _ = world
    res = await call(rt, "rm_rf")
    assert res.code == "unknown_tool" and last_event(rt)["outcome"] == "invalid"
    bad = [
        ("fs_read_file", {}),  # path mancante
        ("fs_read_file", {"path": 5}),
        ("fs_read_file", {"path": f"{proj}/README.md", "offset": -1}),
        ("fs_read_file", {"path": f"{proj}/README.md", "max_bytes": 0}),
        ("fs_read_file", {"path": f"{proj}/README.md", "mode": "w"}),  # argomento extra: mai ignorato
        ("fs_list_roots", {"path": "/"}),
    ]
    for tool, args in bad:
        res = await rt.call(tool, args, actor="admin", origin="test")
        assert res.is_error and res.code == "invalid_arguments", (tool, args)
        assert last_event(rt)["outcome"] == "invalid"
    not_object = await rt.call("fs_list_dir", ["/etc"], actor="admin", origin="test")  # type: ignore[arg-type]
    assert not_object.code == "invalid_arguments"
    none_args = await rt.call("fs_list_roots", None, actor="admin", origin="test")
    assert not none_args.is_error  # None = nessun argomento


async def test_rate_limit_blocks_the_burst_and_is_audited(tmp_path):
    rt = make_runtime(tmp_path, TOOL_RATE_LIMIT_PER_MIN=2)
    results = [await call(rt, "fs_list_roots") for _ in range(4)]
    assert [r.is_error for r in results] == [False, False, True, True]
    assert results[2].code == "rate_limited"
    assert last_event(rt)["outcome"] == "rate_limited"
    rt.close()


async def test_sliding_window_limiter_recovers_after_the_window():
    now = [0.0]
    limiter = SlidingWindowLimiter(2, window_s=60, clock=lambda: now[0])
    assert limiter.allow() and limiter.allow() and not limiter.allow()
    now[0] = 59.9
    assert not limiter.allow()
    now[0] = 60.1
    assert limiter.allow()


async def test_slow_operations_time_out(tmp_path, monkeypatch):
    rt = make_runtime(tmp_path, TOOL_TIMEOUT_S=1)
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / "a.txt").write_text("x", encoding="utf-8")
    rt.policy.add_root(str(proj))
    real_read = fs_tools.read_text_file

    def slow(*a, **k):
        time.sleep(1.4)
        return real_read(*a, **k)

    monkeypatch.setattr(fs_tools, "read_text_file", slow)
    started = time.monotonic()
    res = await call(rt, "fs_read_file", path=f"{os.path.realpath(proj)}/a.txt")
    assert res.is_error and res.code == "timeout" and res.data is None
    assert time.monotonic() - started < 1.35  # ha risposto allo scadere del timeout, non a fine lettura
    assert last_event(rt)["outcome"] == "error" and last_event(rt)["code"] == "timeout"
    rt.close()


async def test_unexpected_errors_do_not_leak_internals(world, monkeypatch):
    rt, _, proj, _ = world

    def explode(*a, **k):
        raise RuntimeError("percorso interno /app/segreto.py")

    monkeypatch.setattr(fs_tools, "read_text_file", explode)
    res = await call(rt, "fs_read_file", path=f"{proj}/README.md")
    assert res.is_error and res.code == "internal_error"
    assert "segreto" not in json.dumps(res.to_dict())
    assert last_event(rt)["outcome"] == "error"


# ------------------------------------------------------------------------------------------------- audit

async def test_every_call_is_audited_exactly_once_with_actor_origin_and_chat(world):
    rt, _, proj, _ = world
    before = len(audit_events(rt))
    await rt.call("fs_read_file", {"path": f"{proj}/README.md"}, actor="giovanni", origin="agent", chat_id="chat-9")
    await rt.call("fs_read_file", {"path": "/etc/passwd"}, actor="giovanni", origin="agent", chat_id="chat-9")
    await rt.call("fs_nope", {}, actor="giovanni", origin="agent")
    events = audit_events(rt)[before:]
    assert [e["outcome"] for e in events] == ["ok", "denied", "invalid"]
    assert all(e["actor"] == "giovanni" and e["origin"] == "agent" for e in events)
    assert events[0]["chat_id"] == "chat-9"
    assert events[0]["args"] == {"path": f"{proj}/README.md"}
    assert events[0]["summary"]["bytes"] == len("# Progetto\nriga due\n".encode())
    assert events[0]["summary"]["path"] == f"{proj}/README.md"  # percorso risolto, per le indagini
    assert events[1]["args"] == {"path": "/etc/passwd"}  # anche il tentativo rifiutato è tracciato


async def test_audit_never_contains_file_content(world):
    rt, _, proj, _ = world
    await call(rt, "fs_read_file", path=f"{proj}/README.md")
    await call(rt, "fs_read_file", path=f"{proj}/.env")
    await call(rt, "fs_list_dir", path=proj)
    raw = rt.auditor.path.read_text(encoding="utf-8")
    assert SECRET_MARKER not in raw
    assert "riga due" not in raw and "Progetto" not in raw


async def test_if_the_audit_cannot_be_written_the_data_is_withheld(world, monkeypatch):
    rt, _, proj, _ = world

    def broken(**kwargs):
        raise AuditWriteError("disco pieno")

    monkeypatch.setattr(rt.auditor, "record", broken)
    res = await call(rt, "fs_read_file", path=f"{proj}/README.md")
    assert res.is_error and res.code == "audit_unavailable" and res.data is None
    assert "Progetto" not in json.dumps(res.to_dict())  # nessun accesso senza traccia
    denied = await call(rt, "fs_read_file", path="/etc/passwd")
    assert denied.is_error and denied.code == "outside_allowlist"  # i rifiuti restano rifiuti
