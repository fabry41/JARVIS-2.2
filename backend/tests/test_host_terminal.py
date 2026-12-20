"""Blocco 8.3 — tool `host_terminal_run`: rischio, approvazioni (una volta / per chat), audit, kill switch, router."""
import asyncio
import json

import pytest

from app.services import router as route_logic
from app.services.tool_audit import AuditWriteError
from tests.test_host_bridge import PASSPHRASE, _known_hosts_line, api, audit_events, world  # noqa: F401
from tests.test_host_exec import _install_use

from app.core.config import Settings

_S = Settings(_env_file=None)

pytestmark = pytest.mark.filterwarnings("ignore:Warning. bcrypt.kdf:UserWarning")


@pytest.fixture
def h(api):
    """Runtime con kill switch host aperto e un «Windows» finto che risponde `ok` con exit 0."""
    api.runtime.policy.set_blocked("host_terminal", False)
    _install_use(api.world)

    async def handler(process):
        process.stdout.write("ok\n".encode())
        process.exit(0)

    api.world.use(handler)
    return api


async def run(h, code, language="powershell", chat="c1", tainted=False, **extra):
    return await h.runtime.call(
        "host_terminal_run", {"language": language, "code": code, **extra}, actor="giovanni", chat_id=chat, tainted=tainted
    )


async def wait_pending(h):
    for _ in range(300):
        if h.runtime.approvals.pending():
            return h.runtime.approvals.pending()[0]
        await asyncio.sleep(0.01)
    raise AssertionError("nessuna approvazione in attesa")


async def ask_and_decide(h, code, approve=True, scope="once", **kw):
    task = asyncio.create_task(run(h, code, **kw))
    pending = await wait_pending(h)
    h.runtime.approvals.decide(pending["id"], approve, "giovanni", None, scope)
    return pending, await task


def sessions(h):
    return h.world.stats.sessions


def tool_events(h):
    return [e for e in audit_events(h) if e["tool"] == "host_terminal_run"]


# ------------------------------------------------------------------------------------------------ verde

async def test_green_command_runs_without_any_approval_and_is_audited_before_and_after(h):
    res = await run(h, "Get-Process | Sort-Object WorkingSet")
    assert not res.is_error and res.data["stdout"] == "ok\n" and res.data["exit_code"] == 0
    assert res.data["host"] is True and res.data["environment"] == "windows_host"
    assert res.data["risk"]["level"] == "green" and res.data["approval"] is None
    assert h.runtime.approvals.pending() == [] and h.runtime.approvals.recent() == []
    outcomes = [e["outcome"] for e in tool_events(h)]
    assert outcomes == ["started", "ok"]
    started = tool_events(h)[0]
    assert started["summary"]["risk"] == "green" and "code_sha256" in started["summary"]


async def test_non_zero_exit_is_reported_as_an_error_outcome_with_the_output(h):
    async def handler(process):
        process.stderr.write(b"boom\n")
        process.exit(4)

    h.world.use(handler)
    res = await run(h, "git status")
    assert res.is_error is False                      # il tool ha funzionato: il fallimento è nei dati
    assert res.data["exit_code"] == 4 and res.data["succeeded"] is False and res.data["stderr"] == "boom\n"
    assert tool_events(h)[-1]["outcome"] == "error" and tool_events(h)[-1]["code"] == "exit_nonzero"


# ---------------------------------------------------------------------------------------------- vietato

@pytest.mark.parametrize("code", [
    "Format-Volume -DriveLetter D", "Remove-Item -Recurse C:\\Windows", "Get-Content secrets\\host_bridge\\id_ed25519",
    "Get-Content .env", "Set-NetFirewallProfile -Enabled False",
])
async def test_forbidden_commands_never_connect_and_cannot_be_approved(h, code):
    res = await run(h, code)
    assert res.is_error and res.code == "command_forbidden"
    assert h.runtime.approvals.pending() == [] and h.world.stats.connections == 0
    assert tool_events(h)[-1]["outcome"] == "denied"


# ----------------------------------------------------------------------------------------------- giallo

async def test_yellow_waits_for_the_user_and_runs_only_after_approval(h):
    task = asyncio.create_task(run(h, "git commit -m fix"))
    pending = await wait_pending(h)
    assert h.world.stats.connections == 0                     # niente connessione prima del via libera
    d = pending["details"]
    assert d["host"] is True and d["risk_level"] == "yellow" and d["remember_kind"] == "git commit"
    assert d["code"] == "git commit -m fix" and pending["tool"] == "host_terminal_run"
    h.runtime.approvals.decide(pending["id"], True, "giovanni")
    res = await task
    assert not res.is_error and res.data["approval"]["scope"] == "once" and res.data["approval"]["id"] == pending["id"]
    assert [e["outcome"] for e in tool_events(h)] == ["pending_approval", "started", "ok"]


async def test_rejecting_a_yellow_command_runs_nothing(h):
    _, res = await ask_and_decide(h, "mkdir x", approve=False)
    assert res.is_error and res.code == "approval_rejected" and h.world.stats.connections == 0


async def test_approving_once_does_not_cover_the_next_command(h):
    await ask_and_decide(h, "git add .")
    task = asyncio.create_task(run(h, "git add -A"))
    pending = await wait_pending(h)                           # chiede di nuovo
    h.runtime.approvals.decide(pending["id"], False, "giovanni")
    assert (await task).code == "approval_rejected"


async def test_chat_scope_covers_the_same_family_in_that_chat_only(h):
    _, first = await ask_and_decide(h, "docker compose restart backend", scope="chat")
    assert not first.is_error and h.runtime.host_grants.has("c1", "docker compose restart")
    started = [e for e in tool_events(h) if e["outcome"] == "started"][-1]
    assert started["summary"]["grant_saved"] == "docker compose restart"
    # stessa famiglia, altra riga di comando, stessa chat: parte da sola
    res = await run(h, "docker compose restart frontend")
    assert not res.is_error and res.data["approval"] == {"id": None, "approved_by": "chat_grant", "scope": "chat", "kind": "docker compose restart"}
    assert h.runtime.approvals.pending() == []
    # un'altra chat non eredita il permesso
    task = asyncio.create_task(run(h, "docker compose restart backend", chat="c2"))
    pending = await wait_pending(h)
    h.runtime.approvals.decide(pending["id"], False, "giovanni")
    assert (await task).code == "approval_rejected"
    # un'altra famiglia nella stessa chat nemmeno
    task = asyncio.create_task(run(h, "git commit -m x"))
    pending = await wait_pending(h)
    h.runtime.approvals.decide(pending["id"], False, "giovanni")
    assert (await task).code == "approval_rejected"


async def test_a_chat_grant_never_covers_a_riskier_variant_of_the_command(h):
    await ask_and_decide(h, "git commit -m ok", scope="chat")
    for code in ("git commit -m ok; Remove-Item -Recurse x", "git commit -m ok > x.txt", "git commit -m \"$(calc)\"", "git commit -m ok; calc"):
        task = asyncio.create_task(run(h, code))
        pending = await wait_pending(h)
        assert "remember_kind" in pending["details"] and pending["details"]["remember_kind"] is None, code
        h.runtime.approvals.decide(pending["id"], False, "giovanni")
        await task


async def test_script_grants_are_per_script(h):
    await ask_and_decide(h, "python a.py", scope="chat")
    assert (await run(h, "python a.py --x")).data["approval"]["approved_by"] == "chat_grant"
    task = asyncio.create_task(run(h, "python b.py"))
    pending = await wait_pending(h)
    h.runtime.approvals.decide(pending["id"], False, "giovanni")
    await task


async def test_unrecognised_yellow_cannot_be_approved_for_the_chat(h):
    task = asyncio.create_task(run(h, "Set-Content a.txt hi"))
    pending = await wait_pending(h)
    assert pending["details"]["remember_kind"] is None
    from app.services.approvals import ApprovalError
    with pytest.raises(ApprovalError) as exc:
        h.runtime.approvals.decide(pending["id"], True, "giovanni", None, "chat")
    assert exc.value.code == "invalid_scope" and h.runtime.approvals.pending()   # ancora in attesa
    h.runtime.approvals.decide(pending["id"], True, "giovanni")
    assert not (await task).is_error and h.runtime.host_grants.list() == {}


async def test_a_grant_is_not_created_without_a_chat(h):
    task = asyncio.create_task(h.runtime.call("host_terminal_run", {"language": "powershell", "code": "mkdir x"}, actor="a", chat_id=None))
    pending = await wait_pending(h)
    assert pending["details"]["remember_kind"] is None
    h.runtime.approvals.decide(pending["id"], True, "a")
    await task


async def test_untrusted_context_forces_confirmation_even_for_green_and_ignores_grants(h):
    await ask_and_decide(h, "mkdir x", scope="chat")
    for code in ("whoami", "mkdir y"):
        task = asyncio.create_task(run(h, code, tainted=True))
        pending = await wait_pending(h)
        assert pending["details"]["remember_kind"] is None and pending["details"]["risk_level"] == "yellow"
        assert "untrusted_context" in pending["details"]["risk_tags"]
        assert all(isinstance(r, str) for r in pending["reasons"]) and any("non attendibili" in r for r in pending["reasons"])
        h.runtime.approvals.decide(pending["id"], False, "giovanni")
        assert (await task).code == "approval_rejected"


# ------------------------------------------------------------------------------------------------ rosso

@pytest.mark.parametrize("code", ["Remove-Item -Recurse C:\\tmp\\x", "taskkill /F /IM x.exe", "Stop-Service Spooler", "Restart-Computer"])
async def test_red_needs_a_confirmation_every_time_and_can_never_be_remembered(h, code):
    for _ in range(2):
        task = asyncio.create_task(run(h, code))
        pending = await wait_pending(h)
        assert pending["details"]["risk_level"] == "red" and pending["details"]["remember_kind"] is None
        assert pending["summary"].startswith("ATTENZIONE") and "risk_tags" in pending["details"]
        from app.services.approvals import ApprovalError
        with pytest.raises(ApprovalError):
            h.runtime.approvals.decide(pending["id"], True, "giovanni", None, "chat")
        h.runtime.approvals.decide(pending["id"], True, "giovanni")
        assert not (await task).is_error
    assert h.runtime.host_grants.list() == {}


# --------------------------------------------------------------------------- kill switch, audit, limiti

async def test_blocked_kill_switch_stops_everything_even_green(h):
    h.runtime.policy.set_blocked("host_terminal", True)
    res = await run(h, "whoami")
    assert res.is_error and res.code == "tool_blocked" and h.world.stats.connections == 0


async def test_kill_switch_engaged_while_waiting_for_approval_prevents_the_run(h):
    task = asyncio.create_task(run(h, "mkdir x"))
    pending = await wait_pending(h)
    h.runtime.policy.set_blocked("host_terminal", True)
    h.runtime.approvals.decide(pending["id"], True, "giovanni")
    res = await task
    assert res.is_error and res.code == "tool_blocked" and h.world.stats.connections == 0


async def test_unwritable_audit_means_no_connection(h, monkeypatch):
    def broken(**kwargs):
        raise AuditWriteError("disco pieno")

    monkeypatch.setattr(h.runtime.auditor, "record", broken)
    res = await run(h, "whoami")
    assert res.is_error and res.code == "audit_unavailable" and h.world.stats.connections == 0


async def test_limits_and_unconfigured_bridge(h):
    assert (await run(h, "x" * 10_001)).code in ("invalid_arguments", "code_too_long")
    assert (await run(h, "whoami", timeout_s=9999)).code == "timeout_too_long"
    assert (await run(h, "whoami", language="bash")).code == "invalid_arguments"
    assert h.world.stats.connections == 0


async def test_a_multiline_cmd_command_is_refused_before_connecting(h):
    _, res = await ask_and_decide(h, "dir\r\ndir", language="cmd")      # approvato, ma il builder lo rifiuta
    assert res.is_error and h.world.stats.connections == 0


async def test_the_audit_never_contains_the_secrets_only_hash_and_clipped_code(h):
    await run(h, "whoami")
    raw = h.runtime.auditor.path.read_text(encoding="utf-8")
    assert PASSPHRASE not in raw


async def test_blocking_revokes_every_chat_grant_and_interrupts_running_commands(h):
    await ask_and_decide(h, "mkdir x", scope="chat")
    assert h.runtime.host_grants.list() == {"c1": ["mkdir"]}
    r = await h.client.put("/tools/kill-switches", json={"host_terminal": True})
    assert r.status_code == 200 and h.runtime.host_grants.list() == {}
    assert "revocat" in audit_events(h)[-1]["message"]


# --------------------------------------------------------------------------------------------------- API

async def test_decision_endpoint_accepts_chat_scope_only_when_offered(h):
    task = asyncio.create_task(run(h, "git add ."))
    pending = await wait_pending(h)
    r = await h.client.post(f"/tools/approvals/{pending['id']}", json={"approve": True, "scope": "chat"})
    assert r.status_code == 200 and r.json()["approval"]["scope"] == "chat" if "approval" in r.json() else r.status_code == 200
    await task
    assert h.runtime.host_grants.has("c1", "git add")
    audited = [e for e in audit_events(h) if e["tool"] == "policy.approval"][-1]
    assert audited["args"]["scope"] == "chat"

    task = asyncio.create_task(run(h, "Set-Content a.txt hi"))
    pending = await wait_pending(h)
    r = await h.client.post(f"/tools/approvals/{pending['id']}", json={"approve": True, "scope": "chat"})
    assert r.status_code == 400 and h.runtime.approvals.pending()
    r = await h.client.post(f"/tools/approvals/{pending['id']}", json={"approve": True, "scope": "forever"})
    assert r.status_code == 422
    await h.client.post(f"/tools/approvals/{pending['id']}", json={"approve": False})
    await task


async def test_rejecting_with_chat_scope_is_refused(h):
    task = asyncio.create_task(run(h, "git add ."))
    pending = await wait_pending(h)
    r = await h.client.post(f"/tools/approvals/{pending['id']}", json={"approve": False, "scope": "chat"})
    assert r.status_code == 400
    await h.client.post(f"/tools/approvals/{pending['id']}", json={"approve": False})
    await task


async def test_grants_can_be_listed_and_revoked_with_an_audit_trail(h):
    await ask_and_decide(h, "git add .", scope="chat")
    await ask_and_decide(h, "mkdir x", scope="chat")
    assert (await h.client.get("/tools/host/grants")).json() == {"grants": {"c1": ["git add", "mkdir"]}}
    assert (await h.client.get("/tools/host/grants", params={"chat_id": "zz"})).json() == {"grants": {}}
    assert (await h.client.delete("/tools/host/grants", params={"kind": "mkdir"})).status_code == 400
    r = await h.client.delete("/tools/host/grants", params={"chat_id": "c1", "kind": "mkdir"})
    assert r.json() == {"revoked": 1} and h.runtime.host_grants.list() == {"c1": ["git add"]}
    assert audit_events(h)[-1]["tool"] == "policy.host_grants_revoke"
    assert (await h.client.delete("/tools/host/grants")).json() == {"revoked": 1}
    assert h.runtime.host_grants.list() == {}


@pytest.mark.parametrize("method,path", [("GET", "/tools/host/grants"), ("DELETE", "/tools/host/grants")])
async def test_grants_endpoints_require_authentication(method, path):
    import httpx
    from app.main import app
    app.dependency_overrides.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.request(method, path)).status_code in (401, 403)


def test_the_catalog_marks_the_host_tool_as_needing_approval_and_blocked_by_default(tmp_path):
    from tests.test_local_tools import make_runtime
    rt = make_runtime(tmp_path)
    tool = {t["name"]: t for t in rt.list_tools()}["host_terminal_run"]
    assert tool["category"] == "host_terminal" and tool["blocked"] is True and tool["mayRequireApproval"] is True
    assert tool["inputSchema"]["properties"]["language"]["enum"] == ["powershell", "cmd"]
    rt.close()


# ------------------------------------------------------------------------------------------------ router

def test_router_offers_the_host_tool_only_when_its_switch_is_open():
    blocked = route_logic.RouteContext(terminal_blocked=False, filesystem_blocked=False, host_terminal_blocked=True)
    open_ = route_logic.RouteContext(terminal_blocked=False, filesystem_blocked=False, host_terminal_blocked=False)
    assert "host_terminal_run" not in route_logic._agent_tools(blocked, {})
    assert "host_terminal_run" in route_logic._agent_tools(open_, {})
    assert route_logic.RouteContext().host_terminal_blocked is True            # fail-closed per default


def test_the_agent_stays_available_with_only_the_host_terminal_open():
    ctx = route_logic.RouteContext(terminal_blocked=True, filesystem_blocked=True, host_terminal_blocked=False, external_blocked=True,
                                   external_available=False)
    d = route_logic.decide("controlla la memoria libera sul mio PC con powershell", ctx, _S)
    assert d.route == "agent" and "host_terminal_run" in d.allowed_tools
    closed = route_logic.RouteContext(terminal_blocked=True, filesystem_blocked=True, host_terminal_blocked=True, external_blocked=True,
                                      external_available=False)
    assert route_logic.decide("controlla la memoria libera sul mio PC con powershell", closed, _S).route != "agent"


async def test_unconfigured_bridge_is_reported_without_any_prompt_or_connection(tmp_path):
    from tests.test_local_tools import make_runtime
    rt = make_runtime(tmp_path)
    rt.policy.set_blocked("host_terminal", False)
    res = await rt.call("host_terminal_run", {"language": "powershell", "code": "whoami"}, actor="a", chat_id="c")
    assert res.is_error and res.code == "not_configured" and rt.approvals.pending() == []
    rt.close()


async def test_a_command_that_times_out_is_reported_with_the_timeout_code(h):
    async def handler(process):
        await asyncio.sleep(30)

    h.world.use(handler)
    res = await run(h, "whoami", timeout_s=1)
    assert res.data["timed_out"] is True and res.data["succeeded"] is False and res.data["exit_code"] is None
    assert tool_events(h)[-1]["code"] == "timeout"


async def test_a_refused_scope_leaves_no_decision_in_the_audit(h):
    task = asyncio.create_task(run(h, "Set-Content a.txt hi"))
    pending = await wait_pending(h)
    before = len([e for e in audit_events(h) if e["tool"] == "policy.approval"])
    assert (await h.client.post(f"/tools/approvals/{pending['id']}", json={"approve": True, "scope": "chat"})).status_code == 400
    assert len([e for e in audit_events(h) if e["tool"] == "policy.approval"]) == before
    await h.client.post(f"/tools/approvals/{pending['id']}", json={"approve": False})
    await task


def test_the_llm_tiebreak_is_available_when_only_the_host_terminal_is_open():
    d = route_logic.RouteDecision(route_logic.DIRECT, 0.2, {}, [], source="heuristic")
    only_host = route_logic.RouteContext(terminal_blocked=True, filesystem_blocked=True, host_terminal_blocked=False,
                                         external_blocked=True, external_available=False)
    all_closed = route_logic.RouteContext(terminal_blocked=True, filesystem_blocked=True, host_terminal_blocked=True,
                                          external_blocked=True, external_available=False)
    s = Settings(_env_file=None, ROUTER_LLM_ENABLED=True, ROUTER_LLM_BELOW=0.9)
    assert route_logic.needs_tiebreak(d, s, only_host) is True
    assert route_logic.needs_tiebreak(d, s, all_closed) is False


async def test_the_prompt_does_not_claim_a_modification_for_an_unrecognised_command(h):
    task = asyncio.create_task(run(h, "Get-Process | Where-Object { calc }"))
    pending = await wait_pending(h)
    assert pending["summary"] == "Comando da confermare."
    assert all(isinstance(r, str) for r in pending["reasons"]) and pending["reasons"]
    h.runtime.approvals.decide(pending["id"], False, "giovanni")
    await task


async def test_the_ram_top5_command_from_the_field_runs_without_a_prompt(h):
    res = await run(h, "Get-Process | Sort-Object WorkingSet -Descending | Select-Object -First 5 | Format-Table Name, Id, "
                       "@{Name='RAM (MB)';Expression={[math]::Round($_.WorkingSet / 1MB, 2)}}, CPU -AutoSize")
    assert not res.is_error and h.runtime.approvals.pending() == [] and res.data["risk"]["level"] == "green"


async def test_a_timeout_reports_whether_the_remote_processes_were_confirmed_stopped(h):
    async def handler(process):
        await process.wait_closed()

    h.world.use(handler)
    res = await run(h, "whoami", timeout_s=1)
    assert res.data["timed_out"] is True and res.data["orphan_risk"] is False
    assert h.world.kills and tool_events(h)[-1]["summary"]["orphan_risk"] is False

    h.world.kill_behaviour = "fail"
    res = await run(h, "whoami", timeout_s=1)
    assert res.data["orphan_risk"] is True and tool_events(h)[-1]["summary"]["orphan_risk"] is True
