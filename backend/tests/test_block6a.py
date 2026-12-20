"""Blocco 6a: la Mappa nel prompt segue la pertinenza; `study_generate` cerca l'argomento con il retriever unico."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.services import context as ctx, kg_retrieve, retrieval, study_generate as sg

pytestmark = pytest.mark.asyncio


def doc(i: str, analysis: str | None = "## Sintesi\nx"):
    return SimpleNamespace(id=i, filename=f"{i}.pdf", analysis=analysis)


def ref(n: int, doc_id: str):
    return ctx.SourceRef(n=n, doc_id=doc_id, filename=f"{doc_id}.pdf", pagina=1, chunk_index=0, text="t", similarity=0.5) \
        if "chunk_index" in ctx.SourceRef.__dataclass_fields__ else SimpleNamespace(n=n, doc_id=doc_id)


# ------------------------------------------------------------------------------ Mappa per pertinenza

def test_whole_library_keeps_only_documents_with_retrieved_passages_most_relevant_first():
    docs = [doc("a"), doc("b"), doc("c")]
    out = ctx.docs_for_map(docs, [ref(1, "c"), ref(2, "a"), ref(3, "c")], whole_library=True)
    assert [d.id for d in out] == ["c", "a"]


def test_whole_library_without_sources_has_no_map():
    assert ctx.docs_for_map([doc("a"), doc("b")], [], whole_library=True) == []


def test_selected_documents_keep_all_but_relevant_first():
    docs = [doc("a"), doc("b"), doc("c")]
    out = ctx.docs_for_map(docs, [ref(1, "c")], whole_library=False)
    assert [d.id for d in out] == ["c", "a", "b"]
    assert [d.id for d in ctx.docs_for_map(docs, [], whole_library=False)] == ["a", "b", "c"]


def test_analysis_block_budget_now_favours_the_relevant_document():
    big = "x" * 300
    docs = [doc("a", big), doc("b", big)]
    ordered = ctx.docs_for_map(docs, [ref(1, "b")], whole_library=False)
    block = ctx.format_analysis_block(ordered, 900)
    assert "### b.pdf" in block and "### a.pdf" not in block and "a.pdf" in block.split("non inclusa")[-1]


# ------------------------------------------------------------------------------ study_generate: retriever unico

def _result(evidence, used):
    return {"evidence": evidence, "method": "vettoriale", "layers": {"used": used}}


async def test_topic_material_comes_from_unified_retrieval_l0_and_l2_but_not_the_map(monkeypatch):
    seen = {}

    async def fake_retrieve(**kw):
        seen.update(kw)
        return _result([
            {"layer": "L0", "source": "geo.pdf", "where": "pagina 2", "text": "Il teorema di Pitagora lega i lati.", "score": 0.9},
            {"layer": "L1", "source": "geo.pdf", "where": "Mappa", "text": "Riassunto del teorema di Pitagora", "score": 0.5},
            {"layer": "L2", "source": "geo.pdf", "where": "pagine 2–3", "text": "Pitagora e il triangolo rettangolo.", "score": 3.0},
        ], ["L0", "L2", "L1"])

    async def boom(*a, **k):
        raise AssertionError("il solo grafo non deve essere usato")

    monkeypatch.setattr(retrieval, "retrieve", fake_retrieve)
    monkeypatch.setattr(kg_retrieve, "search", boom)
    m = await sg.load_material("giovanni", source_id=None, topic="teorema di Pitagora", settings=Settings(), factory=None, vectors=None, deps=object())
    assert [p.where for p in m.pieces] == ["pagina 2", "pagine 2–3"]          # niente Mappa (L1)
    assert m.source["layers"] == ["L0", "L2"] and seen["mode"] == "hybrid"


async def test_topic_with_nothing_on_it_is_still_refused(monkeypatch):
    async def fake_retrieve(**kw):
        return _result([{"layer": "L0", "source": "x.pdf", "where": "p. 1", "text": "Ricetta della carbonara.", "score": 0.9}], ["L0"])

    monkeypatch.setattr(retrieval, "retrieve", fake_retrieve)
    with pytest.raises(sg.GenerateError) as exc:
        await sg.load_material("f", source_id=None, topic="teorema di Pitagora", settings=Settings(), factory=None, vectors=None, deps=object())
    assert exc.value.status == 404


async def test_retriever_failure_falls_back_to_graph_only(monkeypatch):
    async def fail(**kw):
        raise RuntimeError("db giù")

    async def graph(*a, **k):
        return {"evidence": [{"source": "g.pdf", "where": "p. 1", "text": "Il teorema di Pitagora lega i lati."}], "method": "hybrid"}

    monkeypatch.setattr(retrieval, "retrieve", fail)
    monkeypatch.setattr(kg_retrieve, "search", graph)
    m = await sg.load_material("f", source_id=None, topic="teorema di Pitagora", settings=Settings(), factory=None, vectors=None, deps=object())
    assert m.pieces and m.source["layers"] == []


async def test_invalid_scope_becomes_a_422(monkeypatch):
    async def bad(**kw):
        raise retrieval.RetrievalError("invalid_arguments", "La domanda di ricerca è vuota.")

    monkeypatch.setattr(retrieval, "retrieve", bad)
    with pytest.raises(sg.GenerateError) as exc:
        await sg.load_material("f", source_id=None, topic="  ", settings=Settings(), factory=None, vectors=None, deps=object())
    assert exc.value.status == 422


async def test_generate_api_and_tool_pass_the_unified_retriever_deps(monkeypatch):
    from app.api import generate as gen

    seen = {}

    async def fake_load(owner, **kw):
        seen.update(kw)
        return "materiale"

    monkeypatch.setattr(gen, "_require_enabled", lambda: None)
    monkeypatch.setattr(gen, "_require_knowledge", lambda policy: None)
    monkeypatch.setattr(gen.study_generate, "load_material", fake_load)
    body = gen.GenerateConfirmed(topic="teorema di Pitagora", consent=True)
    assert await gen._material(body, "giovanni", object(), None, "kfactory", Settings()) == "materiale"
    deps = seen["deps"]
    assert isinstance(deps, retrieval.RetrievalDeps) and deps.kg_factory == "kfactory"
