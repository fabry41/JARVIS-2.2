"""Broker delle approvazioni umane (Blocco 5.2)."""
import asyncio

import pytest

from app.services.approvals import (
    APPROVED, CANCELLED, EXPIRED, REJECTED, ApprovalBroker, ApprovalError,
)

pytestmark = pytest.mark.asyncio


def make_broker(**kw):
    kw.setdefault("timeout_s", 5)
    return ApprovalBroker(**kw)


async def ask(broker, **kw):
    base = dict(
        tool="terminal_run", summary="rete", reasons=[{"tag": "network", "message": "curl"}],
        details={"code": "curl x"}, actor="giovanni", chat_id="c1",
    )
    base.update(kw)
    return await broker.request(**base)


async def pending_id(broker):
    for _ in range(100):
        if broker.pending():
            return broker.pending()[0]["id"]
        await asyncio.sleep(0.005)
    raise AssertionError("nessuna richiesta in attesa")


async def test_request_waits_until_the_user_approves():
    broker = make_broker()
    task = asyncio.create_task(ask(broker))
    approval_id = await pending_id(broker)
    assert not task.done()  # finché l'utente non decide non si procede
    assert broker.pending()[0]["status"] == "pending"
    broker.decide(approval_id, True, "giovanni")
    decision = await task
    assert decision.approved is True and decision.status == APPROVED and decision.decided_by == "giovanni"
    assert broker.pending() == []
    assert broker.recent()[0]["status"] == "approved" and broker.recent()[0]["decided_by"] == "giovanni"


async def test_rejection_is_not_an_approval():
    broker = make_broker()
    task = asyncio.create_task(ask(broker))
    broker.decide(await pending_id(broker), False, "giovanni", note="no")
    decision = await task
    assert decision.approved is False and decision.status == REJECTED
    assert broker.recent()[0]["note"] == "no"


async def test_no_answer_means_no():
    broker = make_broker(timeout_s=0.05)
    decision = await ask(broker)
    assert decision.approved is False and decision.status == EXPIRED and decision.decided_by is None
    assert broker.pending() == [] and broker.recent()[0]["status"] == "expired"


async def test_cancelling_the_waiting_call_closes_the_request():
    broker = make_broker()
    task = asyncio.create_task(ask(broker))
    approval_id = await pending_id(broker)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert broker.pending() == []
    assert broker.get(approval_id)["status"] == CANCELLED
    with pytest.raises(ApprovalError) as info:  # una richiesta annullata non si può più approvare
        broker.decide(approval_id, True, "giovanni")
    assert info.value.code == "already_decided"


async def test_decide_unknown_and_twice():
    broker = make_broker()
    with pytest.raises(ApprovalError) as info:
        broker.decide("inesistente", True, "u")
    assert info.value.code == "not_found"
    task = asyncio.create_task(ask(broker))
    approval_id = await pending_id(broker)
    broker.decide(approval_id, False, "u")
    await task
    with pytest.raises(ApprovalError) as info:
        broker.decide(approval_id, True, "u")  # non si può cambiare idea dopo che l'operazione è stata negata
    assert info.value.code == "already_decided"


async def test_late_decision_after_expiry_is_refused_and_does_not_authorise():
    now = [1000.0]
    broker = ApprovalBroker(timeout_s=60, clock=lambda: now[0])
    task = asyncio.create_task(ask(broker))
    approval_id = await pending_id(broker)
    now[0] += 61  # l'orologio supera la scadenza prima che il timer di asyncio scatti
    with pytest.raises(ApprovalError) as info:
        broker.decide(approval_id, True, "giovanni")
    assert info.value.code == "expired"
    decision = await asyncio.wait_for(task, timeout=2)
    assert decision.approved is False and decision.status == EXPIRED


async def test_pending_limit():
    broker = make_broker(max_pending=2)
    tasks = [asyncio.create_task(ask(broker, summary=str(i))) for i in range(2)]
    for _ in range(100):
        if len(broker.pending()) == 2:
            break
        await asyncio.sleep(0.005)
    with pytest.raises(ApprovalError) as info:
        await ask(broker)
    assert info.value.code == "too_many_pending"
    for item in broker.pending():
        broker.decide(item["id"], False, "u")
    await asyncio.gather(*tasks)
    assert (await ask_and_reject(broker)).status == REJECTED  # liberato lo spazio, si può di nuovo


async def ask_and_reject(broker):
    task = asyncio.create_task(ask(broker))
    broker.decide(await pending_id(broker), False, "u")
    return await task


async def test_events_are_emitted_in_order_and_unsubscribe_works():
    broker = make_broker()
    seen = []
    unsubscribe = broker.subscribe(seen.append)
    task = asyncio.create_task(ask(broker))
    approval_id = await pending_id(broker)
    broker.decide(approval_id, True, "u")
    await task
    assert [e["type"] for e in seen] == ["human_approval_required", "approval_resolved"]
    assert seen[0]["approval"]["status"] == "pending" and seen[0]["approval"]["details"]["code"] == "curl x"
    assert seen[1]["approval"]["status"] == "approved" and seen[1]["approval"]["id"] == approval_id
    unsubscribe()
    await ask_and_reject(broker)
    assert len(seen) == 2


async def test_a_faulty_subscriber_cannot_block_or_approve():
    broker = make_broker()

    def broken(event):
        raise RuntimeError("boom")

    broker.subscribe(broken)
    decision = await ask_and_reject(broker)
    assert decision.status == REJECTED  # l'errore dell'ascoltatore non cambia l'esito


async def test_on_created_failure_leaves_nothing_pending():
    broker = make_broker()

    def failing(req):
        raise OSError("audit non scrivibile")

    with pytest.raises(OSError):
        await ask(broker, on_created=failing)
    assert broker.pending() == []
    assert broker.recent()[0]["status"] == CANCELLED


async def test_on_created_runs_before_the_event_is_emitted():
    broker = make_broker()
    order = []
    broker.subscribe(lambda e: order.append(e["type"]))
    task = asyncio.create_task(ask(broker, on_created=lambda req: order.append("audit")))
    broker.decide(await pending_id(broker), False, "u")
    await task
    assert order[:2] == ["audit", "human_approval_required"]  # prima la traccia, poi la notifica all'utente


async def test_history_is_bounded_and_newest_first():
    broker = make_broker()
    for i in range(3):
        task = asyncio.create_task(ask(broker, summary=f"s{i}"))
        broker.decide(await pending_id(broker), i % 2 == 0, "u")
        await task
    assert [r["summary"] for r in broker.recent()] == ["s2", "s1", "s0"]
    assert [r["summary"] for r in broker.recent(limit=1)] == ["s2"]
    assert broker.get("nope") is None
