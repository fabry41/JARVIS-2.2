"""GET /knowledge/graph (Fase 7.5): sottografo per il disegno, per fonte e globale, limiti e isolamento."""
from __future__ import annotations

import pytest

from tests.kg_vec_support import CATENA, OWNER, PITAGORA, add_source, kg_vec  # noqa: F401
from tests.knowledge_support import fake_llm, kg_engine, kg_factory, kg_settings, ok_response  # noqa: F401
from tests.phase2_support import api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings  # noqa: F401
from tests.test_knowledge_api import clean_registry, indexed_doc, kg_api, start  # noqa: F401


async def graph(api, **params):
    return await api.client.get("/knowledge/graph", params=params)


async def two_sources(api):
    a = await add_source(api.factory, PITAGORA, ref="d1", title="a.pdf")
    b = await add_source(api.factory, CATENA, ref="d2", title="b.pdf")
    return a, b


async def test_empty_graph_is_empty_not_an_error(kg_api):
    resp = await graph(kg_api)
    assert resp.status_code == 200 and resp.json() == {"nodes": [], "edges": [], "total_entities": 0, "total_relations": 0}


async def test_global_graph_merges_sources_and_ranks_by_mentions(kg_api):
    await two_sources(kg_api)
    data = (await graph(kg_api)).json()
    names = [n["name"] for n in data["nodes"]]
    assert set(names) == {"Teorema di Pitagora", "Triangolo rettangolo", "Ipotenusa", "Euclide"}
    assert names[0] == "Triangolo rettangolo"                     # citato da entrambe le fonti
    assert next(n for n in data["nodes"] if n["name"] == names[0])["mentions"] == 2
    assert data["total_entities"] == 4 and data["total_relations"] == 3 and len(data["edges"]) == 3
    ids = {n["id"] for n in data["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids and e["weight"] >= 1 for e in data["edges"])
    assert any(e["description"] for e in data["edges"]) and all(n["type"] for n in data["nodes"])


async def test_per_source_graph_only_has_that_sources_nodes_and_edges(kg_api):
    a, b = await two_sources(kg_api)
    data = (await graph(kg_api, source_id=b.id)).json()
    assert {n["name"] for n in data["nodes"]} == {"Triangolo rettangolo", "Ipotenusa", "Euclide"}
    assert len(data["edges"]) == 2 and data["total_entities"] == 3
    only_a = (await graph(kg_api, source_id=a.id)).json()
    assert {n["name"] for n in only_a["nodes"]} == {"Teorema di Pitagora", "Triangolo rettangolo"} and len(only_a["edges"]) == 1


async def test_limit_keeps_the_most_cited_and_only_edges_between_kept_nodes(kg_api):
    await two_sources(kg_api)
    data = (await graph(kg_api, limit=2)).json()
    assert len(data["nodes"]) == 2 and data["total_entities"] == 4
    ids = {n["id"] for n in data["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in data["edges"])
    assert data["nodes"][0]["name"] == "Triangolo rettangolo"


async def test_other_users_graph_and_sources_are_invisible(kg_api):
    foreign = await add_source(kg_api.factory, PITAGORA, ref="x", title="altrui.pdf", owner="altro")
    assert (await graph(kg_api)).json()["nodes"] == []
    assert (await graph(kg_api, source_id=foreign.id)).status_code == 404
    assert (await graph(kg_api, source_id="inesistente")).status_code == 404


async def test_limit_is_validated(kg_api):
    assert (await graph(kg_api, limit=0)).status_code == 422
    assert (await graph(kg_api, limit=301)).status_code == 422


async def test_graph_is_available_with_the_knowledge_kill_switch_on(kg_api):
    from app.api.knowledge import get_policy
    from app.main import app
    from app.services.tool_policy import ToolPolicy
    import tempfile, pathlib
    policy = ToolPolicy(pathlib.Path(tempfile.mkdtemp()) / "p.json", protected_paths=[])
    policy.set_blocked("knowledge", True)
    app.dependency_overrides[get_policy] = lambda: policy
    await two_sources(kg_api)
    assert (await graph(kg_api)).status_code == 200


async def test_foreign_mentions_never_take_a_slot_from_my_nodes(kg_api):
    await add_source(kg_api.factory, PITAGORA, ref="mio", title="mio.pdf")
    for i in range(3):
        await add_source(kg_api.factory, PITAGORA, ref=f"x{i}", title=f"altrui{i}.pdf", owner="altro")
    data = (await graph(kg_api, limit=2)).json()
    assert {n["name"] for n in data["nodes"]} == {"Teorema di Pitagora", "Triangolo rettangolo"}


async def test_per_source_edge_needs_a_mention_from_that_source(kg_api):
    from app.services.kg_extract import Extraction, ExtractedEntity as E
    await add_source(kg_api.factory, PITAGORA, ref="d1", title="con-relazione.pdf")
    solo = await add_source(kg_api.factory, Extraction(PITAGORA.entities, []), ref="d2", title="solo-entita.pdf")
    data = (await graph(kg_api, source_id=solo.id)).json()
    assert len(data["nodes"]) == 2 and data["edges"] == []
    assert len((await graph(kg_api)).json()["edges"]) == 1
