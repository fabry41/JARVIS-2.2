"""Filtro per fonte nella ricerca del grafo (Fase 7.5c): servizio, API `/knowledge/search` e strumento `lightrag_search`."""
from __future__ import annotations

import json

import pytest
import pytest_asyncio

from app.services import kg_retrieve, kg_vectors
from app.services.kg_extract import Extraction, ExtractedEntity as E, ExtractedRelation as R
from tests.kg_vec_support import CATENA, OWNER, PITAGORA, add_source, kg_vec  # noqa: F401
from tests.knowledge_support import fake_llm, kg_engine, kg_factory, kg_settings, ok_response  # noqa: F401
from tests.phase2_support import api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings  # noqa: F401
from tests.test_knowledge_api import clean_registry, indexed_doc, kg_api, start  # noqa: F401
from tests.test_knowledge_workspace import wsapi  # noqa: F401

# Le due fonti condividono «Triangolo rettangolo»: senza filtro il multi-hop passa dall'una all'altra.
A_TEXT = "Il Teorema di Pitagora vale nei triangoli rettangoli."
B_TEXT = "Euclide studiò l'Ipotenusa del Triangolo rettangolo."


@pytest.fixture
def cfg(kg_settings):
    return kg_settings.model_copy(update={"KG_VECTORS_ENABLED": True, "KG_SEARCH_MAX_HOPS": 3})


async def two(kg_factory, kg_vec, owner=OWNER):
    a = await add_source(kg_factory, PITAGORA, owner=owner, ref="d1", title="geometria.pdf", label="pagine 3–5", text=A_TEXT)
    b = await add_source(kg_factory, CATENA, owner=owner, ref="d2", title="euclide.md", kind="workspace", label="righe 1–20", text=B_TEXT)
    await kg_vectors.sync_owner(owner, factory=kg_factory, vectors=kg_vec)
    return a, b


async def find(cfg, kg_factory, kg_vec, query="Triangolo rettangolo", vectors=True, **kw):
    return await kg_retrieve.search(OWNER, query, settings=cfg, factory=kg_factory, vectors=kg_vec if vectors else None, **kw)


def names(r, key="entities"):
    return {e["name"] for e in r[key]}


# ------------------------------------------------------------------------------------------- servizio

@pytest.mark.parametrize("vectors", [True, False], ids=["vettoriale", "lessicale"])
async def test_search_stays_inside_the_chosen_source(cfg, kg_factory, kg_vec, vectors):
    a, b = await two(kg_factory, kg_vec)
    free = await find(cfg, kg_factory, kg_vec, vectors=vectors, hops=3)
    assert names(free) >= {"Teorema di Pitagora", "Euclide"}                           # senza filtro attraversa le fonti
    only_a = await find(cfg, kg_factory, kg_vec, vectors=vectors, hops=3, source_id=a.id)
    assert names(only_a) == {"Teorema di Pitagora", "Triangolo rettangolo"}
    assert {e["source"] for e in only_a["evidence"]} == {"geometria.pdf"} and only_a["source"] == {"id": a.id, "title": "geometria.pdf"}
    only_b = await find(cfg, kg_factory, kg_vec, vectors=vectors, hops=3, source_id=b.id)
    assert names(only_b) == {"Triangolo rettangolo", "Ipotenusa", "Euclide"}
    assert {e["source"] for e in only_b["evidence"]} == {"euclide.md"}
    assert {frozenset((r["a"], r["b"])) for r in only_a["relations"]} == {frozenset(("Teorema di Pitagora", "Triangolo rettangolo"))}


async def test_filtered_descriptions_and_relation_counts_come_only_from_that_source(cfg, kg_factory, kg_vec):
    rich = Extraction(
        [E("Triangolo rettangolo", "concetto", "Descrizione LUNGHISSIMA solo della seconda fonte, molto più ricca dell'altra."), E("Ipotenusa", "concetto", "x")],
        [R("Ipotenusa", "Triangolo rettangolo", "parte di", "relazione della seconda fonte")],
    )
    a = await add_source(kg_factory, PITAGORA, ref="d1", title="a.pdf", text=A_TEXT)
    await add_source(kg_factory, rich, ref="d2", title="b.pdf", text=B_TEXT)
    await kg_vectors.sync_owner(OWNER, factory=kg_factory, vectors=kg_vec)
    free = await find(cfg, kg_factory, kg_vec, hops=0, mode="local")
    assert "LUNGHISSIMA" in next(e for e in free["entities"] if e["name"] == "Triangolo rettangolo")["description"]
    only = await find(cfg, kg_factory, kg_vec, hops=0, mode="local", source_id=a.id)
    assert "LUNGHISSIMA" not in json.dumps(only, ensure_ascii=False)
    assert next(e for e in only["entities"] if e["name"] == "Triangolo rettangolo")["mentions"] == 1


async def test_source_without_a_match_says_not_found_instead_of_leaking_other_sources(cfg, kg_factory, kg_vec):
    a, b = await two(kg_factory, kg_vec)
    lexical = await find(cfg, kg_factory, kg_vec, "Euclide Ipotenusa", vectors=False, hops=1, source_id=a.id)
    assert lexical["found"] is False and lexical["entities"] == [] and lexical["evidence"] == []
    semantic = await find(cfg, kg_factory, kg_vec, "Euclide Ipotenusa", mode="local", hops=1, source_id=a.id)   # il più vicino resta DENTRO la fonte
    assert names(semantic) <= {"Teorema di Pitagora", "Triangolo rettangolo"} and {e["source"] for e in semantic["evidence"]} <= {"geometria.pdf"}


async def test_filter_widens_the_candidates_so_other_sources_do_not_crowd_the_target_out(cfg, kg_factory, kg_vec):
    """Molte entità di un'altra fonte più vicine alla domanda non devono lasciare la fonte scelta senza punti di partenza."""
    crowd = Extraction([E(f"Triangolo rettangolo variante {i}", "concetto", "x") for i in range(12)], [])
    await add_source(kg_factory, crowd, ref="folla", title="folla.pdf", text="x" * 50)
    a = await add_source(kg_factory, PITAGORA, ref="d1", title="geometria.pdf", text=A_TEXT)
    await kg_vectors.sync_owner(OWNER, factory=kg_factory, vectors=kg_vec)
    small = cfg.model_copy(update={"KG_SEARCH_TOP_ENTITIES": 2})
    result = await find(small, kg_factory, kg_vec, "Triangolo rettangolo", mode="local", hops=0, source_id=a.id)
    assert "Triangolo rettangolo" in names(result) and names(result) <= {"Teorema di Pitagora", "Triangolo rettangolo"}
    assert not any("variante" in n for n in names(result))


# --------------------------------------------------------------------------------- risoluzione della fonte

async def test_resolve_source_by_id_exact_title_and_unique_fragment(kg_factory, kg_vec):
    a, b = await two(kg_factory, kg_vec)
    assert (await kg_retrieve.resolve_source(OWNER, a.id, kg_factory)).id == a.id
    assert (await kg_retrieve.resolve_source(OWNER, "EUCLIDE.md", kg_factory)).id == b.id
    assert (await kg_retrieve.resolve_source(OWNER, "geometria", kg_factory)).id == a.id


async def test_resolve_source_errors_list_the_available_sources_and_never_other_users(kg_factory, kg_vec):
    await two(kg_factory, kg_vec)
    await add_source(kg_factory, PITAGORA, owner="altro", ref="x", title="segreto.pdf")
    with pytest.raises(kg_retrieve.SourceNotFound) as err:
        await kg_retrieve.resolve_source(OWNER, "inesistente", kg_factory)
    assert "geometria.pdf" in str(err.value) and "euclide.md" in str(err.value) and "segreto" not in str(err.value)
    with pytest.raises(kg_retrieve.SourceNotFound):
        await kg_retrieve.resolve_source(OWNER, "segreto.pdf", kg_factory)
    await add_source(kg_factory, PITAGORA, ref="d3", title="geometria avanzata.pdf")
    with pytest.raises(kg_retrieve.SourceNotFound) as ambiguous:
        await kg_retrieve.resolve_source(OWNER, "geometria", kg_factory)
    assert "più fonti" in str(ambiguous.value)
    assert issubclass(kg_retrieve.SourceNotFound, ValueError)


# --------------------------------------------------------------------------------------------------- API

async def search_api(api, **body):
    return await api.client.post("/knowledge/search", json={"query": "Triangolo rettangolo", **body})


async def test_api_filters_by_source_id_or_title_and_404_for_unknown_or_foreign(kg_api):
    a = await add_source(kg_api.factory, PITAGORA, ref="d1", title="geometria.pdf", text=A_TEXT)
    await add_source(kg_api.factory, CATENA, ref="d2", title="euclide.md", text=B_TEXT)
    foreign = await add_source(kg_api.factory, PITAGORA, owner="altro", ref="x", title="altrui.pdf")
    for ref in (a.id, "geometria.pdf"):
        data = (await search_api(kg_api, source_id=ref, hops=3)).json()
        assert {e["name"] for e in data["entities"]} == {"Teorema di Pitagora", "Triangolo rettangolo"} and data["source"]["id"] == a.id
    for ref in ("inesistente", foreign.id):
        resp = await search_api(kg_api, source_id=ref)
        assert resp.status_code == 404 and "Fonte non trovata" in resp.json()["message"]
    assert (await search_api(kg_api, source_id="")).status_code == 422
    assert "source" not in (await search_api(kg_api)).json()                     # senza filtro il comportamento è invariato


async def test_api_filter_respects_the_knowledge_kill_switch(wsapi):
    a = await add_source(wsapi.factory, PITAGORA, ref="d1", title="geometria.pdf", text=A_TEXT)
    wsapi.policy.set_blocked("knowledge", True)
    assert (await search_api(wsapi, source_id=a.id)).status_code == 423


# ------------------------------------------------------------------------------------------ strumento agente

from tests.test_lightrag_agent import ACTOR, QUERY, feedback_body, knowledge_runtime  # noqa: E402
from tests.test_agent import of, run_agent, tc, world  # noqa: E402,F401


async def seeded_two(world, kg_factory, kg_vec):
    await add_source(kg_factory, PITAGORA, owner=ACTOR, ref="d1", title="geometria.pdf", label="pagine 3–5", text=A_TEXT)
    await add_source(kg_factory, CATENA, owner=ACTOR, ref="d2", title="euclide.md", label="righe 1–20", text=B_TEXT)
    await kg_vectors.sync_owner(ACTOR, factory=kg_factory, vectors=kg_vec)
    return await knowledge_runtime(world, kg_factory, kg_vec)


async def test_agent_tool_accepts_a_source_title_and_stays_inside_it(world, kg_factory, kg_vec):
    runtime = await seeded_two(world, kg_factory, kg_vec)
    outcome, em, llm, _ = await run_agent(
        world, [tc("lightrag_search", query="Triangolo rettangolo", source_id="euclide.md", hops=2), "ok"], runtime=runtime,
    )
    assert outcome.status == "completed"
    _h, body, _t = feedback_body(llm)
    data = json.loads(body)["data"]
    assert {e["source"] for e in data["evidence"]} == {"euclide.md"} and data["source"]["title"] == "euclide.md"
    assert "Teorema di Pitagora" not in {e["name"] for e in data["entities"]}
    assert "source_id" in llm.calls[0][0]["content"]                              # lo schema dello strumento lo dichiara


async def test_agent_tool_unknown_source_is_a_recoverable_error_listing_the_files(world, kg_factory, kg_vec):
    runtime = await seeded_two(world, kg_factory, kg_vec)
    outcome, em, llm, _ = await run_agent(
        world, [tc("lightrag_search", query="Triangolo rettangolo", source_id="manuale.pdf"), "ok"], runtime=runtime,
    )
    header, body, text = feedback_body(llm)
    assert header == '<tool_result name="lightrag_search" status="failed">'
    assert "geometria.pdf" in text and "euclide.md" in text


async def test_global_mode_relation_hits_from_other_sources_are_dropped(cfg, kg_factory, kg_vec):
    a, b = await two(kg_factory, kg_vec)
    r = await find(cfg, kg_factory, kg_vec, "Ipotenusa parte di Triangolo rettangolo: L'ipotenusa appartiene al triangolo rettangolo.",
                   mode="global", hops=0, source_id=a.id)
    assert {frozenset((x["a"], x["b"])) for x in r["relations"]} <= {frozenset(("Teorema di Pitagora", "Triangolo rettangolo"))}
    assert not (names(r) & {"Ipotenusa", "Euclide"}) and {e["source"] for e in r["evidence"]} <= {"geometria.pdf"}


async def test_shared_relation_shows_only_the_chosen_sources_description_and_count(cfg, kg_factory, kg_vec):
    ends = [E("Triangolo rettangolo", "concetto", "t"), E("Ipotenusa", "concetto", "i")]
    a = await add_source(kg_factory, Extraction(ends, [R("Ipotenusa", "Triangolo rettangolo", "lato", "Descrizione dalla fonte A")]), ref="d1", title="a.pdf", text=A_TEXT)
    await add_source(kg_factory, Extraction(ends, [R("Ipotenusa", "Triangolo rettangolo", "misura", "Descrizione molto più lunga dalla fonte B")]), ref="d2", title="b.pdf", text=B_TEXT)
    await kg_vectors.sync_owner(OWNER, factory=kg_factory, vectors=kg_vec)
    both = (await find(cfg, kg_factory, kg_vec, "Ipotenusa", mode="local", hops=1))["relations"][0]
    assert both["mentions"] == 2 and "fonte B" in both["description"]
    only = (await find(cfg, kg_factory, kg_vec, "Ipotenusa", mode="local", hops=1, source_id=a.id))["relations"][0]
    assert only["mentions"] == 1 and only["description"] == "Descrizione dalla fonte A" and only["keywords"] == "lato"


async def test_a_relation_attested_only_by_another_source_never_shows_up_even_between_my_entities(cfg, kg_factory, kg_vec):
    a = await add_source(kg_factory, Extraction(PITAGORA.entities, []), ref="d1", title="solo-entita.pdf", text=A_TEXT)
    await add_source(kg_factory, PITAGORA, ref="d2", title="con-relazione.pdf", text=B_TEXT)
    await kg_vectors.sync_owner(OWNER, factory=kg_factory, vectors=kg_vec)
    free = await find(cfg, kg_factory, kg_vec, "Teorema di Pitagora vale in Triangolo rettangolo", mode="global", hops=1)
    assert len(free["relations"]) == 1
    only = await find(cfg, kg_factory, kg_vec, "Teorema di Pitagora vale in Triangolo rettangolo", mode="global", hops=1, source_id=a.id)
    assert only["relations"] == [] and names(only) <= {"Teorema di Pitagora", "Triangolo rettangolo"}
