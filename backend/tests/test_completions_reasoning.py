"""POST /chat/completions con modelli reasoning: il pensiero non entra in `content` né nel database."""
import json

import httpx
import pytest
from sqlalchemy import select

from app.models import database_models as dm
from tests.phase2_support import (  # noqa: F401
    api, db_engine, fake_embedder, parse_sse, qdrant_store, session_factory, test_settings,
)

pytestmark = pytest.mark.asyncio

REAL_CLIENT = httpx.AsyncClient


class OmniRoute:
    """OmniRoute finto che risponde con delta arbitrari (content / reasoning_content)."""

    def __init__(self):
        self.deltas: list[dict] = []
        self.raw: list[dict] | None = None      # chunk completi (per finish_reason); se None si usano i delta
        self.send_done = True
        self.streams: list[dict] = []
        self.title = "Titolo di prova"
        self.retries: list[dict] = []                 # secondi tentativi senza streaming (dopo una risposta vuota)
        self.retry_message: dict = {"content": ""}
        self.retry_status = 200

    def handler(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        if payload.get("stream") is False:
            if payload.get("model") == "jarvis-worker":          # auto-naming del titolo
                return httpx.Response(200, json={"choices": [{"message": {"content": self.title}}]})
            self.retries.append(payload)
            if self.retry_status != 200:
                return httpx.Response(self.retry_status, text="boom")
            return httpx.Response(200, json={"choices": [{"message": self.retry_message, "finish_reason": "stop"}]})
        self.streams.append(payload)
        chunks = self.raw if self.raw is not None else [{"choices": [{"delta": d}]} for d in self.deltas]
        body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
        return httpx.Response(200, content=(body + ("data: [DONE]\n\n" if self.send_done else "")).encode(),
                              headers={"content-type": "text/event-stream"})


@pytest.fixture
def omni(monkeypatch, test_settings):
    from app.api import completions

    fake = OmniRoute()
    monkeypatch.setattr(completions, "get_settings", lambda: test_settings)
    monkeypatch.setattr(
        completions.httpx, "AsyncClient",
        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(fake.handler), **{k: v for k, v in kw.items() if k != "transport"}),
    )
    return fake


def sse_events(text):
    return [json.loads(b[len("data: "):]) for b in text.split("\n\n") if b.startswith("data: ") and b != "data: [DONE]"]


async def ask(api, text="ciao", chat_id=None):
    body = {"chat_id": chat_id, "model": "auto", "messages": [{"role": "user", "content": text}]}
    resp = await api.client.post("/chat/completions", json=body)
    assert resp.status_code == 200
    return resp.text, sse_events(resp.text)


def answer_of(events):
    return "".join(e["choices"][0]["delta"].get("content", "") for e in events if "choices" in e)


def reasoning_of(events):
    return "".join(e["content"] for e in events if e.get("event") == "reasoning")


async def stored_assistant(api, events):
    chat_id = next(e["chat_id"] for e in events if e.get("event") == "session_ready")
    async with api.factory() as s:
        rows = (await s.execute(select(dm.ChatMessage).where(dm.ChatMessage.chat_id == chat_id))).scalars().all()
    return [r for r in rows if r.role == "assistant"]


async def test_reasoning_content_field_becomes_an_event_and_the_answer_stays_clean(api, omni):
    omni.deltas = [{"role": "assistant", "content": ""},
                   {"reasoning_content": "Okay, l'utente vuole una tabella. "},
                   {"reasoning_content": "Uso il Markdown.", "content": ""},
                   {"content": "| a | b |\n"}, {"content": "|---|---|"}]
    raw, events = await ask(api, "generami una tabella")
    assert reasoning_of(events) == "Okay, l'utente vuole una tabella. Uso il Markdown."
    assert answer_of(events) == "| a | b |\n|---|---|"
    assert "reasoning_content" not in raw
    [msg] = await stored_assistant(api, events)
    assert msg.content == "| a | b |\n|---|---|"


async def test_think_tags_in_content_do_not_reach_chat_or_database(api, omni):
    omni.deltas = [{"content": "<thi"}, {"content": "nk>Okay, devo "}, {"content": "scegliere un argomento.</th"},
                   {"content": "ink>\n\nEcco "}, {"content": "il pensiero ragionato."}]
    raw, events = await ask(api)
    assert reasoning_of(events) == "Okay, devo scegliere un argomento."
    assert answer_of(events) == "Ecco il pensiero ragionato."
    assert "<think>" not in raw and "</think>" not in raw
    [msg] = await stored_assistant(api, events)
    assert msg.content == "Ecco il pensiero ragionato."


async def test_model_that_only_reasons_gets_an_explanatory_message_instead_of_an_empty_one(api, omni):
    omni.deltas = [{"reasoning_content": "Penso, penso, penso…"}]
    _, events = await ask(api)
    assert reasoning_of(events) == "Penso, penso, penso…"
    text = answer_of(events)
    assert "ragionato" in text and "non ha prodotto una risposta" in text
    [msg] = await stored_assistant(api, events)
    assert msg.content == text


async def test_token_limit_reached_while_reasoning_names_the_real_cause(api, omni):
    omni.raw = [{"choices": [{"delta": {"reasoning_content": "Penso a lungo…"}}]},
                {"choices": [{"delta": {}, "finish_reason": "length"}]}]
    _, events = await ask(api)
    text = answer_of(events)
    assert "limite di token" in text and "length" in text and "max_tokens" in text


async def test_connection_closed_midway_without_done_names_the_real_cause(api, omni):
    omni.raw = [{"choices": [{"delta": {"reasoning_content": "Penso…"}}]}]
    omni.send_done = False
    _, events = await ask(api)
    text = answer_of(events)
    assert "connessione con OmniRoute si è chiusa" in text and "ragionando" in text
    [msg] = await stored_assistant(api, events)
    assert msg.content == text


async def test_empty_answer_is_logged_with_diagnostics(api, omni, caplog):
    import logging
    omni.raw = [{"choices": [{"delta": {"reasoning_content": "abc"}}]},
                {"choices": [{"delta": {}, "finish_reason": "length"}]}]
    with caplog.at_level(logging.WARNING):
        await ask(api)
    log = " ".join(r.getMessage() for r in caplog.records)
    assert "finish_reason=length" in log and "caratteri di ragionamento=3" in log
    assert "Ultimi chunk grezzi" in log and '"finish_reason": "length"' in log and "reasoning_content" in log


async def test_completely_empty_stream_says_so(api, omni):
    omni.deltas = []
    _, events = await ask(api)
    assert "nessuna risposta" in answer_of(events)


async def test_plain_models_are_not_affected(api, omni):
    omni.deltas = [{"content": "Il primo giorno "}, {"content": "è il 25."}]
    raw, events = await ask(api)
    assert answer_of(events) == "Il primo giorno è il 25." and reasoning_of(events) == ""
    [msg] = await stored_assistant(api, events)
    assert msg.content == "Il primo giorno è il 25."


async def test_old_messages_saved_with_thinking_are_cleaned_before_going_back_to_the_model(api, omni):
    async with api.factory() as s:
        user = (await s.execute(select(dm.User).where(dm.User.username == "tester"))).scalars().one()
        chat = dm.ChatSession(user_id=user.id, title="Vecchia")
        s.add(chat)
        await s.flush()
        s.add(dm.ChatMessage(chat_id=chat.id, role="user", content="domanda", created_at=dm._utcnow().replace(microsecond=1)))
        s.add(dm.ChatMessage(chat_id=chat.id, role="assistant", content="<think>vecchio pensiero</think>risposta vecchia",
                             created_at=dm._utcnow().replace(microsecond=2)))
        await s.commit()
        chat_id = chat.id
    omni.deltas = [{"content": "ok"}]
    await ask(api, "nuova domanda", chat_id=chat_id)
    sent = omni.streams[0]["messages"]
    assert any(m["role"] == "assistant" and m["content"] == "risposta vecchia" for m in sent)
    assert not any("vecchio pensiero" in m["content"] for m in sent)


async def test_auto_naming_title_is_cleaned_from_thinking(api, omni):
    omni.title = "<think>Devo trovare un titolo</think>Tabella Markdown"
    omni.deltas = [{"content": "ok"}]
    _, events = await ask(api, "generami una tabella")
    chat_id = next(e["chat_id"] for e in events if e.get("event") == "session_ready")
    async with api.factory() as s:
        chat = (await s.execute(select(dm.ChatSession).where(dm.ChatSession.id == chat_id))).scalars().one()
    assert chat.title == "Tabella Markdown"


async def test_max_tokens_is_sent_to_the_provider_by_default(api, omni):
    omni.deltas = [{"content": "ok"}]
    await ask(api)
    assert omni.streams[0]["max_tokens"] == api.settings.CHAT_MAX_TOKENS == 8192


async def test_max_tokens_zero_means_no_limit_is_sent(api, omni, test_settings):
    test_settings.CHAT_MAX_TOKENS = 0
    omni.deltas = [{"content": "ok"}]
    await ask(api)
    assert "max_tokens" not in omni.streams[0]


def test_negative_chat_max_tokens_is_rejected():
    from pydantic import ValidationError
    from app.core.config import Settings
    with pytest.raises(ValidationError):
        Settings(CHAT_MAX_TOKENS=-1)


# ---------------------------------------------------------------------------
# Recupero delle risposte vuote
# ---------------------------------------------------------------------------
STOP_ONLY_REASONING = [{"choices": [{"delta": {"reasoning_content": "Il ragionamento completo."}}]},
                       {"choices": [{"delta": {}, "finish_reason": "stop"}]}]


async def test_empty_stream_is_retried_without_streaming_and_the_answer_is_recovered(api, omni):
    omni.raw = STOP_ONLY_REASONING
    omni.retry_message = {"content": "Ecco la tabella.", "reasoning_content": "ignorato: già visto"}
    _, events = await ask(api, "generami una tabella")
    assert answer_of(events) == "Ecco la tabella."
    assert reasoning_of(events) == "Il ragionamento completo."          # quello dello stream, senza duplicati
    [retry] = omni.retries
    assert retry["model"] == "auto" and retry["stream"] is False and retry["messages"][-1]["content"] == "generami una tabella"
    [msg] = await stored_assistant(api, events)
    assert msg.content == "Ecco la tabella."


async def test_retry_answer_is_cleaned_from_think_tags_and_brings_its_reasoning(api, omni):
    omni.deltas = []
    omni.retry_message = {"content": "<think>penso</think>\n\nRisposta pulita"}
    raw, events = await ask(api)
    assert answer_of(events) == "Risposta pulita" and reasoning_of(events) == "penso"
    assert "<think>" not in raw
    assert raw.rstrip().endswith("data: [DONE]")                          # lo stream si chiude correttamente


async def test_if_the_retry_is_also_empty_the_reasoning_is_shown_as_the_answer(api, omni):
    omni.raw = STOP_ONLY_REASONING
    _, events = await ask(api)
    text = answer_of(events)
    assert text.startswith("ℹ️ Il modello ha ragionato ma non ha restituito una risposta finale")
    assert text.endswith("Il ragionamento completo.")
    assert len(omni.retries) == 1                                            # un solo tentativo, mai a catena
    [msg] = await stored_assistant(api, events)
    assert msg.content == text


async def test_a_failing_retry_never_breaks_the_stream(api, omni):
    omni.raw = STOP_ONLY_REASONING
    omni.retry_status = 500
    _, events = await ask(api)
    assert "Il ragionamento completo." in answer_of(events)
    omni.raw = [{"choices": [{"delta": {"reasoning_content": "Penso…"}}]}]   # senza `stop`: nessun ripiego, solo la spiegazione
    _, events = await ask(api)
    assert "non ha prodotto una risposta" in answer_of(events)


async def test_length_is_not_retried_because_the_same_request_would_end_the_same_way(api, omni):
    omni.raw = [{"choices": [{"delta": {"reasoning_content": "Penso a lungo…"}}]},
                {"choices": [{"delta": {}, "finish_reason": "length"}]}]
    await ask(api)
    assert omni.retries == []


async def test_a_normal_answer_is_never_retried(api, omni):
    omni.deltas = [{"content": "Tutto a posto."}]
    await ask(api)
    assert omni.retries == []


async def test_jarvis_own_notices_are_not_sent_back_to_the_model(api, omni):
    omni.raw = STOP_ONLY_REASONING                       # primo turno: finisce con l'avviso ℹ️ (retry vuoto)
    _, events = await ask(api, "prima domanda")
    chat_id = next(e["chat_id"] for e in events if e.get("event") == "session_ready")
    omni.raw = None
    omni.deltas = [{"content": "ok"}]
    await ask(api, "seconda domanda", chat_id=chat_id)
    sent = omni.streams[-1]["messages"]
    contents = " ".join(m["content"] for m in sent)
    assert "seconda domanda" in contents
    assert "prima domanda" not in contents and "ℹ️" not in contents and "Il ragionamento completo." not in contents
