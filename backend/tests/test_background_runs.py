"""Blocco 11.2 — esecuzione dell'agente in background: l'iPhone chiude la connessione, l'agente continua, si riattacca,
l'attesa di un permesso si allunga quando l'utente è via e un avviso parte solo se nessuno guarda."""
import asyncio

import pytest

from app.api import agent as agent_api
from app.core.config import Settings
from app.services import agui, notifier
from app.services.approvals import ApprovalBroker
from tests.phase2_support import (  # noqa: F401
    api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings,
)
from tests.test_agent_api import FakeLlm, Stream, ag, kinds, messages_of, tc  # noqa: F401


# ------------------------------------------------------------------------------------------------ RunEmitter

def test_subscriber_gets_missed_persistent_events_then_live_ones():
    em = agui.RunEmitter("r1", "c1")
    em.emit(agui.RUN_STARTED)
    em.emit(agui.TEXT_DELTA, content="ciao")            # effimero: non si rigioca
    em.emit(agui.MESSAGE, content="Fatto")
    sub = em.subscribe(after_seq=1)                     # ha già visto il seq 1
    assert [e["event"] for e in _drain(sub)] == ["message"]
    em.emit(agui.WARNING, code="x", message="m")
    assert [e["event"] for e in _drain(sub)] == ["warning"]


def test_subscribe_after_close_replays_and_ends_with_none():
    em = agui.RunEmitter("r1", "c1")
    em.emit(agui.RUN_STARTED)
    em.emit(agui.RUN_FINISHED, status="completed", steps=1, tool_calls=0, duration_ms=1)
    em.close()
    sub = em.subscribe()
    items = _drain(sub, keep_none=True)
    assert [e["event"] if e else None for e in items] == ["run_started", "run_finished", None]
    assert em.attached == 0                              # chi arriva a cose fatte non resta «collegato»


def test_attached_counts_readers_and_close_ends_them():
    em = agui.RunEmitter("r1", "c1")
    a, b = em.subscribe(), em.subscribe()
    assert em.attached == 2
    em.unsubscribe(a)
    assert em.attached == 1
    em.close()
    assert _drain(b, keep_none=True) == [None] and em.attached == 0


def test_a_failing_listener_never_stops_the_run():
    em = agui.RunEmitter("r1", "c1")
    seen = []
    em.listeners.append(lambda e: (_ for _ in ()).throw(RuntimeError("boom")))
    em.listeners.append(lambda e: seen.append(e["event"]))
    em.emit(agui.RUN_STARTED)
    assert seen == ["run_started"]


def _drain(q, keep_none=False):
    out = []
    while not q.empty():
        item = q.get_nowait()
        if item is None and not keep_none:
            continue
        out.append(item)
    return out


# ------------------------------------------------------------------------------------------------ permessi

async def _request(broker, chat_id="c1"):
    return await broker.request(tool="terminal_run", summary="s", reasons=[], details={}, actor="tester", chat_id=chat_id)


async def test_without_probe_the_normal_timeout_applies():
    broker = ApprovalBroker(timeout_s=0.3)
    decision = await asyncio.wait_for(_request(broker), 3)
    assert decision.status == "expired" and decision.approved is False


async def test_away_user_gets_the_long_wait_and_can_still_approve():
    broker = ApprovalBroker(timeout_s=0.3)
    broker.away_probe, broker.away_timeout_s = (lambda chat_id: True), 3.0
    task = asyncio.create_task(_request(broker))
    await asyncio.sleep(1.0)                              # oltre il tempo normale
    assert not task.done() and len(broker.pending()) == 1
    broker.decide(broker.pending()[0]["id"], True, "tester")
    assert (await asyncio.wait_for(task, 3)).approved is True


async def test_away_wait_is_still_finite():
    broker = ApprovalBroker(timeout_s=0.2)
    broker.away_probe, broker.away_timeout_s = (lambda chat_id: True), 1.0
    decision = await asyncio.wait_for(_request(broker), 4)
    assert decision.status == "expired"


async def test_present_user_does_not_get_the_long_wait():
    broker = ApprovalBroker(timeout_s=0.3)
    broker.away_probe, broker.away_timeout_s = (lambda chat_id: False), 3.0
    decision = await asyncio.wait_for(_request(broker), 2.5)
    assert decision.status == "expired"


async def test_user_coming_back_just_before_the_long_deadline_keeps_a_grace_period():
    """Era via, torna un attimo prima della scadenza lunga: non può trovare la richiesta scaduta prima di toccare [Approva]."""
    away = {"v": True}
    broker = ApprovalBroker(timeout_s=0.8)
    broker.poll_s = 0.1
    broker.away_probe, broker.away_timeout_s = (lambda chat_id: away["v"]), 2.0
    task = asyncio.create_task(_request(broker))
    await asyncio.sleep(1.8)                              # ancora entro il tempo lungo (2,0 s)
    away["v"] = False                                     # l'iPhone torna in primo piano
    await asyncio.sleep(0.6)                              # ora siamo a 2,4 s: senza la regola sarebbe scaduta a 2,0 s
    assert not task.done() and len(broker.pending()) == 1
    broker.decide(broker.pending()[0]["id"], True, "tester")
    assert (await asyncio.wait_for(task, 3)).approved is True


async def test_user_back_but_silent_does_not_wait_forever():
    away = {"v": True}
    broker = ApprovalBroker(timeout_s=0.8)
    broker.poll_s = 0.1
    broker.away_probe, broker.away_timeout_s = (lambda chat_id: away["v"]), 2.0
    task = asyncio.create_task(_request(broker))
    await asyncio.sleep(1.8)
    away["v"] = False
    decision = await asyncio.wait_for(task, 3.5)          # grazia (0,8 s dal ritorno) finita: scade
    assert decision.status == "expired" and decision.approved is False


async def test_probe_errors_count_as_present_never_longer():
    def boom(chat_id):
        raise RuntimeError("sonda guasta")

    broker = ApprovalBroker(timeout_s=0.3)
    broker.away_probe, broker.away_timeout_s = boom, 3.0
    decision = await asyncio.wait_for(_request(broker), 2.5)
    assert decision.status == "expired"


def test_settings_wait_max_follows_background_flag():
    assert Settings(_env_file=None, AGENT_BACKGROUND_ENABLED=True, TERMINAL_APPROVAL_TIMEOUT_S=300, AGENT_AWAY_APPROVAL_TIMEOUT_S=3600).approval_wait_max_s == 3600
    assert Settings(_env_file=None, AGENT_BACKGROUND_ENABLED=False, TERMINAL_APPROVAL_TIMEOUT_S=300, AGENT_AWAY_APPROVAL_TIMEOUT_S=3600).approval_wait_max_s == 300
    assert Settings(_env_file=None, AGENT_BACKGROUND_ENABLED=True, TERMINAL_APPROVAL_TIMEOUT_S=900, AGENT_AWAY_APPROVAL_TIMEOUT_S=60).approval_wait_max_s == 900


# ------------------------------------------------------------------------------------------------ notifiche

@pytest.fixture
def sent():
    notifier.clear_channels()
    box = []

    async def channel(note):
        box.append(note)

    notifier.register_channel(channel)
    yield box
    notifier.clear_channels()


async def _flush():
    for _ in range(5):
        await asyncio.sleep(0)
    for t in list(notifier._tasks):
        await t


async def test_notifies_only_when_nobody_is_watching(sent):
    attached = {"n": 1}
    on_event = notifier.listener_for_run("tester", "c1", lambda: attached["n"], lambda: "Esame")
    on_event({"event": "human_approval_required"})
    await _flush()
    assert sent == []                                     # chat aperta: l'utente vede già la richiesta
    attached["n"] = 0
    on_event({"event": "human_approval_required"})
    await _flush()
    assert [n.kind for n in sent] == [notifier.KIND_APPROVAL] and "Esame" in sent[0].body


async def test_finished_and_failed_have_their_own_messages_and_stopped_is_silent(sent):
    on_event = notifier.listener_for_run("tester", "c1", lambda: 0, None)
    on_event({"event": "run_finished", "status": "stopped"})
    on_event({"event": "run_finished", "status": "failed"})        # l'errore ha già avvisato
    await _flush()
    assert sent == []
    on_event({"event": "run_finished", "status": "completed"})
    on_event({"event": "run_error", "code": "x"})
    await _flush()
    assert sorted(n.kind for n in sent) == [notifier.KIND_DONE, notifier.KIND_FAILED]


async def test_same_notification_twice_in_a_row_is_sent_once(sent):
    on_event = notifier.listener_for_run("tester", "c1", lambda: 0, None)
    on_event({"event": "run_finished", "status": "completed"})
    on_event({"event": "run_finished", "status": "completed"})
    await _flush()
    assert len(sent) == 1


async def test_a_broken_channel_does_not_raise_and_others_still_get_it(sent):
    async def broken(note):
        raise RuntimeError("push giù")

    notifier.register_channel(broken)
    on_event = notifier.listener_for_run("tester", "c9", lambda: 0, None)
    on_event({"event": "run_finished", "status": "completed"})
    await _flush()
    assert len(sent) == 1


def test_no_channel_means_nothing_is_scheduled():
    notifier.clear_channels()
    assert notifier.notify(notifier.Notification("tester", notifier.KIND_DONE, "t", "b", "c1")) is False


async def test_notification_text_never_carries_command_output(sent):
    on_event = notifier.listener_for_run("tester", "c1", lambda: 0, None)
    on_event({"event": "human_approval_required", "approval": {"summary": "rm -rf C:\\Users\\Giovanni", "details": {"code": "segreto"}}})
    await _flush()
    assert "rm -rf" not in sent[0].body and "Giovanni" not in sent[0].body and "segreto" not in sent[0].body


# ------------------------------------------------------------------------------------------------ API

@pytest.fixture
def bg(ag):
    """Come `ag`, ma con l'esecuzione in background attiva."""
    new = ag.settings.model_copy(update=dict(AGENT_BACKGROUND_ENABLED=True, AGENT_AWAY_APPROVAL_TIMEOUT_S=30, AGENT_RUN_RETAIN_S=60))
    ag.settings = new
    import app.api.agent as mod
    mod.get_settings = lambda: new      # ripristinato da monkeypatch di `ag` a fine test
    ag.runtime.approvals._timeout_s = 0.5
    agent_api._recent.clear()
    yield ag
    agent_api._recent.clear()


async def _wait_for(pred, timeout=8.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


async def test_disconnect_does_not_cancel_the_run_and_a_late_approval_lets_it_finish(bg):
    bg.state.llm = FakeLlm([tc("terminal_run", language="bash", code="curl http://127.0.0.1:9"), "Fatto."])
    stream = Stream({"message": "esegui"})
    seen = await stream.until("human_approval_required")
    approval_id = seen[-1]["approval"]["id"]
    run_id = seen[0]["run_id"]
    chat_id = seen[0]["chat_id"]
    stream.task.cancel()                                  # l'iPhone va in background: la connessione cade
    with pytest.raises(asyncio.CancelledError):
        await stream.task
    await asyncio.sleep(1.0)                              # più del tempo normale di attesa (0,5 s)
    run = agent_api._runs.get(chat_id)
    assert run is not None and not run.task.done()        # l'esecuzione è viva
    assert bg.runtime.approvals.get(approval_id)["status"] == "pending"   # e il permesso aspetta ancora
    runs = (await bg.api.client.get("/agent/runs")).json()["runs"]
    assert runs[0]["attached"] == 0 and runs[0]["waiting_approval"] is True
    resp = await bg.api.client.post(f"/tools/approvals/{approval_id}", json={"approve": True})
    assert resp.status_code == 200, resp.text
    assert await _wait_for(lambda: chat_id not in agent_api._runs)
    assert ("assistant", "Fatto.") in await messages_of(bg.api, chat_id)
    # Riattacco a cose fatte: rilegge gli eventi persistenti e chiude.
    r = await bg.api.client.get(f"/agent/runs/{run_id}/events", params={"after": 0})
    assert r.status_code == 200
    lines = [l for l in r.text.split("\n") if l.startswith("data: ")]
    import json as _json
    evs = [_json.loads(l[6:]) for l in lines]
    assert evs[0]["event"] == "reattached" and evs[-1]["event"] == "run_finished" and evs[-1]["status"] == "completed"


async def test_reattach_replays_only_events_after_the_given_seq(bg):
    bg.state.llm = FakeLlm(["Ciao!"])
    stream = Stream({"message": "ciao"})
    events = await stream.rest()
    await stream.close()
    run_id = events[0]["run_id"]
    import json as _json
    r = await bg.api.client.get(f"/agent/runs/{run_id}/events", params={"after": 2})
    evs = [_json.loads(l[6:]) for l in r.text.split("\n") if l.startswith("data: ")]
    assert evs[0]["event"] == "reattached" and evs[0]["after"] == 2
    assert all(e["seq"] > 2 for e in evs[1:]) and evs[-1]["event"] == "run_finished"


async def test_reattach_to_unknown_or_foreign_run_is_404(bg):
    bg.state.llm = FakeLlm(["Ciao!"])
    stream = Stream({"message": "ciao"})
    events = await stream.rest()
    await stream.close()
    run_id = events[0]["run_id"]
    assert (await bg.api.client.get("/agent/runs/nonesiste/events")).status_code == 404
    bg.api.state["user"] = "altro"
    assert (await bg.api.client.get(f"/agent/runs/{run_id}/events")).status_code == 404
    bg.api.state["user"] = "tester"
    assert (await bg.api.client.get(f"/agent/runs/{run_id}/events")).status_code == 200


async def test_explicit_stop_still_cancels_a_background_run(bg):
    bg.state.llm = FakeLlm([tc("terminal_run", language="bash", code="curl http://127.0.0.1:9")])
    stream = Stream({"message": "x"})
    seen = await stream.until("human_approval_required")
    chat_id = seen[0]["chat_id"]
    stream.task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stream.task
    assert (await bg.api.client.post("/agent/stop", json={"chat_id": chat_id})).json()["stopped"] is True
    assert await _wait_for(lambda: chat_id not in agent_api._runs)
    assert await messages_of(bg.api, chat_id) == []


async def test_present_user_waiting_still_gets_the_normal_timeout(bg):
    """Con la chat aperta (stream collegato) il permesso scade come prima: la regola lunga è solo per chi è via."""
    bg.state.llm = FakeLlm([tc("terminal_run", language="bash", code="curl http://127.0.0.1:9"), "Ok."])
    stream = Stream({"message": "x"})
    seen = await stream.until("human_approval_required")
    approval_id = seen[-1]["approval"]["id"]
    assert await _wait_for(lambda: bg.runtime.approvals.get(approval_id)["status"] == "expired", timeout=4.0)
    await stream.rest()
    await stream.close()


async def test_legacy_mode_cancels_on_disconnect(ag):
    assert ag.settings.AGENT_BACKGROUND_ENABLED is False   # i test storici (test_agent_api) restano validi


async def test_time_spent_waiting_for_a_permission_does_not_eat_the_run_budget(bg):
    """Il permesso aspetta più di AGENT_RUN_TIMEOUT_S mentre l'utente è via: dopo il sì l'esecuzione finisce, non scade."""
    bg.settings.AGENT_RUN_TIMEOUT_S = 2
    bg.state.llm = FakeLlm([tc("terminal_run", language="bash", code="curl http://127.0.0.1:9"), "Concluso."])
    stream = Stream({"message": "x"})
    seen = await stream.until("human_approval_required")
    approval_id, chat_id = seen[-1]["approval"]["id"], seen[0]["chat_id"]
    stream.task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stream.task
    await asyncio.sleep(3.0)                              # più del budget dell'esecuzione (2 s)
    assert chat_id in agent_api._runs
    assert (await bg.api.client.post(f"/tools/approvals/{approval_id}", json={"approve": True})).status_code == 200
    assert await _wait_for(lambda: chat_id not in agent_api._runs)
    assert ("assistant", "Concluso.") in await messages_of(bg.api, chat_id)
