"""Blocco 12.2 — automazioni: orari (anche con l'ora legale), prenotazione senza doppioni, recupero dopo spegnimento,
eventi con pausa, esiti e notifiche, isolamento tra utenti, API e avvio reale dell'agente senza pagina."""
import asyncio
import datetime as dt
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import agent as agent_api, automations as aapi
from app.core.config import Settings
from app.models.database_models import Automation
from app.services import automations as au, notifier
from app.services import saved_tools as st
from tests.phase2_support import api, db_engine, fake_embedder, qdrant_store, session_factory, test_settings  # noqa: F401
from tests.test_agent_api import FakeLlm, ag, messages_of, tc  # noqa: F401

ROME = "Europe/Rome"
UTC = dt.timezone.utc


def at(y, mo, d, h=0, mi=0):
    return dt.datetime(y, mo, d, h, mi, tzinfo=UTC)


# ------------------------------------------------------------------------------------------------ orari
def test_validazione_orari():
    assert au.validate_schedule({"type": "daily", "time": "8:05"}) == {"type": "daily", "time": "08:05"}
    assert au.validate_schedule({"type": "daily", "time": "07:30", "weekdays": [4, 0, 0]})["weekdays"] == [0, 4]
    assert "weekdays" not in au.validate_schedule({"type": "daily", "time": "07:30", "weekdays": [0, 1, 2, 3, 4, 5, 6]})
    for bad in ({"type": "daily", "time": "25:00"}, {"type": "daily", "time": "ab"}, {"type": "daily", "time": "08:00", "weekdays": [7]},
                {"type": "interval", "minutes": 2}, {"type": "interval", "minutes": True}, {"type": "x"}, "boh", None):
        with pytest.raises(au.AutomationError):
            au.validate_schedule(bad)


def test_prossima_scadenza_giornaliera_nel_fuso_italiano():
    s = {"type": "daily", "time": "08:00"}
    # 14/12/2026 è inverno (UTC+1): le 08:00 sono le 07:00 UTC
    assert au.next_run(s, at(2026, 12, 14, 5), ROME) == at(2026, 12, 14, 7)
    assert au.next_run(s, at(2026, 12, 14, 7), ROME) == at(2026, 12, 15, 7)      # strettamente DOPO
    # ora legale (UTC+2): le 08:00 sono le 06:00 UTC
    assert au.next_run(s, at(2026, 7, 1, 0), ROME) == at(2026, 7, 1, 6)


def test_il_passaggio_all_ora_legale_non_sposta_l_ora_locale():
    s = {"type": "daily", "time": "08:00"}
    sat = au.next_run(s, at(2026, 3, 28, 5), ROME)       # sabato 28/03 ancora inverno (UTC+1): 08:00 = 07:00 UTC
    nxt = au.next_run(s, sat, ROME)                      # domenica 29/03: dalle 02:00 c'è l'ora legale (UTC+2): 08:00 = 06:00 UTC
    assert sat == at(2026, 3, 28, 7) and nxt == at(2026, 3, 29, 6)


def test_giorni_della_settimana_e_intervalli():
    mon_fri = {"type": "daily", "time": "08:00", "weekdays": [0, 4]}
    # sabato 12/12/2026 → il prossimo è lunedì 14
    assert au.next_run(mon_fri, at(2026, 12, 12, 10), ROME) == at(2026, 12, 14, 7)
    assert au.next_run({"type": "interval", "minutes": 30}, at(2026, 12, 14, 7), ROME) == at(2026, 12, 14, 7, 30)
    assert au.describe_schedule({"type": "daily", "time": "08:00", "weekdays": [0, 4]}) == "lun, ven alle 08:00"
    assert au.describe_schedule({"type": "interval", "minutes": 120}) == "ogni 2 ore"


def test_valida_i_campi():
    ok = dict(name="Riepilogo", kind="prompt", prompt="Riassumi", tool_name=None, trigger="schedule", schedule={"type": "interval", "minutes": 10}, event=None, notify="always")
    assert au.validate_fields(**ok)[0] == "Riepilogo"
    for over in ({"name": ""}, {"name": "x" * 61}, {"kind": "boh"}, {"prompt": " "}, {"notify": "boh"}, {"trigger": "boh"},
                 {"trigger": "event", "event": "boh"}, {"kind": "saved_tool", "tool_name": ""}):
        with pytest.raises(au.AutomationError):
            au.validate_fields(**{**ok, **over})


def test_riconosce_i_problemi_di_un_esecuzione():
    assert au.run_problem([], "completed") is False
    assert au.run_problem([], "max_steps") is True
    assert au.run_problem([{"event": "action_failed"}], "completed") is True
    assert au.run_problem([{"event": "action_success", "result": {"exit_code": 1}}], "completed") is True
    assert au.run_problem([{"event": "action_success", "result": {"result": {"exit_code": 2}}}], "completed") is True
    assert au.run_problem([{"event": "action_success", "result": {"exit_code": 0}}], "completed") is False


# ------------------------------------------------------------------------------------- servizio con lanciatore finto
class FakeLauncher:
    def __init__(self, *, events=None, finished="completed", hang=False, error=None):
        self.calls, self.events, self.finished, self.hang, self.error = [], events or [], finished, hang, error

    async def __call__(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        loop = asyncio.get_running_loop()

        async def work():
            if self.hang:
                await asyncio.sleep(60)

        task = loop.create_task(work())
        evs = [*self.events, {"event": "run_finished", "status": self.finished}]
        return SimpleNamespace(chat_id=f"chat{len(self.calls)}", task=task, emitter=SimpleNamespace(events=evs))


def make(factory, launcher, **over):
    settings = Settings(AUTOMATION_RUN_TIMEOUT_S=1, **over)
    sent = []
    svc = au.AutomationService(settings, factory, launcher, notify=lambda *a: sent.append(a))
    return svc, sent


async def add(svc, username="tester", **over):
    base = dict(username=username, name="Riepilogo", kind="prompt", prompt="Riassumi la giornata", trigger="schedule",
                schedule_json=json.dumps({"type": "daily", "time": "08:00"}), next_run_at=at(2026, 12, 14, 7), notify="problems",
                created_at=au.now_utc())
    base.update(over)
    return await svc.store.create(Automation(**base))


async def settle(svc):
    await asyncio.gather(*list(svc._bg), return_exceptions=True)


async def test_scadenza_lanciata_una_volta_e_riprenotata(session_factory):
    svc, sent = make(session_factory, FakeLauncher())
    a = await add(svc)
    assert await svc.tick(at(2026, 12, 14, 6, 59)) == []                    # non ancora
    assert await svc.tick(at(2026, 12, 14, 7, 1)) == [a.id]
    await settle(svc)
    assert await svc.tick(at(2026, 12, 14, 7, 2)) == []                     # prenotata prima di eseguire: niente doppioni
    row = await svc.store.get("tester", a.id)
    assert row.next_run_at.replace(tzinfo=UTC) == at(2026, 12, 15, 7) and row.last_status == "completed" and row.run_count == 1
    assert row.last_chat_id == "chat1"
    assert svc._launcher.calls[0]["title"].startswith("⚙ Riepilogo · ") and "Riassumi la giornata" in svc._launcher.calls[0]["message"]
    assert sent == []                                                       # «problems» e tutto bene: nessun avviso


async def test_recupero_dopo_spegnimento_solo_se_recente(session_factory):
    svc, _ = make(session_factory, FakeLauncher())
    recent = await add(svc, name="Recente")
    old = await add(svc, name="Vecchia", next_run_at=at(2026, 12, 13, 7))        # 24 ore prima
    assert await svc.tick(at(2026, 12, 14, 9)) == [recent.id]                   # 2 ore di ritardo: si recupera UNA esecuzione
    await settle(svc)
    row = await svc.store.get("tester", old.id)
    assert row.last_status == "skipped" and row.run_count == 0
    assert row.next_run_at.replace(tzinfo=UTC) == at(2026, 12, 15, 7)           # ma la scadenza successiva è a posto


async def test_disattivata_o_interruttore_spento_non_parte(session_factory):
    svc, _ = make(session_factory, FakeLauncher())
    await add(svc, enabled=False)
    assert await svc.tick(at(2026, 12, 14, 8)) == []
    svc2, _ = make(session_factory, FakeLauncher(), AUTOMATIONS_ENABLED=False)
    await add(svc2, name="Altra")
    assert await svc2.tick(at(2026, 12, 14, 8)) == [] and await svc2.fire_event("tester", "document_uploaded") == []


@pytest.mark.parametrize("notify,finished,events,expected_sent,status", [
    ("problems", "completed", [], 0, "completed"),
    ("problems", "completed", [{"event": "action_failed"}], 1, "problem"),
    ("problems", "failed", [], 1, "failed"),
    ("always", "completed", [], 1, "completed"),
    ("never", "failed", [], 0, "failed"),
])
async def test_esito_e_notifiche(session_factory, notify, finished, events, expected_sent, status):
    svc, sent = make(session_factory, FakeLauncher(events=events, finished=finished))
    a = await add(svc, notify=notify)
    assert await svc.run(a.id, "tester") == status
    assert len(sent) == expected_sent
    assert (await svc.store.get("tester", a.id)).last_status == status
    if sent:
        assert sent[0][0] == "tester" and "Riepilogo" in sent[0][1] and sent[0][3].startswith("chat")


async def test_troppo_lunga_viene_fermata(session_factory):
    svc, sent = make(session_factory, FakeLauncher(hang=True))
    a = await add(svc)
    status = await asyncio.wait_for(svc.run(a.id, "tester"), 10)
    assert status == "problem" and sent                                       # fermata = non completata: avviso (notify «problems»)


async def test_avvio_impossibile_e_registrato_come_fallita_senza_sollevare(session_factory):
    svc, sent = make(session_factory, FakeLauncher(error=agent_api.RunRefused("Troppe esecuzioni.")))
    a = await add(svc)
    assert await svc.run(a.id, "tester") == "failed"
    row = await svc.store.get("tester", a.id)
    assert row.last_status == "failed" and row.run_count == 1 and len(sent) == 1


async def test_una_alla_volta_e_non_si_sovrappone(session_factory):
    launcher = FakeLauncher()
    svc, _ = make(session_factory, launcher)
    a = await add(svc)
    svc._running.add(a.id)
    assert await svc.run(a.id, "tester") == "skipped" and launcher.calls == []


async def test_strumento_salvato_gira_solo_con_i_suoi_strumenti(session_factory):
    launcher = FakeLauncher()
    svc, _ = make(session_factory, launcher)
    a = await add(svc, kind="saved_tool", prompt=None, tool_name="stato_docker", trigger="schedule")
    await svc.run(a.id, "tester")
    call = launcher.calls[0]
    assert call["allowed_tools"] == ["saved_tool_run", "saved_tool_list"] and "stato_docker" in call["message"]


async def test_evento_documento_passa_il_nome_e_rispetta_la_pausa(session_factory):
    launcher = FakeLauncher()
    svc, _ = make(session_factory, launcher, AUTOMATION_EVENT_COOLDOWN_S=60)
    ev = await add(svc, name="Riassunto", trigger="event", schedule_json=None, next_run_at=None, event="document_uploaded")
    await add(svc, name="Di altri", username="altro", trigger="event", schedule_json=None, next_run_at=None, event="document_uploaded")
    await add(svc, name="Spenta", trigger="event", schedule_json=None, next_run_at=None, event="document_uploaded", enabled=False)
    assert await svc.fire_event("tester", "document_uploaded", document="Dispensa.pdf") == [ev.id]
    await settle(svc)
    assert launcher.calls[0]["selected_documents"] == ["Dispensa.pdf"] and "Dispensa.pdf" in launcher.calls[0]["message"]
    assert await svc.fire_event("tester", "document_uploaded", document="Altra.pdf") == []     # troppo ravvicinato
    assert len(launcher.calls) == 1


async def test_il_ciclo_non_muore_per_un_errore(session_factory, monkeypatch):
    svc, _ = make(session_factory, FakeLauncher(), AUTOMATION_TICK_S=1)
    n = {"c": 0}

    async def boom(now=None):
        n["c"] += 1
        raise RuntimeError("x")

    monkeypatch.setattr(svc, "tick", boom)
    svc.start()
    await asyncio.sleep(1.3)
    await svc.stop()
    assert n["c"] >= 2


# ------------------------------------------------------------------------------------------------------- API
@pytest.fixture
async def svc_api(session_factory, monkeypatch):
    svc, _ = make(session_factory, FakeLauncher())
    aapi.set_service(svc)
    monkeypatch.setattr(aapi, "async_session_factory", session_factory)
    monkeypatch.setattr(aapi, "get_settings", lambda: svc.settings)
    yield svc
    aapi.set_service(None)


def body(**over):
    d = dict(name="Mattina", kind="prompt", prompt="Cosa devo studiare?", trigger="schedule", schedule={"type": "daily", "time": "08:00"})
    d.update(over)
    return aapi.AutomationBody(**d)


async def test_api_crea_elenca_modifica_elimina_e_isola(svc_api):
    created = (await aapi.create_automation(body(), username="tester"))["automation"]
    assert created["schedule_text"] == "ogni giorno alle 08:00" and created["next_run_at"]
    assert [x["name"] for x in (await aapi.list_automations(username="tester"))["automations"]] == ["Mattina"]
    assert (await aapi.list_automations(username="altro"))["automations"] == []
    with pytest.raises(HTTPException) as e:
        await aapi.delete_automation(created["id"], username="altro")
    assert e.value.status_code == 404
    upd = (await aapi.update_automation(created["id"], body(name="Sera", schedule={"type": "daily", "time": "21:00"}), username="tester"))["automation"]
    assert upd["name"] == "Sera" and upd["schedule_text"].endswith("21:00")
    assert (await aapi.delete_automation(created["id"], username="tester"))["deleted"]


async def test_api_rifiuta_dati_non_validi_nomi_doppi_e_strumenti_inesistenti(svc_api):
    for bad in (body(prompt=" "), body(schedule={"type": "interval", "minutes": 1}), body(kind="saved_tool", tool_name="non_esiste"),
                body(trigger="event", event="boh")):
        with pytest.raises(HTTPException) as e:
            await aapi.create_automation(bad, username="tester")
        assert e.value.status_code == 422 and e.value.detail["message"]
    await aapi.create_automation(body(), username="tester")
    with pytest.raises(HTTPException) as e:
        await aapi.create_automation(body(), username="tester")
    assert e.value.detail["code"] == "name_taken"


async def test_api_strumento_salvato_esistente_ok_ricetta_no(svc_api, session_factory):
    store = st.SavedToolStore(session_factory)
    await store.create("tester", name="stato_docker", kind="host", description="d", language="powershell", body="docker ps", chat_id=None)
    await store.create("tester", name="una_ricetta", kind="recipe", description="d", language=None, body="1. fai", chat_id=None)
    ok = await aapi.create_automation(body(name="Docker", kind="saved_tool", prompt=None, tool_name="stato_docker"), username="tester")
    assert ok["automation"]["tool_name"] == "stato_docker"
    with pytest.raises(HTTPException):
        await aapi.create_automation(body(name="Ric", kind="saved_tool", prompt=None, tool_name="una_ricetta"), username="tester")


async def test_api_limite_riattiva_ferma_tutto_ed_esegui_ora(svc_api):
    svc_api.settings.AUTOMATION_MAX_PER_USER = 2
    a = (await aapi.create_automation(body(name="A"), username="tester"))["automation"]
    await aapi.create_automation(body(name="B", enabled=False), username="tester")
    with pytest.raises(HTTPException) as e:
        await aapi.create_automation(body(name="C"), username="tester")
    assert e.value.status_code == 409
    assert (await aapi.disable_all(username="tester"))["disabled"] == 1
    assert (await aapi.set_enabled(a["id"], aapi.EnabledBody(enabled=True), username="tester"))["next_run_at"]
    assert (await aapi.run_now(a["id"], username="tester"))["started"]
    await settle(svc_api)
    assert (await svc_api.store.get("tester", a["id"])).run_count == 1
    svc_api.settings.AUTOMATIONS_ENABLED = False
    with pytest.raises(HTTPException) as e:
        await aapi.run_now(a["id"], username="tester")
    assert e.value.status_code == 403


# --------------------------------------------------------------- avvio reale dell'agente, senza pagina collegata
async def test_run_senza_pagina_crea_la_chat_titolata_e_salva_la_risposta(ag):
    ag.state.llm = FakeLlm(["Ecco il riepilogo."])
    active = await agent_api.launch_headless_run(
        message="Fai il riepilogo", username="tester", title="⚙ Riepilogo · 14/12 08:00", session_factory=ag.api.factory,
        runtime=ag.runtime, llm_factory=lambda s: ag.state.llm, automation_name="Riepilogo",
    )
    await asyncio.wait_for(active.task, 10)
    msgs = await messages_of(ag.api, active.chat_id)
    assert msgs == [("user", "Fai il riepilogo"), ("assistant", "Ecco il riepilogo.")]
    from app.models.database_models import ChatSession
    async with ag.api.factory() as s:
        assert (await s.get(ChatSession, active.chat_id)).title == "⚙ Riepilogo · 14/12 08:00"      # il titolo scelto non viene rinominato


async def test_run_senza_pagina_aspetta_il_permesso_e_avvisa_con_il_nome_dell_automazione(ag):
    got = []

    async def channel(note):
        got.append(note)

    notifier.clear_channels()
    notifier.register_channel(channel)
    ag.runtime.approvals._timeout_s = 0.5
    ag.state.llm = FakeLlm([tc("terminal_run", language="bash", code="curl http://127.0.0.1:9"), "Non eseguito."])
    active = await agent_api.launch_headless_run(
        message="Controlla", username="tester", session_factory=ag.api.factory, runtime=ag.runtime,
        llm_factory=lambda s: ag.state.llm, automation_name="Controllo rete",
    )
    await asyncio.wait_for(active.task, 10)
    await asyncio.sleep(0.1)
    notifier.clear_channels()
    approvals = [n for n in got if n.kind == notifier.KIND_APPROVAL]
    assert approvals and "Controllo rete" in approvals[0].body and approvals[0].chat_id == active.chat_id


async def test_run_senza_pagina_rifiuta_se_ci_sono_troppe_esecuzioni(ag):
    agent_api._runs.update({f"c{i}": object() for i in range(ag.settings.AGENT_MAX_CONCURRENT_RUNS)})
    try:
        with pytest.raises(agent_api.RunRefused):
            await agent_api.launch_headless_run(message="x", username="tester", session_factory=ag.api.factory, runtime=ag.runtime, llm_factory=lambda s: ag.state.llm)
    finally:
        agent_api._runs.clear()
