"""Tool `terminal_run` attraverso l'esecutore (Blocco 5.2): policy, rischio, approvazione umana, audit, sandbox reale."""
import asyncio
import json
import os
import shutil

import pytest

from app.services.local_tools import ToolRuntime, Sandbox
from app.services.sandbox import Capabilities
from app.services.tool_audit import AuditWriteError, ToolAuditor
from app.services.tool_policy import ToolPolicy
from tests.sandbox_support import live_processes, new_base, requires_sandbox, sandbox_settings


@pytest.fixture
def rt(tmp_path):
    base = new_base()
    (tmp_path / "jarvis").mkdir()
    settings = sandbox_settings(base, tmp_path)
    policy = ToolPolicy(settings.TOOLS_POLICY_FILE, protected_paths=[tmp_path / "jarvis"])
    runtime = ToolRuntime(settings, policy=policy, auditor=ToolAuditor(settings.TOOL_AUDIT_LOG_FILE))
    runtime.policy.set_blocked("terminal", False)
    yield runtime
    runtime.close()
    shutil.rmtree(base, ignore_errors=True)


def make_rt(tmp_path, **overrides):
    base = new_base()
    (tmp_path / "jarvis").mkdir(exist_ok=True)
    settings = sandbox_settings(base, tmp_path, **overrides)
    policy = ToolPolicy(settings.TOOLS_POLICY_FILE, protected_paths=[tmp_path / "jarvis"])
    runtime = ToolRuntime(settings, policy=policy, auditor=ToolAuditor(settings.TOOL_AUDIT_LOG_FILE))
    runtime.policy.set_blocked("terminal", False)
    return runtime, base


def events(rt):
    return [json.loads(x) for x in rt.auditor.path.read_text(encoding="utf-8").splitlines()]


async def call(rt, language, code, chat="c1", **extra):
    return await rt.call("terminal_run", {"language": language, "code": code, **extra}, actor="giovanni", chat_id=chat)


async def wait_pending(rt):
    for _ in range(200):
        if rt.approvals.pending():
            return rt.approvals.pending()[0]["id"]
        await asyncio.sleep(0.01)
    raise AssertionError("nessuna approvazione in attesa")


async def approve_when_asked(rt, approve=True):
    approval_id = await wait_pending(rt)
    rt.approvals.decide(approval_id, approve, "giovanni")
    return approval_id


# ------------------------------------------------------------------------------------------- policy e input

async def test_blocked_by_default_and_nothing_runs(tmp_path):
    base = new_base()
    (tmp_path / "jarvis").mkdir()
    settings = sandbox_settings(base, tmp_path)
    runtime = ToolRuntime(settings, policy=ToolPolicy(settings.TOOLS_POLICY_FILE, protected_paths=[tmp_path / "jarvis"]),
                          auditor=ToolAuditor(settings.TOOL_AUDIT_LOG_FILE))
    try:
        res = await call(runtime, "bash", "touch segno")
        assert res.is_error and res.code == "tool_blocked"
        assert not os.path.exists(base)  # nemmeno la cartella di lavoro è stata creata
        assert [e["outcome"] for e in events(runtime)] == ["blocked"]
    finally:
        runtime.close()


@pytest.mark.parametrize("args,code", [
    ({"language": "ruby", "code": "x"}, "invalid_arguments"),
    ({"language": "bash", "code": ""}, "invalid_arguments"),
    ({"language": "bash", "code": "echo", "timeout_s": 0}, "invalid_arguments"),
    ({"language": "bash", "code": "echo", "extra": 1}, "invalid_arguments"),
    ({"language": "bash", "code": "echo", "timeout_s": 31}, "timeout_too_long"),
    ({"language": "bash", "code": "x" * 50001}, "code_too_long"),
])
async def test_invalid_arguments_are_refused_before_anything_runs(rt, args, code):
    res = await rt.call("terminal_run", args, actor="giovanni", chat_id="c1")
    assert res.is_error and res.code == code
    assert [e["outcome"] for e in events(rt)] == ["invalid"] and not os.path.exists(rt.sandbox.session_path("c1"))


async def test_forbidden_commands_are_never_executed_nor_offered_for_approval(rt):
    res = await call(rt, "bash", "rm -rf /")
    assert res.is_error and res.code == "command_forbidden"
    assert rt.approvals.pending() == [] and rt.approvals.recent() == []
    last = events(rt)[-1]
    assert last["outcome"] == "denied" and last["code"] == "command_forbidden"
    assert not os.path.exists(rt.sandbox.session_path("c1"))


# ---------------------------------------------------------------------------------------------- esecuzione

@requires_sandbox
async def test_low_risk_run_is_audited_before_and_after_with_the_same_run_id(rt):
    code = "print('ciao')\nprint('USCITA-' + str(6 * 7))"
    res = await call(rt, "python", code)
    assert not res.is_error and res.data["stdout"] == "ciao\nUSCITA-42\n" and res.data["exit_code"] == 0
    assert res.data["risk"] == {"level": "low", "reasons": []} and res.data["approval"] is None
    started, final = events(rt)
    assert (started["outcome"], final["outcome"]) == ("started", "ok")
    assert started["summary"]["run_id"] == final["summary"]["run_id"] == res.data["run_id"]
    import hashlib
    assert started["summary"]["code_sha256"] == hashlib.sha256(code.encode()).hexdigest()
    assert started["args"]["code"] == code  # il codice eseguito è nel registro
    raw = rt.auditor.path.read_text()
    assert "USCITA-42" not in raw  # l'output non finisce nell'audit
    assert final["summary"]["network"] == "blocked" and final["summary"]["uid_dropped"] is True


@requires_sandbox
async def test_nonzero_exit_is_a_result_for_the_agent_not_a_tool_failure(rt):
    res = await call(rt, "bash", "echo guasto >&2; exit 4")
    assert res.is_error is False and res.data["exit_code"] == 4 and res.data["succeeded"] is False
    assert res.data["stderr"] == "guasto\n"
    last = events(rt)[-1]
    assert last["outcome"] == "error" and last["code"] == "exit_nonzero"


@requires_sandbox
async def test_timeout_and_output_limit_are_reported_with_codes(rt):
    t = await call(rt, "bash", "sleep 78", timeout_s=1)
    assert t.is_error is False and t.data["timed_out"] is True and t.data["killed_reason"] == "timeout"
    assert events(rt)[-1]["code"] == "timeout" and live_processes("sleep 78") == []
    rt.settings.TERMINAL_MAX_OUTPUT_BYTES = 1000
    rt.sandbox._settings = rt.settings
    flood = await call(rt, "bash", "yes riga", timeout_s=20)
    assert flood.data["killed_reason"] == "output_limit" and events(rt)[-1]["code"] == "output_limit"


@requires_sandbox
async def test_terminal_is_not_cut_by_the_generic_tool_timeout(tmp_path):
    runtime, base = make_rt(tmp_path, TOOL_TIMEOUT_S=1)
    try:
        res = await call(runtime, "bash", "sleep 2; echo finito")
        assert not res.is_error and res.data["stdout"] == "finito\n"
    finally:
        runtime.close()
        shutil.rmtree(base, ignore_errors=True)


@requires_sandbox
async def test_workdir_persists_between_calls_of_the_same_chat(rt):
    await call(rt, "bash", "echo memoria > m.txt")
    res = await call(rt, "bash", "cat m.txt")
    assert res.data["stdout"] == "memoria\n"
    other = await call(rt, "bash", "ls -A", chat="altra")
    assert "m.txt" not in other.data["stdout"]


# --------------------------------------------------------------------------------------------- approvazione

@requires_sandbox
async def test_network_script_waits_for_approval_then_runs_with_network(rt):
    code = "import socket\nsocket.socket(socket.AF_INET)\nprint('rete-ok')"
    task = asyncio.create_task(call(rt, "python", code))
    approval_id = await wait_pending(rt)
    assert not task.done()
    pending = rt.approvals.pending()[0]
    assert pending["details"]["network_requested"] is True and any(r["tag"] == "network" for r in pending["reasons"])
    rt.approvals.decide(approval_id, True, "giovanni")
    res = await task
    assert not res.is_error and res.data["stdout"] == "rete-ok\n" and res.data["network"] == "allowed"
    assert res.data["approval"] == {"id": approval_id, "approved_by": "giovanni"}
    log = events(rt)
    assert [e["outcome"] for e in log] == ["pending_approval", "started", "ok"]
    assert log[0]["summary"]["approval_id"] == approval_id and log[1]["summary"]["approved_by"] == "giovanni"
    assert log[1]["summary"]["network"] == "allowed"


@requires_sandbox
async def test_approval_for_a_non_network_reason_does_not_unlock_the_network(rt):
    task = asyncio.create_task(call(rt, "bash", "mkdir b; rm -rf b; echo fatto"))
    await approve_when_asked(rt)
    res = await task
    assert res.data["stdout"] == "fatto\n" and res.data["network"] == "blocked"
    assert "destructive" in {r["tag"] for r in res.data["risk"]["reasons"]}


@requires_sandbox
async def test_rejected_script_is_not_executed(rt):
    task = asyncio.create_task(call(rt, "bash", "curl http://127.0.0.1:9; touch MARK"))
    await approve_when_asked(rt, approve=False)
    res = await task
    assert res.is_error and res.code == "approval_rejected"
    assert not os.path.exists(os.path.join(rt.sandbox.session_path("c1"), "MARK"))
    assert [e["outcome"] for e in events(rt)] == ["pending_approval", "denied"]
    assert all(e["outcome"] != "started" for e in events(rt))


@requires_sandbox
async def test_no_answer_means_not_executed(tmp_path):
    runtime, base = make_rt(tmp_path, TERMINAL_APPROVAL_TIMEOUT_S=1)
    try:
        res = await call(runtime, "bash", "curl http://127.0.0.1:9; touch MARK")
        assert res.is_error and res.code == "approval_expired"
        assert not os.path.exists(os.path.join(runtime.sandbox.session_path("c1"), "MARK"))
        assert events(runtime)[-1]["code"] == "approval_expired"
    finally:
        runtime.close()
        shutil.rmtree(base, ignore_errors=True)


async def test_pending_approvals_are_limited(tmp_path):
    runtime, base = make_rt(tmp_path, TERMINAL_MAX_PENDING_APPROVALS=1)
    try:
        first = asyncio.create_task(call(runtime, "bash", "curl http://x.y"))
        await wait_pending(runtime)
        second = await call(runtime, "bash", "curl http://x.z", chat="c2")
        assert second.is_error and second.code == "too_many_pending"
        runtime.approvals.decide(runtime.approvals.pending()[0]["id"], False, "giovanni")
        assert (await first).code == "approval_rejected"
    finally:
        runtime.close()
        shutil.rmtree(base, ignore_errors=True)


async def test_cancelling_while_waiting_for_approval_closes_the_request(rt):
    task = asyncio.create_task(call(rt, "bash", "curl http://x.y"))
    approval_id = await wait_pending(rt)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert rt.approvals.get(approval_id)["status"] == "cancelled" and rt.approvals.pending() == []


# ------------------------------------------------------------------------------------------ audit e guasti

async def test_if_the_started_event_cannot_be_written_nothing_runs(rt, monkeypatch):
    real = rt.auditor.record

    def selective(**kw):
        if kw["outcome"] == "started":
            raise AuditWriteError("disco pieno")
        return real(**kw)

    monkeypatch.setattr(rt.auditor, "record", selective)
    res = await call(rt, "bash", "touch MARK")
    assert res.is_error and res.code == "audit_unavailable"
    assert not os.path.exists(os.path.join(rt.sandbox.session_path("c1"), "MARK"))
    assert not os.path.exists(rt.sandbox.session_path("c1"))


@requires_sandbox
async def test_result_is_withheld_if_the_final_event_cannot_be_written(rt, monkeypatch):
    real = rt.auditor.record

    def selective(**kw):
        if kw["outcome"] in {"ok", "error"}:
            raise AuditWriteError("disco pieno")
        return real(**kw)

    monkeypatch.setattr(rt.auditor, "record", selective)
    res = await call(rt, "bash", "echo riservato")
    assert res.is_error and res.code == "audit_unavailable" and res.data is None


async def test_sandbox_unavailable_is_reported_as_a_clear_error(rt):
    rt.sandbox._caps = Capabilities(is_root=False, uid_drop=False, seccomp_net=True, arch="x86_64", notes=())
    res = await call(rt, "bash", "echo no")
    assert res.is_error and res.code == "sandbox_unavailable"
    log = events(rt)
    assert [e["outcome"] for e in log] == ["started", "error"] and log[-1]["code"] == "sandbox_unavailable"


@requires_sandbox
async def test_setup_failure_is_reported_and_script_never_ran(rt, monkeypatch):
    monkeypatch.setattr(Sandbox, "_rlimits", lambda self, t: {"NOPE": 1})
    res = await call(rt, "bash", "touch MARK")
    assert res.is_error and res.code == "sandbox_setup_failed"
    assert not os.path.exists(os.path.join(rt.sandbox.session_path("c1"), "MARK"))


# ----------------------------------------------------------------------------------- concorrenza e annullo

@requires_sandbox
async def test_busy_when_the_concurrency_limit_is_reached(tmp_path):
    runtime, base = make_rt(tmp_path, TERMINAL_MAX_CONCURRENT=1)
    try:
        first = asyncio.create_task(call(runtime, "bash", "sleep 2; echo primo"))
        await asyncio.sleep(0.5)
        second = await call(runtime, "bash", "echo secondo", chat="c2")
        assert second.is_error and second.code == "busy"
        assert (await first).data["stdout"] == "primo\n"
    finally:
        runtime.close()
        shutil.rmtree(base, ignore_errors=True)


@requires_sandbox
async def test_concurrent_calls_do_not_kill_each_other(rt):
    slow = asyncio.create_task(call(rt, "bash", "sleep 2; echo lento", chat="a"))
    await asyncio.sleep(0.5)
    fast = await call(rt, "bash", "echo veloce", chat="b")
    assert fast.data["stdout"] == "veloce\n"
    res = await slow
    assert res.data["succeeded"] is True and res.data["stdout"] == "lento\n"


@requires_sandbox
async def test_cancelling_a_running_script_kills_it_and_leaves_a_trace(rt):
    task = asyncio.create_task(call(rt, "bash", "sleep 79 & sleep 80", timeout_s=30))
    await asyncio.sleep(0.8)
    assert live_processes("sleep 80")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert live_processes("sleep 79") == [] and live_processes("sleep 80") == []
    last = events(rt)[-1]
    assert last["outcome"] == "error" and last["code"] == "cancelled"
    assert rt.sandbox.status()["active_runs"] == 0
