"""Endpoint /tools (Blocco 5.1): autenticazione, allowlist, kill switch, chiamata diretta, audit."""
import json
import os
import shutil
from types import SimpleNamespace

import httpx
import pytest

from app.core.dependencies import require_auth
from app.main import app
from app.services.local_tools import get_tool_runtime
from app.services.tool_audit import AuditWriteError
from tests.test_local_tools import make_runtime

pytestmark = pytest.mark.asyncio

ENDPOINTS = [
    ("GET", "/tools"), ("GET", "/tools/policy"), ("PUT", "/tools/kill-switches"),
    ("POST", "/tools/allowlist"), ("DELETE", "/tools/allowlist"), ("POST", "/tools/call"), ("GET", "/tools/audit"),
    ("GET", "/tools/terminal/status"), ("DELETE", "/tools/terminal/workdir"),
    ("GET", "/tools/approvals"), ("POST", "/tools/approvals/abc"),
    ("GET", "/tools/external/status"), ("POST", "/tools/external/refresh"),
    ("GET", "/tools/host/status"), ("POST", "/tools/host/check"), ("POST", "/tools/host/selftest"),
]


@pytest.fixture
def api(tmp_path):
    proj = tmp_path / "ws" / "proj"
    proj.mkdir(parents=True)
    (proj / "note.txt").write_text("ciao dal progetto", encoding="utf-8")
    runtime = make_runtime(tmp_path)
    app.dependency_overrides[require_auth] = lambda: "giovanni"
    app.dependency_overrides[get_tool_runtime] = lambda: runtime
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    yield SimpleNamespace(client=client, runtime=runtime, proj=str(os.path.realpath(proj)), tmp=tmp_path)
    app.dependency_overrides.clear()
    runtime.close()


def events(api):
    return [json.loads(x) for x in api.runtime.auditor.path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("method,path", ENDPOINTS)
async def test_every_tools_endpoint_requires_authentication(method, path):
    app.dependency_overrides.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.request(method, path)
    assert resp.status_code in (401, 403)


async def test_policy_defaults(api):
    body = (await api.client.get("/tools/policy")).json()
    assert body["kill_switches"] == {"terminal": True, "filesystem": False, "external": False, "knowledge": False, "host_terminal": True}
    assert body["allowlist"] == []
    assert body["limits"]["fs_max_read_bytes"] == 1024 * 1024 and body["limits"]["rate_limit_per_min"] == 120


async def test_catalog_endpoint(api):
    tools = (await api.client.get("/tools")).json()["tools"]
    assert {t["name"] for t in tools} == {"fs_list_roots", "fs_list_dir", "fs_read_file", "terminal_run", "host_terminal_run", "knowledge_search", "lightrag_search", "handoff_map", "handoff_extract", "source_read", "workdir_read", "workdir_snapshot", "workdir_diff", "workdir_restore", "workdir_recover", "original_apply", "original_undo", "digest_plan", "digest_run", "digest_read", "study_create", "file_create", "image_generate", "saved_tool_list", "saved_tool_run", "saved_tool_save"}


async def test_allowlist_add_remove_lifecycle_and_audit(api):
    resp = await api.client.post("/tools/allowlist", json={"path": api.proj})
    assert resp.status_code == 201
    body = resp.json()
    assert body["root"] == {"path": api.proj, "added_at": body["root"]["added_at"], "created": True}
    assert [r["path"] for r in body["allowlist"]] == [api.proj] and body["allowlist"][0]["status"] == "ok"

    again = await api.client.post("/tools/allowlist", json={"path": api.proj})
    assert again.status_code == 201 and again.json()["root"]["created"] is False
    assert len(again.json()["allowlist"]) == 1

    removed = await api.client.delete("/tools/allowlist", params={"path": api.proj})
    assert removed.status_code == 200 and removed.json()["allowlist"] == []
    missing = await api.client.delete("/tools/allowlist", params={"path": api.proj})
    assert missing.status_code == 404 and "message" in missing.json()

    log = [(e["tool"], e["outcome"], e["actor"]) for e in events(api)]
    assert log == [("policy.allowlist_add", "ok", "giovanni"), ("policy.allowlist_remove", "ok", "giovanni")]
    # il secondo POST (già presente) non produce un evento duplicato; il DELETE 404 non cambia nulla


@pytest.mark.parametrize("path,fragment", [
    ("/", "troppo ampia"),
    ("/etc", "sistema"),
    ("C:\\Users\\Giovanni", "Windows"),
    ("relativo", "assoluto"),
    ("/non/esiste/proprio", "non esiste"),
])
async def test_dangerous_or_invalid_roots_are_rejected_with_a_clear_message_and_audited(api, path, fragment):
    resp = await api.client.post("/tools/allowlist", json={"path": path})
    assert resp.status_code == 422
    assert resp.json()["error"] is True and fragment in resp.json()["message"]
    assert (await api.client.get("/tools/policy")).json()["allowlist"] == []  # nulla è stato autorizzato
    last = events(api)[-1]
    assert last["tool"] == "policy.allowlist_add" and last["outcome"] == "denied" and last["code"] == "root_rejected"


async def test_allowlist_payload_validation(api):
    assert (await api.client.post("/tools/allowlist", json={})).status_code == 422
    assert (await api.client.post("/tools/allowlist", json={"path": ""})).status_code == 422
    assert (await api.client.post("/tools/allowlist", json={"path": "/x", "extra": 1})).status_code == 422


async def test_knowledge_kill_switch_can_be_set_alone_and_persists(api):
    r = await api.client.put("/tools/kill-switches", json={"knowledge": True})
    assert r.status_code == 200 and r.json()["kill_switches"]["knowledge"] is True
    assert (await api.client.get("/tools/policy")).json()["kill_switches"]["knowledge"] is True
    assert (await api.client.put("/tools/kill-switches", json={"knowledge": False})).json()["kill_switches"]["knowledge"] is False
    last = events(api)[-1]
    assert last["tool"] == "policy.kill_switch" and last["args"] == {"knowledge": False}


async def test_kill_switch_update_still_needs_at_least_one_known_field(api):
    for body in ({}, {"knowledge": None}, {"boh": True}):
        assert (await api.client.put("/tools/kill-switches", json=body)).status_code == 422


async def test_kill_switch_update_is_partial_persistent_and_audited(api):
    resp = await api.client.put("/tools/kill-switches", json={"filesystem": True})
    assert resp.status_code == 200
    assert resp.json()["kill_switches"] == {"terminal": True, "filesystem": True, "external": False, "knowledge": False, "host_terminal": True}
    resp = await api.client.put("/tools/kill-switches", json={"terminal": False, "external": True})
    assert resp.json()["kill_switches"] == {"terminal": False, "filesystem": True, "external": True, "knowledge": False, "host_terminal": True}
    assert (await api.client.get("/tools/policy")).json()["kill_switches"]["filesystem"] is True
    last = events(api)[-1]
    assert last["tool"] == "policy.kill_switch" and last["args"] == {"terminal": False, "external": True}


@pytest.mark.parametrize("body", [{}, {"terminal": None}, {"magia": True}, {"filesystem": "forse"}])
async def test_kill_switch_rejects_empty_or_invalid_bodies(api, body):
    assert (await api.client.put("/tools/kill-switches", json=body)).status_code == 422
    assert (await api.client.get("/tools/policy")).json()["kill_switches"]["filesystem"] is False  # invariato


async def test_call_endpoint_runs_the_same_controlled_path(api):
    await api.client.post("/tools/allowlist", json={"path": api.proj})
    ok = (await api.client.post("/tools/call", json={"tool": "fs_read_file", "arguments": {"path": f"{api.proj}/note.txt"}})).json()
    assert ok["is_error"] is False and ok["data"]["content"] == "ciao dal progetto" and ok["audit_id"]
    no = (await api.client.post("/tools/call", json={"tool": "fs_read_file", "arguments": {"path": "/etc/passwd"}})).json()
    assert no["is_error"] is True and no["code"] == "outside_allowlist" and no["data"] is None
    assert [e["outcome"] for e in events(api)[-2:]] == ["ok", "denied"]
    assert events(api)[-2]["origin"] == "api" and events(api)[-2]["actor"] == "giovanni"


async def test_kill_switch_stops_the_call_endpoint_at_once(api):
    await api.client.post("/tools/allowlist", json={"path": api.proj})
    payload = {"tool": "fs_list_dir", "arguments": {"path": api.proj}}
    assert (await api.client.post("/tools/call", json=payload)).json()["is_error"] is False
    await api.client.put("/tools/kill-switches", json={"filesystem": True})
    blocked = (await api.client.post("/tools/call", json=payload)).json()
    assert blocked["is_error"] is True and blocked["code"] == "tool_blocked"
    await api.client.put("/tools/kill-switches", json={"filesystem": False})
    assert (await api.client.post("/tools/call", json=payload)).json()["is_error"] is False


async def test_call_payload_validation(api):
    assert (await api.client.post("/tools/call", json={})).status_code == 422
    assert (await api.client.post("/tools/call", json={"tool": "fs_list_roots", "arguments": "x"})).status_code == 422
    unknown = await api.client.post("/tools/call", json={"tool": "rm_rf"})
    assert unknown.status_code == 200 and unknown.json()["code"] == "unknown_tool"


async def test_audit_endpoint_returns_newest_first_and_honours_limit(api):
    for i in range(5):
        await api.client.post("/tools/call", json={"tool": "fs_list_roots", "chat_id": f"c{i}"})
    body = (await api.client.get("/tools/audit", params={"limit": 3})).json()
    assert [e["chat_id"] for e in body["events"]] == ["c4", "c3", "c2"]
    assert (await api.client.get("/tools/audit", params={"limit": 0})).status_code == 422
    assert (await api.client.get("/tools/audit", params={"limit": 501})).status_code == 422


async def test_policy_change_fails_loudly_if_audit_cannot_be_written(api, monkeypatch):
    def broken(**kwargs):
        raise AuditWriteError("disco pieno")

    monkeypatch.setattr(api.runtime.auditor, "record", broken)
    resp = await api.client.put("/tools/kill-switches", json={"filesystem": True})
    assert resp.status_code == 503 and "audit" in resp.json()["message"]


# ------------------------------------------------------------------------------------------ Blocco 5.2

async def test_terminal_status_shape_and_ready_flag(api):
    body = (await api.client.get("/tools/terminal/status")).json()
    assert body["blocked"] is True and body["ready"] is False  # bloccato di default
    assert set(body["capabilities"]) == {"is_root", "uid_drop", "seccomp_net", "arch", "notes"}
    assert body["limits"]["memory_mb"] == 512 and body["active_runs"] == 0 and body["sessions"] == []
    await api.client.put("/tools/kill-switches", json={"terminal": False})
    caps = body["capabilities"]
    again = (await api.client.get("/tools/terminal/status")).json()
    assert again["blocked"] is False and again["ready"] is (caps["uid_drop"] and caps["seccomp_net"])


async def test_approvals_list_and_decide_lifecycle(api):
    import asyncio
    await api.client.put("/tools/kill-switches", json={"terminal": False})
    task = asyncio.create_task(api.runtime.call("terminal_run", {"language": "bash", "code": "curl http://x.y"},
                                                actor="agente", chat_id="c1"))
    for _ in range(200):
        if api.runtime.approvals.pending():
            break
        await asyncio.sleep(0.01)
    listing = (await api.client.get("/tools/approvals")).json()
    assert len(listing["pending"]) == 1 and listing["recent"] == []
    approval_id = listing["pending"][0]["id"]
    assert listing["pending"][0]["details"]["code"] == "curl http://x.y"

    resp = await api.client.post(f"/tools/approvals/{approval_id}", json={"approve": False, "note": "no grazie"})
    assert resp.status_code == 200 and resp.json()["status"] == "rejected" and resp.json()["decided_by"] == "giovanni"
    result = await task
    assert result.code == "approval_rejected"
    decision_events = [e for e in events(api) if e["tool"] == "policy.approval"]
    assert len(decision_events) == 1 and decision_events[0]["args"]["approve"] is False
    assert decision_events[0]["actor"] == "giovanni"

    again = await api.client.post(f"/tools/approvals/{approval_id}", json={"approve": True})
    assert again.status_code == 409  # una decisione chiusa non si riapre
    assert api.runtime.approvals.get(approval_id)["status"] == "rejected"
    assert (await api.client.post("/tools/approvals/inesistente", json={"approve": True})).status_code == 404
    assert (await api.client.post("/tools/approvals/" + "x" * 65, json={"approve": True})).status_code == 404
    assert (await api.client.post(f"/tools/approvals/{approval_id}", json={})).status_code == 422
    assert (await api.client.post(f"/tools/approvals/{approval_id}", json={"approve": True, "x": 1})).status_code == 422


async def test_approval_is_not_applied_if_the_audit_cannot_be_written(api, monkeypatch):
    import asyncio
    await api.client.put("/tools/kill-switches", json={"terminal": False})
    task = asyncio.create_task(api.runtime.call("terminal_run", {"language": "bash", "code": "curl http://x.y"},
                                                actor="agente", chat_id="c1"))
    for _ in range(200):
        if api.runtime.approvals.pending():
            break
        await asyncio.sleep(0.01)
    approval_id = api.runtime.approvals.pending()[0]["id"]

    def broken(**kwargs):
        raise AuditWriteError("disco pieno")

    monkeypatch.setattr(api.runtime.auditor, "record", broken)
    resp = await api.client.post(f"/tools/approvals/{approval_id}", json={"approve": True})
    assert resp.status_code == 503
    assert api.runtime.approvals.get(approval_id)["status"] == "pending"  # nessuna approvazione senza traccia
    monkeypatch.undo()
    api.runtime.approvals.decide(approval_id, False, "giovanni")
    assert (await task).code == "approval_rejected"


async def test_wipe_workdir_endpoint(api):
    assert (await api.client.delete("/tools/terminal/workdir", params={"chat_id": "nessuna"})).status_code == 404
    path = api.runtime.sandbox.session_path("c1")
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        open(os.path.join(path, "f.txt"), "w").write("x")
        resp = await api.client.delete("/tools/terminal/workdir", params={"chat_id": "c1"})
        assert resp.status_code == 200 and resp.json() == {"wiped": True, "chat_id": "c1"}
        assert not os.path.exists(path)
        assert events(api)[-1]["tool"] == "policy.terminal_wipe"
    finally:
        shutil.rmtree(api.runtime.settings.TERMINAL_WORK_DIR, ignore_errors=True)


# ------------------------------------------------------------------------------------------ Blocco 5.3

def _with_fake_omniroute(api, fake=None, transport=None, **settings):
    from app.services.external_tools import ExternalTools
    from tests.mcp_fake import FakeOmniRoute, transport_for

    fake = fake or FakeOmniRoute(api_key="sk-test")
    values = dict(OMNIROUTE_BASE_URL="http://omniroute.test/v1", OMNIROUTE_API_KEY="sk-test", EXTERNAL_MCP_TIMEOUT_S=5)
    values.update(settings)
    for key, value in values.items():
        setattr(api.runtime.settings, key, value)
    api.runtime.external = ExternalTools(api.runtime.settings, transport=transport or transport_for(fake))
    return fake


async def test_external_status_does_not_use_the_network_and_hides_the_key(api):
    fake = _with_fake_omniroute(api)
    body = (await api.client.get("/tools/external/status")).json()
    assert fake.requests == []
    assert body["configured"] is True and body["blocked"] is False and body["catalog_loaded"] is False
    assert body["url"] == "http://omniroute.test/api/mcp/stream" and body["has_api_key"] is True
    assert "sk-test" not in json.dumps(body) and body["limits"]["timeout_s"] == 5
    assert "omniroute_web_search" in body["allowlist"]


async def test_external_refresh_loads_the_catalog_and_audits(api):
    fake = _with_fake_omniroute(api)
    resp = await api.client.post("/tools/external/refresh")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body["available"]) == {"omniroute_web_search", "omniroute_web_fetch", "omniroute_cost_report", "omniroute_check_quota"}
    assert body["missing"] == [] and body["catalog_loaded"] is True
    assert events(api)[-1]["tool"] == "policy.external_refresh" and events(api)[-1]["outcome"] == "ok"
    tools = {t["name"] for t in (await api.client.get("/tools")).json()["tools"]}
    assert "omniroute_web_search" in tools and "terminal_run" in tools
    assert "omniroute_memory_clear" not in tools and fake.tool_calls() == []


async def test_external_refresh_refuses_to_connect_when_blocked(api):
    fake = _with_fake_omniroute(api)
    await api.client.put("/tools/kill-switches", json={"external": True})
    resp = await api.client.post("/tools/external/refresh")
    assert resp.status_code == 409 and "kill switch" in resp.json()["message"]
    assert fake.requests == []


async def test_external_refresh_reports_unreachable_server_and_audits_the_failure(api):
    def boom(request):
        raise httpx.ConnectError("no")

    _with_fake_omniroute(api, transport=httpx.MockTransport(boom))
    resp = await api.client.post("/tools/external/refresh")
    assert resp.status_code == 502 and "non raggiungibile" in resp.json()["message"]
    last = events(api)[-1]
    assert last["tool"] == "policy.external_refresh" and last["outcome"] == "error" and last["code"] == "external_unreachable"
    status = (await api.client.get("/tools/external/status")).json()
    assert status["last_error"]["code"] == "external_unreachable"


async def test_call_endpoint_runs_external_tools_through_the_same_path(api):
    fake = _with_fake_omniroute(api)
    body = (await api.client.post("/tools/call", json={"tool": "omniroute_web_search", "arguments": {"query": "ciao"}})).json()
    assert body["is_error"] is False and body["data"]["untrusted"] is True and "ciao" in body["data"]["text"]
    assert events(api)[-1]["origin"] == "api" and events(api)[-1]["actor"] == "giovanni"
    await api.client.put("/tools/kill-switches", json={"external": True})
    blocked = (await api.client.post("/tools/call", json={"tool": "omniroute_web_search", "arguments": {"query": "ciao"}})).json()
    assert blocked["code"] == "tool_blocked" and len(fake.tool_calls()) == 1
