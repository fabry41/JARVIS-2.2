"""Archivio della memoria operativa (Fase 6): normalizzazione, doppioni, stati, segreti, registro."""
import json

import pytest
from sqlalchemy import func, select

from app.models import memory_models as mm
from app.services import memory_store as ms
from app.services.memory_store import MemoryStoreError
from tests.memory_support import MAX_CHARS, MAX_ITEMS, memory_engine, memory_factory  # noqa: F401

LIMITS = {"max_items": MAX_ITEMS, "max_chars": MAX_CHARS}


async def add(db, text, owner="u", category="profilo", topic=None):
    return (await ms.create_manual(db, owner, category=category, content=text, topic=topic, **LIMITS)).item


async def prop(db, text, owner="u", category="profilo", **kw):
    return await ms.propose(db, owner, category=category, content=text, **LIMITS, **kw)


# ------------------------------------------------------------------------------------------ pezzi puri

def test_normalize_key_ignores_case_punctuation_and_spaces():
    assert ms.normalize_key("  Preferisco  PYTHON, non Java! ") == "preferisco python non java"
    assert ms.normalize_key("Usa_fastembed") == "usa fastembed"
    assert ms.normalize_key("è così") == "è così"  # gli accenti restano: «e» ed «è» sono parole diverse


def test_similarity_is_jaccard_on_words():
    assert ms.similarity("uno due tre quattro", "uno due tre quattro") == 1.0
    assert ms.similarity("alfa beta gamma delta", "alfa beta gamma omega") == pytest.approx(3 / 5)
    assert ms.similarity("", "alfa") == 0.0


def test_similarity_ignores_stopwords_but_keeps_negations():
    assert ms.similarity("preferisco risposte lunghe e complete", "preferisco le risposte lunghe complete") == 1.0
    assert ms.similarity("preferisco python", "non preferisco python") == pytest.approx(2 / 3)  # «non» conta


def test_clean_content_rules():
    assert ms.clean_content("  due\n  righe\t", 50) == "due righe"
    with pytest.raises(MemoryStoreError) as e:
        ms.clean_content("   ", 50)
    assert e.value.code == "invalid"
    with pytest.raises(MemoryStoreError) as e:
        ms.clean_content("x" * 51, 50)
    assert "massimo è 50" in e.value.message
    with pytest.raises(MemoryStoreError):
        ms.clean_content(123, 50)


def test_clean_topic_rules():
    assert ms.clean_topic(None) is None
    assert ms.clean_topic("   ") is None
    assert ms.clean_topic("  Analisi  1 ") == "Analisi 1"
    with pytest.raises(MemoryStoreError):
        ms.clean_topic("x" * (ms.MAX_TOPIC_CHARS + 1))


@pytest.mark.parametrize("text", [
    "la mia chiave è sk-abcdefghijklmnop1234",
    "token ghp_" + "a" * 36,
    "AKIAABCDEFGHIJKLMNOP",
    "Authorization: Bearer abcdefghijklmnopqrstuvwxyz",
    "-----BEGIN RSA PRIVATE KEY-----",
    "password: hunter2hunter2",
    "api_key=abcdef123456",
    "eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0NTY3.SflKxwRJSMeKKF2QT4",
])
def test_secrets_are_recognised(text):
    assert ms.contains_secret(text)


@pytest.mark.parametrize("text", [
    "Preferisco risposte brevi in italiano",
    "Il progetto usa la porta 8000",
    "Sto preparando l'esame di Analisi 1",
])
def test_normal_text_is_not_a_secret(text):
    assert not ms.contains_secret(text)


# --------------------------------------------------------------------------------- creazione manuale

async def test_manual_item_is_active_and_logged(memory_factory):
    async with memory_factory() as db:
        item = await add(db, "  Preferisco   risposte brevi ", topic=" Stile ")
        assert (item.status, item.source, item.content, item.topic) == ("active", "manual", "Preferisco risposte brevi", "Stile")
        events = await ms.list_events(db, "u")
    assert [(e.action, e.actor) for e in events] == [("created", "user")]
    assert json.loads(events[0].after)["content"] == "Preferisco risposte brevi"
    assert events[0].before is None


async def test_manual_rejects_unknown_category_empty_long_and_secret(memory_factory):
    async with memory_factory() as db:
        for kwargs, code in (
            ({"category": "altro", "content": "x"}, "invalid"),
            ({"category": "profilo", "content": "  "}, "invalid"),
            ({"category": "profilo", "content": "x" * (MAX_CHARS + 1)}, "invalid"),
            ({"category": "profilo", "content": "uso sk-abcdefghijklmnop1234"}, "secret"),
        ):
            with pytest.raises(MemoryStoreError) as e:
                await ms.create_manual(db, "u", topic=None, **LIMITS, **kwargs)
            assert e.value.code == code
        assert await ms.list_items(db, "u") == []
        assert await ms.list_events(db, "u") == []


async def test_exact_duplicate_is_refused_even_with_different_case_and_punctuation(memory_factory):
    async with memory_factory() as db:
        first = await add(db, "Uso Python 3.13 per il backend")
        with pytest.raises(MemoryStoreError) as e:
            await add(db, "uso python 3 13 per il backend!!")
        assert e.value.code == "duplicate" and first.content in e.value.message


async def test_near_duplicate_is_refused_but_short_phrases_are_only_compared_exactly(memory_factory):
    async with memory_factory() as db:
        await add(db, "usa fastembed in locale per calcolare gli embedding dei documenti universitari caricati")
        with pytest.raises(MemoryStoreError):  # una parola cambiata su otto: Jaccard 0.78
            await add(db, "usa fastembed in locale per calcolare gli embedding dei documenti universitari importati")
        await add(db, "porta 8000")
        await add(db, "porta 8001")  # 2 parole: troppo corto per la somiglianza, non è un doppione
        assert len(await ms.list_items(db, "u")) == 3


async def test_same_text_in_another_category_or_owner_is_not_a_duplicate(memory_factory):
    async with memory_factory() as db:
        await add(db, "Preferisco risposte brevi", category="profilo")
        await add(db, "Preferisco risposte brevi", category="studio")
        await add(db, "Preferisco risposte brevi", owner="altro")
        assert len(await ms.list_items(db, "u")) == 2
        assert len(await ms.list_items(db, "altro")) == 1


async def test_limit_counts_active_and_pending_but_not_rejected(memory_factory):
    async with memory_factory() as db:
        for i in range(MAX_ITEMS - 1):
            await add(db, f"voce di memoria n{i} m{i} con testo diverso")
        proposal = await prop(db, "proposta ancora diversa dalle altre voci")
        assert proposal.outcome == "created"
        with pytest.raises(MemoryStoreError) as e:
            await add(db, "una voce di troppo, completamente nuova")
        assert e.value.code == "limit_reached"
        assert (await prop(db, "altra proposta mai vista prima d'ora")).outcome == "limit_reached"
        await ms.reject(db, "u", proposal.item.id)  # la lapide non conta nel limite
        await add(db, "adesso c'è di nuovo spazio per una voce")


# ------------------------------------------------------------------------------------------ proposte

async def test_proposal_is_always_pending_and_never_active(memory_factory):
    async with memory_factory() as db:
        result = await prop(db, "Preferisce spiegazioni con esempi", confidence=0.9, evidence="  l'ha detto\n due volte ",
                            source_chat_id="chat-1", topic="Stile")
        item = result.item
        assert result.outcome == "created"
        assert (item.status, item.source, item.confidence, item.evidence, item.source_chat_id) == (
            "pending", "reflection", 0.9, "l'ha detto due volte", "chat-1")
        assert await ms.list_items(db, "u", status="active") == []
        events = await ms.list_events(db, "u")
    assert [(e.action, e.actor) for e in events] == [("proposed", "reflection")]


async def test_proposal_confidence_is_clamped_and_evidence_is_cut(memory_factory):
    async with memory_factory() as db:
        a = (await prop(db, "voce alta con fiducia fuori scala", confidence=7)).item
        b = (await prop(db, "voce bassa con fiducia negativa qui", confidence=-3, evidence="e" * 1000)).item
        c = (await prop(db, "voce senza alcuna fiducia indicata")).item
    assert (a.confidence, b.confidence, c.confidence) == (1.0, 0.0, None)
    assert len(b.evidence) == ms.MAX_EVIDENCE_CHARS


async def test_proposal_never_raises_for_expected_cases(memory_factory):
    async with memory_factory() as db:
        assert (await prop(db, "")).outcome == "invalid"
        assert (await prop(db, "x", category="boh")).outcome == "invalid"
        assert (await prop(db, "x" * (MAX_CHARS + 1))).outcome == "invalid"
        assert (await prop(db, "la password: abcdef123456")).outcome == "secret"
        first = await prop(db, "Studia meglio la sera")
        again = await prop(db, "studia MEGLIO la sera.")
        assert (first.outcome, again.outcome) == ("created", "duplicate")
        assert again.item.id == first.item.id
        assert len(await ms.list_items(db, "u")) == 1


async def test_proposal_duplicate_of_an_active_item_is_skipped(memory_factory):
    async with memory_factory() as db:
        manual = await add(db, "Uso Windows 11 con WSL2")
        result = await prop(db, "uso windows 11 con wsl2")
        assert result.outcome == "duplicate" and result.item.id == manual.id
        assert len(await ms.list_items(db, "u")) == 1


async def test_rejected_proposal_is_not_proposed_again(memory_factory):
    async with memory_factory() as db:
        first = (await prop(db, "Preferisce Java a Python")).item
        await ms.reject(db, "u", first.id)
        again = await prop(db, "preferisce java a python")
        assert again.outcome == "previously_rejected" and again.item.status == "rejected"
        assert len(await ms.list_items(db, "u")) == 1


async def test_deleting_the_tombstone_allows_a_new_proposal(memory_factory):
    async with memory_factory() as db:
        first = (await prop(db, "Preferisce Java a Python")).item
        await ms.reject(db, "u", first.id)
        await ms.delete_item(db, "u", first.id)
        assert (await prop(db, "Preferisce Java a Python")).outcome == "created"


# ---------------------------------------------------------------------------------- approva / rifiuta

async def test_approve_makes_the_item_active_and_logs_it(memory_factory):
    async with memory_factory() as db:
        item = (await prop(db, "Preferisce risposte con esempi")).item
        approved = await ms.approve(db, "u", item.id)
        assert approved.status == "active"
        events = await ms.list_events(db, "u")
    assert [e.action for e in events] == ["approved", "proposed"]  # più recenti per prime
    assert json.loads(events[0].before)["status"] == "pending" and json.loads(events[0].after)["status"] == "active"


async def test_approve_and_reject_only_work_on_pending_items(memory_factory):
    async with memory_factory() as db:
        active = await add(db, "voce già attiva da sempre")
        for fn in (ms.approve, ms.reject):
            with pytest.raises(MemoryStoreError) as e:
                await fn(db, "u", active.id)
            assert e.value.code == "not_pending"
        pending = (await prop(db, "proposta ancora da decidere")).item
        await ms.reject(db, "u", pending.id)
        for fn in (ms.approve, ms.reject):
            with pytest.raises(MemoryStoreError) as e:
                await fn(db, "u", pending.id)
            assert e.value.code == "not_pending"
        assert (await ms.get_item(db, "u", active.id)).status == "active"


async def test_reject_keeps_a_tombstone_and_logs(memory_factory):
    async with memory_factory() as db:
        item = (await prop(db, "Proposta da ignorare subito")).item
        rejected = await ms.reject(db, "u", item.id)
        assert rejected.status == "rejected"
        assert [e.action for e in await ms.list_events(db, "u")] == ["rejected", "proposed"]


async def test_tombstones_are_capped_dropping_the_oldest(memory_factory, monkeypatch):
    monkeypatch.setattr(ms, "MAX_TOMBSTONES", 2)
    async with memory_factory() as db:
        ids = []
        for i in range(3):
            item = (await prop(db, f"proposta n{i} m{i} sufficientemente diversa")).item
            await ms.reject(db, "u", item.id)
            ids.append(item.id)
        left = {i.id for i in await ms.list_items(db, "u", status="rejected")}
    assert left == set(ids[1:])


# ------------------------------------------------------------------------------------------- modifica

async def test_update_changes_fields_and_logs_before_and_after(memory_factory):
    async with memory_factory() as db:
        item = await add(db, "Uso Python", topic="Backend")
        updated = await ms.update_item(db, "u", item.id, {"content": "Uso Python 3.13", "category": "progetti", "topic": None},
                                       max_chars=MAX_CHARS)
        assert (updated.content, updated.category, updated.topic) == ("Uso Python 3.13", "progetti", None)
        assert updated.content_key == "uso python 3 13"
        edited = (await ms.list_events(db, "u"))[0]
    assert edited.action == "edited"
    assert json.loads(edited.before) == {"category": "profilo", "content": "Uso Python", "topic": "Backend", "status": "active"}
    assert json.loads(edited.after)["content"] == "Uso Python 3.13"


async def test_update_without_real_change_writes_no_event(memory_factory):
    async with memory_factory() as db:
        item = await add(db, "Uso Python")
        await ms.update_item(db, "u", item.id, {"content": " Uso   Python "}, max_chars=MAX_CHARS)
        assert [e.action for e in await ms.list_events(db, "u")] == ["created"]


async def test_update_refuses_duplicates_secrets_and_bad_values_keeping_the_item(memory_factory):
    async with memory_factory() as db:
        a = await add(db, "Prima voce di memoria")
        b = await add(db, "Seconda voce completamente diversa")
        for fields, code in (
            ({"content": "prima voce di memoria"}, "duplicate"),
            ({"content": "il token: abcdef123456"}, "secret"),
            ({"content": ""}, "invalid"),
            ({"category": "boh"}, "invalid"),
            ({"topic": "x" * 500}, "invalid"),
        ):
            with pytest.raises(MemoryStoreError) as e:
                await ms.update_item(db, "u", b.id, fields, max_chars=MAX_CHARS)
            assert e.value.code == code
        assert (await ms.get_item(db, "u", b.id)).content == "Seconda voce completamente diversa"
        assert (await ms.get_item(db, "u", a.id)).content == "Prima voce di memoria"


async def test_update_of_a_pending_item_keeps_it_pending(memory_factory):
    async with memory_factory() as db:
        item = (await prop(db, "Preferisce risposte brevi")).item
        updated = await ms.update_item(db, "u", item.id, {"content": "Preferisce risposte brevi e dirette"}, max_chars=MAX_CHARS)
        assert updated.status == "pending"


async def test_rejected_items_are_not_editable(memory_factory):
    async with memory_factory() as db:
        item = (await prop(db, "Proposta poi ignorata dall'utente")).item
        await ms.reject(db, "u", item.id)
        with pytest.raises(MemoryStoreError) as e:
            await ms.update_item(db, "u", item.id, {"content": "altro testo"}, max_chars=MAX_CHARS)
        assert e.value.code == "not_editable"


async def test_manual_add_of_a_rejected_phrase_restores_it_as_active(memory_factory):
    async with memory_factory() as db:
        item = (await prop(db, "Preferisce Java a Python", confidence=0.4, evidence="boh")).item
        await ms.reject(db, "u", item.id)
        restored = await add(db, "preferisce JAVA a Python.", topic="Linguaggi")  # stessa chiave: il testo nuovo vince
        assert restored.id == item.id and restored.content == "preferisce JAVA a Python."
        assert (restored.status, restored.source, restored.confidence, restored.evidence, restored.topic) == (
            "active", "manual", None, None, "Linguaggi")
        assert "restored" in [e.action for e in await ms.list_events(db, "u")]
        assert len(await ms.list_items(db, "u")) == 1


# ------------------------------------------------------------------------------- lettura e isolamento

async def test_list_filters_search_and_order(memory_factory):
    async with memory_factory() as db:
        a = await add(db, "Studio Analisi la mattina", category="studio", topic="Esami")
        b = await add(db, "Backend in FastAPI", category="progetti")
        await prop(db, "Preferisce il tema scuro", category="profilo")
        assert {i.id for i in await ms.list_items(db, "u", category="studio")} == {a.id}
        assert {i.id for i in await ms.list_items(db, "u", status="pending")} != {a.id, b.id}
        assert [i.content for i in await ms.list_items(db, "u", status="pending")] == ["Preferisce il tema scuro"]
        assert [i.id for i in await ms.list_items(db, "u", query="fastapi")] == [b.id]
        assert [i.id for i in await ms.list_items(db, "u", query="ESAMI")] == [a.id]  # cerca anche nell'argomento
        assert await ms.list_items(db, "u", query="inesistente") == []
        assert (await ms.list_items(db, "u"))[0].content == "Preferisce il tema scuro"  # ultimo toccato per primo


async def test_search_is_case_insensitive_for_accented_letters(memory_factory):
    async with memory_factory() as db:
        item = await add(db, "È un esame ORALE")
        assert [i.id for i in await ms.list_items(db, "u", query="è")] == [item.id]
        assert [i.id for i in await ms.list_items(db, "u", query="È UN")] == [item.id]


async def test_counts_by_category_ignore_rejected(memory_factory):
    async with memory_factory() as db:
        await add(db, "voce profilo uno", category="profilo")
        await add(db, "voce studio uno", category="studio")
        await prop(db, "proposta studio due", category="studio")
        gone = (await prop(db, "proposta profilo ignorata", category="profilo")).item
        await ms.reject(db, "u", gone.id)
        assert await ms.counts(db, "u") == {
            "profilo": {"active": 1, "pending": 0},
            "progetti": {"active": 0, "pending": 0},
            "studio": {"active": 1, "pending": 1},
        }


async def test_items_of_other_owners_do_not_exist(memory_factory):
    async with memory_factory() as db:
        mine = await add(db, "voce solo mia", owner="u")
        for fn, args in ((ms.get_item, ()), (ms.approve, ()), (ms.reject, ()), (ms.delete_item, ())):
            with pytest.raises(MemoryStoreError) as e:
                await fn(db, "intruso", mine.id, *args)
            assert e.value.code == "not_found"
        with pytest.raises(MemoryStoreError):
            await ms.update_item(db, "intruso", mine.id, {"content": "rubata"}, max_chars=MAX_CHARS)
        assert (await ms.get_item(db, "u", mine.id)).content == "voce solo mia"
        assert await ms.list_events(db, "intruso") == []


async def test_delete_removes_the_item_but_keeps_the_log(memory_factory):
    async with memory_factory() as db:
        item = await add(db, "voce da cancellare")
        await ms.delete_item(db, "u", item.id)
        assert await ms.list_items(db, "u") == []
        events = await ms.list_events(db, "u")
        assert [e.action for e in events] == ["deleted", "created"]
        assert json.loads(events[0].before)["content"] == "voce da cancellare" and events[0].after is None
        assert (await db.execute(select(func.count(mm.MemoryEvent.id)))).scalar() == 2


async def test_events_limit_is_clamped(memory_factory):
    async with memory_factory() as db:
        for i in range(3):
            await add(db, f"voce evento n{i} m{i} diversa")
        assert len(await ms.list_events(db, "u", 2)) == 2
        assert len(await ms.list_events(db, "u", 0)) == 1
        assert len(await ms.list_events(db, "u", 10_000)) == 3


async def test_memory_models_do_not_pollute_the_main_database_metadata():
    from sqlmodel import SQLModel

    assert "memory_items" not in SQLModel.metadata.tables
    assert "memory_events" not in SQLModel.metadata.tables
    assert set(mm.MemoryBase.metadata.tables) == {"memory_items", "memory_events", "reflection_state"}


async def test_manual_add_similar_to_a_rejected_item_restores_that_item(memory_factory):
    async with memory_factory() as db:
        item = (await prop(db, "usa fastembed in locale per calcolare gli embedding dei documenti universitari caricati")).item
        await ms.reject(db, "u", item.id)
        restored = await add(db, "usa fastembed in locale per calcolare gli embedding dei documenti universitari importati")  # Jaccard 0.78
        assert restored.id == item.id and restored.status == "active"
        assert restored.content.endswith("importati")
        assert len(await ms.list_items(db, "u")) == 1


@pytest.mark.parametrize("second", [
    "preferisco le risposte lunghe",          # sinonimo con articolo: 3 parole su 4
    "preferisco risposte lunghe complete",    # senza la «e»
    "Preferisco le risposte lunghe e complete!",
])
async def test_rephrasings_of_the_same_preference_are_duplicates(memory_factory, second):
    async with memory_factory() as db:
        await add(db, "preferisco risposte lunghe e complete")
        with pytest.raises(MemoryStoreError) as e:
            await add(db, second)
        assert e.value.code == "duplicate"
        assert (await prop(db, second)).outcome == "duplicate"


@pytest.mark.parametrize("other", [
    "preferisco risposte brevi e sintetiche",   # il contrario
    "preferisco esempi di codice commentati",   # stessa apertura, argomento diverso
    "preferisco tema scuro e font grande",
])
async def test_different_preferences_are_not_duplicates(memory_factory, other):
    async with memory_factory() as db:
        await add(db, "preferisco risposte lunghe e complete")
        await add(db, other)
        assert len(await ms.list_items(db, "u")) == 2


# ------------------------------------------------------------------- affinamento (voce più specifica)

async def manual(db, text, **kw):
    return await ms.create_manual(db, "u", category=kw.pop("category", "progetti"), content=text,
                                  topic=kw.pop("topic", None), on_conflict=kw.pop("on_conflict", "ask"), **LIMITS)


async def test_more_specific_text_updates_the_generic_item_in_place(memory_factory):
    async with memory_factory() as db:
        generic = (await manual(db, "uso python backend", topic="JARVIS")).item
        result = await manual(db, "uso python backend fastapi")
        assert result.outcome == "updated" and result.item.id == generic.id
        assert result.item.content == "uso python backend fastapi" and result.item.topic == "JARVIS"  # l'argomento resta
        assert len(await ms.list_items(db, "u")) == 1
        edited = (await ms.list_events(db, "u"))[0]
    assert edited.action == "edited" and edited.actor == "user"
    assert json.loads(edited.before)["content"] == "uso python backend" and json.loads(edited.after)["content"] == "uso python backend fastapi"


async def test_refinement_can_change_topic_and_activates_a_pending_proposal(memory_factory):
    async with memory_factory() as db:
        pending = (await prop(db, "usa python backend", category="progetti", confidence=0.7, evidence="detto")).item
        result = await manual(db, "usa python backend fastapi", topic="Nuovo")
        item = result.item
        assert result.outcome == "updated" and item.id == pending.id
        assert (item.status, item.source, item.topic, item.confidence, item.evidence) == ("active", "manual", "Nuovo", None, None)


async def test_generic_item_with_extra_information_is_not_replaced(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso python backend e next.js frontend")
        with pytest.raises(MemoryStoreError) as e:  # non contiene «next.js frontend»: nessuna perdita in silenzio, decide l'utente
            await manual(db, "uso python backend fastapi")
        assert e.value.code == "conflict" and "next.js frontend" in e.value.item.content
        result = await manual(db, "uso python backend fastapi", on_conflict="keep_both")
        assert result.outcome == "created"
        assert len(await ms.list_items(db, "u")) == 2


async def test_text_already_covered_by_a_more_specific_item_is_a_duplicate(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso python backend e next.js frontend")
        with pytest.raises(MemoryStoreError) as e:
            await manual(db, "uso python backend")
        assert e.value.code == "duplicate" and "next.js frontend" in e.value.message


async def test_refinement_picks_the_closest_generic_item(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso python backend")
        closer = (await manual(db, "uso python backend fastapi")).item
        await manual(db, "preferisco tema scuro sempre")
        result = await manual(db, "uso python backend fastapi async")
        assert result.outcome == "updated" and result.item.id == closer.id
        assert len(await ms.list_items(db, "u")) == 2


async def test_refinement_does_not_use_up_the_limit(memory_factory):
    async with memory_factory() as db:
        for i in range(MAX_ITEMS - 1):
            await manual(db, f"voce di memoria n{i} m{i} con testo diverso")
        await manual(db, "uso python backend")
        assert len(await ms.list_items(db, "u")) == MAX_ITEMS
        assert (await manual(db, "uso python backend fastapi")).outcome == "updated"  # non aggiunge voci: nessun limite
        with pytest.raises(MemoryStoreError) as e:
            await manual(db, "una voce davvero nuova e diversa")
        assert e.value.code == "limit_reached"


async def test_refinement_in_another_category_or_owner_is_not_related(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso python backend", category="progetti")
        assert (await manual(db, "uso python backend fastapi", category="profilo")).outcome == "created"
        assert (await ms.create_manual(db, "altro", category="progetti", content="uso python backend fastapi", topic=None, **LIMITS)).outcome == "created"
        assert len(await ms.list_items(db, "u")) == 2


async def test_rejected_generic_item_is_not_overwritten_by_a_more_specific_text(memory_factory):
    async with memory_factory() as db:
        old = (await prop(db, "uso python backend", category="progetti")).item
        await ms.reject(db, "u", old.id)
        result = await manual(db, "uso python backend fastapi")
        assert result.outcome == "created" and result.item.id != old.id
        assert (await ms.get_item(db, "u", old.id)).status == "rejected"


# ----------------------------------------------------------------------------- contraddizioni

async def conflict_of(db, text, **kw):
    with pytest.raises(MemoryStoreError) as e:
        await manual(db, text, **kw)
    return e.value


@pytest.mark.parametrize("first, second", [
    ("uso python", "non uso python"),                                         # il caso più corto
    ("non uso python", "uso python"),
    ("uso python backend", "non uso python backend fastapi"),                 # una contiene l'altra
    ("non uso python backend", "uso python backend fastapi"),
    ("uso sempre python backend", "mai uso python backend"),
    ("preferisco risposte lunghe e complete", "non preferisco risposte lunghe complete"),
    ("Uso Python.", "NON uso python!"),
])
async def test_opposite_statements_ask_the_user_instead_of_saving_both(memory_factory, first, second):
    async with memory_factory() as db:
        old = (await manual(db, first)).item
        err = await conflict_of(db, second)
        assert err.code == "conflict" and err.item.id == old.id and err.item.content == first
        assert f"«{first}»" in err.message
        assert [i.content for i in await ms.list_items(db, "u")] == [first]  # nulla è stato scritto
        assert [e.action for e in await ms.list_events(db, "u")] == ["created"]


async def test_conflict_replace_rewrites_the_old_item_in_place_and_logs_it(memory_factory):
    async with memory_factory() as db:
        old = (await manual(db, "uso python", topic="Stack")).item
        result = await manual(db, "non uso python", on_conflict="replace")
        assert result.outcome == "replaced" and result.item.id == old.id
        assert (result.item.content, result.item.topic, result.item.status, result.item.source) == ("non uso python", "Stack", "active", "manual")
        assert len(await ms.list_items(db, "u")) == 1
        edited = (await ms.list_events(db, "u"))[0]
    assert edited.action == "edited" and json.loads(edited.before)["content"] == "uso python"
    assert json.loads(edited.after)["content"] == "non uso python"


async def test_conflict_keep_both_saves_a_second_item(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso python")
        result = await manual(db, "non uso python", on_conflict="keep_both")
        assert result.outcome == "created"
        assert sorted(i.content for i in await ms.list_items(db, "u")) == ["non uso python", "uso python"]


async def test_keep_both_still_respects_the_limit_but_replace_does_not_need_room(memory_factory):
    async with memory_factory() as db:
        for i in range(MAX_ITEMS - 1):
            await manual(db, f"voce di memoria n{i} m{i} con testo diverso")
        await manual(db, "uso python")
        with pytest.raises(MemoryStoreError) as e:
            await manual(db, "non uso python", on_conflict="keep_both")
        assert e.value.code == "limit_reached"
        assert (await manual(db, "non uso python", on_conflict="replace")).outcome == "replaced"
        assert len(await ms.list_items(db, "u")) == MAX_ITEMS


async def test_invalid_on_conflict_value_is_rejected(memory_factory):
    async with memory_factory() as db:
        with pytest.raises(MemoryStoreError) as e:
            await manual(db, "uso python", on_conflict="boh")
        assert e.value.code == "invalid"


async def test_pending_proposal_in_conflict_is_asked_about_and_replace_activates_it(memory_factory):
    async with memory_factory() as db:
        pending = (await prop(db, "uso python", category="progetti", confidence=0.6)).item
        assert (await conflict_of(db, "non uso python")).item.id == pending.id
        result = await manual(db, "non uso python", on_conflict="replace")
        assert result.item.id == pending.id and result.item.status == "active" and result.item.confidence is None


async def test_unrelated_negations_are_not_conflicts(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso python")
        assert (await manual(db, "non uso java")).outcome == "created"          # altro argomento
        assert (await manual(db, "non mi piace il caffè amaro")).outcome == "created"
        assert len(await ms.list_items(db, "u")) == 3


async def test_two_negative_statements_are_compared_normally(memory_factory):
    async with memory_factory() as db:
        generic = (await manual(db, "non uso python backend")).item
        result = await manual(db, "non uso python backend fastapi")  # entrambe negano: è un affinamento, non una contraddizione
        assert result.outcome == "updated" and result.item.id == generic.id
        with pytest.raises(MemoryStoreError) as e:
            await manual(db, "non uso python backend")
        assert e.value.code == "duplicate"


async def test_different_kinds_of_negation_are_not_related(memory_factory):
    async with memory_factory() as db:
        await manual(db, "non uso python backend")
        assert (await manual(db, "mai uso python backend fastapi")).outcome == "created"


async def test_rejected_items_never_conflict(memory_factory):
    async with memory_factory() as db:
        old = (await prop(db, "uso python", category="progetti")).item
        await ms.reject(db, "u", old.id)
        result = await manual(db, "non uso python")
        assert result.outcome == "created" and result.item.id != old.id


async def test_conflicts_stay_inside_category_and_owner(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso python", category="progetti")
        assert (await manual(db, "non uso python", category="studio")).outcome == "created"
        assert (await ms.create_manual(db, "altro", category="progetti", content="non uso python", topic=None, **LIMITS)).outcome == "created"


async def test_conflict_wins_over_refinement(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso python backend")            # la nuova la affinerebbe…
        old = (await manual(db, "uso java frontend")).item
        err = await conflict_of(db, "non uso python backend fastapi")  # …ma la nega: si chiede, non si sovrascrive
        assert err.code == "conflict" and err.item.content == "uso python backend"
        assert old.content == "uso java frontend"


async def test_proposal_that_contradicts_an_item_writes_nothing(memory_factory):
    async with memory_factory() as db:
        old = (await manual(db, "uso python", category="progetti")).item
        result = await prop(db, "non uso python", category="progetti")
        assert result.outcome == "conflict" and result.item.id == old.id
        assert [(i.content, i.status) for i in await ms.list_items(db, "u")] == [("uso python", "active")]
        assert [e.action for e in await ms.list_events(db, "u")] == ["created"]


async def test_find_related_reports_the_conflict_kind(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso python")
        related = await ms.find_related(db, "u", "progetti", "non uso python")
        assert related is not None and related[0] == "conflict"
        assert await ms.find_duplicate(db, "u", "progetti", "non uso python") is None


async def test_edit_into_a_contradiction_asks_then_replace_deletes_the_other(memory_factory):
    async with memory_factory() as db:
        other = (await manual(db, "uso python")).item
        mine = (await manual(db, "preferisco tema scuro sempre")).item
        with pytest.raises(MemoryStoreError) as e:
            await ms.update_item(db, "u", mine.id, {"content": "non uso python"}, max_chars=MAX_CHARS)
        assert e.value.code == "conflict" and e.value.item.id == other.id
        assert (await ms.get_item(db, "u", mine.id)).content == "preferisco tema scuro sempre"
        updated = await ms.update_item(db, "u", mine.id, {"content": "non uso python"}, max_chars=MAX_CHARS, on_conflict="replace")
        assert updated.content == "non uso python"
        assert [i.id for i in await ms.list_items(db, "u")] == [mine.id]
        actions = [(e.action, e.item_id) for e in await ms.list_events(db, "u")]
    assert ("deleted", other.id) in actions and ("edited", mine.id) in actions


async def test_edit_into_a_contradiction_with_keep_both_keeps_both(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso python")
        mine = (await manual(db, "preferisco tema scuro sempre")).item
        await ms.update_item(db, "u", mine.id, {"content": "non uso python"}, max_chars=MAX_CHARS, on_conflict="keep_both")
        assert sorted(i.content for i in await ms.list_items(db, "u")) == ["non uso python", "uso python"]


async def test_proposal_that_refines_an_active_item_writes_nothing(memory_factory):
    async with memory_factory() as db:
        generic = (await manual(db, "uso python backend")).item
        result = await prop(db, "uso python backend fastapi", category="progetti")
        assert result.outcome == "refinement" and result.item.id == generic.id
        items = await ms.list_items(db, "u")
        assert [(i.content, i.status) for i in items] == [("uso python backend", "active")]
        assert [e.action for e in await ms.list_events(db, "u")] == ["created"]


async def test_proposal_covered_by_a_more_specific_item_is_a_duplicate(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso python backend e next.js frontend")
        assert (await prop(db, "uso python backend", category="progetti")).outcome == "duplicate"


async def test_find_duplicate_ignores_refinements(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso python backend")
        assert await ms.find_duplicate(db, "u", "progetti", "uso python backend fastapi") is None
        related = await ms.find_related(db, "u", "progetti", "uso python backend fastapi")
        assert related is not None and related[0] == "refines"


async def test_editing_an_item_into_a_refinement_of_another_is_allowed(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso python backend")
        other = (await manual(db, "preferisco tema scuro sempre")).item
        updated = await ms.update_item(db, "u", other.id, {"content": "uso python backend fastapi"}, max_chars=MAX_CHARS)
        assert updated.content == "uso python backend fastapi"  # modifica esplicita: niente fusioni a sorpresa
        assert len(await ms.list_items(db, "u")) == 2


# --- ripetizioni segnalate al collaudo 6.5 -------------------------------------------------------------------------

async def test_a_two_word_generic_item_is_refined_by_a_more_specific_text(memory_factory):
    async with memory_factory() as db:
        first = (await manual(db, "uso frontend")).item
        result = await manual(db, "uso come frontend next.js")
        assert result.outcome == "updated" and result.item.id == first.id
        assert [i.content for i in await ms.list_items(db, "u")] == ["uso come frontend next.js"]


async def test_one_word_item_is_never_refined(memory_factory):
    async with memory_factory() as db:
        await manual(db, "python")
        assert (await manual(db, "uso python per il backend")).outcome == "created"


async def test_same_frame_with_a_different_detail_asks_instead_of_saving_both_silently(memory_factory):
    async with memory_factory() as db:
        old = (await manual(db, "uso come frontend e fastapi")).item
        with pytest.raises(MemoryStoreError) as e:
            await manual(db, "uso come frontend next.js")
        assert e.value.code == "conflict" and e.value.item.id == old.id
        replaced = await manual(db, "uso come frontend next.js", on_conflict="replace")
        assert replaced.outcome == "replaced" and replaced.item.id == old.id
        assert [i.content for i in await ms.list_items(db, "u")] == ["uso come frontend next.js"]


async def test_unrelated_phrases_with_few_shared_words_do_not_ask(memory_factory):
    async with memory_factory() as db:
        await manual(db, "uso come frontend e fastapi")
        assert (await manual(db, "studio analisi matematica per esame")).outcome == "created"
        assert (await manual(db, "uso docker compose per qdrant")).outcome == "created"
