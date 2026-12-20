"""Immagini inviate direttamente al modello della chat (Fase 4): app/services/chat_images.py e POST /chat/completions."""
import base64
import io
import json

import pytest
from PIL import Image
from sqlalchemy import select

from app.models import database_models as dm
from app.services import chat_images
from app.services.chat_images import ChatImageError
from tests.phase2_support import (  # noqa: F401
    api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings,
)
from tests.test_completions_context import (  # noqa: F401
    OmniRoute, ask, events, make_chat, omni, parse_sse_lenient, stored,
)

pytestmark = pytest.mark.asyncio


# ------------------------------------------------------------------ helpers


def data_url(img: Image.Image | None = None, fmt: str = "PNG", mime: str | None = None) -> str:
    img = img or Image.new("RGB", (64, 48), (200, 30, 30))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    mime = mime or f"image/{'jpeg' if fmt == 'JPEG' else fmt.lower()}"
    return f"data:{mime};base64," + base64.b64encode(buf.getvalue()).decode()


def decode(url: str) -> Image.Image:
    assert url.startswith("data:image/jpeg;base64,")
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))


@pytest.fixture
def cfg(test_settings):
    return test_settings


# ------------------------------------------------------------------ normalize_images


def test_normalize_reencodes_to_a_bounded_jpeg(cfg):
    big = Image.new("RGB", (4000, 1000), (10, 120, 200))
    [out] = chat_images.normalize_images([data_url(big)], cfg)
    img = decode(out)
    assert img.format == "JPEG" and max(img.size) == cfg.CHAT_IMAGE_MAX_SIDE == 1280


def test_normalize_accepts_png_jpeg_webp_and_flattens_transparency(cfg):
    transparent = Image.new("RGBA", (50, 50), (0, 0, 0, 0))
    urls = [data_url(), data_url(fmt="JPEG"), data_url(fmt="WEBP"), data_url(transparent)]
    out = chat_images.normalize_images(urls, cfg)
    assert len(out) == 4 and all(decode(u).mode == "RGB" for u in out)
    assert decode(out[3]).getpixel((5, 5))[0] > 240  # sfondo bianco, non nero


def test_normalize_drops_metadata(cfg):
    img = Image.new("RGB", (40, 40), "blue")
    exif = Image.Exif()
    exif[0x010F] = "FotoCamera Inc."      # Make
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    assert b"FotoCamera" in buf.getvalue()
    [out] = chat_images.normalize_images([url], cfg)
    assert b"FotoCamera" not in base64.b64decode(out.split(",", 1)[1])


def test_normalize_respects_exif_orientation(cfg):
    img = Image.new("RGB", (100, 40), "white")
    exif = Image.Exif()
    exif[0x0112] = 6                     # ruotata di 90° in senso orario
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    [out] = chat_images.normalize_images([url], cfg)
    assert decode(out).size == (40, 100)


@pytest.mark.parametrize("bad, needle", [
    ("data:image/gif;base64,R0lGODlhAQABAAAAACw=", "formato non supportato"),
    ("data:text/plain;base64,aGVsbG8=", "formato non supportato"),
    ("http://example.com/a.png", "formato non supportato"),
    ("data:image/png;base64,@@@non-base64@@@", "formato non supportato"),
    ("data:image/png;base64,aGVsbG8gbm9uIHNvbm8gdW4naW1tYWdpbmU=", "non è un'immagine valida"),
])
def test_normalize_rejects_bad_input_with_a_clear_message(cfg, bad, needle):
    with pytest.raises(ChatImageError, match=needle):
        chat_images.normalize_images([bad], cfg)


def test_normalize_rejects_broken_base64_padding(cfg):
    with pytest.raises(ChatImageError, match="non validi"):
        chat_images.normalize_images(["data:image/png;base64,AAAAA"], cfg)


def test_normalize_names_the_offending_image(cfg):
    with pytest.raises(ChatImageError, match="Immagine 2"):
        chat_images.normalize_images([data_url(), "data:image/png;base64,aGVsbG8="], cfg)


def test_normalize_enforces_count_and_size_limits(cfg, monkeypatch):
    with pytest.raises(ChatImageError, match="Al massimo 4 immagini"):
        chat_images.normalize_images([data_url()] * 5, cfg)
    monkeypatch.setattr(cfg, "CHAT_IMAGE_MAX_BYTES", 1024)
    noisy = Image.effect_noise((200, 200), 80).convert("RGB")
    with pytest.raises(ChatImageError, match="troppo pesante"):
        chat_images.normalize_images([data_url(noisy)], cfg)


# ------------------------------------------------------------------ salvataggio e cronologia


def test_dump_and_load_roundtrip_and_garbage():
    urls = ["data:image/jpeg;base64,AAAA", "data:image/jpeg;base64,BBBB"]
    assert chat_images.load_images(chat_images.dump_images(urls)) == urls
    assert chat_images.dump_images([]) is None and chat_images.dump_images(None) is None
    for raw in (None, "", "{rovinato", '{"a": 1}', '["non un data uri", 5]'):
        assert chat_images.load_images(raw) is None
    assert chat_images.load_images('["data:image/jpeg;base64,AAAA", 5, "x"]') == ["data:image/jpeg;base64,AAAA"]


class Row:
    def __init__(self, id, role="user", images=None, image_model=None):
        self.id, self.role, self.images, self.image_model = id, role, images, image_model


def test_history_image_ids_rules():
    rows = [Row("a", images="[1]", image_model="m1"), Row("b", role="assistant", images="[1]", image_model="m1"),
            Row("c", images="[1]", image_model="m1"), Row("d"), Row("e", images="[1]", image_model="m2")]
    assert chat_images.history_image_ids(rows, "m1", 1) == set()          # l'ultimo con immagini è "e" (altro modello)
    assert chat_images.history_image_ids(rows, "m2", 1) == {"e"}
    assert chat_images.history_image_ids(rows, "m1", 2) == {"c"}          # ultimi due: c ed e; solo c è di m1
    assert chat_images.history_image_ids(rows, "m1", 3) == {"a", "c"}
    assert chat_images.history_image_ids(rows, "m1", 0) == set()
    assert chat_images.history_image_ids(rows, "", 5) == set()
    assert chat_images.history_image_ids([Row("x", images="[1]")], "m1", 5) == set()   # modello non registrato


def test_to_model_messages_builds_multimodal_content_without_leaking_keys():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "guarda", "images": ["data:image/jpeg;base64,AAAA", "data:image/jpeg;base64,BBBB"]},
        {"role": "assistant", "content": "ok", "images": []},
        {"role": "user", "content": "e ora?", "sources": None},
    ]
    out = chat_images.to_model_messages(msgs)
    assert out[0] == {"role": "system", "content": "sys"}
    assert out[1] == {"role": "user", "content": [
        {"type": "text", "text": "guarda"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,BBBB"}},
    ]}
    assert out[2] == {"role": "assistant", "content": "ok"} and "images" not in out[3]
    assert "images" in msgs[1]            # l'input non viene modificato


# ------------------------------------------------------------------ POST /chat/completions


async def test_image_travels_with_the_question_to_the_chosen_model(api, omni):
    sse = await ask(api, "Che colore è?", model="jarvis-vision-router", images=[data_url()])
    assert events(sse, "session_ready")
    payload = omni.streams[0]
    assert payload["model"] == "jarvis-vision-router"
    last = payload["messages"][-1]
    assert last["role"] == "user" and isinstance(last["content"], list)
    assert last["content"][0] == {"type": "text", "text": "Che colore è?"}
    assert last["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert isinstance(payload["messages"][0]["content"], str)            # il prompt di sistema resta testo


async def test_the_image_is_saved_and_returned_by_the_chat_history(api, omni):
    sse = await ask(api, "Che colore è?", model="gpt-vision", images=[data_url()])
    chat_id = events(sse, "session_ready")[0]["chat_id"]
    rows = await stored(api, chat_id)
    user = next(r for r in rows if r.role == "user")
    assistant = next(r for r in rows if r.role == "assistant")
    assert user.image_model == "gpt-vision" and len(chat_images.load_images(user.images)) == 1
    assert assistant.images is None and assistant.image_model is None
    detail = (await api.client.get(f"/chats/{chat_id}")).json()
    shown = [m for m in detail["messages"] if m["role"] == "user"][0]
    assert shown["images"][0].startswith("data:image/jpeg;base64,")
    assert [m["images"] for m in detail["messages"] if m["role"] == "assistant"] == [None]


async def test_image_without_text_asks_for_a_description(api, omni):
    sse = await ask(api, "", images=[data_url()])
    last = omni.streams[0]["messages"][-1]["content"]
    assert last[0]["text"] == chat_images.IMAGE_ONLY_PROMPT
    rows = await stored(api, events(sse, "session_ready")[0]["chat_id"])
    assert next(r for r in rows if r.role == "user").content == chat_images.IMAGE_ONLY_PROMPT


async def test_text_only_requests_are_unchanged(api, omni):
    sse = await ask(api, "ciao")
    assert omni.streams[0]["messages"][-1] == {"role": "user", "content": "ciao"}
    rows = await stored(api, events(sse, "session_ready")[0]["chat_id"])
    assert all(r.images is None and r.image_model is None for r in rows)


async def test_follow_up_with_the_same_model_still_shows_the_image(api, omni):
    sse = await ask(api, "Che colore è?", model="vis", images=[data_url()])
    chat_id = events(sse, "session_ready")[0]["chat_id"]
    await ask(api, "E la forma?", chat_id=chat_id, model="vis")
    sent = omni.streams[1]["messages"]
    earlier = next(m for m in sent if m["role"] == "user" and isinstance(m["content"], list))
    assert earlier["content"][0]["text"] == "Che colore è?" and earlier["content"][1]["type"] == "image_url"
    assert sent[-1] == {"role": "user", "content": "E la forma?"}


async def test_follow_up_with_another_model_never_gets_the_image(api, omni):
    sse = await ask(api, "Che colore è?", model="vis", images=[data_url()])
    chat_id = events(sse, "session_ready")[0]["chat_id"]
    await ask(api, "E la forma?", chat_id=chat_id, model="solo-testo")
    sent = omni.streams[1]["messages"]
    assert all(isinstance(m["content"], str) for m in sent)
    old = next(m for m in sent if m["content"].startswith("Che colore è?"))
    assert chat_images.HIDDEN_IMAGE_NOTE in old["content"]      # il modello sa che c'era un allegato, non lo vede


async def test_history_images_can_be_turned_off(api, omni):
    api.settings.CHAT_IMAGE_HISTORY = 0
    sse = await ask(api, "Che colore è?", model="vis", images=[data_url()])
    chat_id = events(sse, "session_ready")[0]["chat_id"]
    await ask(api, "E la forma?", chat_id=chat_id, model="vis")
    assert all(isinstance(m["content"], str) for m in omni.streams[1]["messages"])


async def test_only_the_most_recent_image_message_is_resent(api, omni):
    sse = await ask(api, "Prima foto", model="vis", images=[data_url()])
    chat_id = events(sse, "session_ready")[0]["chat_id"]
    await ask(api, "Seconda foto", chat_id=chat_id, model="vis", images=[data_url(Image.new("RGB", (30, 30), "green"))])
    await ask(api, "Domanda finale", chat_id=chat_id, model="vis")
    sent = omni.streams[2]["messages"]
    with_images = [m for m in sent if isinstance(m["content"], list)]
    assert [m["content"][0]["text"] for m in with_images] == ["Seconda foto"]
    first = next(m for m in sent if isinstance(m["content"], str) and m["content"].startswith("Prima foto"))
    assert chat_images.HIDDEN_IMAGE_NOTE in first["content"]


@pytest.mark.parametrize("images, needle", [
    (["data:image/gif;base64,R0lGODlhAQABAAAAACw="], "formato non supportato"),
    (["data:image/png;base64,aGVsbG8="], "non è un'immagine valida"),
])
async def test_invalid_images_are_rejected_before_anything_is_created(api, omni, images, needle):
    resp = await api.client.post("/chat/completions", json={
        "model": "auto", "messages": [{"role": "user", "content": "guarda"}], "images": images})
    assert resp.status_code == 422 and needle in resp.json()["message"]
    assert omni.streams == []
    assert (await api.client.get("/chats")).json() == []          # nessuna chat orfana


async def test_too_many_images_is_a_422(api, omni):
    resp = await api.client.post("/chat/completions", json={
        "model": "auto", "messages": [{"role": "user", "content": "guarda"}], "images": [data_url()] * 5})
    assert resp.status_code == 422 and "Al massimo 4" in resp.json()["message"]


async def test_images_need_a_user_message(api, omni):
    resp = await api.client.post("/chat/completions", json={
        "model": "auto", "messages": [{"role": "assistant", "content": "ciao"}], "images": [data_url()]})
    assert resp.status_code == 422 and "messaggio dell'utente" in resp.json()["message"]
    assert omni.streams == []


async def test_provider_error_with_an_image_suggests_a_vision_model(api, omni):
    omni.status = 400
    sse = await ask(api, "Che colore è?", model="solo-testo", images=[data_url()])
    text = "".join(c["choices"][0]["delta"]["content"] for c in sse if "choices" in c)
    assert "status `400`" in text and "`solo-testo`" in text and "jarvis-vision-router" in text


async def test_provider_error_without_images_has_no_vision_hint(api, omni):
    omni.status = 400
    sse = await ask(api, "ciao")
    text = "".join(c["choices"][0]["delta"]["content"] for c in sse if "choices" in c)
    assert "status `400`" in text and "visione" not in text


async def test_a_failed_image_turn_is_not_replayed_to_the_model(api, omni):
    omni.status = 400
    sse = await ask(api, "Che colore è?", model="vis", images=[data_url()])
    chat_id = events(sse, "session_ready")[0]["chat_id"]
    omni.status = 200
    await ask(api, "Riproviamo, ciao", chat_id=chat_id, model="vis")
    sent = omni.streams[1]["messages"]
    assert [m["role"] for m in sent] == ["system", "user"] and sent[-1]["content"] == "Riproviamo, ciao"
