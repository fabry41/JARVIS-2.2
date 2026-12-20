"""Il motore agentico orchestra un tool aggiunto al runtime SENZA modifiche al ciclo (predisposizione Fase 7: `lightrag_search`).

Un finto `knowledge_search` (ricerca nei documenti indicizzati, risultati lunghissimi) viene registrato come farà il tool vero:
una `ToolSpec` con modello degli argomenti e handler. Il ciclo lo scopre, lo mostra al modello, lo valida, lo esegue con audit e
limiti, ne accorcia i risultati e ne compatta quelli vecchi."""
import json

import pytest
from pydantic import Field

from app.services import tool_policy

from app.services.local_tools import ToolOutput, ToolSpec, _Args
from tests.test_agent import kinds, of, run_agent, tc, world  # noqa: F401

PASSAGE = "Il circuito di raffreddamento dell'unità richiede la pressione indicata nel capitolo 7. " * 80  # ~6700 caratteri


class SearchArgs(_Args):
    query: str = Field(min_length=1, max_length=300, description="Cosa cercare nei documenti indicizzati.")
    top_k: int = Field(default=5, ge=1, le=20, description="Quanti passaggi restituire.")


async def _handle_search(rt, args: SearchArgs, ctx) -> ToolOutput:
    passages = [{"source": "manuale.pdf", "page": 120 + i, "text": PASSAGE, "asked_by": ctx.actor} for i in range(args.top_k)]
    return ToolOutput(data={"query": args.query, "passages": passages}, summary={"passages": len(passages)})


@pytest.fixture(autouse=True)
def knowledge_category(monkeypatch):
    """L'unica modifica fuori dal ciclo che serve a un tool nuovo: la sua categoria (kill switch) nella policy."""
    monkeypatch.setattr(tool_policy, "KILL_SWITCH_NAMES", (*tool_policy.KILL_SWITCH_NAMES, "knowledge"))
    monkeypatch.setitem(tool_policy.DEFAULT_BLOCKED, "knowledge", False)


def add_search_tool(rt, category="knowledge"):
    rt._specs["knowledge_search"] = ToolSpec(
        name="knowledge_search",
        description="Cerca nei documenti indicizzati dell'utente (manuali, appunti) e restituisce i passaggi più pertinenti.",
        category=category, args_model=SearchArgs, handler=_handle_search,
    )


async def run_with_search(world, replies, *, category="knowledge", allowed=None, **settings):
    rt, cfg = world.build(**settings)
    add_search_tool(rt, category)
    return await run_agent(world, replies, runtime=(rt, cfg), allowed=allowed)


async def test_the_loop_lists_validates_runs_and_audits_a_new_tool(world):
    outcome, em, llm, rt = await run_with_search(world, [
        tc("knowledge_search", query="pressione raffreddamento", top_k=2), "A pagina 120 la pressione è indicata nel capitolo 7.",
    ])
    assert "knowledge_search" in {t["name"] for t in of(em, "run_started")[0]["tools"]}
    system = llm.calls[0][0]["content"]
    assert "- knowledge_search:" in system and '"top_k"' in system and '"query"' in system
    success = of(em, "action_success")[0]
    assert [p["page"] for p in success["result"]["passages"]] == [120, 121] and success["result"]["passages"][0]["asked_by"] == "giovanni"
    feedback = llm.calls[1][-1]["content"]
    assert feedback.startswith('<tool_result name="knowledge_search" status="success">') and "manuale.pdf" in feedback
    assert outcome.status == "completed" and outcome.tool_calls == 1
    audit = [json.loads(x) for x in rt.auditor.path.read_text().splitlines()]
    assert audit[-1]["tool"] == "knowledge_search" and audit[-1]["origin"] == "agent" and audit[-1]["actor"] == "giovanni"
    assert audit[-1]["chat_id"] == "c1" and audit[-1]["outcome"] == "ok"


async def test_invalid_arguments_are_refused_by_the_runtime_and_the_model_can_retry(world):
    outcome, em, llm, _ = await run_with_search(world, [
        tc("knowledge_search", query="x", top_k=99), tc("knowledge_search", query="x", top_k=3), "Fatto.",
    ])
    failed = of(em, "action_failed")[0]
    assert failed["code"] == "invalid_arguments" and failed["recoverable"] is False
    assert 'status="failed"' in llm.calls[1][-1]["content"] and outcome.status == "completed" and len(of(em, "action_success")) == 1


async def test_a_huge_result_is_clipped_before_it_reaches_the_model(world):
    outcome, em, llm, _ = await run_with_search(world, [tc("knowledge_search", query="tutto", top_k=20), "Ho letto abbastanza."])
    raw_chars = len(json.dumps(of(em, "action_success")[0]["result"], ensure_ascii=False))
    feedback = llm.calls[1][-1]["content"]
    limit = world.build()[1].AGENT_RESULT_MAX_CHARS
    assert raw_chars > 100_000 and len(feedback) < limit * 3 + 600 and "caratteri omessi" in feedback
    assert outcome.status == "completed"


async def test_old_results_are_replaced_by_placeholders_to_protect_the_context_window(world):
    replies = [tc("knowledge_search", query=f"argomento {i}", top_k=4) for i in range(4)] + ["Sintesi finale."]
    outcome, _, llm, _ = await run_with_search(world, replies, AGENT_CONTEXT_MAX_CHARS=12000)
    last_call = llm.calls[-1]
    results = [m["content"] for m in last_call if m["role"] == "user" and m["content"].startswith("<tool_result")]
    assert len(results) == 4
    assert all("[risultato omesso per risparmiare spazio]" in r for r in results[:-1])
    assert "[risultato omesso" not in results[-1] and "manuale.pdf" in results[-1]
    assert outcome.status == "completed"


async def test_the_repeat_guard_applies_to_the_new_tool_too(world):
    same = tc("knowledge_search", query="stessa domanda", top_k=1)
    outcome, em, _, _ = await run_with_search(world, [same, same, same, "Basta."])
    assert [f["code"] for f in of(em, "action_failed")] == ["repeated_call"] and len(of(em, "action_success")) == 2
    assert outcome.status == "completed"


async def test_allowed_tools_and_the_kill_switch_apply_to_the_new_tool(world):
    outcome, em, llm, _ = await run_with_search(world, [tc("knowledge_search", query="x"), "Non posso."], allowed=["fs_list_roots"])
    assert "- knowledge_search:" not in llm.calls[0][0]["content"] and of(em, "action_failed")[0]["code"] == "unknown_tool"
    rt, cfg = world.build()
    add_search_tool(rt)
    rt.policy.set_blocked("knowledge", True)
    _, em2, llm2, _ = await run_agent(world, ["ok"], runtime=(rt, cfg))
    assert "knowledge_search" not in {t["name"] for t in of(em2, "run_started")[0]["tools"]}
    assert "- knowledge_search:" not in llm2.calls[0][0]["content"]


async def test_the_plan_and_the_new_tool_work_together(world):
    outcome, em, _, _ = await run_with_search(world, [
        tc("agent_plan", steps=["Cercare nel manuale", "Rispondere"]), tc("knowledge_search", query="capitolo 7", top_k=1), "Capitolo 7, pag. 120.",
    ])
    assert kinds(em) == ["run_started", "plan", "action_proposed", "action_running", "action_success", "message", "run_finished"]
    assert outcome.status == "completed"
