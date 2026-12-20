"""POST /agent/run (Blocco 5.4): stream AG-UI end-to-end con approvazione umana, persistenza, stop e limiti."""
import asyncio
import json
import shutil
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.api import agent as agent_api
from app.api import completions
from app.core.dependencies import require_auth
from app.main import app
from app.models import database_models as dm
from app.services.agent import AgentError, LlmReply
from app.services.external_tools import ExternalTools
from app.services.local_tools import ToolRuntime, get_tool_runtime
from app.services.tool_audit import ToolAuditor
from app.services.tool_policy import ToolPolicy
from tests.mcp_fake import FakeOmniRoute, transport_for
from tests.phase2_support import (  # noqa: F401
    api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings,
)
from tests.sandbox_support import new_base

REAL_CLIENT = httpx.AsyncClient


def tc(name, **arguments):
    if name.startswith(("terminal_", "fs_")):  # dal Blocco 5.8 la spiegazione per l'utente è obbligatoria
        arguments.setdefault("human_explanation", "Esegue l'operazione richiesta per questa prova.")
    return f"<tool_call>\n{json.dumps({'name': name, 'arguments': arguments})}\n</tool_call>"


class FakeLlm:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    async def complete(self, messages, model):
        self.calls.append([dict(m) for m in messages])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, LlmReply) else LlmReply(text=reply)

    async def aclose(self):
        pass


@pytest.fixture
def ag(api, tmp_path, monkeypatch):
    base = new_base()
    (tmp_path / "jarvis").mkdir()
    settings = api.settings.model_copy(update=dict(
        TOOLS_POLICY_FILE=str(tmp_path / "jarvis" / "policy.json"), TOOL_AUDIT_LOG_FILE=str(tmp_path / "jarvis" / "tool_audit.log"),
        TERMINAL_WORK_DIR=base, TERMINAL_APPROVAL_TIMEOUT_S=5, OMNIROUTE_BASE_URL="http://omniroute.test/v1",
        OMNIROUTE_API_KEY="sk-test", AGENT_KEEPALIVE_S=1,
    ))
    fake = FakeOmniRoute(api_key="sk-test")
    runtime = ToolRuntime(
        settings, policy=ToolPolicy(settings.TOOLS_POLICY_FILE, protected_paths=[tmp_path / "jarvis"]),
        auditor=ToolAuditor(settings.TOOL_AUDIT_LOG_FILE), external=ExternalTools(settings, transport=transport_for(fake)),
    )
    runtime.policy.set_blocked("terminal", False)
    state = SimpleNamespace(llm=FakeLlm([]), llms=[])

    def factory(_settings):
        llm = state.llm
        state.llms.append(llm)
        return llm

    app.dependency_overrides[get_tool_runtime] = lambda: runtime
    app.dependency_overrides[agent_api.get_llm_factory] = lambda: factory
    app.dependency_overrides[agent_api.get_session_factory] = lambda: api.factory
    monkeypatch.setattr(agent_api, "get_settings", lambda: settings)
    monkeypatch.setattr(completions, "get_settings", lambda: settings)

    def title_handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": "Titolo agente"}}]})

    def client_factory(**kw):
        # `completions.httpx` è il modulo httpx globale: chi passa un trasporto proprio (client MCP) non va toccato.
        if kw.get("transport") is not None:
            return REAL_CLIENT(**kw)
        return REAL_CLIENT(transport=httpx.MockTransport(title_handler), **kw)

    monkeypatch.setattr(completions.httpx, "AsyncClient", client_factory)
    yield SimpleNamespace(api=api, runtime=runtime, settings=settings, state=state, fake=fake)
    agent_api._runs.clear()
    runtime.close()
    shutil.rmtree(base, ignore_errors=True)


class Stream:
    """Esegue una richiesta ASGI e consegna gli eventi SSE man mano che arrivano (httpx.ASGITransport bufferizza tutto)."""

    def __init__(self, body, username_header=None, path="/agent/run"):
        self.queue: asyncio.Queue = asyncio.Queue()
        self.disconnect = asyncio.Event()
        self.status = None
        self.headers = {}
        self.raw = ""
        payload = json.dumps(body).encode()
        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": payload, "more_body": False}
            await self.disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            await self.queue.put(message)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "path": path,
            "raw_path": path.encode(), "query_string": b"", "scheme": "http", "server": ("test", 80), "client": ("c", 1),
            "headers": [(b"content-type", b"application/json"), (b"host", b"test")],
        }
        self.task = asyncio.create_task(app(scope, receive, send))
        self._buffer = ""

    async def _next_message(self, timeout):
        return await asyncio.wait_for(self.queue.get(), timeout)

    async def events(self, timeout=10):
        """Generatore degli eventi JSON; i commenti SSE (keepalive) finiscono in `self.raw`."""
        while True:
            msg = await self._next_message(timeout)
            if msg["type"] == "http.response.start":
                self.status = msg["status"]
                self.headers = {k.decode().lower(): v.decode() for k, v in msg["headers"]}
                continue
            if msg["type"] != "http.response.body":
                continue
            self._buffer += msg.get("body", b"").decode()
            self.raw += msg.get("body", b"").decode()
            while "\n\n" in self._buffer:
                block, self._buffer = self._buffer.split("\n\n", 1)
                if block.startswith("data: ") and block[6:] != "[DONE]":
                    yield json.loads(block[6:])
            if not msg.get("more_body", False):
                return

    async def until(self, event_type, timeout=10):
        seen = []
        async for event in self.events(timeout):
            seen.append(event)
            if event["event"] == event_type:
                return seen
        raise AssertionError(f"evento {event_type} non ricevuto; visti: {[e['event'] for e in seen]}")

    async def rest(self, timeout=10):
        return [e async for e in self.events(timeout)]

    async def close(self):
        self.disconnect.set()
        await asyncio.wait_for(self.task, 10)


async def run_to_end(body):
    stream = Stream(body)
    events = await stream.rest()
    await stream.close()
    return stream, events


def kinds(events):
    return [e["event"] for e in events]


async def messages_of(api, chat_id):
    async with api.factory() as s:
        rows = (await s.execute(select(dm.ChatMessage).where(dm.ChatMessage.chat_id == chat_id).order_by(dm.ChatMessage.created_at))).scalars().all()
    return [(r.role, r.content) for r in rows]


# ------------------------------------------------------------------------------------------------ base

@pytest.mark.parametrize("method,path", [("POST", "/agent/run"), ("POST", "/agent/stop"), ("GET", "/agent/runs")])
async def test_agent_endpoints_require_authentication(method, path):
    app.dependency_overrides.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.request(method, path)
    assert resp.status_code in (401, 403)


async def test_simple_run_streams_agui_events_and_saves_the_exchange(ag):
    ag.state.llm = FakeLlm(["Ciao Giovanni!"])
    stream, events = await run_to_end({"message": "ciao"})
    assert stream.status == 200 and stream.headers["content-type"].startswith("text/event-stream")
    assert kinds(events) == ["session_ready", "run_started", "message", "run_finished"]
    ready = events[0]
    assert ready["chat_id"] and ready["run_id"] and stream.headers["x-chat-id"] == ready["chat_id"]
    assert events[2]["content"] == "Ciao Giovanni!" and events[3]["status"] == "completed"
    assert await messages_of(ag.api, ready["chat_id"]) == [("user", "ciao"), ("assistant", "Ciao Giovanni!")]
    async with ag.api.factory() as s:
        assert (await s.get(dm.ChatSession, ready["chat_id"])).title == "Titolo agente"
    assert agent_api._runs == {}


async def test_history_is_passed_to_the_model_on_the_next_run(ag):
    ag.state.llm = FakeLlm(["Piacere!"])
    _, first = await run_to_end({"message": "mi chiamo Giovanni"})
    chat_id = first[0]["chat_id"]
    ag.state.llm = FakeLlm(["Ti chiami Giovanni."])
    await run_to_end({"message": "come mi chiamo?", "chat_id": chat_id, "system_prompt": "Prompt personalizzato."})
    sent = ag.state.llm.calls[0]
    assert sent[0]["role"] == "system" and sent[0]["content"].startswith("Prompt personalizzato.") and "terminal_run" in sent[0]["content"]
    assert [(m["role"], m["content"]) for m in sent[1:]] == [
        ("user", "mi chiamo Giovanni"), ("assistant", "Piacere!"), ("user", "come mi chiamo?"),
    ]


async def test_tool_events_flow_through_the_stream(ag):
    ag.state.llm = FakeLlm([tc("fs_list_roots"), "Nessuna cartella autorizzata."])
    _, events = await run_to_end({"message": "cosa posso leggere?"})
    assert kinds(events) == [
        "session_ready", "run_started", "action_proposed", "action_running", "action_success", "message", "run_finished",
    ]
    assert {"fs_list_roots", "terminal_run", "omniroute_web_search"} <= {t["name"] for t in events[1]["tools"]}
    assert events[4]["result"]["roots"] == [] and events[2]["tool"] == "fs_list_roots"
    seqs = [e["seq"] for e in events[1:]]
    assert seqs == list(range(1, len(seqs) + 1))


# -------------------------------------------------------------------------------------- approvazione e2e

async def test_human_approval_over_http_resumes_the_stream(ag):
    ag.state.llm = FakeLlm([tc("terminal_run", language="bash", code="curl http://127.0.0.1:9"), "Ok, non eseguito."])
    stream = Stream({"message": "scarica la pagina"})
    seen = await stream.until("human_approval_required")
    approval = seen[-1]["approval"]
    assert seen[-1]["action_id"] == seen[-2]["action_id"] and approval["status"] == "pending"
    listing = (await ag.api.client.get("/tools/approvals")).json()
    assert [p["id"] for p in listing["pending"]] == [approval["id"]]
    assert (await ag.api.client.get("/agent/runs")).json()["runs"][0]["chat_id"] == seen[0]["chat_id"]

    resp = await ag.api.client.post(f"/tools/approvals/{approval['id']}", json={"approve": False, "note": "no"})
    assert resp.status_code == 200 and resp.json()["status"] == "rejected"
    rest = await stream.rest()
    await stream.close()
    assert kinds(rest) == ["approval_resolved", "action_failed", "message", "run_finished"]
    assert rest[0]["approval"]["status"] == "rejected" and rest[1]["code"] == "approval_rejected"
    assert await messages_of(ag.api, seen[0]["chat_id"]) == [("user", "scarica la pagina"), ("assistant", "Ok, non eseguito.")]
    audit = [json.loads(x) for x in ag.runtime.auditor.path.read_text().splitlines()]
    assert [e["tool"] for e in audit if e["tool"].startswith("policy.")] == ["policy.approval"]
    assert [e["outcome"] for e in audit if e["tool"] == "terminal_run"] == ["pending_approval", "denied"]


async def test_keepalive_comments_keep_the_connection_open_while_waiting(ag):
    ag.state.llm = FakeLlm([tc("terminal_run", language="bash", code="curl http://127.0.0.1:9"), "fine"])
    stream = Stream({"message": "x"})
    seen = await stream.until("human_approval_required")
    await asyncio.sleep(2.3)  # AGENT_KEEPALIVE_S = 1
    # i commenti arrivano nel flusso, non come eventi: si leggono scorrendo la coda
    while not stream.queue.empty():
        msg = stream.queue.get_nowait()
        stream.raw += msg.get("body", b"").decode() if msg["type"] == "http.response.body" else ""
    assert stream.raw.count(": keepalive") >= 2
    await ag.api.client.post(f"/tools/approvals/{seen[-1]['approval']['id']}", json={"approve": False})
    await stream.rest()
    await stream.close()


async def test_stop_endpoint_interrupts_a_run_waiting_for_approval(ag):
    ag.state.llm = FakeLlm([tc("terminal_run", language="bash", code="curl http://127.0.0.1:9")])
    stream = Stream({"message": "x"})
    seen = await stream.until("human_approval_required")
    chat_id = seen[0]["chat_id"]
    resp = await ag.api.client.post("/agent/stop", json={"chat_id": chat_id})
    assert resp.json()["stopped"] is True
    rest = await stream.rest()
    await stream.close()
    assert rest[-1]["event"] == "run_finished" and rest[-1]["status"] == "stopped"
    assert ag.runtime.approvals.pending() == [] and agent_api._runs == {}
    assert await messages_of(ag.api, chat_id) == []  # un'esecuzione interrotta non lascia una risposta a metà
    assert (await ag.api.client.post("/agent/stop", json={"chat_id": chat_id})).json()["stopped"] is False


async def test_client_disconnect_cancels_the_run_and_the_approval(ag):
    ag.state.llm = FakeLlm([tc("terminal_run", language="bash", code="curl http://127.0.0.1:9")])
    stream = Stream({"message": "x"})
    seen = await stream.until("human_approval_required")
    approval_id = seen[-1]["approval"]["id"]
    stream.task.cancel()  # il browser chiude la connessione
    with pytest.raises(asyncio.CancelledError):
        await stream.task
    for _ in range(100):
        if agent_api._runs == {}:
            break
        await asyncio.sleep(0.05)
    assert agent_api._runs == {} and ag.runtime.approvals.get(approval_id)["status"] == "cancelled"


async def test_only_one_run_per_chat_and_a_global_limit(ag):
    ag.state.llm = FakeLlm([tc("terminal_run", language="bash", code="curl http://127.0.0.1:9")])
    first = Stream({"message": "uno"})
    seen = await first.until("human_approval_required")
    chat_id = seen[0]["chat_id"]
    resp = await ag.api.client.post("/agent/run", json={"message": "due", "chat_id": chat_id})
    assert resp.status_code == 409
    object.__setattr__(ag.settings, "AGENT_MAX_CONCURRENT_RUNS", 1)
    resp = await ag.api.client.post("/agent/run", json={"message": "tre"})
    assert resp.status_code == 429
    await ag.api.client.post("/agent/stop", json={"chat_id": chat_id})
    await first.rest()
    await first.close()


# ------------------------------------------------------------------------------------------ errori e input

async def test_a_failed_run_reports_the_error_and_saves_nothing(ag):
    ag.state.llm = FakeLlm([AgentError("omniroute_unreachable", "OmniRoute non raggiungibile.")])
    _, events = await run_to_end({"message": "ciao"})
    assert kinds(events) == ["session_ready", "run_started", "run_error", "run_finished"]
    assert events[2]["code"] == "omniroute_unreachable" and events[3]["status"] == "failed"
    assert await messages_of(ag.api, events[0]["chat_id"]) == []


async def test_unexpected_exceptions_never_leak_a_traceback(ag, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("segreto interno")

    monkeypatch.setattr(agent_api, "_load_context", boom)
    stream, events = await run_to_end({"message": "ciao"})
    assert kinds(events)[-2:] == ["run_error", "run_finished"] and events[-2]["code"] == "internal_error"
    assert "segreto interno" not in stream.raw and events[-1]["status"] == "failed"


async def test_persist_failure_is_a_warning_not_an_error(ag, monkeypatch):
    async def boom(*a, **k):
        raise OSError("disco pieno")

    monkeypatch.setattr(agent_api, "_persist_result", boom)
    ag.state.llm = FakeLlm(["risposta"])
    _, events = await run_to_end({"message": "ciao"})
    assert kinds(events) == ["session_ready", "run_started", "message", "warning", "run_finished"] and events[-1]["status"] == "completed"
    assert next(e for e in events if e["event"] == "warning")["code"] == "persist_failed"


async def test_unknown_or_foreign_chat_is_404(ag):
    resp = await ag.api.client.post("/agent/run", json={"message": "x", "chat_id": "non-esiste"})
    assert resp.status_code == 404
    ag.state.llm = FakeLlm(["ok"])
    _, events = await run_to_end({"message": "mia"})
    ag.api.state["user"] = "altro"
    assert (await ag.api.client.post("/agent/run", json={"message": "x", "chat_id": events[0]["chat_id"]})).status_code == 404
    ag.api.state["user"] = "tester"


@pytest.mark.parametrize("body", [{}, {"message": ""}, {"message": "x" * 20001}, {"message": "x", "extra": 1},
                                  {"message": "x", "allowed_tools": "fs_read_file"}])
async def test_invalid_requests_are_rejected_before_anything_starts(ag, body):
    resp = await ag.api.client.post("/agent/run", json=body)
    assert resp.status_code == 422 and agent_api._runs == {}


async def test_runs_listing_and_stop_are_scoped_to_the_user(ag):
    ag.state.llm = FakeLlm([tc("terminal_run", language="bash", code="curl http://127.0.0.1:9")])
    stream = Stream({"message": "x"})
    seen = await stream.until("human_approval_required")
    chat_id = seen[0]["chat_id"]
    ag.api.state["user"] = "altro"
    assert (await ag.api.client.get("/agent/runs")).json() == {"runs": []}
    assert (await ag.api.client.post("/agent/stop", json={"chat_id": chat_id})).json()["stopped"] is False
    ag.api.state["user"] = "tester"
    assert len((await ag.api.client.get("/agent/runs")).json()["runs"]) == 1
    await ag.api.client.post("/agent/stop", json={"chat_id": chat_id})
    await stream.rest()
    await stream.close()


async def test_shutdown_cancels_active_runs(ag):
    ag.state.llm = FakeLlm([tc("terminal_run", language="bash", code="curl http://127.0.0.1:9")])
    stream = Stream({"message": "x"})
    await stream.until("human_approval_required")
    await agent_api.shutdown_agent_runs()
    assert ag.runtime.approvals.pending() == []
    rest = await stream.rest()
    await stream.close()
    assert rest[-1]["status"] == "stopped"
