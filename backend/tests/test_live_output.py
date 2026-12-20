"""Blocco 5.7b – output del terminale in diretta (`action_output`)."""
import asyncio
import json
import time

import pytest

from app.services import agui
from app.services.agent import AgentEngine, LiveOutput
from app.services.sandbox import OUTPUT_SINK
from tests.sandbox_support import requires_sandbox
from tests.test_agent import MESSAGES, FakeLlm, world  # noqa: F401  (fixture `world`)


def drain(em):
    out = []
    while not em.queue.empty():
        item = em.queue.get_nowait()
        if item is not None:
            out.append(item)
    return out


def outputs(em):
    return [e for e in drain(em) if e["event"] == "action_output"]


# --------------------------------------------------------------------------------------------- LiveOutput
async def test_primo_frammento_subito_poi_a_pacchetti():
    em = agui.RunEmitter("r", "c")
    live = LiveOutput(em, "a1", 1000, interval=0.05)
    live("stdout", "uno\n")
    assert [(e["stream"], e["content"]) for e in drain(em)] == [("stdout", "uno\n")]  # nessuna attesa
    for i in range(50):
        live("stdout", f"r{i}\n")
    assert drain(em) == []  # raggruppati: il timer non è ancora scattato
    await asyncio.sleep(0.15)
    batch = drain(em)
    assert len(batch) == 1 and batch[0]["content"] == "".join(f"r{i}\n" for i in range(50))
    assert batch[0]["action_id"] == "a1" and "truncated" not in batch[0]


async def test_close_svuota_i_frammenti_rimasti():
    em = agui.RunEmitter("r", "c")
    live = LiveOutput(em, "a1", 1000, interval=10)
    live("stdout", "a")  # parte subito
    assert [e["content"] for e in drain(em)] == ["a"]
    live("stderr", "e")
    live("stderr", "e2")
    live("stdout", "coda")
    assert drain(em) == []  # in attesa del pacchetto
    live.close()
    assert [(e["stream"], e["content"]) for e in drain(em)] == [("stderr", "ee2"), ("stdout", "coda")]
    live("stdout", "dopo la chiusura")
    assert drain(em) == []


async def test_stdout_e_stderr_restano_distinti_e_in_ordine():
    em = agui.RunEmitter("r", "c")
    live = LiveOutput(em, "a1", 1000, interval=10)
    live("stdout", "primo")  # parte subito
    live("stderr", "err1")
    live("stderr", "err2")
    live("stdout", "dopo")
    live.close()
    assert [(e["stream"], e["content"]) for e in drain(em)] == [("stdout", "primo"), ("stderr", "err1err2"), ("stdout", "dopo")]


async def test_tetto_di_caratteri_con_marcatore_truncated_e_poi_silenzio():
    em = agui.RunEmitter("r", "c")
    live = LiveOutput(em, "a1", 10, interval=0)
    live("stdout", "12345")
    live("stdout", "6789012345")  # ne entrano solo 5
    live("stdout", "ancora")
    live.close()
    events = drain(em)
    assert "".join(e["content"] for e in events) == "1234567890"
    assert events[-1]["truncated"] is True and not any("truncated" in e for e in events[:-1])
    assert len(events) == 2


async def test_tetto_esatto_non_segna_troncato_finche_non_arriva_altro():
    em = agui.RunEmitter("r", "c")
    live = LiveOutput(em, "a1", 5, interval=0)
    live("stdout", "12345")
    live.close()
    assert [e.get("truncated") for e in drain(em)] == [None]
    live2 = LiveOutput(em, "a2", 5, interval=0)
    live2("stdout", "12345")
    live2("stdout", "6")
    ev = drain(em)
    assert ev[-1]["truncated"] is True and ev[-1]["content"] == ""


async def test_codici_ansi_rimossi():
    em = agui.RunEmitter("r", "c")
    live = LiveOutput(em, "a1", 100, interval=0)
    live("stdout", "\x1b[31mrosso\x1b[0m\n")
    assert drain(em)[0]["content"] == "rosso\n"


def test_action_output_e_effimero_e_conosciuto():
    assert agui.ACTION_OUTPUT in agui.EVENT_TYPES and agui.ACTION_OUTPUT in agui.EPHEMERAL_TYPES
    em = agui.RunEmitter("r", "c")
    em.emit(agui.ACTION_OUTPUT, action_id="a", stream="stdout", content="x")
    assert em.events == [] and em.queue.qsize() == 1


# ------------------------------------------------------------------------------------------- sandbox vero
@requires_sandbox
async def test_il_sandbox_consegna_l_output_mentre_il_processo_gira(world):
    rt, _ = world.build()
    got: list[tuple[float, str, str]] = []
    t0 = time.monotonic()
    token = OUTPUT_SINK.set(lambda stream, text: got.append((time.monotonic() - t0, stream, text)))
    try:
        result = await rt.sandbox.run(
            "python", "import sys,time\nprint('prima', flush=False)\ntime.sleep(1.0)\nprint('errore', file=sys.stderr)\ntime.sleep(0.3)\nprint('fine')",
            chat_id="c1", timeout_s=20, allow_network=False,
        )
    finally:
        OUTPUT_SINK.reset(token)
    total = time.monotonic() - t0
    first = next(g for g in got if "prima" in g[2])
    assert first[0] < total - 0.8  # arrivato ben prima della fine (python -u: nessun buffer di blocco)
    assert any(s == "stderr" and "errore" in t for _, s, t in got)
    assert "".join(t for _, s, t in got if s == "stdout") == result.stdout == "prima\nfine\n"
    assert "".join(t for _, s, t in got if s == "stderr") == result.stderr


@requires_sandbox
async def test_senza_sink_nulla_cambia_e_un_sink_rotto_non_interrompe(world):
    rt, _ = world.build()
    assert (await rt.sandbox.run("python", "print('ok')", chat_id="c1", timeout_s=20, allow_network=False)).stdout == "ok\n"

    def boom(stream, text):
        raise RuntimeError("sink rotto")

    token = OUTPUT_SINK.set(boom)
    try:
        r = await rt.sandbox.run("bash", "echo ciao", chat_id="c1", timeout_s=20, allow_network=False)
    finally:
        OUTPUT_SINK.reset(token)
    assert r.stdout == "ciao\n" and r.exit_code == 0


@requires_sandbox
async def test_utf8_spezzato_fra_due_letture_non_si_rompe(world):
    rt, _ = world.build()
    parts = []
    token = OUTPUT_SINK.set(lambda s, t: parts.append(t))
    try:
        await rt.sandbox.run("python", "import sys\nsys.stdout.buffer.write('è'.encode()[:1]); sys.stdout.buffer.flush()\nimport time; time.sleep(0.3)\nsys.stdout.buffer.write('è'.encode()[1:]); sys.stdout.buffer.flush()", chat_id="c1", timeout_s=20, allow_network=False)
    finally:
        OUTPUT_SINK.reset(token)
    assert "".join(parts) == "è"


# ------------------------------------------------------------------------------------------- nell'agente
def call(code, language="python"):
    return f"<tool_call>{json.dumps({'name': 'terminal_run', 'arguments': {'language': language, 'code': code, 'human_explanation': 'Esegue lo script di prova.'}})}</tool_call>"


@requires_sandbox
async def test_agente_emette_action_output_prima_della_fine_e_il_risultato_finale_e_completo(world):
    rt, cfg = world.build()
    em = agui.RunEmitter("r1", "c1")
    code = "import time\nprint('riga 1')\ntime.sleep(1.2)\nprint('riga 2')"
    task = asyncio.create_task(
        AgentEngine(rt, cfg, FakeLlm([call(code), "Fatto."])).run(emitter=em, actor="f", model="auto", messages=MESSAGES)
    )
    seen: list[dict] = []
    first_output_while_running = None
    while True:
        item = await asyncio.wait_for(em.queue.get(), timeout=30)
        if item is None:
            break
        seen.append(item)
        if item["event"] == "action_output" and first_output_while_running is None:
            first_output_while_running = not task.done() and not any(e["event"] == "action_success" for e in seen)
        if item["event"] == "run_finished":
            break
    await task
    kinds = [e["event"] for e in seen]
    assert first_output_while_running is True
    assert kinds.index("action_running") < kinds.index("action_output") < kinds.index("action_success")
    live = "".join(e["content"] for e in seen if e["event"] == "action_output" and e["stream"] == "stdout")
    final = next(e for e in seen if e["event"] == "action_success")
    assert live == "riga 1\nriga 2\n" == final["result"]["stdout"]
    assert all(e["action_id"] == "r1-a1" for e in seen if e["event"] == "action_output")
    assert not any(e["event"] == "action_output" for e in em.events)  # non conservato nella cronologia


@requires_sandbox
async def test_agente_script_che_fallisce_mostra_stderr_in_diretta_e_poi_action_failed(world):
    rt, cfg = world.build()
    em = agui.RunEmitter("r1", "c1")
    await AgentEngine(rt, cfg, FakeLlm([call("print('a')\nprint(1/0)"), "Errore capito."])).run(
        emitter=em, actor="f", model="auto", messages=MESSAGES
    )
    events = drain(em)
    err = "".join(e["content"] for e in events if e["event"] == "action_output" and e["stream"] == "stderr")
    assert "ZeroDivisionError" in err
    k = [e["event"] for e in events]
    assert k.index("action_output") < k.index("action_failed")
    assert "ZeroDivisionError" in next(e for e in events if e["event"] == "action_failed")["result"]["stderr"]


@requires_sandbox
async def test_tool_non_terminale_non_produce_action_output(world):
    rt, cfg = world.build()
    em = agui.RunEmitter("r1", "c1")
    await AgentEngine(rt, cfg, FakeLlm(['<tool_call>{"name":"fs_list_roots","arguments":{"human_explanation":"Elenco le cartelle autorizzate."}}</tool_call>', "ok"])).run(
        emitter=em, actor="f", model="auto", messages=MESSAGES
    )
    assert not any(e["event"] == "action_output" for e in drain(em))


@requires_sandbox
async def test_impostazione_zero_disattiva_il_live(world):
    rt, cfg = world.build()
    object.__setattr__(cfg, "AGENT_LIVE_OUTPUT_MAX_CHARS", 0)
    em = agui.RunEmitter("r1", "c1")
    outcome = await AgentEngine(rt, cfg, FakeLlm([call("print('x')"), "ok"])).run(emitter=em, actor="f", model="auto", messages=MESSAGES)
    assert outcome.status == "completed"
    assert not any(e["event"] == "action_output" for e in drain(em))
