"""Audio STT/TTS a plugin (Fase 7.7): registro, plugin, provider OmniRoute (rete finta), endpoint, consenso, limiti."""
from __future__ import annotations

import json

import httpx
import pytest
import pytest_asyncio

from app.services import audio as audio_svc
from app.core.config import Settings
from tests.phase2_support import api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings  # noqa: F401

pytestmark = pytest.mark.asyncio
PLUGIN = "tests.audio_fake_plugin:factory"
WAV = b"RIFF....WAVEfmt " + b"\x00" * 64


def settings(**kw) -> Settings:
    return Settings(AUDIO_ENABLED=True, **kw)


# ------------------------------------------------------------------------------------------------ registro e plugin

def test_registry_validates_providers():
    from tests.audio_fake_plugin import EchoProvider

    reg = audio_svc.AudioRegistry()
    reg.register(EchoProvider())
    with pytest.raises(ValueError, match="già un provider"):
        reg.register(EchoProvider())
    bad = EchoProvider()
    bad.name = "Nome Storto!"
    with pytest.raises(ValueError, match="Nome"):
        reg.register(bad)
    nocloud = EchoProvider()
    nocloud.name, nocloud.cloud = "x1", "no"
    with pytest.raises(ValueError, match="cloud"):
        reg.register(nocloud)
    assert reg.names() == ["echo"] and reg.describe() == [{"name": "echo", "cloud": False, "stt": True, "tts": True}]


def test_capability_errors_are_501_and_readable():
    reg = audio_svc.build_registry(settings(AUDIO_PLUGINS=PLUGIN))
    assert reg.tts("echo").name == "echo"
    with pytest.raises(audio_svc.AudioError) as e1:
        reg.tts("solo-stt")
    assert e1.value.status == 501 and "non supporta" in e1.value.message
    with pytest.raises(audio_svc.AudioError) as e2:
        reg.stt("fantasma")
    assert e2.value.status == 501 and "echo" in e2.value.message and "omniroute" in e2.value.message


def test_broken_plugins_never_stop_the_others():
    spec = ",".join([PLUGIN, "tests.audio_fake_plugin:broken", "tests.audio_fake_plugin:bad_shape", "tests.audio_fake_plugin:duplicate",
                     "modulo_che_non_esiste:f", "senza_due_punti", "tests.audio_fake_plugin:non_esiste", " "])
    reg = audio_svc.build_registry(settings(AUDIO_PLUGINS=spec))
    assert reg.names() == ["echo", "omniroute", "solo-stt"]
    ok = {r["plugin"]: r for r in reg.plugin_report}
    assert ok[PLUGIN]["ok"] and ok[PLUGIN]["providers"] == ["echo", "solo-stt"]
    assert "scheda audio assente" in ok["tests.audio_fake_plugin:broken"]["error"]
    assert "transcribe" in ok["tests.audio_fake_plugin:bad_shape"]["error"]
    assert "già un provider" in ok["tests.audio_fake_plugin:duplicate"]["error"]
    assert not ok["modulo_che_non_esiste:f"]["ok"] and "formato atteso" in ok["senza_due_punti"]["error"]
    assert len(reg.plugin_report) == 7  # la voce vuota non conta


def test_upload_validation():
    v = audio_svc.validate_upload
    v("a.wav", "audio/wav", 10, 100)
    v("a.webm", "video/webm;codecs=opus", 10, 100)
    for args, status in ((("a.wav", "audio/wav", 0, 100), 422), (("a.wav", "audio/wav", 101, 100), 413),
                         (("a.exe", "audio/wav", 5, 100), 415), (("a.wav", "text/html", 5, 100), 415), (("a", "audio/wav", 5, 100), 415)):
        with pytest.raises(audio_svc.AudioError) as exc:
            v(*args)
        assert exc.value.status == status, args


# ------------------------------------------------------------------------------------------------ provider OmniRoute

def omni(handler, **kw):
    s = settings(OMNIROUTE_API_KEY="chiave", AUDIO_STT_MODEL="stt-1", AUDIO_TTS_MODEL="tts-1", **kw)
    return audio_svc.OmniRouteAudio(s, client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://gw"))


async def test_omniroute_transcribes_through_the_openai_compatible_endpoint():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["path"], seen["ctype"], seen["body"] = req.url.path, req.headers["content-type"], req.content
        return httpx.Response(200, json={"text": " ciao mondo ", "language": "it", "duration": 2.5})

    out = await omni(handler).transcribe(WAV, "voce.wav", "audio/wav", "it")
    assert out == audio_svc.Transcription(text="ciao mondo", provider="omniroute", language="it", duration_s=2.5)
    assert seen["path"] == "/audio/transcriptions" and seen["ctype"].startswith("multipart/form-data")
    assert b'name="model"' in seen["body"] and b"stt-1" in seen["body"] and b"voce.wav" in seen["body"] and WAV in seen["body"]


async def test_omniroute_speaks_and_reports_gateway_errors_in_plain_words():
    def ok(req):
        body = json.loads(req.content)
        assert req.url.path == "/audio/speech" and body == {"model": "tts-1", "input": "ciao", "voice": "alloy", "response_format": "wav"}
        return httpx.Response(200, content=b"AUDIO")

    out = await omni(ok).synthesize("ciao", None, "wav", None)
    assert out == audio_svc.Speech(audio=b"AUDIO", content_type="audio/wav", provider="omniroute")
    cases = {401: 502, 404: 501, 429: 429, 400: 422, 500: 502}
    for code, expected in cases.items():
        with pytest.raises(audio_svc.AudioError) as exc:
            await omni(lambda r, c=code: httpx.Response(c, text="dettagli interni segreti")).synthesize("x", None, "mp3", None)
        assert exc.value.status == expected and "segreti" not in exc.value.message
    with pytest.raises(audio_svc.AudioError) as denied:
        await omni(lambda r: httpx.Response(403)).synthesize("x", None, "mp3", None)
    assert "chiave" in denied.value.message  # 401/403 hanno un messaggio proprio, non quello generico
    with pytest.raises(audio_svc.AudioError) as empty:
        await omni(lambda r: httpx.Response(200, content=b"")).synthesize("x", None, "mp3", None)
    assert empty.value.status == 502


async def test_omniroute_unconfigured_timeouts_and_garbage():
    unconfigured = audio_svc.OmniRouteAudio(settings())
    for call in (unconfigured.transcribe(WAV, "a.wav", "audio/wav", None), unconfigured.synthesize("x", None, "mp3", None)):
        with pytest.raises(audio_svc.AudioError) as exc:
            await call
        assert exc.value.status == 501 and "AUDIO_" in exc.value.message

    def slow(req):
        raise httpx.ReadTimeout("t", request=req)

    def down(req):
        raise httpx.ConnectError("c", request=req)

    for handler, status in ((slow, 504), (down, 502), (lambda r: httpx.Response(200, text="non json"), 502), (lambda r: httpx.Response(200, json={"x": 1}), 502)):
        with pytest.raises(audio_svc.AudioError) as exc:
            await omni(handler).transcribe(WAV, "a.wav", "audio/wav", None)
        assert exc.value.status == status


# ------------------------------------------------------------------------------------------------ endpoint

@pytest_asyncio.fixture
async def aapi(api, monkeypatch):
    from app.api import audio as audio_api

    cfg = settings(AUDIO_PLUGINS=PLUGIN, AUDIO_STT_PROVIDER="echo", AUDIO_TTS_PROVIDER="echo", AUDIO_MAX_BYTES=2000, AUDIO_TTS_MAX_CHARS=50)
    monkeypatch.setattr(audio_api, "get_settings", lambda: cfg)
    monkeypatch.setattr(audio_api, "_running", 0)
    audio_svc.reset_registry()
    api.cfg = cfg
    yield api
    audio_svc.reset_registry()


def put(api, **over):
    for k, v in over.items():
        setattr(api.cfg, k, v)


def files(name="voce.wav", data=WAV, ctype="audio/wav"):
    return {"file": (name, data, ctype)}


async def test_status_lists_providers_plugins_and_limits(aapi):
    r = await aapi.client.get("/audio/status")
    body = r.json()
    assert r.status_code == 200 and body["enabled"] is True
    assert body["stt"] == {"provider": "echo", "available": True, "cloud": False, "configured": True}
    assert [p["name"] for p in body["providers"]] == ["echo", "omniroute", "solo-stt"]
    assert body["plugins"][0]["ok"] and body["limits"]["max_audio_bytes"] == 2000
    put(aapi, AUDIO_TTS_PROVIDER="solo-stt", AUDIO_STT_PROVIDER="omniroute")
    body = (await aapi.client.get("/audio/status")).json()
    assert body["tts"]["available"] is False and "non supporta" in body["tts"]["reason"]
    assert body["stt"] == {"provider": "omniroute", "available": True, "cloud": True, "configured": False}


async def test_everything_is_off_until_enabled(aapi):
    put(aapi, AUDIO_ENABLED=False)
    assert (await aapi.client.post("/audio/transcriptions", files=files())).status_code == 503
    assert (await aapi.client.post("/audio/speech", json={"text": "ciao"})).status_code == 503


async def test_transcription_with_a_local_plugin(aapi):
    r = await aapi.client.post("/audio/transcriptions", files=files(), data={"language": "it"})
    assert r.status_code == 200
    assert r.json() == {"text": f"{len(WAV)} byte da voce.wav", "language": "it", "duration_s": 1.5, "provider": "echo"}


async def test_transcription_rejects_bad_input_before_calling_any_provider(aapi):
    post = aapi.client.post
    assert (await post("/audio/transcriptions", files=files(data=b""))).status_code == 422
    assert (await post("/audio/transcriptions", files=files(data=b"x" * 2001))).status_code == 413
    assert (await post("/audio/transcriptions", files=files(name="s.exe"))).status_code == 415
    assert (await post("/audio/transcriptions", files=files(), data={"language": "italiano!!"})).status_code == 422
    assert (await post("/audio/transcriptions")).status_code == 422


async def test_filename_is_sanitized(aapi):
    r = await aapi.client.post("/audio/transcriptions", files=files(name="../../etc/pa ss;wd.wav"))
    assert r.status_code == 200 and "/" not in r.json()["text"] and ";" not in r.json()["text"] and " da " in r.json()["text"]


async def test_speech_returns_audio_bytes_without_caching(aapi):
    r = await aapi.client.post("/audio/speech", json={"text": "ciao", "voice": "voce1", "format": "wav"})
    assert r.status_code == 200 and r.content == b"voce1:wav:ciao"
    assert r.headers["content-type"] == "audio/mpeg" and r.headers["x-audio-provider"] == "echo" and r.headers["cache-control"] == "no-store"


async def test_speech_limits_and_validation(aapi):
    post = aapi.client.post
    assert (await post("/audio/speech", json={"text": "x" * 51})).status_code == 413
    assert (await post("/audio/speech", json={"text": ""})).status_code == 422
    assert (await post("/audio/speech", json={"text": "ciao", "format": "exe"})).status_code == 422
    assert (await post("/audio/speech", json={"text": "ciao", "extra": 1})).status_code == 422
    put(aapi, AUDIO_TTS_PROVIDER="solo-stt")
    r = await post("/audio/speech", json={"text": "ciao"})
    assert r.status_code == 501 and "non supporta" in r.json()["message"]


async def test_cloud_providers_need_explicit_consent_and_missing_model_is_501(aapi):
    put(aapi, AUDIO_STT_PROVIDER="omniroute", AUDIO_TTS_PROVIDER="omniroute")
    r = await aapi.client.post("/audio/transcriptions", files=files())
    assert r.status_code == 422 and "consent=true" in r.json()["message"]
    r = await aapi.client.post("/audio/speech", json={"text": "ciao"})
    assert r.status_code == 422 and "consent=true" in r.json()["message"]
    r = await aapi.client.post("/audio/speech", json={"text": "ciao", "consent": True})
    assert r.status_code == 501 and "AUDIO_TTS_MODEL" in r.json()["message"]
    r = await aapi.client.post("/audio/transcriptions", files=files(), data={"consent": "true"})
    assert r.status_code == 501 and "AUDIO_STT_MODEL" in r.json()["message"]


async def test_too_many_concurrent_requests_get_429_and_the_counter_recovers(aapi, monkeypatch):
    from app.api import audio as audio_api

    monkeypatch.setattr(audio_api, "_running", 2)
    assert (await aapi.client.post("/audio/speech", json={"text": "ciao"})).status_code == 429
    monkeypatch.setattr(audio_api, "_running", 0)
    assert (await aapi.client.post("/audio/speech", json={"text": "ciao"})).status_code == 200
    assert audio_api._running == 0
    echo = audio_svc.get_registry(aapi.cfg).get("echo")

    async def fail(*a, **k):
        raise audio_svc.AudioError(504, "lento")

    monkeypatch.setattr(echo, "synthesize", fail)
    r = await aapi.client.post("/audio/speech", json={"text": "ciao"})
    assert r.status_code == 504 and r.json()["message"] == "lento" and audio_api._running == 0


async def test_requires_authentication(aapi):
    from app.main import app
    from app.core.dependencies import require_auth

    app.dependency_overrides.pop(require_auth, None)
    for method, path in (("get", "/audio/status"), ("post", "/audio/speech"), ("post", "/audio/transcriptions")):
        assert (await getattr(aapi.client, method)(path)).status_code in (401, 403)
