"""API /memory (Fase 6): CRUD, approva/rifiuta, filtri, registro, errori, isolamento tra utenti, autenticazione."""
import httpx
import pytest

from app.services import memory_store as ms
from tests.memory_support import MAX_CHARS, MAX_ITEMS, memory_api, memory_engine, memory_factory  # noqa: F401


async def create(api, content, category="profilo", **extra):
    return await api.client.post("/memory", json={"category": category, "content": content, **extra})


async def propose(api, content, category="profilo", user="tester", **kw):
    async with api.factory() as db:
        result = await ms.propose(db, user, category=category, content=content,
                                  max_items=MAX_ITEMS, max_chars=MAX_CHARS, **kw)
        return result.item


async def test_requires_authentication(memory_factory):
    from app.main import app
    from app.memory_db import get_memory_session

    async def override_session():
        async with memory_factory() as session:
            yield session

    app.dependency_overrides[get_memory_session] = override_session
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
            for method, path in (("GET", "/memory"), ("POST", "/memory"), ("GET", "/memory/events"),
                                 ("PUT", "/memory/x"), ("DELETE", "/memory/x"),
                                 ("POST", "/memory/x/approve"), ("POST", "/memory/x/reject")):
                resp = await client.request(method, path, json={"category": "profilo", "content": "x"} if method != "GET" else None)
                assert resp.status_code == 401, (method, path)
    finally:
        app.dependency_overrides.clear()


async def test_empty_list_has_zero_counts_and_limits(memory_api):
    body = (await memory_api.client.get("/memory")).json()
    assert body["items"] == [] and body["pending_total"] == 0
    assert body["max_items"] == MAX_ITEMS and body["max_item_chars"] == MAX_CHARS
    assert body["counts"] == {c: {"active": 0, "pending": 0} for c in ("profilo", "progetti", "studio")}


async def test_create_returns_201_with_an_active_manual_item(memory_api):
    resp = await create(memory_api, "  Preferisco   risposte brevi ", topic="Stile")
    assert resp.status_code == 201
    body = resp.json()
    assert (body["content"], body["topic"], body["status"], body["source"], body["category"]) == (
        "Preferisco risposte brevi", "Stile", "active", "manual", "profilo")
    assert body["confidence"] is None and body["id"]
    assert body["created_at"].endswith("Z") or body["created_at"].endswith("+00:00")  # il client sa che è UTC
    assert (await memory_api.client.get("/memory")).json()["items"][0]["id"] == body["id"]


async def test_create_validation_errors(memory_api):
    c = memory_api.client
    assert (await create(memory_api, "x", category="altro")).status_code == 422
    assert (await c.post("/memory", json={"content": "x"})).status_code == 422
    assert (await c.post("/memory", json={"category": "profilo", "content": "x", "status": "active"})).status_code == 422  # campo extra
    assert (await create(memory_api, "")).status_code == 422
    too_long = await create(memory_api, "x" * (MAX_CHARS + 1))
    assert too_long.status_code == 422 and f"massimo è {MAX_CHARS}" in too_long.json()["message"]
    secret = await create(memory_api, "la mia chiave è sk-abcdefghijklmnop1234")
    assert secret.status_code == 422 and "chiave" in secret.json()["message"]
    assert (await c.get("/memory")).json()["items"] == []


async def test_duplicate_is_409_and_limit_is_409(memory_api):
    assert (await create(memory_api, "Uso Python per il backend")).status_code == 201
    dup = await create(memory_api, "uso python per il backend.")
    assert dup.status_code == 409 and "Uso Python per il backend" in dup.json()["message"]
    for i in range(MAX_ITEMS - 1):
        assert (await create(memory_api, f"voce di memoria n{i} m{i} diversa")).status_code == 201
    full = await create(memory_api, "una voce in più che non entra")
    assert full.status_code == 409 and str(MAX_ITEMS) in full.json()["message"]


async def test_update_edits_only_the_fields_sent(memory_api):
    item = (await create(memory_api, "Uso Python", topic="Backend")).json()
    resp = await memory_api.client.put(f"/memory/{item['id']}", json={"content": "Uso Python 3.13"})
    body = resp.json()
    assert resp.status_code == 200 and (body["content"], body["topic"], body["category"]) == ("Uso Python 3.13", "Backend", "profilo")
    cleared = (await memory_api.client.put(f"/memory/{item['id']}", json={"topic": None})).json()
    assert cleared["topic"] is None and cleared["content"] == "Uso Python 3.13"
    moved = (await memory_api.client.put(f"/memory/{item['id']}", json={"category": "progetti"})).json()
    assert moved["category"] == "progetti"


async def test_update_errors(memory_api):
    c = memory_api.client
    a = (await create(memory_api, "Prima voce di memoria")).json()
    b = (await create(memory_api, "Seconda voce molto diversa")).json()
    assert (await c.put(f"/memory/{a['id']}", json={})).status_code == 422
    assert (await c.put(f"/memory/{a['id']}", json={"status": "pending"})).status_code == 422  # lo stato non si cambia con PUT
    assert (await c.put(f"/memory/{a['id']}", json={"category": "boh"})).status_code == 422
    assert (await c.put(f"/memory/{a['id']}", json={"content": "seconda voce molto diversa"})).status_code == 409
    assert (await c.put("/memory/non-esiste", json={"content": "x"})).status_code == 404
    assert (await c.put(f"/memory/{a['id']}", json={"content": "x" * (MAX_CHARS + 1)})).status_code == 422
    assert [i["content"] for i in (await c.get("/memory")).json()["items"] if i["id"] == b["id"]] == ["Seconda voce molto diversa"]


async def test_delete_is_204_then_404(memory_api):
    item = (await create(memory_api, "voce da cancellare")).json()
    resp = await memory_api.client.delete(f"/memory/{item['id']}")
    assert resp.status_code == 204 and resp.content == b""
    assert (await memory_api.client.delete(f"/memory/{item['id']}")).status_code == 404
    assert (await memory_api.client.get("/memory")).json()["items"] == []


async def test_approve_flow_over_http(memory_api):
    item = await propose(memory_api, "Preferisce spiegazioni con esempi", confidence=0.8, evidence="detto due volte")
    listed = (await memory_api.client.get("/memory")).json()
    assert listed["pending_total"] == 1 and listed["counts"]["profilo"] == {"active": 0, "pending": 1}
    only = listed["items"][0]
    assert (only["status"], only["source"], only["confidence"], only["evidence"]) == ("pending", "reflection", 0.8, "detto due volte")
    resp = await memory_api.client.post(f"/memory/{item.id}/approve")
    assert resp.status_code == 200 and resp.json()["status"] == "active"
    again = await memory_api.client.post(f"/memory/{item.id}/approve")
    assert again.status_code == 409
    assert (await memory_api.client.post(f"/memory/{item.id}/reject")).status_code == 409
    assert (await memory_api.client.get("/memory")).json()["pending_total"] == 0


async def test_reject_flow_over_http_keeps_the_phrase_from_returning(memory_api):
    item = await propose(memory_api, "Preferisce Java a Python")
    resp = await memory_api.client.post(f"/memory/{item.id}/reject")
    assert resp.status_code == 200 and resp.json()["status"] == "rejected"
    assert (await memory_api.client.post(f"/memory/{item.id}/approve")).status_code == 409
    assert (await memory_api.client.put(f"/memory/{item.id}", json={"content": "altro"})).status_code == 409
    async with memory_api.factory() as db:
        assert (await ms.propose(db, "tester", category="profilo", content="preferisce java a python",
                                 max_items=MAX_ITEMS, max_chars=MAX_CHARS)).outcome == "previously_rejected"
    counts = (await memory_api.client.get("/memory")).json()["counts"]["profilo"]
    assert counts == {"active": 0, "pending": 0}


async def test_approve_and_reject_of_unknown_items_are_404(memory_api):
    for action in ("approve", "reject"):
        assert (await memory_api.client.post(f"/memory/non-esiste/{action}")).status_code == 404


async def test_list_filters(memory_api):
    c = memory_api.client
    await create(memory_api, "Studio Analisi la mattina", category="studio", topic="Esami")
    await create(memory_api, "Backend in FastAPI", category="progetti")
    await propose(memory_api, "Preferisce il tema scuro")
    contents = lambda body: sorted(i["content"] for i in body["items"])
    assert contents((await c.get("/memory", params={"category": "studio"})).json()) == ["Studio Analisi la mattina"]
    assert contents((await c.get("/memory", params={"status": "pending"})).json()) == ["Preferisce il tema scuro"]
    assert contents((await c.get("/memory", params={"q": "fastapi"})).json()) == ["Backend in FastAPI"]
    assert contents((await c.get("/memory", params={"q": "esami"})).json()) == ["Studio Analisi la mattina"]
    assert (await c.get("/memory", params={"category": "boh"})).status_code == 422
    assert (await c.get("/memory", params={"status": "boh"})).status_code == 422
    assert len((await c.get("/memory")).json()["items"]) == 3


async def test_events_log_every_change_most_recent_first(memory_api):
    c = memory_api.client
    item = (await create(memory_api, "Uso Python")).json()
    await c.put(f"/memory/{item['id']}", json={"content": "Uso Python 3.13"})
    proposal = await propose(memory_api, "Preferisce risposte brevi")
    await c.post(f"/memory/{proposal.id}/approve")
    await c.delete(f"/memory/{item['id']}")
    events = (await c.get("/memory/events")).json()
    assert [(e["action"], e["actor"]) for e in events] == [
        ("deleted", "user"), ("approved", "user"), ("proposed", "reflection"), ("edited", "user"), ("created", "user")]
    deleted = events[0]
    assert deleted["item_id"] == item["id"] and deleted["before"]["content"] == "Uso Python 3.13" and deleted["after"] is None
    assert events[3]["before"]["content"] == "Uso Python" and events[3]["after"]["content"] == "Uso Python 3.13"
    assert events[0]["at"].endswith("Z") or events[0]["at"].endswith("+00:00")
    assert len((await c.get("/memory/events", params={"limit": 2})).json()) == 2
    assert (await c.get("/memory/events", params={"limit": 0})).status_code == 422


async def test_users_never_see_each_others_memory(memory_api):
    c = memory_api.client
    mine = (await create(memory_api, "voce privata di tester")).json()
    await propose(memory_api, "proposta privata di tester")
    memory_api.state["user"] = "altro"
    body = (await c.get("/memory")).json()
    assert body["items"] == [] and body["pending_total"] == 0
    assert (await c.get("/memory/events")).json() == []
    assert (await c.put(f"/memory/{mine['id']}", json={"content": "rubata"})).status_code == 404
    assert (await c.delete(f"/memory/{mine['id']}")).status_code == 404
    assert (await c.post(f"/memory/{mine['id']}/approve")).status_code == 404
    assert (await create(memory_api, "voce privata di tester")).status_code == 201  # stesso testo: per lui non è un doppione
    memory_api.state["user"] = "tester"
    contents = [i["content"] for i in (await c.get("/memory")).json()["items"]]
    assert "voce privata di tester" in contents and "rubata" not in contents and len(contents) == 2


async def test_create_reports_the_outcome_and_uses_200_when_it_refines(memory_api):
    first = await create(memory_api, "uso python backend", category="progetti", topic="JARVIS")
    assert first.status_code == 201 and first.json()["outcome"] == "created"
    refined = await create(memory_api, "uso python backend fastapi", category="progetti")
    body = refined.json()
    assert refined.status_code == 200 and body["outcome"] == "updated"
    assert body["id"] == first.json()["id"] and body["content"] == "uso python backend fastapi" and body["topic"] == "JARVIS"
    assert len((await memory_api.client.get("/memory")).json()["items"]) == 1
    covered = await create(memory_api, "uso python backend", category="progetti")
    assert covered.status_code == 409 and "uso python backend fastapi" in covered.json()["message"]
    separate = await create(memory_api, "uso python backend e next.js frontend", category="progetti")
    # stessa cornice, dettaglio diverso: non si decide in silenzio, si chiede (e «tieni entrambe» salva a parte)
    assert separate.status_code == 409 and separate.json()["code"] == "conflict"
    assert separate.json()["conflicts_with"]["content"] == "uso python backend fastapi"
    both = await create(memory_api, "uso python backend e next.js frontend", category="progetti", on_conflict="keep_both")
    assert both.status_code == 201 and both.json()["outcome"] == "created"


async def test_create_of_a_rejected_phrase_reports_restored(memory_api):
    item = await propose(memory_api, "Preferisce Java a Python")
    await memory_api.client.post(f"/memory/{item.id}/reject")
    resp = await create(memory_api, "preferisce java a python.")
    assert resp.status_code == 201 and resp.json()["outcome"] == "restored" and resp.json()["id"] == item.id


async def test_contradiction_returns_409_with_the_conflicting_item(memory_api):
    first = (await create(memory_api, "uso python", category="progetti", topic="Stack")).json()
    resp = await create(memory_api, "non uso python", category="progetti")
    body = resp.json()
    assert resp.status_code == 409 and body["code"] == "conflict" and body["error"] is True and body["status_code"] == 409
    assert "uso python" in body["message"] and "sostituirla" in body["message"]
    assert body["conflicts_with"]["id"] == first["id"] and body["conflicts_with"]["content"] == "uso python"
    assert len((await memory_api.client.get("/memory")).json()["items"]) == 1


async def test_contradiction_replace_and_keep_both_over_http(memory_api):
    first = (await create(memory_api, "uso python", category="progetti")).json()
    replaced = await create(memory_api, "non uso python", category="progetti", on_conflict="replace")
    assert replaced.status_code == 201 and replaced.json()["outcome"] == "replaced" and replaced.json()["id"] == first["id"]
    assert [i["content"] for i in (await memory_api.client.get("/memory")).json()["items"]] == ["non uso python"]
    both = await create(memory_api, "uso python", category="progetti", on_conflict="keep_both")
    assert both.status_code == 201 and both.json()["outcome"] == "created" and both.json()["id"] != first["id"]
    assert len((await memory_api.client.get("/memory")).json()["items"]) == 2
    assert (await create(memory_api, "x", on_conflict="boh")).status_code == 422


async def test_edit_into_a_contradiction_over_http(memory_api):
    c = memory_api.client
    other = (await create(memory_api, "uso python", category="progetti")).json()
    mine = (await create(memory_api, "preferisco tema scuro sempre", category="progetti")).json()
    resp = await c.put(f"/memory/{mine['id']}", json={"content": "non uso python"})
    assert resp.status_code == 409 and resp.json()["code"] == "conflict" and resp.json()["conflicts_with"]["id"] == other["id"]
    ok = await c.put(f"/memory/{mine['id']}", json={"content": "non uso python", "on_conflict": "replace"})
    assert ok.status_code == 200 and ok.json()["content"] == "non uso python"
    assert [i["id"] for i in (await c.get("/memory")).json()["items"]] == [mine["id"]]
    assert (await c.put(f"/memory/{mine['id']}", json={"on_conflict": "replace"})).status_code == 422  # on_conflict da solo non è una modifica


async def test_every_store_error_carries_a_stable_code(memory_api):
    c = memory_api.client
    item = (await create(memory_api, "Uso Python per il backend")).json()
    cases = [
        (await create(memory_api, "uso python per il backend"), 409, "duplicate"),
        (await create(memory_api, "la chiave sk-abcdefghijklmnop1234"), 422, "secret"),
        (await create(memory_api, "x" * (MAX_CHARS + 1)), 422, "invalid"),
        (await c.put("/memory/non-esiste", json={"content": "x"}), 404, "not_found"),
        (await c.post(f"/memory/{item['id']}/approve"), 409, "not_pending"),
        (await c.delete("/memory/non-esiste"), 404, "not_found"),
    ]
    for resp, http, code in cases:
        assert resp.status_code == http and resp.json()["code"] == code and resp.json()["error"] is True
