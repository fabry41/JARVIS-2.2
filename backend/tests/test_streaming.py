"""Streaming token per token (Blocco 5.5b): filtro dei <tool_call>, client LLM, eventi AG-UI, percorso web."""
import asyncio
import json

import httpx
import pytest

from app.core.config import Settings
from app.services import agui
from app.services.agent import AgentError, LlmReply, OmniRouteLlm
from app.services.streaming import ToolCallGate
from tests.test_agent_api import (  # noqa: F401
    Stream, ag, api, db_engine, fake_embedder, kinds, messages_of, qdrant_store, run_to_end, session_factory, tc,
    test_settings,
)
from tests.test_auto_chat import au, auto, route_event  # noqa: F401


# ------------------------------------------------------------------------------------------------ filtro

def feed_all(chunks):
    gate = ToolCallGate()
    return [gate.feed(c) for c in chunks], gate


def test_testo_normale_passa_subito():
    out, gate = feed_all(["Ciao ", "mondo", "!"])
    assert out == ["Ciao ", "mondo", "!"] and gate.emitted == "Ciao mondo!" and not gate.blocked


def test_il_blocco_di_chiamata_non_esce_mai_comunque_sia_spezzato():
    text = 'Controllo la cartella.\n<tool_call>{"name":"fs_list_dir","arguments":{"path":"/x"}}</tool_call>'
    for size in (1, 2, 3, 5, 7, 50):
        chunks = [text[i:i + size] for i in range(0, len(text), size)]
        out, gate = feed_all(chunks)
        shown = "".join(out)
        assert shown == "Controllo la cartella.\n", (size, shown)
        assert gate.blocked and "tool_call" not in shown and "{" not in shown


@pytest.mark.parametrize("tag", ["<tool-call>", "< tool_call >", "<TOOL_CALL>", "<function_call>", "<toolcall>"])
def test_varianti_del_tag_sono_bloccate(tag):
    out, gate = feed_all(["Ok ", tag[:3], tag[3:], '{"name":"a"}'])
    assert "".join(out) == "Ok " and gate.blocked


def test_un_minore_che_non_e_un_tag_viene_rilasciato():
    out, gate = feed_all(["se a ", "<", " b allora ", "<", "t", "ranquillo"])
    assert "".join(out) == "se a < b allora <tranquillo" and not gate.blocked


def test_un_prefisso_lungo_non_e_un_tag():
    text = "<" + " " * 300
    out, gate = feed_all([text])
    assert "".join(out) == text and not gate.blocked
    # ...mentre un tag con molti spazi ma sotto il limite resta trattenuto e poi bloccato
    out, gate = feed_all(["ok <", " " * 50, "tool_call>{}"])
    assert "".join(out) == "ok " and gate.blocked
    # un nome che inizia come il tag ma continua è il tag (si blocca per prudenza)
    out, gate = feed_all(["<tool_call_extra>"])
    assert gate.blocked and out == [""]


def test_json_nudo_o_recinto_trattengono_tutto_il_turno():
    out, gate = feed_all(['  {"name":"a",', '"arguments":{}}'])
    assert out == ["", ""] and gate.hold_all and gate.emitted == ""
    out, gate = feed_all(["```json\n", '{"name":"a"}'])
    assert out == ["", ""] and gate.hold_all


def test_dopo_il_blocco_non_esce_piu_nulla():
    gate = ToolCallGate()
    assert gate.feed("a <tool_call>") == "a "
    assert gate.feed(" altro testo") == "" and gate.feed("</tool_call> coda") == ""


def test_chunk_vuoto():
    assert ToolCallGate().feed("") == ""


# ------------------------------------------------------------------------------------------------ client

def sse(*events):
    body = "".join(f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n" for e in events)
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())


def delta(content=None, reasoning=None, finish=None):
    d = {}
    if content is not None:
        d["content"] = content
    if reasoning is not None:
        d["reasoning_content"] = reasoning
    return {"choices": [{"delta": d, "finish_reason": finish}]}


def make(handler, **overrides):
    settings = Settings(_env_file=None, OMNIROUTE_BASE_URL="http://omni.test/v1", OMNIROUTE_API_KEY="sk-xyz", **overrides)
    return OmniRouteLlm(settings, transport=httpx.MockTransport(handler))


async def collect(llm, messages=None):
    got = []
    reply = await llm.stream(messages or [{"role": "user", "content": "hi"}], "m", lambda k, t: got.append((k, t)))
    return reply, got


async def test_stream_richiesta_e_frammenti():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return sse(delta(reasoning="Penso "), delta(reasoning="un po'"), delta(content="Ciao "), delta(content="mondo", finish="stop"), "[DONE]")

    llm = make(handler, CHAT_MAX_TOKENS=99)
    reply, got = await collect(llm)
    await llm.aclose()
    assert seen[0]["stream"] is True and seen[0]["max_tokens"] == 99
    assert got == [("reasoning", "Penso "), ("reasoning", "un po'"), ("text", "Ciao "), ("text", "mondo")]
    assert reply.text == "Ciao mondo" and reply.reasoning == "Penso un po'" and reply.finish_reason == "stop"


async def test_stream_separa_i_tag_think_dal_contenuto():
    llm = make(lambda r: sse(delta(content="<thi"), delta(content="nk>ragiono</think>"), delta(content="Risposta"), "[DONE]"))
    reply, got = await collect(llm)
    assert reply.text == "Risposta" and reply.reasoning == "ragiono"
    assert all("think" not in t for _, t in got) and ("reasoning", "ragiono") in got and ("text", "Risposta") in got


async def test_stream_ignora_eventi_non_di_contenuto_e_commenti():
    llm = make(lambda r: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=(
        b": ping\n\ndata: {\"usage\":{}}\n\ndata: non json\n\ndata: {\"choices\":[]}\n\n"
        b"data: " + json.dumps(delta(content="ok")).encode() + b"\n\ndata: [DONE]\n\n")))
    reply, _ = await collect(llm)
    assert reply.text == "ok"


async def test_stream_se_il_gateway_ignora_stream_si_legge_il_json():
    llm = make(lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "Tutto insieme", "reasoning_content": "r"}, "finish_reason": "stop"}]}))
    reply, got = await collect(llm)
    assert reply.text == "Tutto insieme" and reply.reasoning == "r"
    assert got == [("reasoning", "r"), ("text", "Tutto insieme")]


async def test_stream_json_non_valido():
    llm = make(lambda r: httpx.Response(200, json={"nope": 1}))
    with pytest.raises(AgentError) as exc:
        await collect(llm)
    assert exc.value.code == "omniroute_invalid_reply"


async def test_stream_errori_http_e_di_rete():
    with pytest.raises(AgentError) as exc:
        await collect(make(lambda r: httpx.Response(503, text="giù")))
    assert exc.value.code == "omniroute_http_error" and "503" in exc.value.message

    def refuse(request):
        raise httpx.ConnectError("no")

    with pytest.raises(AgentError) as exc:
        await collect(make(refuse))
    assert exc.value.code == "omniroute_unreachable"

    def slow(request):
        raise httpx.ReadTimeout("lento")

    with pytest.raises(AgentError) as exc:
        await collect(make(slow))
    assert exc.value.code == "omniroute_timeout"


async def test_stream_ha_una_durata_massima_totale():
    async def handler(request):
        await asyncio.sleep(5)
        return sse(delta(content="tardi"))

    with pytest.raises(AgentError) as exc:
        await collect(make(handler, AGENT_LLM_TOTAL_TIMEOUT_S=1))
    assert exc.value.code == "omniroute_timeout"


async def test_stream_la_chiave_non_finisce_negli_errori():
    with pytest.raises(AgentError) as exc:
        await collect(make(lambda r: httpx.Response(500, text="sk-xyz boom")))
    assert "sk-xyz" not in exc.value.message


# ------------------------------------------------------------------------------------------------ eventi

class StreamingLlm:
    """Ogni risposta è una lista di (tipo, frammento). `complete` non deve essere usato quando lo streaming è attivo."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.used_complete = False

    async def stream(self, messages, model, on_delta):
        self.calls.append([dict(m) for m in messages])
        parts = self.replies.pop(0)
        if isinstance(parts, Exception):
            raise parts
        text = reasoning = ""
        for kind, chunk in parts:
            on_delta(kind, chunk)
            await asyncio.sleep(0)
            if kind == "text":
                text += chunk
            else:
                reasoning += chunk
        return LlmReply(text=text.strip(), reasoning=reasoning.strip())

    async def complete(self, messages, model):
        self.used_complete = True
        raise AssertionError("con lo streaming attivo non si deve usare complete()")

    async def aclose(self):
        pass


def pieces(text, size=3):
    return [("text", text[i:i + size]) for i in range(0, len(text), size)]


def joined(events, kind, step=None):
    return "".join(e["content"] for e in events if e["event"] == kind and (step is None or e["step"] == step))


async def test_risposta_finale_in_streaming(ag):
    llm = StreamingLlm([[("reasoning", "Penso"), ("reasoning", " bene")] + pieces("Ciao Giovanni, come va?")])
    ag.state.llm = llm
    _, events = await run_to_end({"message": "ciao"})
    assert kinds(events) == ["session_ready", "run_started"] + ["reasoning_delta"] * 2 + ["text_delta"] * 8 + ["reasoning", "message", "run_finished"]
    assert joined(events, "reasoning_delta") == "Penso bene" and joined(events, "text_delta") == "Ciao Giovanni, come va?"
    # gli eventi canonici hanno il contenuto completo e sostituiscono i frammenti
    assert next(e for e in events if e["event"] == "reasoning")["content"] == "Penso bene"
    assert next(e for e in events if e["event"] == "message")["content"] == "Ciao Giovanni, come va?"
    assert [e["seq"] for e in events[1:]] == list(range(1, len(events)))
    assert not llm.used_complete
    chat_id = events[0]["chat_id"]
    assert await messages_of(ag.api, chat_id) == [("user", "ciao"), ("assistant", "Ciao Giovanni, come va?")]


async def test_i_frammenti_non_contengono_mai_il_protocollo(ag):
    call = tc("fs_list_roots")
    llm = StreamingLlm([pieces("Guardo le cartelle autorizzate.\n" + call, 4), pieces("Ecco l'elenco.", 5)])
    ag.state.llm = llm
    _, events = await run_to_end({"message": "cosa posso leggere?"})
    shown = joined(events, "text_delta")
    assert "tool_call" not in shown and "{" not in shown and '"name"' not in shown
    assert joined(events, "text_delta", step=1) == "Guardo le cartelle autorizzate.\n"
    assert next(e for e in events if e["event"] == "thought")["content"] == "Guardo le cartelle autorizzate."
    order = kinds(events)
    assert order.index("thought") > max(i for i, k in enumerate(order) if k == "text_delta" and events[i]["step"] == 1)
    assert order.index("action_proposed") > order.index("thought")
    assert joined(events, "text_delta", step=2) == "Ecco l'elenco." and events[-2]["content"] == "Ecco l'elenco."


async def test_chiamata_nuda_in_json_non_mostra_nulla_ma_funziona(ag):
    bare = json.dumps({"name": "fs_list_roots", "arguments": {"human_explanation": "Elenco le cartelle autorizzate."}})
    llm = StreamingLlm([pieces(bare, 4), pieces("Fatto.")])
    ag.state.llm = llm
    _, events = await run_to_end({"message": "x"})
    assert joined(events, "text_delta", step=1) == "" and "action_success" in kinds(events)
    assert events[-1]["status"] == "completed"


async def test_risposta_malformata_azzera_il_testo_provvisorio(ag):
    bad = "Provo così <tool_call>{\"name\": \"fs_list_roots\", \"argu"  # troncata: errore di formato
    llm = StreamingLlm([pieces(bad, 5), pieces("Risposta corretta.")])
    ag.state.llm = llm
    _, events = await run_to_end({"message": "x"})
    order = kinds(events)
    assert order.count("text_reset") == 1 and events[order.index("text_reset")]["step"] == 1
    assert joined(events, "text_delta", step=1) == "Provo così "
    assert "tool_call" not in joined(events, "text_delta")
    assert events[-2]["content"] == "Risposta corretta." and events[-1]["status"] == "completed"


async def test_nessun_reset_se_non_era_stato_mostrato_testo(ag):
    llm = StreamingLlm([pieces('<tool_call>{"name": "fs_list_roots", "argu', 6), pieces("Ok.")])
    ag.state.llm = llm
    _, events = await run_to_end({"message": "x"})
    assert "text_reset" not in kinds(events)


async def test_streaming_disattivabile(ag, monkeypatch):
    from app.api import agent as agent_api

    settings = ag.settings.model_copy(update={"AGENT_STREAMING": False})
    monkeypatch.setattr(agent_api, "get_settings", lambda: settings)

    class Both(StreamingLlm):
        async def complete(self, messages, model):
            return LlmReply(text="Senza streaming.")

    ag.state.llm = Both([])
    _, events = await run_to_end({"message": "x"})
    assert not any(k.endswith("_delta") for k in kinds(events)) and events[-2]["content"] == "Senza streaming."


async def test_client_senza_stream_continua_a_funzionare(ag):
    from tests.test_agent_api import FakeLlm

    ag.state.llm = FakeLlm(["Ciao."])
    _, events = await run_to_end({"message": "x"})
    assert kinds(events) == ["session_ready", "run_started", "message", "run_finished"]


async def test_errore_durante_lo_stream(ag):
    ag.state.llm = StreamingLlm([AgentError("omniroute_timeout", "lento")])
    _, events = await run_to_end({"message": "x"})
    assert events[-2]["event"] == "run_error" and events[-2]["code"] == "omniroute_timeout" and events[-1]["status"] == "failed"


def test_i_frammenti_non_si_accumulano_in_events():
    emitter = agui.RunEmitter("r", "c")
    emitter.emit(agui.TEXT_DELTA, step=1, content="a")
    emitter.emit(agui.REASONING_DELTA, step=1, content="b")
    emitter.emit(agui.TEXT_RESET, step=1)
    emitter.emit(agui.MESSAGE, step=1, content="ab")
    assert [e["event"] for e in emitter.events] == ["message"] and emitter.queue.qsize() == 4
    assert [e["seq"] for e in list(emitter.queue._queue)] == [1, 2, 3, 4]


async def test_chiusura_del_client_durante_lo_stream_annulla_l_esecuzione(ag):
    from app.api import agent as agent_api

    class Endless(StreamingLlm):
        async def stream(self, messages, model, on_delta):
            for _ in range(10000):
                on_delta("text", "x")
                await asyncio.sleep(0.01)

    ag.state.llm = Endless([])
    stream = Stream({"message": "x"})
    async for e in stream.events():
        if e["event"] == "text_delta":
            break
    await stream.close()
    assert agent_api._runs == {}


# ------------------------------------------------------------------------------------------------ percorso web

WEB = "cerca online le ultime notizie su Python 3.14"


async def test_percorso_web_in_streaming(au):
    au.state.llm = StreamingLlm([[("reasoning", "valuto")] + pieces("Python 3.14 è uscito.", 4)])
    _, events = await auto({"message": WEB})
    order = kinds(events[1:])
    assert order[:5] == ["session_ready", "run_started", "action_proposed", "action_running", "action_success"]
    assert joined(events, "text_delta") == "Python 3.14 è uscito." and joined(events, "reasoning_delta") == "valuto"
    assert events[-2]["event"] == "message" and events[-2]["content"] == "Python 3.14 è uscito." and events[-1]["status"] == "completed"
    assert "<risultati_web" in au.state.llm.calls[0][-1]["content"]
    assert await messages_of(au.api, events[1]["chat_id"]) == [("user", WEB), ("assistant", "Python 3.14 è uscito.")]


async def test_percorso_web_errore_in_streaming(au):
    au.state.llm = StreamingLlm([AgentError("omniroute_http_error", "OmniRoute ha risposto con status 500.")])
    _, events = await auto({"message": WEB})
    assert events[-2]["code"] == "omniroute_http_error" and events[-1]["status"] == "failed"


async def test_stream_dopo_done_non_si_legge_altro():
    llm = make(lambda r: sse(delta(content="uno"), "[DONE]", delta(content=" DOPO")))
    reply, got = await collect(llm)
    assert reply.text == "uno" and got == [("text", "uno")]


async def test_stream_rilascia_il_testo_trattenuto_a_fine_flusso():
    # «<th» potrebbe essere l'inizio di «<think>»: si trattiene, ma a fine flusso deve comparire
    llm = make(lambda r: sse(delta(content="<th"), "[DONE]"))
    reply, got = await collect(llm)
    assert reply.text == "<th" and got == [("text", "<th")]


# ------------------------------------------------------------------------------------------------ stream senza testo (11.4)

def plain(text, reasoning=None):
    msg = {"role": "assistant", "content": text}
    if reasoning:
        msg["reasoning_content"] = reasoning
    return httpx.Response(200, json={"choices": [{"message": msg, "finish_reason": "stop"}]})


async def test_stream_solo_ragionamento_riprova_senza_streaming_e_recupera_la_risposta():
    modes = []

    def handler(request):
        body = json.loads(request.content)
        modes.append(body["stream"])
        if body["stream"]:
            return sse(delta(reasoning="**Using host tool**", finish="stop"), "[DONE]")
        return plain('<tool_call>{"name":"x","arguments":{}}</tool_call>')

    reply, got = await collect(make(handler))
    assert modes == [True, False]
    assert "<tool_call>" in reply.text and "Using host tool" in reply.reasoning


async def test_stream_con_testo_non_fa_nessuna_richiesta_in_piu():
    modes = []

    def handler(request):
        modes.append(json.loads(request.content)["stream"])
        return sse(delta(content="ok", finish="stop"), "[DONE]")

    reply, _ = await collect(make(handler))
    assert reply.text == "ok" and modes == [True]


async def test_stream_se_anche_il_ripiego_fallisce_si_tiene_la_risposta_originale():
    def handler(request):
        if json.loads(request.content)["stream"]:
            return sse(delta(reasoning="penso", finish="stop"), "[DONE]")
        return httpx.Response(500, text="boom")

    reply, _ = await collect(make(handler))
    assert reply.text == "" and reply.reasoning == "penso"


async def test_stream_testo_in_campi_non_standard_viene_letto():
    ev = {"choices": [{"delta": {"reasoning_content": "penso"}, "message": {"role": "assistant", "content": "Ecco la risposta"}, "finish_reason": "stop"}]}
    modes = []

    def handler(request):
        modes.append(json.loads(request.content)["stream"])
        return sse(ev, "[DONE]")

    reply, _ = await collect(make(handler))
    assert reply.text == "Ecco la risposta" and modes == [True]
