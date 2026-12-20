"""10.5b — abbassamento giallo→verde di un comando host mai visto: guardie del codice, decisione, fail-open e integrazione nel tool."""
from __future__ import annotations

import json

import httpx
import pytest

from app.services import decision_client as dc, host_lowering as hl, host_risk
from app.services.decision_client import DecisionClient
from app.services.segment_triage import DailyCap, Throttle, VerdictCache
from tests.decision_support import FakeDecisionApi, decision_settings
from tests.test_host_bridge import api, audit_events, world  # noqa: F401
from tests.test_host_terminal import h, run, tool_events, wait_pending  # noqa: F401

PS, C = host_risk.POWERSHELL, host_risk.CMD
MAX = 300


def risk(code, language=PS):
    return host_risk.assess(language, code)


def why(code, language=PS, max_chars=MAX):
    return hl.eligibility(language, code, risk(code, language), max_chars)


# ------------------------------------------------------------------------------------------------ guardie del codice

@pytest.mark.parametrize("language,code", [
    (PS, "Get-Volume"), (PS, "Get-WinEvent -MaxEvents 5"), (PS, "Get-Disk"), (PS, "Get-PSDrive"), (PS, "Test-WSMan"),
    (PS, "Measure-Command -Expression x"), (PS, "Resolve-DnsName example.com"), (PS, "getmac"), (PS, "driverquery"),
    (PS, "Get-ItemProperty C:\\Temp\\a.txt"), (C, "getmac"), (C, "driverquery"), (PS, "Get-NetRoute"),
    (PS, "Get-WinEvent -LogName System -MaxEvents 5"), (C, "getmac /v"), (PS, "getmac /v"),
])
def test_eligible_read_commands(language, code):
    assert risk(code, language).level == host_risk.YELLOW, "il test presuppone un comando che host_risk NON conosce"
    assert why(code, language) is None, code


@pytest.mark.parametrize("code,expected", [
    ("Get-ChildItem", hl.NOT_YELLOW), ("Remove-Item -Recurse x", hl.NOT_YELLOW), ("Format-Volume -DriveLetter D", hl.NOT_YELLOW),
    ("git add .", hl.KNOWN_FAMILY), ("mkdir x", hl.KNOWN_FAMILY),
    ("Get-Volume | Out-File x.txt", hl.NOT_FILTER_PIPE), ("Get-Volume; calc", hl.NOT_UNKNOWN_ONLY),
    ("Get-Volume > a.txt", hl.NOT_UNKNOWN_ONLY), ("Get-Volume $x", hl.NOT_UNKNOWN_ONLY),
    ("powershell -Command Get-Volume", hl.NOT_UNKNOWN_ONLY), ("Get-Volume `n calc", hl.NOT_UNKNOWN_ONLY),
    ("Get-Volume\ncalc", hl.NOT_UNKNOWN_ONLY), ("Get-Volume # x", hl.NOT_SIMPLE), ("Get-Volume ?", hl.NOT_SIMPLE),
    ("C:\\x\\getmac.exe", hl.DENIED_NAME), (".\\driverquery", hl.DENIED_NAME), ("Get-Credential", hl.DENIED_NAME),
    ("Get-Clipboard", hl.DENIED_NAME), ("curl http://x.example", hl.DENIED_NAME), ("python x", hl.DENIED_NAME),
    ("wmic process list", hl.DENIED_NAME), ("netsh interface show", hl.DENIED_NAME), ("docker inspect x", hl.DENIED_NAME),
    ("Set-Date 01/01/2020", hl.NOT_READ_VERB), ("Invoke-Foo", hl.NOT_READ_VERB), ("New-Thing", hl.NOT_READ_VERB),
    ("Start-Foo x", hl.NOT_READ_VERB), ("Out-Thing x", hl.NOT_READ_VERB),
    ("Get-WinEvent -ComputerName srv", hl.DENIED_ARG), ("Get-Volume -Credential x", hl.DENIED_ARG), ("getmac /s host", hl.DENIED_ARG),
    ("getmac /u utente", hl.DENIED_ARG), ("driverquery /fo csv", hl.DENIED_ARG), ("tool /reset", hl.DENIED_ARG),
    ("tool --remove-all", hl.DENIED_ARG), ("tool -delete", hl.DENIED_ARG), ("tool valore", hl.DENIED_ARG), ("tool /v=1", hl.DENIED_ARG), ("Get-Foo -Wait", hl.DENIED_ARG), ("Get-Foo -OutFile a.txt", hl.DENIED_ARG),
    ("Get-Foo delete", hl.DENIED_ARG), ("tool --force", hl.DENIED_ARG),
])
def test_not_eligible(code, expected):
    assert why(code) == expected, (code, why(code), risk(code).tags)


def test_too_long_and_only_simple_characters():
    assert why("Get-Volume " + "a" * 400) == hl.TOO_LONG
    assert why("Get-Volume " + "a" * 100, max_chars=50) == hl.TOO_LONG
    for ch in ";&<>`$(){}@%^~!?[]+#":
        assert why(f"Get-Volume a{ch}b") in (hl.NOT_SIMPLE, hl.NOT_UNKNOWN_ONLY), ch


def test_red_and_forbidden_are_never_eligible():
    for code in ("Remove-Item -Recurse x", "git reset --hard", "Set-ExecutionPolicy Unrestricted", "Format-Volume -DriveLetter D", "Get-Content .env"):
        assert why(code) == hl.NOT_YELLOW, code


# ------------------------------------------------------------------------------------------------ decisione

def answers(p_read, p_change):
    return {hl.Q_READ: {"type": "noul", "p": p_read, "confidence": 0.9}, hl.Q_CHANGE: {"type": "noul", "p": p_change, "confidence": 0.9}}


def test_decide_needs_both_questions():
    assert hl.decide(answers(0.99, 0.01), 0.97).lowered
    assert hl.decide(answers(0.97, 0.03), 0.97).lowered                      # confini inclusi
    assert not hl.decide(answers(0.96, 0.01), 0.97).lowered                  # poco sicuro che sia lettura
    assert not hl.decide(answers(0.99, 0.04), 0.97).lowered                  # non abbastanza sicuro che non modifichi
    assert not hl.decide(answers(0.99, 0.50), 0.97).lowered
    assert not hl.decide(answers(0.50, 0.50), 0.97).lowered
    assert not hl.decide(answers(0.0, 1.0), 0.97).lowered
    d = hl.decide(answers(0.991, 0.009), 0.97)
    assert (d.p_read, d.p_change, d.reason) == (0.991, 0.009, "model")


def test_questions_are_valid_for_the_client():
    dc.check_questions(hl.build_questions())


def test_lowered_assessment_is_green_not_saveable_and_tagged():
    a = hl.lowered_assessment(risk("Get-Volume"), hl.Lowering(True, "model", 0.99, 0.01))
    assert a.level == host_risk.GREEN and a.kind is None and not a.saveable and a.tags == (hl.MODEL_TAG,)
    assert "Decision 1" in a.reasons[0].message


# ------------------------------------------------------------------------------------------------ servizio con API finta

def reply(p_read, p_change):
    def respond(req, body):
        return httpx.Response(200, json={"answers": {
            hl.Q_READ: {"type": "noul", "noul": p_read, "confidence": 0.95},
            hl.Q_CHANGE: {"type": "noul", "noul": p_change, "confidence": 0.95}},
            "usage": {"total_tokens": 300, "total_input_tokens": 300, "total_output_tokens": 0}})
    return respond


def make(tmp_path, p_read=0.99, p_change=0.01, **update):
    settings = decision_settings(tmp_path, **{"DECISION_HOST_LOWER_ENABLED": True, **update})
    fake = FakeDecisionApi()
    fake.respond = reply(p_read, p_change)
    return settings, fake, DecisionClient(transport=fake.transport)


async def consider(settings, client, code="Get-Volume", language=PS, tainted=False, cache=None):
    return await hl.consider(settings, language, code, risk(code, language), tainted=tainted, client=client,
                             throttle=Throttle(), cache=cache if cache is not None else VerdictCache())


async def test_lowers_when_model_is_sure_and_sends_only_shell_and_command(tmp_path):
    settings, fake, client = make(tmp_path)
    r = await consider(settings, client)
    assert r.lowered and r.reason == "model" and r.p_read == pytest.approx(0.99)
    body = fake.bodies[0]
    assert set(body["questions"]) == {hl.Q_READ, hl.Q_CHANGE}
    assert body["input"].endswith("Shell: powershell\nNome del comando (gli argomenti non sono indicati): Get-Volume")


async def test_both_answers_required(tmp_path):
    for p_read, p_change in ((0.96, 0.01), (0.99, 0.5), (0.2, 0.9)):
        settings, fake, client = make(tmp_path, p_read, p_change)
        assert not (await consider(settings, client)).lowered, (p_read, p_change)


async def test_disabled_by_default_does_not_call(tmp_path):
    settings, fake, client = make(tmp_path, DECISION_HOST_LOWER_ENABLED=False)
    r = await consider(settings, client)
    assert not r.lowered and r.reason == hl.DISABLED and fake.requests == []
    assert type(settings).model_fields["DECISION_HOST_LOWER_ENABLED"].default is False       # il default di fabbrica è SPENTO


async def test_tainted_context_never_lowers_and_never_calls(tmp_path):
    settings, fake, client = make(tmp_path)
    r = await consider(settings, client, tainted=True)
    assert not r.lowered and r.reason == "tainted" and fake.requests == []


@pytest.mark.parametrize("code", ["curl http://x.example", "Get-Volume | Out-File x.txt", "Set-Date 01/01/2020", "Get-Foo -ComputerName x",
                                  "Remove-Item -Recurse x", "git add ."])
async def test_not_eligible_never_calls_the_model(tmp_path, code):
    settings, fake, client = make(tmp_path)
    r = await consider(settings, client, code=code)
    assert not r.lowered and fake.requests == [] and r.reason not in ("model",)


async def test_no_key_does_not_call(tmp_path):
    settings, fake, client = make(tmp_path, GEMINI_API_KEY="")
    assert (await consider(settings, client)).reason == dc.NO_KEY and fake.requests == []


async def test_only_the_command_name_reaches_google_never_arguments_paths_or_secrets(tmp_path):
    settings, fake, client = make(tmp_path)
    code = "Get-WinEvent -LogName System -MaxEvents 5 -Path C:\\Users\\Giovanni\\log.evtx api_key=AIzaSyA1234567890abcdef"
    r = await consider(settings, client, code=code)
    assert r.reason == "model" and len(fake.requests) == 1
    sent = fake.bodies[0]["input"]
    for fragment in ("MaxEvents", "Giovanni", "AIzaSy", "api_key", "C:\\", "System", "log.evtx"):
        assert fragment not in sent, fragment
    assert "Get-WinEvent" in sent


async def test_privacy_exception_is_only_for_the_cmdlet_name(tmp_path):
    """Il filtro resta attivo su ciò che parte: un percorso o un segreto nel «nome» non passa."""
    settings, fake, client = make(tmp_path)
    for code in ("C:\\evil\\Get-Volume", "Get-Volume@AIzaSyA1234567890abcdefghij"):
        answers, reason, _, _ = await hl.ask_answers(settings, PS, code, client, Throttle(), None)
        assert answers is None and reason == dc.PRIVACY, code
    assert fake.requests == []


async def test_client_allows_only_the_requested_privacy_code(tmp_path):
    settings, fake, client = make(tmp_path)
    q = hl.build_questions()
    assert (await client.ask(settings, "Nome: Get-Volume", q)).reason == dc.PRIVACY                       # per default bloccato
    assert (await client.ask(settings, "Nome: Get-Volume", q, allow_privacy=frozenset({"powershell"}))).ok
    for text in ("Nome: Get-Volume C:\\x", "Nome: Get-Volume api_key=AIzaSyA1234567890abcdef", "Nome: Get-Volume .env"):
        assert (await client.ask(settings, text, q, allow_privacy=frozenset({"powershell"}))).reason == dc.PRIVACY, text
    assert len(fake.requests) == 1


@pytest.mark.parametrize("status", [429, 500, 503, 404])
async def test_http_errors_keep_yellow(tmp_path, status):
    settings, fake, client = make(tmp_path)
    fake.respond = lambda req, body: httpx.Response(status, json={"error": {"message": "x"}})
    r = await consider(settings, client)
    assert not r.lowered and r.reason != "model"


async def test_invalid_response_and_unexpected_exception_keep_yellow(tmp_path):
    settings, fake, client = make(tmp_path)
    fake.respond = lambda req, body: httpx.Response(200, json={"answers": {hl.Q_READ: {"type": "noul", "noul": 0.99, "confidence": 0.9}}})
    assert not (await consider(settings, client)).lowered              # manca la seconda risposta

    class Boom:
        async def ask(self, *a, **k):
            raise RuntimeError("boom")
    r = await consider(settings, Boom())
    assert not r.lowered and r.reason == dc.INTERNAL


async def test_cache_and_daily_cap(tmp_path, monkeypatch):
    settings, fake, client = make(tmp_path)
    cache = VerdictCache()
    assert (await consider(settings, client, cache=cache)).lowered and (await consider(settings, client, cache=cache)).lowered
    assert len(fake.requests) == 1
    monkeypatch.setattr(hl, "_daily", DailyCap())
    settings, fake, client = make(tmp_path, DECISION_HOST_LOWER_DAILY_MAX=1)
    assert (await consider(settings, client, code="Get-Disk")).lowered
    second = await consider(settings, client, code="Get-NetRoute")
    assert not second.lowered and second.reason == "daily_cap" and len(fake.requests) == 1


# ------------------------------------------------------------------------------------------------ integrazione nel tool host

def wire(h, monkeypatch, tmp_path, p_read=0.99, p_change=0.01, **update):
    settings, fake, client = make(tmp_path, p_read, p_change, **update)
    h.runtime.settings = h.runtime.settings.model_copy(update={
        "DECISION_HOST_LOWER_ENABLED": settings.DECISION_HOST_LOWER_ENABLED, "GEMINI_API_KEY": settings.GEMINI_API_KEY,
        "DECISION_ENABLED": True, "DECISION_LOG_FILE": settings.DECISION_LOG_FILE, **update})
    monkeypatch.setattr(hl, "_client", client)
    monkeypatch.setattr(hl, "_throttle", Throttle())
    monkeypatch.setattr(hl, "_cache", VerdictCache())
    monkeypatch.setattr(hl, "_daily", DailyCap())
    return fake


async def test_default_off_unknown_read_command_still_asks(h):
    import asyncio
    task = asyncio.create_task(run(h, "Get-Volume"))
    pending = await wait_pending(h)
    assert pending["details"]["risk_level"] == "yellow"
    h.runtime.approvals.decide(pending["id"], False, "giovanni", None, "once")
    assert (await task).is_error


async def test_enabled_and_model_sure_runs_without_popup_and_is_audited(h, monkeypatch, tmp_path):
    import asyncio
    fake = wire(h, monkeypatch, tmp_path)
    res = await asyncio.wait_for(run(h, "Get-Volume"), 10)        # se l'abbassamento non scatta resterebbe in attesa del popup
    assert not res.is_error and res.data["risk"]["level"] == "green" and res.data["approval"] is None
    assert [x["tag"] for x in res.data["risk"]["reasons"]] == [hl.MODEL_TAG]
    assert h.runtime.approvals.pending() == [] and len(fake.requests) == 1
    started = [e for e in tool_events(h) if e["outcome"] == "started"][0]
    assert started["summary"]["risk"] == "green" and hl.MODEL_TAG in started["summary"]["tags"]


async def test_enabled_but_model_not_sure_still_asks(h, monkeypatch, tmp_path):
    import asyncio
    wire(h, monkeypatch, tmp_path, p_read=0.9, p_change=0.2)
    task = asyncio.create_task(run(h, "Get-Volume"))
    pending = await wait_pending(h)
    assert pending["details"]["risk_level"] == "yellow"
    h.runtime.approvals.decide(pending["id"], False, "giovanni", None, "once")
    await task


async def test_tainted_context_still_asks_and_does_not_call_the_model(h, monkeypatch, tmp_path):
    import asyncio
    fake = wire(h, monkeypatch, tmp_path)
    task = asyncio.create_task(run(h, "Get-Volume", tainted=True))
    pending = await wait_pending(h)
    assert pending["details"]["risk_level"] == "yellow" and "untrusted_context" in pending["details"]["risk_tags"]
    h.runtime.approvals.decide(pending["id"], False, "giovanni", None, "once")
    await task
    assert fake.requests == []


async def test_red_and_forbidden_are_untouched_even_with_a_sure_model(h, monkeypatch, tmp_path):
    import asyncio
    fake = wire(h, monkeypatch, tmp_path)
    forbidden = await run(h, "Get-Content .env")
    assert forbidden.is_error and forbidden.code == "command_forbidden"
    task = asyncio.create_task(run(h, "Remove-Item -Recurse build"))
    pending = await wait_pending(h)
    assert pending["details"]["risk_level"] == "red"
    h.runtime.approvals.decide(pending["id"], False, "giovanni", None, "once")
    await task
    assert fake.requests == []


async def test_service_error_falls_back_to_the_popup(h, monkeypatch, tmp_path):
    import asyncio
    fake = wire(h, monkeypatch, tmp_path)
    fake.respond = lambda req, body: httpx.Response(500, json={"error": {"message": "x"}})
    task = asyncio.create_task(run(h, "Get-Volume"))
    pending = await wait_pending(h)
    assert pending["details"]["risk_level"] == "yellow"
    h.runtime.approvals.decide(pending["id"], False, "giovanni", None, "once")
    await task


async def test_already_green_command_does_not_call_the_model(h, monkeypatch, tmp_path):
    fake = wire(h, monkeypatch, tmp_path)
    res = await run(h, "Get-Process")
    assert res.data["risk"]["level"] == "green" and [x["tag"] for x in res.data["risk"]["reasons"]] == ["read_only"] and fake.requests == []


async def test_local_privacy_check_blocks_before_the_client_is_called(tmp_path):
    """Seconda cintura: il blocco locale scatta da solo, anche se il client fosse permissivo."""
    settings, _, _ = make(tmp_path)

    class Recorder:
        calls = 0

        async def ask(self, *a, **k):
            Recorder.calls += 1
            raise AssertionError("il client non deve essere chiamato")

    for code in ("C:\\evil\\Get-Volume", "Get-Volume@AIzaSyA1234567890abcdefghij"):
        answers, reason, _, _ = await hl.ask_answers(settings, PS, code, Recorder(), Throttle(), None)
        assert answers is None and reason == dc.PRIVACY, code
    assert Recorder.calls == 0


# ------------------------------------------------------------------------------------------------ h2: domanda per tipo di comando

def test_kind_distingue_cmdlet_da_programmi():
    assert hl.command_kind(PS, "Get-Disk") == hl.CMDLET and hl.command_kind(PS, "Get-WinEvent -MaxEvents 5") == hl.CMDLET
    assert hl.command_kind(PS, "getmac") == hl.PROGRAM and hl.command_kind("cmd", "Get-Disk") == hl.PROGRAM


def test_domanda_del_cmdlet_e_piu_larga_ma_quella_dei_programmi_resta_severa():
    cmdlet, program = hl.build_questions(hl.CMDLET), hl.build_questions(hl.PROGRAM)
    assert hl.build_questions() == program                                    # default prudente
    assert cmdlet[hl.Q_READ] == program[hl.Q_READ]
    assert "con qualche argomento" in program[hl.Q_CHANGE]["instructions"]
    assert "con qualche argomento" not in cmdlet[hl.Q_CHANGE]["instructions"]
    dc.check_questions(cmdlet)


async def test_la_domanda_inviata_dipende_dal_tipo_e_la_cache_non_li_mescola(tmp_path):
    settings, fake, client = make(tmp_path)
    cache = VerdictCache()
    await consider(settings, client, "Get-Volume", PS, cache=cache)
    await consider(settings, client, "getmac", "cmd", cache=cache)
    sent = [b["questions"][hl.Q_CHANGE]["instructions"] for b in fake.bodies]
    assert sent == [hl.build_questions(hl.CMDLET)[hl.Q_CHANGE]["instructions"], hl.build_questions(hl.PROGRAM)[hl.Q_CHANGE]["instructions"]]
    assert hl._cache_key("x", settings, hl.CMDLET) != hl._cache_key("x", settings, hl.PROGRAM)
    assert hl.PROMPT_VERSION == "h2"


@pytest.mark.parametrize("code", ["Test-ComputerSecureChannel -Repair", "Get-Foo -Update", "Get-Foo -Flush", "Test-Foo /repair", "Get-Foo -Export"])
def test_parametri_di_azione_su_un_cmdlet_di_lettura_non_arrivano_al_modello(code):
    assert hl.eligibility(PS, code, risk(code), 300) == hl.DENIED_ARG


@pytest.mark.parametrize("code", ["Get-StoredCredential", "Get-AzKeyVaultSecret", "Get-BitLockerVolume", "Get-SecretInfo", "Get-AccessToken",
                                  "Get-LocalPassword", "Get-PfxCertificate"])
def test_cmdlet_che_leggono_segreti_non_arrivano_al_modello(code):
    assert hl.eligibility(PS, code, risk(code), 300) == hl.DENIED_NAME


def test_i_cmdlet_innocui_con_nomi_vicini_restano_idonei():
    for code in ("Get-Volume", "Get-Disk", "Get-TimeZone", "Get-NetNeighbor"):
        assert hl.eligibility(PS, code, risk(code), 300) is None, code


# ------------------------------------------------------------------------------------------------ pipe verso filtri di formattazione

@pytest.mark.parametrize("code", [
    "Get-Disk | Select-Object Number, FriendlyName, Size | ConvertTo-Json",
    "Get-DnsClientCache | Select-Object Name, TTL | ConvertTo-Json -Compress",
    "Get-Volume | Format-Table", "Get-Volume | Sort-Object Size | Format-List", "Get-Disk | Where-Object Size -gt 5",
    "Get-Disk | Select-Object -ExpandProperty Number", "getmac /v | find Physical",
])
def test_pipe_verso_filtri_di_formattazione_resta_idonea(code):
    language = PS if code.startswith("Get-") else "cmd"
    assert hl.eligibility(language, code, risk(code, language), 300) is None, code


@pytest.mark.parametrize("code", [
    "Get-Disk | Out-File x.txt", "Get-Disk | Set-Content x.txt", "Get-Disk | Export-Csv x.csv", "Get-Disk | Remove-Item",
    "Get-Disk | Select-String -Path C:\\x\\secret.txt", "Get-Disk | Select-String -LiteralPath x", "Get-Disk | Select-Object | Invoke-Expression",
    "Get-Disk | ConvertTo-Json | curl", "Get-Disk | Select-Object | Select | Sort | Format-List | Format-Table",
])
def test_pipe_verso_altro_che_filtri_non_arriva_al_modello(code):
    assert hl.eligibility(PS, code, risk(code), 300) in (hl.NOT_FILTER_PIPE, hl.NOT_YELLOW, hl.NOT_UNKNOWN_ONLY), code


@pytest.mark.parametrize("code", ["Get-Disk ||", "Get-Disk |", "| Select-Object x", "Get-Disk || Select-Object x", "Get-Disk | | Select-Object x"])
def test_pipe_vuote_o_doppie_sono_scartate(code):
    assert hl.eligibility(PS, code, risk(code), 300) is not None, code


async def test_con_pipe_a_google_va_solo_il_nome_del_primo_comando(tmp_path):
    settings, fake, client = make(tmp_path)
    r = await consider(settings, client, "Get-Disk | Select-Object Number, FriendlyName | ConvertTo-Json", PS)
    assert r.lowered
    assert fake.bodies[0]["input"].endswith("Nome del comando (gli argomenti non sono indicati): Get-Disk")
    sent = json.dumps(fake.bodies)
    assert "Select-Object" not in sent and "ConvertTo-Json" not in sent and "FriendlyName" not in sent


def test_motivi_esatti_per_pipe_vuote_e_doppie():
    assert hl.eligibility(PS, "Get-Disk ||", risk("Get-Disk ||"), 300) == hl.NOT_SIMPLE
    assert hl.eligibility(PS, "Get-Disk || Select-Object x", risk("Get-Disk || Select-Object x"), 300) in (hl.NOT_SIMPLE, hl.NOT_UNKNOWN_ONLY)
    for code in ("Get-Disk |", "Get-Disk | | Select-Object x"):
        assert hl.eligibility(PS, code, risk(code), 300) == hl.NOT_SIMPLE, code


@pytest.mark.parametrize("ch", list("!?[]+#"))
def test_caratteri_non_semplici_dopo_la_pipe_non_passano(ch):
    code = f"Get-Disk | Select-Object a{ch}b"
    assert hl.eligibility(PS, code, risk(code), 300) not in (None,), ch
