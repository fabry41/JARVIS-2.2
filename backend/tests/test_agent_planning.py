"""Motore agentico (Fase 6.4): piano esplicito (`agent_plan` → evento AG-UI `plan`), protocollo di lavoro nel prompt,
tentativi consecutivi massimi configurabili (`AGENT_MAX_ATTEMPTS`)."""
import json

import pytest

from app.services import agui
from app.services.agent import (
    PLAN_MAX_STEPS, PLAN_TITLE_CHARS, PLAN_TOOL, Plan, build_agent_instructions, parse_plan,
)
from app.services.local_tools import ToolResult
from tests.test_agent import MESSAGES, FakeLlm, kinds, of, run_agent, tc, world  # noqa: F401
from tests.test_agent_api import ag, messages_of, run_to_end  # noqa: F401
from tests.phase2_support import (  # noqa: F401
    api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings,
)

TOOLS = [
    {"name": "terminal_run", "description": "Esegue codice nel sandbox.", "category": "terminal", "mayRequireApproval": True,
     "inputSchema": {"type": "object", "properties": {"code": {"type": "string"}}}},
    {"name": "fs_read_file", "description": "Legge un file.", "category": "filesystem", "mayRequireApproval": False,
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}}},
]


def plan_call(*steps, **extra):
    return tc(PLAN_TOOL, steps=list(steps), **extra)


# ------------------------------------------------------------------------------------------ parse_plan

def test_a_plan_of_plain_strings_starts_pending():
    plan, problem = parse_plan({"steps": ["Leggere il file", "  Scrivere   lo script  "]})
    assert problem is None and plan == Plan((("Leggere il file", "pending"), ("Scrivere lo script", "pending")), None)
    assert plan.as_event_steps() == [{"title": "Leggere il file", "status": "pending"}, {"title": "Scrivere lo script", "status": "pending"}]


def test_a_plan_with_statuses_titles_aliases_and_reason():
    plan, problem = parse_plan({"steps": [
        {"title": "Leggo i dati", "status": "done"},
        {"text": "Calcolo", "status": "In Progress"},
        {"step": "Scrivo il file", "status": "doing"},
        {"name": "Controllo", "status": "completed"},
        {"title": "Extra", "status": "boh"},
        {"title": "Salto", "status": "skipped"},
        {"title": "Errore", "status": "failed"},
        {"title": "Senza stato"},
    ], "reason": "  la prima  strada\nfallisce "})
    assert problem is None
    assert [s for _, s in plan.steps] == ["done", "in_progress", "in_progress", "done", "pending", "skipped", "failed", "pending"]
    assert [t for t, _ in plan.steps][:4] == ["Leggo i dati", "Calcolo", "Scrivo il file", "Controllo"]
    assert plan.reason == "la prima strada fallisce"


def test_long_titles_and_reasons_are_clipped():
    plan, _ = parse_plan({"steps": ["x" * 500], "reason": "y" * 900})
    assert len(plan.steps[0][0]) == PLAN_TITLE_CHARS and plan.steps[0][0].endswith("…") and len(plan.reason) == 200


@pytest.mark.parametrize("arguments", [
    None, "piano", [], {}, {"steps": None}, {"steps": "uno, due"}, {"steps": []}, {"steps": {"a": 1}},
    {"steps": [5]}, {"steps": [None]}, {"steps": [""]}, {"steps": ["   "]}, {"steps": [{"status": "done"}]},
    {"steps": [{"title": ""}]}, {"steps": [{"title": 7}]}, {"steps": ["ok", ["annidato"]]},
])
def test_invalid_plans_explain_what_to_fix(arguments):
    plan, problem = parse_plan(arguments)
    assert plan is None and isinstance(problem, str)
    assert "«steps»" in problem


def test_too_many_steps_are_refused():
    plan, problem = parse_plan({"steps": [f"passo {i}" for i in range(PLAN_MAX_STEPS + 1)]})
    assert plan is None and f"al massimo {PLAN_MAX_STEPS}" in problem
    plan, problem = parse_plan({"steps": [f"passo {i}" for i in range(PLAN_MAX_STEPS)]})
    assert problem is None and len(plan.steps) == PLAN_MAX_STEPS


def test_an_unknown_status_never_invalidates_the_plan():
    plan, problem = parse_plan({"steps": [{"title": "A", "status": 5}, {"title": "B", "status": None}, {"title": "C", "status": "  "}]})
    assert problem is None and [s for _, s in plan.steps] == ["pending"] * 3


# --------------------------------------------------------------------------------------------- prompt

def test_the_instructions_contain_the_strict_cycle_and_the_plan_tool():
    text = build_agent_instructions(TOOLS)
    assert "Pianifica → Scrivi → Esegui → Valuta → Consegna" in text
    for phase in ("1. PIANIFICA", "2. SCRIVI", "3. ESEGUI", "4. VALUTA", "5. CONSEGNA"):
        assert phase in text
    assert "Conformità AG-UI" in text and "finte finestre di conferma" in text
    assert f"- {PLAN_TOOL}:" in text and '"minItems":1' in text and '"maxItems":10' in text
    assert "al massimo 3 tentativi falliti di fila" in text and "al massimo 4 piani" in text
    assert text.index("Protocollo di lavoro") < text.index("Strumenti disponibili:") < text.index(f"- {PLAN_TOOL}:")
    assert text.index("- terminal_run:") < text.index(f"- {PLAN_TOOL}:")


def test_the_instructions_follow_the_settings():
    text = build_agent_instructions(TOOLS, max_attempts=7, max_plan_revisions=2)
    assert "al massimo 7 tentativi falliti di fila" in text and "al massimo 2 piani" in text


def test_without_planning_the_cycle_stays_but_the_plan_tool_goes():
    text = build_agent_instructions(TOOLS, planning=False)
    assert PLAN_TOOL not in text and "Pianifica → Scrivi → Esegui → Valuta → Consegna" in text
    assert "5. CONSEGNA" in text and "Conformità AG-UI" in text


def test_without_tools_there_is_no_workflow_and_no_plan():
    text = build_agent_instructions([])
    assert "NON hai strumenti" in text and PLAN_TOOL not in text and "Protocollo di lavoro" not in text


def test_the_workflow_does_not_remove_the_existing_rules():
    text = build_agent_instructions(TOOLS)
    for fragment in ("Spazio operativo e responsabilità", "human_explanation", "Una sola chiamata per risposta", "<tool_call>"):
        assert fragment in text


# -------------------------------------------------------------------------------------- piano nel ciclo

async def test_a_plan_is_shown_and_acknowledged_without_being_an_action(world):
    outcome, em, llm, _ = await run_agent(world, [
        "Preparo il lavoro.\n" + plan_call("Elencare le cartelle", {"title": "Rispondere", "status": "pending"}),
        "Fatto.",
    ])
    assert kinds(em) == ["run_started", "thought", "plan", "message", "run_finished"]
    plan = of(em, "plan")[0]
    assert plan["revision"] == 1 and plan["step"] == 1 and "reason" not in plan
    assert plan["steps"] == [{"title": "Elencare le cartelle", "status": "pending"}, {"title": "Rispondere", "status": "pending"}]
    assert of(em, "thought")[0]["content"] == "Preparo il lavoro."
    assert outcome.status == "completed" and outcome.tool_calls == 0 and not of(em, "action_proposed")
    feedback = llm.calls[1][-1]["content"]
    assert feedback.startswith(f'<tool_result name="{PLAN_TOOL}" status="success">') and "Piano registrato" in feedback
    assert '"steps": 2' in feedback and '"revision": 1' in feedback
    assert llm.calls[1][-2]["role"] == "assistant" and PLAN_TOOL in llm.calls[1][-2]["content"]
    assert all(e["event"] in agui.EVENT_TYPES for e in em.events)


async def test_the_plan_does_not_consume_a_working_step(world):
    outcome, em, _, _ = await run_agent(
        world, [plan_call("Guardare le cartelle", "Rispondere"), tc("fs_list_roots"), "Ecco le cartelle."],
        settings={"AGENT_MAX_STEPS": 2},
    )
    assert outcome.status == "completed" and outcome.final_text == "Ecco le cartelle." and outcome.tool_calls == 1
    assert kinds(em) == ["run_started", "plan", "action_proposed", "action_running", "action_success", "message", "run_finished"]
    assert outcome.steps == 3  # tre turni del modello: il piano non conta nei 2 passi di lavoro


async def test_without_a_plan_the_step_limit_is_the_same_as_before(world):
    outcome, em, _, _ = await run_agent(
        world, [tc("fs_list_roots"), tc("fs_list_dir", path=world.proj), "Controllo."], settings={"AGENT_MAX_STEPS": 2},
    )
    assert outcome.status == "max_steps" and em.events[-1]["status"] == "max_steps" and "reason" not in em.events[-1]


async def test_a_revision_replaces_the_plan_and_keeps_the_reason(world):
    outcome, em, _, _ = await run_agent(world, [
        plan_call("Leggere", "Scrivere"),
        plan_call({"title": "Leggere", "status": "done"}, {"title": "Scrivere", "status": "failed"}, "Riprovare", reason="lo script non parte"),
        "Concluso.",
    ])
    plans = of(em, "plan")
    assert [p["revision"] for p in plans] == [1, 2] and plans[1]["reason"] == "lo script non parte"
    assert [s["status"] for s in plans[1]["steps"]] == ["done", "failed", "pending"]
    assert outcome.status == "completed" and outcome.steps == 3


async def test_identical_plans_are_not_blocked_by_the_repeat_guard(world):
    outcome, em, _, _ = await run_agent(world, [plan_call("Uno", "Due")] * 3 + ["ok"])
    assert len(of(em, "plan")) == 3 and outcome.status == "completed"


async def test_plan_revisions_are_capped(world):
    outcome, em, llm, _ = await run_agent(
        world, [plan_call("A"), plan_call("B"), plan_call("C"), "Fine."], settings={"AGENT_MAX_PLAN_REVISIONS": 1},
    )
    assert len(of(em, "plan")) == 1 and outcome.status == "completed"
    refused = llm.calls[2][-1]["content"]
    assert 'status="failed"' in refused and "plan_limit" in refused and "Non si possono registrare altri piani" in refused
    assert outcome.steps == 4  # solo il primo piano è gratuito: gli altri due consumano passi


async def test_a_malformed_plan_is_explained_and_can_be_rewritten(world):
    outcome, em, llm, _ = await run_agent(world, [tc(PLAN_TOOL, steps="uno, due"), plan_call("Uno", "Due"), "Fatto."])
    assert outcome.status == "completed" and [p["revision"] for p in of(em, "plan")] == [1]
    feedback = llm.calls[1][-1]["content"]
    assert feedback.startswith("[Errore di formato]") and "steps" in feedback and "Riscrivi la chiamata agent_plan" in feedback


async def test_after_repeated_plan_problems_the_run_goes_on_without_a_plan(world):
    bad = tc(PLAN_TOOL, steps=[])
    outcome, em, llm, _ = await run_agent(world, [bad, bad, bad, plan_call("Troppo tardi"), tc("fs_list_roots"), "Fine."])
    assert outcome.status == "completed" and not of(em, "plan") and outcome.tool_calls == 1
    assert "Procedi senza piano" in llm.calls[3][-1]["content"]
    assert "plan_limit" in llm.calls[4][-1]["content"]


async def test_a_plan_is_not_an_unknown_tool_nor_a_catalog_entry(world):
    _, em, _, _ = await run_agent(world, [plan_call("Uno"), "ok"])
    assert not of(em, "action_failed") and PLAN_TOOL not in {t["name"] for t in of(em, "run_started")[0]["tools"]}


async def test_with_planning_off_the_model_does_not_see_the_tool_and_a_call_is_unknown(world):
    outcome, em, llm, _ = await run_agent(world, [plan_call("Uno"), "ok"], settings={"AGENT_PLANNING_ENABLED": False})
    assert PLAN_TOOL not in llm.calls[0][0]["content"] and "Pianifica → Scrivi → Esegui → Valuta → Consegna" in llm.calls[0][0]["content"]
    assert not of(em, "plan") and of(em, "action_failed")[0]["code"] == "unknown_tool" and outcome.status == "completed"


async def test_without_tools_there_is_no_plan_tool(world):
    outcome, em, llm, _ = await run_agent(world, [plan_call("Uno"), "ok"], allowed=[])
    assert PLAN_TOOL not in llm.calls[0][0]["content"] and not of(em, "plan") and of(em, "action_failed")[0]["code"] == "unknown_tool"


async def test_the_engine_prompt_carries_the_workflow_and_the_settings(world):
    _, _, llm, _ = await run_agent(world, ["ok"], settings={"AGENT_MAX_ATTEMPTS": 5, "AGENT_MAX_PLAN_REVISIONS": 2})
    system = llm.calls[0][0]["content"]
    assert system.startswith("Sei JARVIS.") and "al massimo 5 tentativi falliti di fila" in system and "al massimo 2 piani" in system
    assert f"- {PLAN_TOOL}:" in system


# ---------------------------------------------------------------------------- tentativi consecutivi

def fake_terminal(rt, outcomes):
    """terminal_run finto: True = script riuscito, False = script che esce con errore (fallimento recuperabile)."""
    original, queue, calls = rt.call, list(outcomes), []

    async def call(name, arguments, **kw):
        if name != "terminal_run":
            return await original(name, arguments, **kw)
        calls.append(arguments)
        if queue.pop(0):
            data = {"succeeded": True, "exit_code": 0, "stdout": "ok\n", "stderr": ""}
        else:
            data = {"succeeded": False, "exit_code": 1, "stdout": "", "stderr": "Traceback: boom"}
        return ToolResult(tool="terminal_run", is_error=False, data=data, duration_ms=1, audit_id="audit")

    rt.call = call
    return calls


def script(i):
    return tc("terminal_run", language="python", code=f"print({i})")


async def run_with_terminal(world, replies, outcomes, **settings):
    rt, cfg = world.build(**settings)
    calls = fake_terminal(rt, outcomes)
    outcome, em, llm, _ = await run_agent(world, replies, runtime=(rt, cfg))
    return outcome, em, llm, calls


async def test_the_run_stops_after_the_configured_consecutive_failures(world):
    outcome, em, llm, calls = await run_with_terminal(
        world, [script(1), script(2), script(3), "Non sono riuscito: lo script esce sempre con errore."], [False] * 3,
    )
    assert outcome.status == "max_steps" and outcome.stop_reason == "max_attempts" and len(calls) == 3
    assert outcome.final_text == "Non sono riuscito: lo script esce sempre con errore."
    assert [f["code"] for f in of(em, "action_failed")] == ["exit_nonzero"] * 3
    finished = em.events[-1]
    assert finished["event"] == "run_finished" and finished["status"] == "max_steps" and finished["reason"] == "max_attempts"
    assert kinds(em)[-2:] == ["message", "run_finished"] and finished["tool_calls"] == 3
    assert "Tentativo 1 di 3 fallito" in llm.calls[1][-1]["content"] and "Tentativo 2 di 3 fallito" in llm.calls[2][-1]["content"]
    last = llm.calls[3][-2]["content"]
    assert "Tentativo 3 di 3 fallito: tentativi esauriti, NON eseguire altro." in last
    assert "Hai esaurito i 3 tentativi consecutivi" in llm.calls[3][-1]["content"]
    assert len(llm.calls) == 4  # nessun turno in più dopo il terzo fallimento


async def test_a_success_resets_the_consecutive_count(world):
    outcome, em, llm, calls = await run_with_terminal(
        world, [script(1), script(2), script(3), script(4), script(5), script(6), "Fatto."],
        [False, False, True, False, False, True],
    )
    assert outcome.status == "completed" and outcome.stop_reason is None and len(calls) == 6
    assert "reason" not in em.events[-1]
    assert "Tentativo 2 di 3 fallito" in llm.calls[5][-1]["content"]  # dopo il successo si riparte da 1


async def test_the_limit_is_configurable(world):
    outcome, _, _, calls = await run_with_terminal(world, [script(1), "Mi fermo subito."], [False], AGENT_MAX_ATTEMPTS=1)
    assert outcome.stop_reason == "max_attempts" and len(calls) == 1
    outcome, em, llm, calls = await run_with_terminal(
        world, [script(i) for i in range(5)] + ["Riuscito al quinto."], [False] * 4 + [True], AGENT_MAX_ATTEMPTS=5,
    )
    assert outcome.status == "completed" and len(calls) == 5 and "Tentativo 4 di 5 fallito" in llm.calls[4][-1]["content"]


async def test_failures_that_are_not_failed_scripts_do_not_count(world):
    rt, cfg = world.build(AGENT_MAX_ATTEMPTS=1)
    outcome, em, _, _ = await run_agent(world, [
        tc("fs_list_dir", path="/non/autorizzato/uno"), tc("fs_list_dir", path="/non/autorizzato/due"), "Non posso leggerle.",
    ], runtime=(rt, cfg))
    assert [f["recoverable"] for f in of(em, "action_failed")] == [False, False]
    assert outcome.status == "completed" and outcome.stop_reason is None


async def test_the_exhausted_run_survives_a_model_that_keeps_calling_tools(world):
    outcome, em, _, _ = await run_with_terminal(world, [script(1), script(2), script(3), script(4)], [False] * 3)
    assert outcome.status == "max_steps" and outcome.stop_reason == "max_attempts"
    assert outcome.final_text == "Ho esaurito i 3 tentativi senza completare il compito: controlla gli errori delle azioni qui sopra."
    assert of(em, "message")[0]["content"] == outcome.final_text


async def test_the_exhausted_answer_is_saved_like_a_normal_one(world):
    rt, cfg = world.build()
    fake_terminal(rt, [False] * 3)
    saved = []

    async def on_complete(result):
        saved.append((result.status, result.stop_reason, result.final_text))

    from app.services import agui as agui_module
    from app.services.agent import AgentEngine

    em = agui_module.RunEmitter("r1", "c1")
    llm = FakeLlm([script(1), script(2), script(3), "Spiego cosa è andato storto."])
    await AgentEngine(rt, cfg, llm).run(emitter=em, actor="f", model="auto", messages=MESSAGES, on_complete=on_complete)
    assert saved == [("max_steps", "max_attempts", "Spiego cosa è andato storto.")]
    assert em.events[-1]["event"] == "run_finished"


async def test_a_plan_and_attempts_work_together(world):
    outcome, em, _, calls = await run_with_terminal(
        world, [plan_call("Scrivere lo script", "Eseguirlo"), script(1), script(2), "Fatto."], [False, True],
    )
    assert outcome.status == "completed" and len(calls) == 2 and len(of(em, "plan")) == 1
    assert kinds(em).index("plan") < kinds(em).index("action_proposed")


# ------------------------------------------------------------------------------- AG-UI e impostazioni

def test_plan_is_a_documented_non_ephemeral_agui_event():
    assert agui.PLAN == "plan" and agui.PLAN in agui.EVENT_TYPES and agui.PLAN not in agui.EPHEMERAL_TYPES
    assert "Piano di lavoro" in agui.__doc__ and "reason" in agui.__doc__


def test_the_plan_event_travels_on_the_stream():
    em = agui.RunEmitter("r1", "c1")
    event = em.emit(agui.PLAN, step=1, revision=1, steps=[{"title": "Uno", "status": "pending"}])
    assert event["seq"] == 1 and em.events == [event]
    line = agui.encode_sse(event)
    assert json.loads(line[len("data: "):])["steps"][0]["title"] == "Uno"


def test_settings_defaults_and_validation(monkeypatch):
    from pydantic import ValidationError

    from app.core.config import Settings

    for name in ("AGENT_PLANNING_ENABLED", "AGENT_MAX_PLAN_REVISIONS", "AGENT_MAX_ATTEMPTS"):
        monkeypatch.delenv(name, raising=False)
    s = Settings(_env_file=None)
    assert (s.AGENT_PLANNING_ENABLED, s.AGENT_MAX_PLAN_REVISIONS, s.AGENT_MAX_ATTEMPTS) == (True, 4, 3)
    for field in ("AGENT_MAX_PLAN_REVISIONS", "AGENT_MAX_ATTEMPTS"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **{field: 0})
    assert Settings(_env_file=None, AGENT_PLANNING_ENABLED=False).AGENT_PLANNING_ENABLED is False


# ------------------------------------------------------------------------------------ /agent/run (API)

async def test_the_plan_event_reaches_the_client_and_the_answer_is_saved(ag):
    ag.state.llm.replies = [plan_call("Guardare le cartelle", "Rispondere"), tc("fs_list_roots"), "Ho guardato le cartelle."]
    stream, events = await run_to_end({"message": "cosa posso leggere?"})
    assert [e["event"] for e in events] == [
        "session_ready", "run_started", "plan", "action_proposed", "action_running", "action_success", "message", "run_finished",
    ]
    plan = next(e for e in events if e["event"] == "plan")
    assert plan["revision"] == 1 and [s["title"] for s in plan["steps"]] == ["Guardare le cartelle", "Rispondere"]
    assert events[-1]["status"] == "completed" and "reason" not in events[-1]
    assert (await messages_of(ag.api, events[0]["chat_id"]))[-1] == ("assistant", "Ho guardato le cartelle.")
    system = ag.state.llm.calls[0][0]["content"]
    assert "Protocollo di lavoro" in system and f"- {PLAN_TOOL}:" in system
