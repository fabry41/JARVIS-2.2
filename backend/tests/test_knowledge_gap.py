"""10.4 — quando i documenti non bastano l'agente chiede all'utente: cercare sul web o restare sui soli documenti."""
from __future__ import annotations

import asyncio

import pytest

from app.services import agui, evidence_check as ec
from app.services.agent import AgentEngine, GAP_NOTE_DOCS, GAP_NOTE_WEB, GAP_TOOL, WEB_BLOCKED_MESSAGE, is_web_tool
from tests.phase2_support import create_user, db_engine, fake_embedder, qdrant_store, session_factory, test_settings  # noqa: F401
from tests.test_agent import FakeLlm, of, tc, wait_pending, world  # noqa: F401
from tests.test_retrieval import MAPPA, OWNER, TEXT_PIT, base, make_doc  # noqa: F401

MESSAGES = [{"role": "system", "content": "Sei JARVIS."}, {"role": "user", "content": "parlami del file geometria.pdf"}]
PRE = {"query": "parlami del file geometria.pdf", "documents": ["geometria.pdf"]}


def force_verdict(monkeypatch, warn=True):
    verdict = ec.Sufficiency(checked=True, enough=not warn, p_enough=0.02 if warn else 0.95, warn=warn)

    async def fake_check(settings, query, evidence, **kw):
        return verdict
    monkeypatch.setattr(ec, "check", fake_check)


async def run_engine(world, session_factory, qdrant_store, fake_embedder, monkeypatch, replies, *, choice, allowed_tools=None, pre=PRE, **settings):
    """`choice`: True = «cerca sul web», False = «solo documenti», None = nessuna risposta (scade)."""
    rt, cfg = world.build(**settings)
    rt.document_store, rt.document_session_factory = qdrant_store, session_factory
    monkeypatch.setattr("app.services.embeddings.get_embedder", lambda: fake_embedder)
    monkeypatch.setattr("app.services.reranker.get_reranker", lambda: None)
    llm = FakeLlm(replies)
    em = agui.RunEmitter("r1", "c1")
    task = asyncio.create_task(AgentEngine(rt, cfg, llm).run(
        emitter=em, actor=OWNER, model="auto", messages=[dict(m) for m in MESSAGES], pre_retrieval=pre, allowed_tools=allowed_tools))
    if choice is not None:
        pending = await wait_pending(rt)
        assert pending["tool"] == GAP_TOOL
        rt.approvals.decide(pending["id"], choice, OWNER)
    outcome = await asyncio.wait_for(task, 20)
    return outcome, em, llm, rt


def test_is_web_tool():
    assert is_web_tool("omniroute_web_search") and is_web_tool("omniroute_web_fetch")
    assert not is_web_tool("knowledge_search") and not is_web_tool("omniroute_cost_report")


async def test_only_documents_choice_blocks_web(world, base, session_factory, qdrant_store, fake_embedder, monkeypatch):
    force_verdict(monkeypatch)
    replies = [tc("omniroute_web_search", query="teorema di Pitagora"), "Dai tuoi documenti non risulta."]
    outcome, em, llm, rt = await run_engine(world, session_factory, qdrant_store, fake_embedder, monkeypatch, replies, choice=False)
    assert outcome.status == "completed" and outcome.gap_choice == "docs"
    gap = [e for e in of(em, "action_proposed") if e["tool"] == GAP_TOOL]
    assert len(gap) == 1 and gap[0]["may_require_approval"] is True
    required = of(em, "human_approval_required")
    assert len(required) == 1 and required[0]["approval"]["tool"] == GAP_TOOL and required[0]["action_id"] == gap[0]["action_id"]
    assert [e["result"] for e in of(em, "action_success") if e["action_id"] == gap[0]["action_id"]] == [{"choice": "docs"}]
    assert GAP_NOTE_DOCS in llm.calls[0][-1]["content"]
    blocked = [e for e in of(em, "action_failed") if e.get("code") == "web_blocked_by_user"]
    assert len(blocked) == 1 and WEB_BLOCKED_MESSAGE in llm.calls[1][-1]["content"]


async def test_web_choice_allows_web(world, base, session_factory, qdrant_store, fake_embedder, monkeypatch):
    force_verdict(monkeypatch)
    replies = [tc("omniroute_web_search", query="teorema di Pitagora"), "Ecco."]
    outcome, em, llm, rt = await run_engine(world, session_factory, qdrant_store, fake_embedder, monkeypatch, replies, choice=True)
    assert outcome.gap_choice == "web"
    assert GAP_NOTE_WEB in llm.calls[0][-1]["content"]
    assert not [e for e in of(em, "action_failed") if e.get("code") == "web_blocked_by_user"]
    assert any(e["tool"] == "omniroute_web_search" for e in of(em, "action_proposed"))


async def test_no_question_when_documents_are_enough(world, base, session_factory, qdrant_store, fake_embedder, monkeypatch):
    force_verdict(monkeypatch, warn=False)
    outcome, em, llm, rt = await run_engine(world, session_factory, qdrant_store, fake_embedder, monkeypatch, ["Ecco."], choice=None)
    assert outcome.gap_choice is None and not of(em, "human_approval_required")
    assert [e["tool"] for e in of(em, "action_proposed")] == ["knowledge_search"]


async def test_no_answer_means_only_documents(world, base, session_factory, qdrant_store, fake_embedder, monkeypatch):
    force_verdict(monkeypatch)
    replies = [tc("omniroute_web_search", query="x"), "Non c'è nei documenti."]
    outcome, em, llm, rt = await run_engine(world, session_factory, qdrant_store, fake_embedder, monkeypatch, replies, choice=None,
                                            TERMINAL_APPROVAL_TIMEOUT_S=1)
    assert outcome.gap_choice == "docs"
    assert [a["approval"]["status"] for a in of(em, "approval_resolved")] == ["expired"]
    assert [e for e in of(em, "action_failed") if e.get("code") == "web_blocked_by_user"]


async def test_asked_only_once_per_run(world, base, session_factory, qdrant_store, fake_embedder, monkeypatch):
    force_verdict(monkeypatch)
    replies = [tc("knowledge_search", query="applicazioni geometria piana", documents=["geometria.pdf"]), "Fatto."]
    outcome, em, llm, rt = await run_engine(world, session_factory, qdrant_store, fake_embedder, monkeypatch, replies, choice=False)
    assert len(of(em, "human_approval_required")) == 1
    assert len([e for e in of(em, "action_proposed") if e["tool"] == GAP_TOOL]) == 1


async def test_asks_after_a_model_requested_search(world, base, session_factory, qdrant_store, fake_embedder, monkeypatch):
    """Senza ricerca preventiva: la domanda scatta dopo la `knowledge_search` chiesta dal modello."""
    force_verdict(monkeypatch)
    replies = [tc("knowledge_search", query="teorema di Pitagora", documents=["geometria.pdf"]), "Ecco."]
    outcome, em, llm, rt = await run_engine(world, session_factory, qdrant_store, fake_embedder, monkeypatch, replies, choice=False, pre=None)
    assert outcome.gap_choice == "docs" and GAP_NOTE_DOCS in llm.calls[1][-1]["content"]


async def test_no_question_without_web_tools(world, base, session_factory, qdrant_store, fake_embedder, monkeypatch):
    force_verdict(monkeypatch)
    outcome, em, llm, rt = await run_engine(world, session_factory, qdrant_store, fake_embedder, monkeypatch, ["Ecco."], choice=None,
                                            allowed_tools=["knowledge_search"])
    assert outcome.gap_choice is None and not of(em, "human_approval_required")


async def test_too_many_pending_means_only_documents(world, base, session_factory, qdrant_store, fake_embedder, monkeypatch):
    """Se il broker rifiuta la richiesta (troppe in attesa) il web NON parte: si resta sui documenti."""
    force_verdict(monkeypatch)
    rt, cfg = world.build()
    rt.approvals._max_pending = 0
    rt.document_store, rt.document_session_factory = qdrant_store, session_factory
    monkeypatch.setattr("app.services.embeddings.get_embedder", lambda: fake_embedder)
    monkeypatch.setattr("app.services.reranker.get_reranker", lambda: None)
    llm = FakeLlm([tc("omniroute_web_search", query="x"), "Non c'è."])
    em = agui.RunEmitter("r1", "c1")
    outcome = await AgentEngine(rt, cfg, llm).run(
        emitter=em, actor=OWNER, model="auto", messages=[dict(m) for m in MESSAGES], pre_retrieval=PRE)
    assert outcome.gap_choice == "docs" and [e for e in of(em, "action_failed") if e.get("code") == "web_blocked_by_user"]
