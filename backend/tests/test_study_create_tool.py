"""Blocco 7.6: lo strumento study_create e l'evento AG-UI `artifact` (consenso, contenuto solo alla UI, kill switch)."""
from __future__ import annotations

import asyncio
import json

import pytest

from app.services import agui
from tests.kg_vec_support import PITAGORA, add_source, kg_vec  # noqa: F401
from tests.knowledge_support import fake_llm, kg_engine, kg_factory, ok_response  # noqa: F401
from tests.phase2_support import fake_embedder  # noqa: F401
from tests.test_agent import of, run_agent, tc, wait_pending, world  # noqa: F401
from tests.test_lightrag_agent import ACTOR, SETTINGS, knowledge_runtime

pytestmark = pytest.mark.asyncio


def quiz_reply(n=3):
    return ok_response(json.dumps({"questions": [
        {"prompt": f"Domanda {i} sul teorema?", "options": ["a", "b", "c", "d"], "correct_index": 0, "explanation": "Dal materiale.", "source": 1}
        for i in range(n)]}))


async def build(world, kg_factory, kg_vec, fake_llm, **settings):
    await add_source(kg_factory, PITAGORA, owner=ACTOR, title="geometria.pdf", label="pagine 3–5", text="Il Teorema di Pitagora lega i lati. " * 4)
    fake_llm.script = lambda n, p: quiz_reply()
    return await knowledge_runtime(world, kg_factory, kg_vec, **{"KG_VECTORS_ENABLED": False, **settings})


async def run_with_decision(world, runtime, approve):
    task = asyncio.create_task(run_agent(world, [tc("study_create", kind="quiz", source_id="geometria.pdf", count=3), "Pronto."], runtime=runtime))
    pend = await wait_pending(runtime[0])
    runtime[0].approvals.decide(pend["id"], approve, "giovanni")
    return pend, await task


async def test_artifact_goes_to_the_ui_and_the_model_gets_only_the_outcome(world, kg_factory, kg_vec, fake_llm):
    runtime = await build(world, kg_factory, kg_vec, fake_llm)
    pend, (outcome, em, llm, _) = await run_with_decision(world, runtime, True)
    assert outcome.status == "completed" and "geometria.pdf" in pend["summary"]
    (art,) = of(em, "artifact")
    assert art["kind"] == "quiz" and len(art["artifact"]["questions"]) == 3 and art["artifact"]["version"] == 1
    success = of(em, "action_success")[0]
    assert art["action_id"] == success["action_id"] and "questions" not in json.dumps(success["result"])
    feedback = llm.calls[1][-1]["content"]
    assert "Domanda 0" not in feedback and "3 domande create" in feedback
    assert [e["event"] for e in em.events].index("artifact") > [e["event"] for e in em.events].index("action_success")


async def test_rejection_creates_nothing_and_never_calls_the_model(world, kg_factory, kg_vec, fake_llm):
    runtime = await build(world, kg_factory, kg_vec, fake_llm)
    _, (outcome, em, _, _) = await run_with_decision(world, runtime, False)
    assert not of(em, "artifact") and of(em, "action_failed") and fake_llm.requests == []


async def test_needs_exactly_one_of_source_or_topic_and_respects_cap(world, kg_factory, kg_vec, fake_llm):
    rt, _ = await build(world, kg_factory, kg_vec, fake_llm)
    both = await rt.call("study_create", {"kind": "quiz", "source_id": "x", "topic": "yy"}, actor=ACTOR)
    assert both.is_error and both.code == "invalid_arguments"
    none = await rt.call("study_create", {"kind": "quiz"}, actor=ACTOR)
    assert none.is_error and none.code == "invalid_arguments"
    many = await rt.call("study_create", {"kind": "quiz", "topic": "pitagora", "count": 100}, actor=ACTOR)
    assert many.is_error and many.code == "too_many_items"
    assert not rt.approvals.pending()


async def test_knowledge_kill_switch_blocks_study_create(world, kg_factory, kg_vec, fake_llm):
    rt, _ = await build(world, kg_factory, kg_vec, fake_llm)
    rt.policy.set_blocked("knowledge", True)
    r = await rt.call("study_create", {"kind": "quiz", "topic": "pitagora"}, actor=ACTOR)
    assert r.is_error and r.code == "tool_blocked"


async def test_artifact_event_is_part_of_the_protocol():
    assert agui.ARTIFACT in agui.EVENT_TYPES
    em = agui.RunEmitter("r", "c")
    ev = em.emit(agui.ARTIFACT, action_id="a1", kind="quiz", artifact={"type": "quiz"})
    assert ev["event"] == "artifact" and em.events[-1] is ev


async def test_unknown_source_is_a_readable_refusal_without_approval(world, kg_factory, kg_vec, fake_llm):
    rt, _ = await build(world, kg_factory, kg_vec, fake_llm)
    r = await rt.call("study_create", {"kind": "flashcards", "source_id": "non-esiste.pdf"}, actor=ACTOR)
    assert r.is_error and not rt.approvals.pending() and fake_llm.requests == []


# ------------------------------------------------------------------------ documenti caricati (archivio RAG)

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402
from sqlmodel import SQLModel  # noqa: E402

from app.models import database_models as dm  # noqa: E402


class _Rec:
    def __init__(self, page, idx, text):
        self.payload = {"pagina": page, "chunk_index": idx, "text": text}


class _Store:
    async def scan_document_chunks(self, doc_id, max_chunks=0):
        return [_Rec(1, 0, "Il teorema di Pitagora lega i lati."), _Rec(2, 1, "L'ipotenusa è il lato più lungo.")]


async def with_documents(rt, tmp_path):
    engine = create_async_engine("sqlite+aiosqlite://", connect_args={"check_same_thread": False})
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    uploads = tmp_path / "uploads"
    uploads.mkdir(exist_ok=True)
    (uploads / "d1.txt").write_text("Il teorema di Pitagora lega i lati.\nL'ipotenusa è il lato più lungo.\n", encoding="utf-8")
    (uploads / "d2.txt").write_text("segreto", encoding="utf-8")
    rt.settings.UPLOAD_DIR = str(uploads)
    async with factory() as db:
        me = dm.User(username=ACTOR, hashed_password="x")
        other = dm.User(username="altro", hashed_password="x")
        db.add_all([me, other])
        await db.flush()
        mine = dm.Document(user_id=me.id, content_hash="h", status=dm.DOC_STATUS_INDEXED, filename="roadmap jarvis 2.2.txt", stored_path=str(uploads / "d1.txt"))
        theirs = dm.Document(user_id=other.id, content_hash="h", status=dm.DOC_STATUS_INDEXED, filename="segreto.txt", stored_path=str(uploads / "d2.txt"))
        db.add_all([mine, theirs])
        await db.commit()
        ids = (mine.id, theirs.id)
    rt.document_session_factory = factory
    rt.document_store = _Store()
    return engine, ids


async def test_quiz_from_an_uploaded_document_by_name(world, kg_factory, kg_vec, fake_llm, tmp_path):
    runtime = await build(world, kg_factory, kg_vec, fake_llm)
    engine, _ = await with_documents(runtime[0], tmp_path)
    task = asyncio.create_task(run_agent(world, [tc("study_create", kind="quiz", document_id="roadmap jarvis", count=3), "Pronto."], runtime=runtime))
    pend = await wait_pending(runtime[0])
    assert "roadmap jarvis 2.2.txt" in pend["summary"]
    runtime[0].approvals.decide(pend["id"], True, "giovanni")
    outcome, em, _, _ = await task
    (art,) = of(em, "artifact")
    assert outcome.status == "completed" and len(art["artifact"]["questions"]) == 3
    sent = json.dumps(fake_llm.requests)
    assert "Pitagora" in sent and "righe 1" in sent
    await engine.dispose()


async def test_documents_of_other_users_and_unknown_names_are_refused_without_approval(world, kg_factory, kg_vec, fake_llm, tmp_path):
    rt, _ = await build(world, kg_factory, kg_vec, fake_llm)
    engine, (_mine, theirs) = await with_documents(rt, tmp_path)
    for ref in (theirs, "segreto.txt", "non-esiste"):
        r = await rt.call("study_create", {"kind": "flashcards", "document_id": ref}, actor=ACTOR)
        assert r.is_error and r.code in {"not_found", "ambiguous"}, ref
    assert not rt.approvals.pending() and fake_llm.requests == []
    await engine.dispose()


async def test_source_name_that_is_really_a_document_gets_a_hint_and_one_target_only(world, kg_factory, kg_vec, fake_llm):
    rt, _ = await build(world, kg_factory, kg_vec, fake_llm)
    r = await rt.call("study_create", {"kind": "quiz", "source_id": "roadmap jarvis 2.2.txt"}, actor=ACTOR)
    assert r.is_error and "document_id" in r.message
    two = await rt.call("study_create", {"kind": "quiz", "source_id": "x", "document_id": "y"}, actor=ACTOR)
    assert two.is_error and two.code == "invalid_arguments"


def test_text_documents_are_split_with_line_ranges_and_pages_keep_their_numbers():
    from app.services import study_generate as sg

    text = "\n".join(f"riga {i} " + "x" * 60 for i in range(1, 80))
    segs = sg.segments_from_text(text)
    assert len(segs) > 1 and segs[0][0].startswith("righe 1–")
    assert "".join(b for _l, b in segs).count("riga") == 79
    m = sg.material_from_document("d.pdf", text=None, pages=[(3, "tre"), (4, " "), (5, "cinque")], doc_id="x", max_chars=10_000)
    assert [(p.where, p.text) for p in m.pieces] == [("pagina 3", "tre"), ("pagina 5", "cinque")]
    with pytest.raises(sg.GenerateError):
        sg.material_from_document("v.txt", text="  \n", pages=None, doc_id="x", max_chars=100)


async def test_model_adding_human_explanation_does_not_make_the_call_fail(world, kg_factory, kg_vec, fake_llm):
    runtime = await build(world, kg_factory, kg_vec, fake_llm)
    task = asyncio.create_task(run_agent(world, [tc("study_create", kind="quiz", source_id="geometria.pdf", count=3, human_explanation="Serve per studiare."), "Pronto."], runtime=runtime))
    pend = await wait_pending(runtime[0])
    runtime[0].approvals.decide(pend["id"], True, "giovanni")
    outcome, em, _, _ = await task
    assert outcome.status == "completed" and len(of(em, "artifact")) == 1


async def test_off_topic_search_results_never_become_a_quiz(world, kg_factory, kg_vec, fake_llm):
    """Il grafo contiene solo geometria: chiedere un quiz su un romanzo non deve produrre domande sul materiale sbagliato."""
    rt, _ = await build(world, kg_factory, kg_vec, fake_llm)
    r = await rt.call("study_create", {"kind": "quiz", "topic": "L'insostenibile leggerezza dell'essere"}, actor=ACTOR)
    assert r.is_error and r.code == "generate_error" and "nulla su questo argomento" in r.message
    assert not rt.approvals.pending() and fake_llm.requests == []


def test_topic_coverage_check():
    from app.services.study_generate import Piece, topic_is_covered, topic_tokens

    pieces = [Piece("geometria.pdf", "p. 3", "Il teorema di Pitagora lega i lati del triangolo.")]
    assert topic_tokens("L'insostenibile leggerezza dell'essere") == ["insostenibile", "leggerezza"]
    assert topic_is_covered("teorema di Pitagora", pieces)
    assert topic_is_covered("triangoli", pieces)            # singolare/plurale
    assert not topic_is_covered("L'insostenibile leggerezza dell'essere", pieces)
    assert topic_is_covered("io e te", pieces)               # solo parole brevi: non si può giudicare


async def test_search_that_returns_unrelated_evidence_is_refused(monkeypatch, kg_factory, kg_vec):
    """La ricerca nel grafo restituisce sempre qualcosa: se i brani non nominano l'argomento, niente generazione."""
    from app.core.config import Settings
    from app.services import kg_retrieve, study_generate as sg

    async def fake_search(*a, **k):
        return {"evidence": [{"source": "blueprint.txt", "where": "righe 1–9", "text": "JARVIS usa ColPali e LightRAG per i documenti."}], "method": "hybrid"}

    monkeypatch.setattr(kg_retrieve, "search", fake_search)
    with pytest.raises(sg.GenerateError) as exc:
        await sg.load_material(ACTOR, source_id=None, topic="L'insostenibile leggerezza dell'essere", settings=Settings(), factory=kg_factory, vectors=None)
    assert exc.value.status == 404 and "nulla su questo argomento" in exc.value.message
    ok = await sg.load_material(ACTOR, source_id=None, topic="ColPali e documenti", settings=Settings(), factory=kg_factory, vectors=None)
    assert ok.pieces and ok.title.startswith("ColPali")


async def test_topic_that_is_the_name_of_an_uploaded_document_uses_that_document(world, kg_factory, kg_vec, fake_llm, tmp_path):
    runtime = await build(world, kg_factory, kg_vec, fake_llm)
    engine, _ = await with_documents(runtime[0], tmp_path)
    task = asyncio.create_task(run_agent(world, [tc("study_create", kind="quiz", topic="roadmap jarvis", count=3), "Pronto."], runtime=runtime))
    pend = await wait_pending(runtime[0])
    assert "roadmap jarvis 2.2.txt" in pend["summary"]
    runtime[0].approvals.decide(pend["id"], True, "giovanni")
    outcome, em, _, _ = await task
    assert outcome.status == "completed" and len(of(em, "artifact")) == 1
    await engine.dispose()


async def test_unknown_topic_refusal_lists_the_uploaded_documents(world, kg_factory, kg_vec, fake_llm, tmp_path):
    rt, _ = await build(world, kg_factory, kg_vec, fake_llm)
    engine, _ = await with_documents(rt, tmp_path)
    r = await rt.call("study_create", {"kind": "quiz", "topic": "L'insostenibile leggerezza dell'essere di Milan Kundera"}, actor=ACTOR)
    assert r.is_error and "roadmap jarvis 2.2.txt" in r.message and "segreto.txt" not in r.message
    assert not rt.approvals.pending() and fake_llm.requests == []
    await engine.dispose()


def test_match_is_at_word_start_and_needs_half_of_the_words():
    from app.services.study_generate import Piece, topic_is_covered, word_hit

    assert not word_hit("milan", "frasi con similarità elevata")       # «mila» dentro «similarità»: no
    assert not word_hit("leggerezza", "un alleggerezza")              # a metà parola: no
    assert word_hit("milan", "il milano")
    assert word_hit("triangoli", "un triangolo")                       # singolare/plurale
    jarvis = [Piece("blueprint.txt", "r. 1", "Documenti simili: similarità e istruzioni per Jarvis.")]
    assert not topic_is_covered("L'insostenibile leggerezza dell'essere di Milan Kundera", jarvis)
    two = [Piece("libro.txt", "p. 1", "La leggerezza e il peso nel romanzo di Kundera.")]
    assert topic_is_covered("L'insostenibile leggerezza dell'essere di Milan Kundera", two)   # 2 parole su 4


async def test_refusal_and_prompt_forbid_silently_answering_from_general_knowledge(world, kg_factory, kg_vec, fake_llm):
    from app.services.agent import STUDY_RULE

    rt, _ = await build(world, kg_factory, kg_vec, fake_llm)
    r = await rt.call("study_create", {"kind": "quiz", "topic": "L'insostenibile leggerezza dell'essere"}, actor=ACTOR)
    assert r.is_error and "NON scrivere tu il quiz" in r.message
    assert "non inventare il quiz dalla tua conoscenza generale" in STUDY_RULE
