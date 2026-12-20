"""Blocco 11.3 — Web Push: sottoscrizione, isolamento per utente, consegna, pulizia dei dispositivi morti."""
import pytest
from sqlalchemy import select

from app.api import push as push_api
from app.models.database_models import PushSubscription
from app.services import notifier, push as push_svc
from tests.phase2_support import (  # noqa: F401
    api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings,
)

SUB = {"endpoint": "https://push.example/abc123456", "p256dh": "BPkey1234567890", "auth": "authkey1"}


@pytest.fixture
def push_on(api, test_settings, tmp_path, monkeypatch):
    test_settings.PUSH_ENABLED = True
    test_settings.VAPID_KEY_FILE = str(tmp_path / "vapid.pem")
    monkeypatch.setattr(push_api, "get_settings", lambda: test_settings)
    return api


async def _rows(api):
    async with api.factory() as s:
        return (await s.execute(select(PushSubscription))).scalars().all()


async def test_public_key_is_stable_and_well_formed(push_on):
    a = (await push_on.client.get("/push/public-key")).json()["public_key"]
    b = (await push_on.client.get("/push/public-key")).json()["public_key"]
    assert a == b and len(a) == 87 and "=" not in a            # punto non compresso P-256, base64url
    assert (await push_on.client.get("/push/public-key")).status_code == 200


async def test_disabled_push_answers_503(api, test_settings, monkeypatch):
    test_settings.PUSH_ENABLED = False
    monkeypatch.setattr(push_api, "get_settings", lambda: test_settings)
    assert (await api.client.get("/push/public-key")).status_code == 503
    assert (await api.client.post("/push/subscribe", json=SUB)).status_code == 503


async def test_subscribe_twice_keeps_one_row_and_unsubscribe_removes_it(push_on):
    assert (await push_on.client.post("/push/subscribe", json={**SUB, "label": "iPhone"})).json() == {"subscribed": True}
    await push_on.client.post("/push/subscribe", json=SUB)
    assert len(await _rows(push_on)) == 1
    st = (await push_on.client.get("/push/status")).json()
    assert st["enabled"] and len(st["devices"]) == 1 and st["devices"][0]["label"] == "iPhone"
    assert (await push_on.client.post("/push/unsubscribe", json={"endpoint": SUB["endpoint"]})).json() == {"removed": 1}
    assert await _rows(push_on) == []


async def test_users_cannot_see_or_remove_each_others_devices(push_on):
    await push_on.client.post("/push/subscribe", json=SUB)
    push_on.state["user"] = "altro"
    assert (await push_on.client.get("/push/status")).json()["devices"] == []
    assert (await push_on.client.post("/push/unsubscribe", json={"endpoint": SUB["endpoint"]})).json() == {"removed": 0}
    assert len(await _rows(push_on)) == 1


async def test_device_limit(push_on, monkeypatch):
    monkeypatch.setattr(push_api, "MAX_DEVICES", 2)
    for i in range(2):
        assert (await push_on.client.post("/push/subscribe", json={**SUB, "endpoint": f"https://push.example/dev{i}xxxxx"})).status_code == 200
    r = await push_on.client.post("/push/subscribe", json={**SUB, "endpoint": "https://push.example/dev3xxxxx"})
    assert r.status_code == 409
    # lo stesso dispositivo già registrato si può sempre aggiornare
    assert (await push_on.client.post("/push/subscribe", json={**SUB, "endpoint": "https://push.example/dev0xxxxx"})).status_code == 200


async def test_deliver_only_to_the_owner_and_cleans_dead_ones(push_on, test_settings):
    await push_on.client.post("/push/subscribe", json={**SUB, "endpoint": "https://push.example/okxxxxxxx"})
    await push_on.client.post("/push/subscribe", json={**SUB, "endpoint": "https://push.example/deadxxxxx"})
    push_on.state["user"] = "altro"
    await push_on.client.post("/push/subscribe", json={**SUB, "endpoint": "https://push.example/otherxxxx"})
    sent = []

    def sender(settings, sub, payload):
        sent.append((sub["endpoint"], payload))
        return 410 if "dead" in sub["endpoint"] else 201

    note = notifier.Notification("tester", notifier.KIND_DONE, "Fatto", "Ho finito.", "c1", tag="c1")
    n = await push_svc.deliver(test_settings, push_on.factory, note, sender=sender)
    assert n == 1 and sorted(e for e, _ in sent) == ["https://push.example/deadxxxxx", "https://push.example/okxxxxxxx"]
    assert '"chat_id": "c1"' in sent[0][1]
    left = sorted(r.endpoint for r in await _rows(push_on))
    assert left == ["https://push.example/okxxxxxxx", "https://push.example/otherxxxx"]          # il morto è sparito, quello dell'altro è intatto
    ok = [r for r in await _rows(push_on) if r.endpoint.endswith("okxxxxxxx")][0]
    assert ok.last_ok_at is not None


async def test_transient_error_keeps_the_device(push_on, test_settings):
    await push_on.client.post("/push/subscribe", json=SUB)
    note = notifier.Notification("tester", notifier.KIND_DONE, "t", "b")
    assert await push_svc.deliver(test_settings, push_on.factory, note, sender=lambda *a: 500) == 0
    assert len(await _rows(push_on)) == 1


async def test_no_devices_means_no_send(push_on, test_settings):
    called = []
    note = notifier.Notification("tester", notifier.KIND_DONE, "t", "b")
    assert await push_svc.deliver(test_settings, push_on.factory, note, sender=lambda *a: called.append(1) or 201) == 0
    assert called == []


async def test_test_endpoint_uses_the_real_channel(push_on, monkeypatch):
    seen = []

    async def fake_deliver(settings, factory, note, **kw):
        seen.append(note)
        return 1

    monkeypatch.setattr(push_svc, "deliver", fake_deliver)
    r = await push_on.client.post("/push/test")
    assert r.json() == {"delivered": 1} and seen[0].username == "tester" and seen[0].kind == "test"


def test_real_webpush_encrypts_and_signs_without_network(test_settings, tmp_path, monkeypatch):
    """Usa pywebpush DAVVERO (cifratura + firma VAPID) con le chiavi di un «telefono» finto; la rete è sostituita."""
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    test_settings.VAPID_KEY_FILE = str(tmp_path / "v.pem")
    phone = ec.generate_private_key(ec.SECP256R1())
    raw = phone.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    sub = {"endpoint": "https://push.example/real", "p256dh": b64(raw), "auth": b64(b"0123456789abcdef")}
    posted = {}

    class Resp:
        status_code = 201
        ok = True
        text = ""
        headers: dict = {}

    def fake_post(url, data=None, headers=None, timeout=None, **kw):
        posted.update(url=url, headers=headers, body=data)
        return Resp()

    import requests
    monkeypatch.setattr(requests, "post", fake_post)
    assert push_svc._send_blocking(test_settings, sub, '{"title":"x"}') == 201
    assert posted["url"] == sub["endpoint"] and posted["headers"]["content-encoding"] == "aes128gcm"
    assert posted["headers"]["authorization"].startswith("vapid ") and b'"title"' not in posted["body"]   # cifrato


def test_subject_problem_flags_localhost_and_accepts_real_domains(test_settings):
    for bad in ("mailto:jarvis@localhost", "mailto:x@casa.local", "localhost"):
        test_settings.VAPID_SUBJECT = bad
        assert push_svc.subject_problem(test_settings), bad
    for good in ("mailto:giovanni@example.com", "https://example.com/contatto"):
        test_settings.VAPID_SUBJECT = good
        assert push_svc.subject_problem(test_settings) is None, good


async def test_test_endpoint_returns_hint_when_nothing_delivered_and_subject_bad(push_on, test_settings, monkeypatch):
    async def none(*a, **k): return 0
    monkeypatch.setattr(push_svc, "deliver", none)
    test_settings.VAPID_SUBJECT = "mailto:jarvis@localhost"
    assert "VAPID_SUBJECT" in (await push_on.client.post("/push/test")).json()["hint"]
    test_settings.VAPID_SUBJECT = "mailto:me@example.com"
    assert "hint" not in (await push_on.client.post("/push/test")).json()
