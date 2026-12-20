"""Blocco 8.2: snapshot, diff, ripristino, applica sull'originale (con approvazione) e annulla."""
import asyncio
import os

import pytest

from tests.test_handoff_tools import env, call as _call, workdir, handoff_text, A  # noqa: F401

pytestmark = pytest.mark.asyncio


async def extract(rt, ws):
    r = await _call(rt, "handoff_extract", kind="workspace", ref=str(ws / "handoff.md"), all=True)
    assert not r.is_error
    return r


async def wait_pending(rt):
    for _ in range(300):
        if rt.approvals.pending():
            return rt.approvals.pending()[0]
        await asyncio.sleep(0.01)
    raise AssertionError("nessuna approvazione in attesa")


async def apply(rt, path, target, approve=True, mutate=None):
    task = asyncio.create_task(_call(rt, "original_apply", path=path, target=str(target), human_explanation="test"))
    if approve is None:
        return task
    pend = await wait_pending(rt)
    if mutate:
        mutate()
    rt.approvals.decide(pend["id"], approve, "giovanni")
    return await task


def edit(rt, rel, text):
    with open(os.path.join(workdir(rt), rel), "w", encoding="utf-8", newline="") as f:
        f.write(text)


async def test_extract_takes_baseline_snapshot_and_diff_sees_edits(env):
    rt, ws, _ = env
    r = await extract(rt, ws)
    assert r.data["snapshot"]["id"] == "s0001" and r.data["snapshot"]["files"] == 2
    d = await _call(rt, "workdir_diff")
    assert d.data["counts"] == {"added": 0, "modified": 0, "deleted": 0}
    edit(rt, "backend/a.py", A.replace("return 1", "return 99"))
    d = await _call(rt, "workdir_diff", path="backend/a.py")
    assert d.data["state"] == "modificato" and "+    return 99" in d.data["diff"]["text"]
    d = await _call(rt, "workdir_diff")
    assert [m["path"] for m in d.data["modified"]] == ["backend/a.py"]


async def test_restore_goes_back_and_saves_pre_restore_snapshot(env):
    rt, ws, _ = env
    await extract(rt, ws)
    edit(rt, "backend/a.py", "rotto\n")
    r = await _call(rt, "workdir_restore", path="backend/a.py", snapshot="s0001", human_explanation="x")
    assert not r.is_error and r.data["snapshot_before_restore"] == "s0002"
    assert open(os.path.join(workdir(rt), "backend/a.py"), encoding="utf-8").read() == A
    back = await _call(rt, "workdir_restore", path="backend/a.py", snapshot="s0002", human_explanation="x")
    assert open(os.path.join(workdir(rt), "backend/a.py")).read() == "rotto\n" and not back.is_error


async def test_restore_unknown_file_or_snapshot_refused(env):
    rt, ws, _ = env
    await extract(rt, ws)
    assert (await _call(rt, "workdir_restore", path="nope.py", snapshot="s0001", human_explanation="x")).code == "not_in_snapshot"
    assert (await _call(rt, "workdir_restore", path="backend/a.py", snapshot="s0099", human_explanation="x")).is_error
    assert (await _call(rt, "workdir_restore", path="../x", snapshot="s0001", human_explanation="x")).code == "invalid_path"


async def test_apply_requires_approval_then_writes_verifies_and_undo_restores(env):
    rt, ws, _ = env
    await extract(rt, ws)
    target = ws / "a.py"
    target.write_text("vecchio\n")
    os.chmod(target, 0o640)
    edit(rt, "backend/a.py", "nuovo\n")
    task = await apply(rt, "backend/a.py", target, approve=None)
    pend = await wait_pending(rt)
    assert pend["details"]["language"] == "diff" and "-vecchio" in pend["details"]["code"] and "+nuovo" in pend["details"]["code"]
    assert target.read_text() == "vecchio\n"                                   # finché non approvi, non si tocca
    rt.approvals.decide(pend["id"], True, "giovanni")
    r = await task
    assert not r.is_error and r.data["status"] == "applied" and r.data["apply_id"] == "a0001"
    assert target.read_text() == "nuovo\n" and (os.stat(target).st_mode & 0o777) == 0o640
    assert not [p for p in os.listdir(ws) if p.endswith(".tmp")]
    u = await _call(rt, "original_undo", apply_id="a0001", human_explanation="x")
    assert u.data["status"] == "undone" and target.read_text() == "vecchio\n"
    assert (await _call(rt, "original_undo", apply_id="a0001", human_explanation="x")).code == "already_undone"


@pytest.mark.parametrize("approve,code", [(False, "approval_rejected")])
async def test_apply_rejected_leaves_original(env, approve, code):
    rt, ws, _ = env
    await extract(rt, ws)
    target = ws / "a.py"
    target.write_text("vecchio\n")
    edit(rt, "backend/a.py", "nuovo\n")
    r = await apply(rt, "backend/a.py", target, approve=False)
    assert r.is_error and r.code == code and target.read_text() == "vecchio\n"


async def test_apply_expired_approval(env):
    rt, ws, _ = env
    await extract(rt, ws)
    target = ws / "a.py"
    target.write_text("vecchio\n")
    edit(rt, "backend/a.py", "nuovo\n")
    rt.approvals._timeout_s = 0.05
    r = await _call(rt, "original_apply", path="backend/a.py", target=str(target), human_explanation="x")
    assert r.is_error and r.code == "approval_expired" and target.read_text() == "vecchio\n"


async def test_apply_blocked_if_original_changes_during_approval(env):
    rt, ws, _ = env
    await extract(rt, ws)
    target = ws / "a.py"
    target.write_text("vecchio\n")
    edit(rt, "backend/a.py", "nuovo\n")
    r = await apply(rt, "backend/a.py", target, mutate=lambda: target.write_text("cambiato da altri\n"))
    assert r.code == "changed_during_approval" and target.read_text() == "cambiato da altri\n"


async def test_apply_new_file_and_undo_removes_it(env):
    rt, ws, _ = env
    await extract(rt, ws)
    target = ws / "nuovo.py"
    r = await apply(rt, "backend/a.py", target)
    assert r.data["new_file"] is True and target.read_text() == A
    u = await _call(rt, "original_undo", apply_id=r.data["apply_id"], human_explanation="x")
    assert u.data["removed_new_file"] is True and not target.exists()


async def test_undo_refuses_when_file_changed_after_apply(env):
    rt, ws, _ = env
    await extract(rt, ws)
    target = ws / "a.py"
    target.write_text("vecchio\n")
    edit(rt, "backend/a.py", "nuovo\n")
    r = await apply(rt, "backend/a.py", target)
    target.write_text("lavoro dell'utente\n")
    u = await _call(rt, "original_undo", apply_id=r.data["apply_id"], human_explanation="x")
    assert u.code == "changed_since_apply" and target.read_text() == "lavoro dell'utente\n"


async def test_apply_identical_is_a_noop_without_approval(env):
    rt, ws, _ = env
    await extract(rt, ws)
    target = ws / "a.py"
    target.write_text(A)
    r = await _call(rt, "original_apply", path="backend/a.py", target=str(target), human_explanation="x")
    assert r.data["status"] == "unchanged" and rt.approvals.pending() == []


async def test_apply_refuses_outside_roots_symlink_binary_and_missing(env, tmp_path):
    rt, ws, _ = env
    await extract(rt, ws)
    outside = tmp_path / "fuori.py"
    outside.write_text("x")
    assert (await _call(rt, "original_apply", path="backend/a.py", target=str(outside), human_explanation="x")).is_error
    real = ws / "real.py"
    real.write_text("r\n")
    (ws / "link.py").symlink_to(real)
    r = await apply(rt, "backend/a.py", ws / "link.py", approve=False)     # il link si risolve sul file vero (dentro la cartella autorizzata): serve il consenso
    assert r.code == "approval_rejected" and real.read_text() == "r\n" and (ws / "link.py").is_symlink()
    (ws / "bin.dat").write_bytes(b"\x00\x01\x02")
    assert (await _call(rt, "original_apply", path="backend/a.py", target=str(ws / "bin.dat"), human_explanation="x")).code == "binary_file"
    assert (await _call(rt, "original_apply", path="missing.py", target=str(ws / "q.py"), human_explanation="x")).code == "not_found"
    assert (await _call(rt, "original_apply", path="backend/a.py", target=str(ws / "no/dir/q.py"), human_explanation="x")).is_error
    assert rt.approvals.pending() == []


async def test_apply_audits_started_before_writing(env):
    rt, ws, _ = env
    await extract(rt, ws)
    target = ws / "a.py"
    target.write_text("v\n")
    edit(rt, "backend/a.py", "n\n")
    await apply(rt, "backend/a.py", target)
    import json
    log = [json.loads(x) for x in rt.auditor.path.read_text(encoding="utf-8").splitlines()]
    mine = [e["outcome"] for e in log if e.get("tool") == "original_apply"]
    assert mine[:2] == ["pending_approval", "started"] and mine[-1] == "ok"


async def test_apply_verify_failure_puts_original_back(env, monkeypatch):
    from app.services import local_tools as lt
    rt, ws, _ = env
    await extract(rt, ws)
    target = ws / "a.py"
    target.write_text("vecchio\n")
    edit(rt, "backend/a.py", "nuovo\n")
    real = lt._write_original
    calls = []

    def bad(path, data, mode, owner):
        calls.append(data)
        real(path, b"corrotto\n" if len(calls) == 1 else data, mode, owner)

    monkeypatch.setattr(lt, "_write_original", bad)
    r = await apply(rt, "backend/a.py", target)
    assert r.code == "verify_failed" and target.read_text() == "vecchio\n" and len(calls) == 2
    assert rt.snapshots.list_applies(__import__("app.services.sandbox", fromlist=["x"]).session_key("chat1")) == []


async def test_apply_blocked_if_target_path_repoints_during_approval(env):
    rt, ws, _ = env
    await extract(rt, ws)
    a, b = ws / "a.py", ws / "b.py"
    a.write_text("a\n")
    b.write_text("b\n")
    link = ws / "l.py"
    # il percorso passato è un file normale; durante l'attesa il resolver lo vede puntare altrove
    edit(rt, "backend/a.py", "nuovo\n")
    orig = rt.policy.resolve
    seen = []

    def flip(p):
        res = orig(p)
        seen.append(1)
        if len(seen) >= 2:
            res = type(res)(**{**res.__dict__, "real": str(b)}) if hasattr(res, "__dict__") else res
        return res

    rt.policy.resolve = flip
    r = await apply(rt, "backend/a.py", a)
    assert r.code == "target_changed" and a.read_text() == "a\n" and b.read_text() == "b\n"
    del link


async def test_apply_waiting_for_user_is_not_cut_by_the_short_tool_timeout(env):
    rt, ws, _ = env
    await extract(rt, ws)
    rt.settings.TOOL_TIMEOUT_S = 1                       # il tetto generico dei tool locali (15 s) non deve valere qui
    target = ws / "a.py"
    target.write_text("vecchio\n")
    edit(rt, "backend/a.py", "nuovo\n")
    task = asyncio.create_task(_call(rt, "original_apply", path="backend/a.py", target=str(target), human_explanation="x"))
    pend = await wait_pending(rt)
    await asyncio.sleep(1.5)
    assert rt.approvals.pending()                        # dopo 1,5 s la richiesta è ancora viva
    rt.approvals.decide(pend["id"], True, "giovanni")
    r = await task
    assert r.data["status"] == "applied" and target.read_text() == "nuovo\n"


async def test_apply_write_error_is_explained_and_leaves_original(env, monkeypatch):
    rt, ws, _ = env
    await extract(rt, ws)
    target = ws / "a.py"
    target.write_text("vecchio\n")
    edit(rt, "backend/a.py", "nuovo\n")

    real_replace = os.replace

    def deny(src, dst):
        if str(dst) == str(target):
            raise PermissionError(13, "Permission denied")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", deny)
    r = await apply(rt, "backend/a.py", target)
    monkeypatch.undo()
    assert r.code == "write_failed" and "Permission denied" in r.message
    assert target.read_text() == "vecchio\n" and not [p for p in os.listdir(ws) if p.endswith(".tmp")]


async def test_terminal_treats_authorized_folders_as_outside_the_sandbox(env, monkeypatch):
    from app.services import local_tools as lt
    rt, ws, _ = env
    rt.policy.set_blocked("terminal", False)
    assert rt.policy.active_roots()                          # c'è almeno una cartella autorizzata
    seen = {}
    real = lt.terminal_risk.assess

    def spy(language, code, *, workdir, allowed_roots=()):
        seen["roots"] = list(allowed_roots)
        return real(language, code, workdir=workdir, allowed_roots=allowed_roots)

    monkeypatch.setattr(lt.terminal_risk, "assess", spy)
    await rt.call("terminal_run", {"language": "python", "code": "print(1)", "human_explanation": "x"}, actor="giovanni", chat_id="chat1")
    assert seen["roots"] == []
    from app.services.terminal_risk import assess
    r = assess("python", "open('/projects/ciao.txt','w').write('x')", workdir="/w", allowed_roots=[])
    assert r.level != "low"


async def test_workdir_active_reflects_files_in_the_chat_workdir(env):
    from app.api.auto_chat import _workdir_active
    rt, ws, _ = env
    assert _workdir_active(rt, "chat1") is False and _workdir_active(rt, None) is False
    await extract(rt, ws)
    assert _workdir_active(rt, "chat1") is True and _workdir_active(rt, "altra-chat") is False


async def test_undo_without_id_takes_the_latest_open_apply_and_explains_when_none(env):
    rt, ws, _ = env
    await extract(rt, ws)
    none = await _call(rt, "original_undo", human_explanation="x")
    assert none.code == "nothing_to_undo"
    t1, t2 = ws / "uno.txt", ws / "due.txt"
    t1.write_text("1\n")
    t2.write_text("2\n")
    edit(rt, "backend/a.py", "nuovo\n")
    r1 = await apply(rt, "backend/a.py", t1)
    assert r1.data["snapshot"]["label"].startswith("dopo applica")
    r2 = await apply(rt, "backend/a.py", t2)
    u = await _call(rt, "original_undo", human_explanation="x")
    assert u.data["apply_id"] == r2.data["apply_id"] and t2.read_text() == "2\n" and t1.read_text() == "nuovo\n"
    u = await _call(rt, "original_undo", human_explanation="x")
    assert u.data["apply_id"] == r1.data["apply_id"] and t1.read_text() == "1\n"
    assert (await _call(rt, "original_undo", human_explanation="x")).code == "nothing_to_undo"


async def test_recent_tool_use_marks_chat_as_active_even_with_empty_workdir(env):
    from app.api.auto_chat import _workdir_active
    rt, ws, _ = env
    assert _workdir_active(rt, "nuova") is False
    await rt.call("fs_list_roots", {}, actor="giovanni", chat_id="nuova")
    assert _workdir_active(rt, "nuova") is True and _workdir_active(rt, "altra") is False
    rt._recent_calls["nuova"] -= 7 * 3600
    assert _workdir_active(rt, "nuova") is False


async def test_work_brief_describes_files_snapshots_and_open_applies(env):
    rt, ws, _ = env
    assert rt.work_brief("chat1") == "" and rt.work_brief(None) == ""
    await extract(rt, ws)
    brief = rt.work_brief("chat1")
    assert "backend/a.py" in brief and "frontend/b.ts" in brief and "s0001" in brief and "mai /root/workdir" in brief
    assert "annullabili" not in brief
    target = ws / "x.txt"
    target.write_text("v\n")
    edit(rt, "backend/a.py", "n\n")
    r = await apply(rt, "backend/a.py", target)
    assert f"{r.data['apply_id']} → {target}" in rt.work_brief("chat1")
    await _call(rt, "original_undo", human_explanation="x")
    assert "annullabili" not in rt.work_brief("chat1")
    assert rt.work_brief("altra-chat") == ""                         # nessuna perdita tra chat


async def test_work_brief_goes_into_agent_instructions_only_when_present():
    from app.services.agent import build_agent_instructions
    tools = [{"name": "workdir_read", "description": "d", "category": "filesystem", "mayRequireApproval": False, "inputSchema": {"type": "object", "properties": {}}}]
    assert "Stato di lavoro" not in build_agent_instructions(tools)
    out = build_agent_instructions(tools, work_brief="Stato di lavoro di questa chat: a.py")
    assert "Stato di lavoro di questa chat: a.py" in out and out.index("Stato di lavoro") < out.index("Strumenti disponibili:")


async def test_terminal_takes_a_baseline_snapshot_before_the_first_run(env):
    rt, ws, _ = env
    rt.policy.set_blocked("terminal", False)
    r = await rt.call("terminal_run", {"language": "bash", "code": "echo ciao > nuovo.txt", "human_explanation": "x"}, actor="giovanni", chat_id="chatT")
    assert not r.is_error
    from app.services.sandbox import session_key
    snaps = rt.snapshots.list_snapshots(session_key("chatT"))
    assert [x["label"] for x in snaps] == ["prima del terminale"] and snaps[0]["files"] == 0
    d = await rt.call("workdir_diff", {"human_explanation": "x"}, actor="giovanni", chat_id="chatT")
    assert d.data["added"] == ["nuovo.txt"]
    await rt.call("terminal_run", {"language": "bash", "code": "echo due > due.txt", "human_explanation": "x"}, actor="giovanni", chat_id="chatT")
    assert len(rt.snapshots.list_snapshots(session_key("chatT"))) == 1          # solo la prima volta


import shutil


def wipe_workdir(rt):
    shutil.rmtree(workdir(rt), ignore_errors=True)
    os.makedirs(workdir(rt), exist_ok=True)


async def test_recover_rebuilds_emptied_workdir(env):
    rt, ws, _ = env
    await extract(rt, ws)
    wipe_workdir(rt)
    assert "workdir_recover" in rt.work_brief("chat1")
    r = await _call(rt, "workdir_recover", human_explanation="x")
    assert not r.is_error and r.data["recovered"] == 2 and r.data["already_present"] == 0
    with open(os.path.join(workdir(rt), "backend/a.py"), encoding="utf-8") as f:
        assert f.read() == A
    d = await _call(rt, "workdir_diff")
    assert d.data["counts"] == {"added": 0, "modified": 0, "deleted": 0}


async def test_recover_never_overwrites_existing_files(env):
    rt, ws, _ = env
    await extract(rt, ws)
    edit(rt, "backend/a.py", "modifica mia\n")
    os.remove(os.path.join(workdir(rt), "backend/b.py")) if os.path.exists(os.path.join(workdir(rt), "backend/b.py")) else None
    r = await _call(rt, "workdir_recover", human_explanation="x")
    assert not r.is_error and r.data["already_present"] >= 1
    with open(os.path.join(workdir(rt), "backend/a.py"), encoding="utf-8") as f:
        assert f.read() == "modifica mia\n"


async def test_recover_without_snapshot_and_isolation(env):
    rt, ws, _ = env
    await extract(rt, ws)
    r = await _call(rt, "workdir_recover", chat="altra", human_explanation="x")
    assert r.is_error and r.code == "no_snapshot"
    bad = await _call(rt, "workdir_recover", snapshot="s0099", human_explanation="x")
    assert bad.is_error


async def test_digest_plan_empty_message_suggests_recover(env):
    rt, ws, _ = env
    await extract(rt, ws)
    wipe_workdir(rt)
    r = await _call(rt, "digest_plan", human_explanation="x")
    assert r.is_error and r.code == "empty_workdir"
