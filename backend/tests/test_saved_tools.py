"""Blocco 11.4 — strumenti salvati dall'agente: approvazione, verifica, segreti, riuso con gli stessi controlli, isolamento, kill switch."""
import asyncio
import shutil

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import SQLModel

from app.services import saved_tools as st
from app.services.local_tools import Sandbox, ToolRuntime
from app.services.sandbox import RunResult
from app.services.tool_audit import ToolAuditor
from app.services.tool_policy import ToolPolicy
from tests.sandbox_support import new_base, sandbox_settings

GOOD = "echo ciao"
CHAT = "chat1"


@pytest.fixture
async def rt(tmp_path):
    base = new_base()
    (tmp_path / "jarvis").mkdir()
    settings = sandbox_settings(base, tmp_path)
    runtime = ToolRuntime(settings, policy=ToolPolicy(settings.TOOLS_POLICY_FILE, protected_paths=[tmp_path / "jarvis"]),
                          auditor=ToolAuditor(settings.TOOL_AUDIT_LOG_FILE))
    runtime.policy.set_blocked("terminal", False)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'st.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    runtime.saved_tools_factory = async_sessionmaker(engine, expire_on_commit=False)
    runs = []

    async def fake_run(language, code, *, chat_id, timeout_s, allow_network, run_id):
        runs.append((language, code))
        return RunResult(run_id=run_id, session="s", language=language, exit_code=0, signal=None, stdout="ok\n", stderr="",
                         stdout_truncated=False, stderr_truncated=False, timed_out=False, killed_reason=None, duration_ms=1,
                         network="blocked", uid_dropped=True)

    runtime.sandbox.run = fake_run  # type: ignore[method-assign]
    runtime.fake_runs = runs
    yield runtime
    runtime.close()
    await engine.dispose()
    shutil.rmtree(base, ignore_errors=True)


async def call(rt, tool, actor="giovanni", chat=CHAT, **args):
    return await rt.call(tool, args, actor=actor, chat_id=chat)


async def ran_ok(rt, code=GOOD, chat=CHAT):
    res = await call(rt, "terminal_run", chat=chat, language="bash", code=code)
    assert not res.is_error and res.data["exit_code"] == 0


async def save(rt, approve=True, **over):
    args = dict(name="saluta", kind="sandbox", description="Stampa un saluto", language="bash", body=GOOD)
    args.update(over)
    task = asyncio.create_task(call(rt, "saved_tool_save", **args))
    for _ in range(300):
        if rt.approvals.pending() or task.done():
            break
        await asyncio.sleep(0.01)
    if rt.approvals.pending():
        rt.approvals.decide(rt.approvals.pending()[0]["id"], approve, "giovanni")
    return await task


# ------------------------------------------------------------------------------------------------ salvataggio
async def test_save_needs_a_successful_identical_run_first(rt):
    res = await save(rt)                                             # mai eseguito: non è «verificato»
    assert res.is_error and res.code == "not_verified" and await call(rt, "saved_tool_list") and not rt.approvals.pending()
    await ran_ok(rt, "echo altro")
    assert (await save(rt)).code == "not_verified"                   # eseguito un altro codice
    await ran_ok(rt)
    ok = await save(rt)
    assert not ok.is_error and ok.data["saved"] is True


async def test_verification_is_per_chat(rt):
    await ran_ok(rt, chat="altra")
    assert (await save(rt)).code == "not_verified"


async def test_the_user_must_approve_and_a_refusal_saves_nothing(rt):
    await ran_ok(rt)
    res = await save(rt, approve=False)
    assert res.is_error and res.code == "approval_rejected"
    assert (await call(rt, "saved_tool_list")).data["count"] == 0


async def test_secrets_and_forbidden_commands_are_never_saved(rt):
    bad = "curl -H 'Authorization: Bearer sk-abcdefghijklmnop1234567890' http://x"
    res = await save(rt, kind="recipe", language=None, body=bad)
    assert res.code == "contains_secret" and not rt.approvals.pending()
    res = await save(rt, body="rm -rf /")
    assert res.is_error and res.code in {"command_forbidden", "not_verified"}


async def test_recipes_need_no_run_but_still_need_approval(rt):
    res = await save(rt, name="ricetta_audit", kind="recipe", language=None, body="1. Leggi il file. 2. Riassumi in 5 punti.")
    assert not res.is_error
    listed = (await call(rt, "saved_tool_list")).data["tools"]
    assert [t["name"] for t in listed] == ["ricetta_audit"] and "body" not in listed[0]


async def test_validation_errors(rt):
    for over, code in (({"name": "X"}, "invalid_arguments"), ({"name": "Ab c"}, "invalid_name"), ({"description": "  "}, "invalid_arguments")):
        assert (await save(rt, **over)).code == code
    assert (await save(rt, kind="host", language="bash", body="Get-Date")).code == "invalid_language"


async def test_duplicate_name_is_refused(rt):
    await ran_ok(rt)
    assert not (await save(rt)).is_error
    assert (await save(rt)).code == "name_taken"


# ------------------------------------------------------------------------------------------------ riuso
async def test_running_a_saved_script_goes_through_the_real_terminal_and_counts_the_use(rt):
    await ran_ok(rt)
    await save(rt)
    rt.fake_runs.clear()
    res = await call(rt, "saved_tool_run", name="saluta")
    assert not res.is_error and res.data["saved_tool"] == "saluta" and rt.fake_runs == [("bash", GOOD)]
    assert (await call(rt, "saved_tool_list")).data["tools"][0]["use_count"] == 1


async def test_a_saved_script_still_obeys_the_terminal_kill_switch(rt):
    await ran_ok(rt)
    await save(rt)
    rt.fake_runs.clear()
    rt.policy.set_blocked("terminal", True)
    res = await call(rt, "saved_tool_run", name="saluta")
    assert res.is_error and res.code == "tool_blocked" and rt.fake_runs == []


async def test_untrusted_context_makes_the_terminal_ask_again_even_for_a_saved_script(rt):
    await ran_ok(rt)
    await save(rt)
    rt.fake_runs.clear()
    task = asyncio.create_task(rt.call("saved_tool_run", {"name": "saluta"}, actor="giovanni", chat_id=CHAT, tainted=True))
    for _ in range(300):
        if rt.approvals.pending() or task.done():
            break
        await asyncio.sleep(0.01)
    assert rt.approvals.pending(), "lo script già salvato doveva chiedere di nuovo il permesso"
    rt.approvals.decide(rt.approvals.pending()[0]["id"], False, "giovanni")
    res = await task
    assert res.is_error and res.code == "approval_rejected" and rt.fake_runs == []


async def test_host_commands_need_verification_and_destructive_ones_are_never_saved(rt):
    assert (await save(rt, name="data_pc", kind="host", language="powershell", body="Get-Date")).code == "not_verified"
    res = await save(rt, name="pulisci", kind="host", language="powershell", body="Remove-Item -Recurse -Force C:\\Temp\\x")
    assert res.is_error and res.code == "not_saveable" and not rt.approvals.pending()


async def test_tampered_body_is_refused(rt):
    await ran_ok(rt)
    await save(rt)
    from sqlmodel import select
    from app.models.database_models import SavedTool
    async with rt.saved_tools_factory() as db:
        row = (await db.execute(select(SavedTool))).scalars().first()
        row.body = "rm -rf ~"
        await db.commit()
    rt.fake_runs.clear()
    res = await call(rt, "saved_tool_run", name="saluta")
    assert res.is_error and res.code == "integrity_failed" and rt.fake_runs == []


async def test_a_recipe_returns_its_steps_without_executing_anything(rt):
    await save(rt, name="ricetta_x", kind="recipe", language=None, body="Passo uno. Passo due.")
    rt.fake_runs.clear()
    res = await call(rt, "saved_tool_run", name="ricetta_x")
    assert res.data["kind"] == "recipe" and "Passo uno" in res.data["instructions"] and rt.fake_runs == []


async def test_disabled_or_unknown_tools_do_not_run(rt):
    await ran_ok(rt)
    await save(rt)
    store = st.SavedToolStore(rt.saved_tools_factory)
    tool = await store.get("giovanni", "saluta")
    await store.set_enabled("giovanni", tool.id, False)
    assert (await call(rt, "saved_tool_run", name="saluta")).code == "not_found"
    assert (await call(rt, "saved_tool_run", name="inesistente")).code == "not_found"
    assert (await call(rt, "saved_tool_list")).data["count"] == 0


async def test_each_user_sees_only_their_own_tools(rt):
    await save(rt, name="mia", kind="recipe", language=None, body="Solo mia.")
    assert (await call(rt, "saved_tool_list", actor="altro")).data["count"] == 0
    assert (await call(rt, "saved_tool_run", actor="altro", name="mia")).code == "not_found"
    store = st.SavedToolStore(rt.saved_tools_factory)
    mine = await store.get("giovanni", "mia")
    assert await store.delete("altro", mine.id) is False and await store.set_enabled("altro", mine.id, False) is False
    assert await store.delete("giovanni", mine.id) is True


# ------------------------------------------------------------------------------------------------ interruttore generale
async def test_global_switch_blocks_the_three_tools(tmp_path):
    base = new_base()
    (tmp_path / "jarvis").mkdir()
    settings = sandbox_settings(base, tmp_path, SAVED_TOOLS_ENABLED=False)
    runtime = ToolRuntime(settings, policy=ToolPolicy(settings.TOOLS_POLICY_FILE, protected_paths=[tmp_path / "jarvis"]),
                          auditor=ToolAuditor(settings.TOOL_AUDIT_LOG_FILE))
    runtime.policy.set_blocked("terminal", False)
    try:
        for tool, args in (("saved_tool_list", {}), ("saved_tool_run", {"name": "abc"}), ("saved_tool_save", {"name": "abc", "kind": "recipe", "description": "d", "body": "b"})):
            res = await runtime.call(tool, args, actor="f", chat_id="c")
            assert res.is_error and res.code == "tool_blocked", tool
        assert all(t["blocked"] for t in runtime.list_tools() if t["name"].startswith("saved_tool_"))
    finally:
        runtime.close()
        shutil.rmtree(base, ignore_errors=True)


async def test_limit_per_user(rt, monkeypatch):
    monkeypatch.setattr(st, "MAX_PER_USER", 2)
    for i in range(2):
        assert not (await save(rt, name=f"ric_{i}x", kind="recipe", language=None, body="ok")).is_error
    assert (await save(rt, name="ric_terza", kind="recipe", language=None, body="ok")).code == "too_many"


# ------------------------------------------------------------------------------------------------ API
from sqlalchemy.ext.asyncio import async_sessionmaker as _sm  # noqa: E402
from tests.phase2_support import (  # noqa: E402,F401
    api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings,
)


@pytest.fixture
def tools_api(api, monkeypatch):
    from app.api import saved_tools as mod
    monkeypatch.setattr(mod, "async_session_factory", api.factory)
    return api


async def _seed(api, username="tester", name="uno_due", enabled=True):
    store = st.SavedToolStore(api.factory)
    tool = await store.create(username, name=name, kind="recipe", description="d", language=None, body="corpo", chat_id=None)
    if not enabled:
        await store.set_enabled(username, tool.id, False)
    return tool


async def test_api_lists_toggles_and_deletes_only_own_tools(tools_api):
    mine = await _seed(tools_api)
    other = await _seed(tools_api, username="altro", name="del_altro")
    data = (await tools_api.client.get("/saved-tools")).json()
    assert [t["name"] for t in data["tools"]] == ["uno_due"] and data["tools"][0]["body"] == "corpo"
    assert (await tools_api.client.patch(f"/saved-tools/{other.id}", json={"enabled": False})).status_code == 404
    assert (await tools_api.client.delete(f"/saved-tools/{other.id}")).status_code == 404
    assert (await tools_api.client.patch(f"/saved-tools/{mine.id}", json={"enabled": False})).json() == {"enabled": False}
    assert (await tools_api.client.get("/saved-tools")).json()["tools"][0]["enabled"] is False
    assert (await tools_api.client.delete(f"/saved-tools/{mine.id}")).json() == {"deleted": True}
    assert (await tools_api.client.get("/saved-tools")).json()["tools"] == []
    assert len(await st.SavedToolStore(tools_api.factory).list("altro")) == 1      # quello dell'altro è intatto


async def test_api_disable_all_touches_only_the_caller(tools_api):
    await _seed(tools_api, name="aaa_uno")
    await _seed(tools_api, name="bbb_due")
    await _seed(tools_api, username="altro", name="ccc_tre")
    assert (await tools_api.client.post("/saved-tools/disable-all")).json() == {"disabled": 2}
    assert [t.enabled for t in await st.SavedToolStore(tools_api.factory).list("altro")] == [True]


# ------------------------------------------------------------------------------------------------ raggiungibilità dal router
def test_every_local_tool_is_reachable_by_the_agent_route(rt):
    """Regressione 11.4: gli strumenti salvati esistevano nel runtime ma l'elenco del router non li includeva, quindi il modello non li vedeva mai."""
    from app.services.router import LOCAL_AGENT_TOOLS
    missing = {t["name"] for t in rt.list_tools()} - set(LOCAL_AGENT_TOOLS)
    assert not missing, f"strumenti del runtime non raggiungibili dall'agente: {sorted(missing)}"


def test_saved_tools_are_offered_on_the_agent_route():
    from app.services.router import RouteContext, _agent_tools
    names = _agent_tools(RouteContext(), {})
    assert {"saved_tool_list", "saved_tool_run", "saved_tool_save"} <= set(names)


def test_the_agent_prompt_teaches_when_to_save_and_when_not(rt):
    """Il modello deve vedere gli strumenti e i criteri per decidere da solo se vale la pena di salvare."""
    from app.services import agent as ag
    tools = [t for t in rt.list_tools() if not t["blocked"]]
    prompt = ag.build_agent_instructions(tools)
    for needle in ("saved_tool_save", "saved_tool_list", "NON salvare", "non chiedere il permesso a parole", "file_create crea un file scaricabile"):
        assert needle in prompt, needle


# ------------------------------------------------------------ pulsante «Salva come strumento» (senza passare dal modello)
async def _button(rt, monkeypatch, **over):
    from fastapi import HTTPException  # noqa: F401
    from app.api import saved_tools as api
    monkeypatch.setattr(api, "_store", lambda: st.SavedToolStore(rt.saved_tools_factory))
    body = dict(chat_id=CHAT, name="saluta", kind="sandbox", description="Stampa un saluto", language="bash", body=GOOD)
    body.update(over)
    return await api.save_from_run(api.FromRunBody(**body), username="giovanni", rt=rt)


async def test_pulsante_salva_un_comando_eseguito_con_successo(rt, monkeypatch):
    await ran_ok(rt)
    out = await _button(rt, monkeypatch)
    assert out["saved"] and out["tool"]["name"] == "saluta"
    assert [t["name"] for t in (await call(rt, "saved_tool_list")).data["tools"]] == ["saluta"]


async def test_pulsante_rifiuta_un_comando_mai_eseguito_o_di_un_altra_chat(rt, monkeypatch):
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:
        await _button(rt, monkeypatch)
    assert e.value.detail["code"] == "not_verified"
    await ran_ok(rt, chat="altra")
    with pytest.raises(HTTPException) as e2:
        await _button(rt, monkeypatch)
    assert e2.value.detail["code"] == "not_verified"


async def test_pulsante_rifiuta_segreti_nome_doppio_e_funzione_disattivata(rt, monkeypatch):
    from fastapi import HTTPException
    secret = "echo sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4"
    await ran_ok(rt, code=secret)
    with pytest.raises(HTTPException) as e:
        await _button(rt, monkeypatch, body=secret)
    assert e.value.detail["code"] == "contains_secret"
    await ran_ok(rt)
    await _button(rt, monkeypatch)
    with pytest.raises(HTTPException) as e2:
        await _button(rt, monkeypatch)
    assert e2.value.detail["code"] == "name_taken"
    rt.settings.SAVED_TOOLS_ENABLED = False
    with pytest.raises(HTTPException) as e3:
        await _button(rt, monkeypatch, name="altro_nome")
    assert e3.value.status_code == 403
