"""Client di Gemini Decision 1 (Fase 10, blocco 10.1): ogni errore diventa un fallback con codice, mai un'eccezione."""
import asyncio
import json
import logging

import httpx
import pytest

from app.services import decision_client as dc
from app.services.decision_client import DecisionClient, check_questions, parse_answers, privacy_block_reason
from app.services.decision_router import build_questions
from tests.decision_support import FakeDecisionApi, answers_for, decision_settings

MSG = "crea un pdf con il riassunto del capitolo 3"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(tmp_path, api=None, **update):
    api = api or FakeDecisionApi()
    clock = Clock()
    return DecisionClient(transport=api.transport, clock=clock), api, decision_settings(tmp_path, **update), clock


# ------------------------------------------------------------------------------------------------ successo

async def test_richiesta_e_risposta_nel_formato_verificato(tmp_path):
    client, api, settings, _ = make(tmp_path, FakeDecisionApi(route="agent", confidence=0.9915, web=0.02, own=0.03))
    res = await client.ask(settings, MSG, build_questions())
    assert res.ok and res.reason is None and res.tokens == 190 and res.http_status == 200
    req = api.requests[0]
    assert req.method == "POST" and str(req.url) == "https://generativelanguage.googleapis.com/v1beta/decisions"
    assert req.headers["x-goog-api-key"] == settings.GEMINI_API_KEY and req.headers["content-type"] == "application/json"
    assert "key=" not in str(req.url)                       # la chiave non viaggia mai nell'URL
    body = api.bodies[0]
    assert body["model"] == "gemini-decision-1" and body["input"] == MSG
    assert set(body["questions"]) == {"rotta", "serve_web", "docs_propri"}
    assert set(body["questions"]["rotta"]["criteria"]) == {"direct", "rag", "web", "agent"}
    assert body["questions"]["serve_web"]["type"] == "noul"   # il tipo sì/no si scrive esattamente «noul»
    rotta = res.answers["rotta"]
    assert rotta["choice"] == "agent" and rotta["confidence"] == 0.9915 and abs(sum(rotta["probabilities"].values()) - 1) < 1e-9
    assert res.answers["serve_web"]["p"] == 0.02
    snap = client.snapshot(settings)
    assert snap["attempts"] == 1 and snap["successes"] == 1 and snap["input_tokens"] == 190 and snap["latency_ms"]["samples"] == 1


async def test_il_prefisso_gemini_del_modello_si_toglie(tmp_path):
    client, api, settings, _ = make(tmp_path, DECISION_MODEL="gemini/gemini-decision-1")
    await client.ask(settings, MSG, build_questions())
    assert api.bodies[0]["model"] == "gemini-decision-1"


async def test_il_messaggio_si_taglia_al_massimo_configurato(tmp_path):
    client, api, settings, _ = make(tmp_path, DECISION_MAX_INPUT_CHARS=50)
    await client.ask(settings, "a" * 500, build_questions())
    assert len(api.bodies[0]["input"]) == 50


# ------------------------------------------------------------------------------------------------ chiamate che non partono

@pytest.mark.parametrize("update,reason", [({"DECISION_ENABLED": False}, "disabled"), ({"GEMINI_API_KEY": ""}, "no_api_key")])
async def test_disattivato_o_senza_chiave_non_chiama_google(tmp_path, update, reason):
    client, api, settings, _ = make(tmp_path, **update)
    res = await client.ask(settings, MSG, build_questions())
    assert not res.ok and res.reason == reason and api.requests == []
    assert client.snapshot(settings)["skipped_by_reason"] == {reason: 1} and client.snapshot(settings)["attempts"] == 0


async def test_messaggio_vuoto_non_parte(tmp_path):
    client, api, settings, _ = make(tmp_path)
    res = await client.ask(settings, "   \n ", build_questions())
    assert res.reason == "empty_input" and api.requests == []


@pytest.mark.parametrize("text,code", [
    ("la mia chiave è AIzaSyA1B2C3D4E5F6G7H8I9J0K1L2M3N4O5", "api_key"),
    ("usa sk-abcdefghijklmnop1234 per OmniRoute", "api_key"),
    ("-----BEGIN OPENSSH PRIVATE KEY-----\nxx", "private_key"),
    ("password: hunter2hunter2", "credential"),
    ("GEMINI_API_KEY=abc123", "env_line"),
    ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123", "token"),
    ("apri il file .env e dimmi cosa c'è", "env_file"),
    ("leggi secrets/host_bridge/id_ed25519", "secrets_dir"),
    ("copia la chiave id_ed25519 sul server", "ssh_material"),
    ("apri C:\\Users\\Giovanni\\Desktop\\x.txt", "windows_path"),
    ("mostra il contenuto di /workspace/mio-progetto/a.py", "internal_path"),
    ("lancia Get-ChildItem sul desktop", "powershell"),
])
async def test_il_filtro_privacy_blocca_segreti_percorsi_e_comandi(tmp_path, text, code):
    assert privacy_block_reason(text) == code
    client, api, settings, _ = make(tmp_path)
    res = await client.ask(settings, text, build_questions())
    assert res.reason == "privacy_blocked" and api.requests == []
    assert client.breaker.snapshot()["consecutive_failures"] == 0   # un blocco di privacy non è un errore del servizio


@pytest.mark.parametrize("text", [
    MSG, "Che tempo fa a Bari domani?", "spiegami il teorema di Bayes", "quanto fa 12 per 7?",
    "cerca online le ultime novità su Next.js 15", "riassumi il capitolo 2 dei miei appunti di statistica",
    "il token di attenzione nei transformer come funziona?", "come si usa il comando ls?",
])
def test_messaggi_normali_passano_il_filtro(text):
    assert privacy_block_reason(text) is None


# ------------------------------------------------------------------------------------------------ errori

@pytest.mark.parametrize("status,body,reason", [
    (401, {"error": {"code": 401, "message": "API key not valid"}}, "auth"),
    (403, {"error": {"code": 403, "message": "denied"}}, "auth"),
    # Corpo reale di Google per chiave non valida (verificato con la sonda): HTTP 400, non 401.
    (400, {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT",
                     "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID",
                                  "domain": "googleapis.com"}]}}, "auth"),
    (400, {"error": {"code": 400, "message": "boh", "details": [{"reason": "API_KEY_INVALID"}]}}, "auth"),
    (400, {"error": {"code": 400, "message": "Invalid value", "status": "INVALID_ARGUMENT", "details": [{"reason": "OTHER"}]}}, "bad_request"),
    (404, {"error": {"message": "Requested model not found...", "code": "not_found"}}, "not_found"),
    (429, {"error": {"code": 429, "message": "quota"}}, "rate_limited"),
    (500, {"error": {"code": 500, "message": "boom"}}, "server_error"),
    (503, {}, "server_error"),
    (400, {"error": {"code": "safety", "message": "Request blocked due to safety violations (harmful content)."}}, "safety_block"),
    (400, {"error": {"code": "model_endpoint_mismatch", "message": "x"}}, "bad_request"),
    (422, {"error": {"message": "x"}}, "bad_request"),
    (302, {}, "http_error"),
])
async def test_errori_http_diventano_fallback_con_codice(tmp_path, status, body, reason):
    api = FakeDecisionApi()
    api.respond = lambda req, b: httpx.Response(status, json=body)
    client, _, settings, _ = make(tmp_path, api)
    res = await client.ask(settings, MSG, build_questions())
    assert not res.ok and res.reason == reason and res.http_status == status and res.answers is None
    assert client.snapshot(settings)["errors_by_reason"] == {reason: 1}


def _valid(body, **kw):
    return answers_for(body, **kw)


def _mut(fn):
    def respond(req, body):
        data = _valid(body, route="agent")
        fn(data)
        return httpx.Response(200, json=data)
    return respond


@pytest.mark.parametrize("name,mutate", [
    ("choice sconosciuta", lambda d: d["answers"]["rotta"].update(choice="altro")),
    ("manca una domanda", lambda d: d["answers"].pop("serve_web")),
    ("manca answers", lambda d: d.pop("answers")),
    ("probabilità che non sommano 1", lambda d: d["answers"]["rotta"]["probabilities"].update(direct=0.9)),
    ("probabilità mancante", lambda d: d["answers"]["rotta"]["probabilities"].pop("web")),
    ("la scelta non è la più probabile", lambda d: d["answers"]["rotta"].update(choice="direct")),
    ("confidenza oltre 1", lambda d: d["answers"]["rotta"].update(confidence=1.5)),
    ("confidenza booleana", lambda d: d["answers"]["rotta"].update(confidence=True)),
    ("noul fuori scala", lambda d: d["answers"]["serve_web"].update(noul=1.7)),
    ("noul stringa", lambda d: d["answers"]["serve_web"].update(noul="0.5")),
    ("tipo diverso", lambda d: d["answers"]["serve_web"].update(type="choice")),
    ("answers non è un oggetto", lambda d: d.update(answers=[])),
])
async def test_risposte_non_valide_sono_un_fallback(tmp_path, name, mutate):
    api = FakeDecisionApi()
    api.respond = _mut(mutate)
    client, _, settings, _ = make(tmp_path, api)
    res = await client.ask(settings, MSG, build_questions())
    assert not res.ok and res.reason == "invalid_response", name


async def test_confidenza_nan_non_e_valida(tmp_path):
    api = FakeDecisionApi()
    api.respond = lambda req, b: httpx.Response(200, content=json.dumps(_valid(b, route="agent")).replace("0.95,", "NaN,", 1).encode())
    client, _, settings, _ = make(tmp_path, api)
    assert (await client.ask(settings, MSG, build_questions())).reason == "invalid_response"


async def test_json_illeggibile(tmp_path):
    api = FakeDecisionApi()
    api.respond = lambda req, b: httpx.Response(200, content=b"<html>non json</html>")
    client, _, settings, _ = make(tmp_path, api)
    assert (await client.ask(settings, MSG, build_questions())).reason == "invalid_response"


async def test_timeout_totale_rapido(tmp_path):
    api = FakeDecisionApi()

    async def slow(req, body):
        await asyncio.sleep(2)
        return httpx.Response(200, json=answers_for(body))
    api.respond = slow
    client, _, settings, _ = make(tmp_path, api, DECISION_TIMEOUT_S=0.2)
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    res = await client.ask(settings, MSG, build_questions())
    assert res.reason == "timeout" and loop.time() - t0 < 1.0


async def test_errore_di_rete_e_imprevisto(tmp_path):
    api = FakeDecisionApi()
    api.respond = lambda req, b: (_ for _ in ()).throw(httpx.ConnectError("Could not resolve host"))
    client, _, settings, _ = make(tmp_path, api)
    assert (await client.ask(settings, MSG, build_questions())).reason == "network"
    api.respond = lambda req, b: (_ for _ in ()).throw(RuntimeError("bug"))
    assert (await client.ask(settings, MSG, build_questions())).reason == "internal_error"


async def test_la_chiave_non_compare_in_log_errori_e_contatori(tmp_path, caplog):
    api = FakeDecisionApi()
    key = "AIza-test-key-0123456789abcdef"
    api.respond = lambda req, b: httpx.Response(400, json={"error": {"code": "bad", "message": f"invalid {key}"}})
    client, _, settings, _ = make(tmp_path, api)
    with caplog.at_level(logging.DEBUG):
        res = await client.ask(settings, MSG, build_questions())
    assert key not in (res.detail or "") and "***" in res.detail
    assert key not in caplog.text and key not in json.dumps(client.snapshot(settings))


# ------------------------------------------------------------------------------------------------ interruttore

def failing(api, status=500):
    api.respond = lambda req, b: httpx.Response(status, json={"error": {"code": status}})


async def test_l_interruttore_si_apre_dopo_errori_consecutivi(tmp_path):
    api = FakeDecisionApi()
    failing(api)
    client, _, settings, clock = make(tmp_path, api, DECISION_BREAKER_FAILURES=3, DECISION_BREAKER_COOLDOWN_S=60)
    for _ in range(3):
        assert (await client.ask(settings, MSG, build_questions())).reason == "server_error"
    assert client.breaker.state() == "open"
    n = len(api.requests)
    res = await client.ask(settings, MSG, build_questions())
    assert res.reason == "breaker_open" and len(api.requests) == n      # aperto: nessuna chiamata a Google
    assert client.snapshot(settings)["breaker"]["opens"] == 1


async def test_un_successo_azzera_gli_errori_consecutivi(tmp_path):
    api = FakeDecisionApi()
    client, _, settings, _ = make(tmp_path, api, DECISION_BREAKER_FAILURES=3)
    failing(api)
    await client.ask(settings, MSG, build_questions()); await client.ask(settings, MSG, build_questions())
    api.respond = None
    assert (await client.ask(settings, MSG, build_questions())).ok
    failing(api)
    await client.ask(settings, MSG, build_questions()); await client.ask(settings, MSG, build_questions())
    assert client.breaker.state() == "closed"                          # 2+2 non consecutivi: mai 3 di fila


async def test_mezza_apertura_una_sola_prova_poi_si_richiude(tmp_path):
    api = FakeDecisionApi()
    failing(api)
    client, _, settings, clock = make(tmp_path, api, DECISION_BREAKER_FAILURES=2, DECISION_BREAKER_COOLDOWN_S=30)
    await client.ask(settings, MSG, build_questions()); await client.ask(settings, MSG, build_questions())
    clock.t += 31
    assert client.breaker.state() == "half_open"
    gate = asyncio.Event()

    async def slow_ok(req, body):
        await gate.wait()
        return httpx.Response(200, json=answers_for(body))
    api.respond = slow_ok
    probe = asyncio.create_task(client.ask(settings, MSG, build_questions()))
    await asyncio.sleep(0.05)
    second = await client.ask(settings, MSG, build_questions())         # mentre la prova è in corso: niente altre chiamate
    assert second.reason == "breaker_open"
    gate.set()
    assert (await probe).ok and client.breaker.state() == "closed"


async def test_prova_fallita_riapre_con_nuovo_cooldown(tmp_path):
    api = FakeDecisionApi()
    failing(api)
    client, _, settings, clock = make(tmp_path, api, DECISION_BREAKER_FAILURES=2, DECISION_BREAKER_COOLDOWN_S=30)
    await client.ask(settings, MSG, build_questions()); await client.ask(settings, MSG, build_questions())
    clock.t += 31
    assert (await client.ask(settings, MSG, build_questions())).reason == "server_error"   # la prova
    assert client.breaker.state() == "open"
    assert (await client.ask(settings, MSG, build_questions())).reason == "breaker_open"
    clock.t += 31
    assert client.breaker.state() == "half_open"


async def test_prova_annullata_libera_l_interruttore(tmp_path):
    api = FakeDecisionApi()
    failing(api)
    client, _, settings, clock = make(tmp_path, api, DECISION_BREAKER_FAILURES=1, DECISION_BREAKER_COOLDOWN_S=10)
    await client.ask(settings, MSG, build_questions())
    clock.t += 11

    async def hang(req, body):
        await asyncio.sleep(30)
    api.respond = hang
    task = asyncio.create_task(client.ask(settings, MSG, build_questions(), ))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.breaker.state() == "half_open"                         # non è rimasta «in prova» per sempre


async def test_il_test_manuale_ignora_l_interruttore(tmp_path):
    api = FakeDecisionApi()
    failing(api)
    client, _, settings, _ = make(tmp_path, api, DECISION_BREAKER_FAILURES=1)
    await client.ask(settings, MSG, build_questions())
    api.respond = None
    assert (await client.ask(settings, MSG, build_questions())).reason == "breaker_open"
    assert (await client.ask(settings, MSG, build_questions(), bypass_breaker=True)).ok
    assert client.breaker.state() == "closed"


# ------------------------------------------------------------------------------------------------ domande e validazione

def test_domande_mal_descritte_non_partono_mai():
    with pytest.raises(ValueError):
        check_questions({"x": {"type": "score", "instructions": "?", "criteria": ["a", "b"]}})   # «score»: formato non verificato
    with pytest.raises(ValueError):
        check_questions({"x": {"type": "choice", "instructions": "?", "criteria": {"solo": "uno"}}})
    with pytest.raises(ValueError):
        check_questions({"x": {"type": "noul", "instructions": " "}})
    with pytest.raises(ValueError):
        check_questions({})


def test_parse_answers_risposta_reale_di_esempio():
    q = {"rotta": {"type": "choice", "instructions": "?", "criteria": {"direct": "a", "agent": "b", "web": "c"}},
         "serve_file": {"type": "noul", "instructions": "?"}}
    payload = {"answers": {"rotta": {"type": "choice", "choice": "agent", "confidence": 0.9915, "probabilities": {"direct": 0.0043, "agent": 0.9915, "web": 0.0042}},
                           "serve_file": {"type": "noul", "noul": 0.9794, "confidence": 0.9794}},
               "usage": {"total_tokens": 190}}
    out = parse_answers(q, payload)
    assert out["rotta"]["choice"] == "agent" and out["serve_file"]["p"] == 0.9794


def test_percentili():
    assert dc._percentile([], 0.5) is None
    assert dc._percentile([10, 20, 30, 40], 0.5) == 20 and dc._percentile([10, 20, 30, 40], 0.95) == 40


def test_allow_salta_solo_i_codici_ammessi_e_controlla_tutti_gli_altri():
    key = "AIzaSyA1234567890abcdefghijklmnop"
    assert dc.privacy_block_reason("C:\\x\\y.txt") == "windows_path"
    assert dc.privacy_block_reason("C:\\x\\y.txt", dc.SOFT_PRIVACY) is None
    assert dc.privacy_block_reason(f"C:\\x\\y.txt {key}", dc.SOFT_PRIVACY) == "api_key"
    assert dc.privacy_block_reason("C:\\x\\.ssh\\id_rsa e Get-Disk", dc.SOFT_PRIVACY) == "ssh_material"
    assert dc.privacy_block_reason("Get-Disk e .env", frozenset({"powershell"})) == "env_file"
    assert dc.privacy_block_reason("leggi .env", dc.SOFT_PRIVACY) == "env_file"
    assert {"env_file", "secrets_dir", "ssh_material", "api_key", "token", "credential", "private_key", "env_line"}.isdisjoint(dc.SOFT_PRIVACY)


def test_l_eccezione_non_puo_mai_riguardare_un_segreto_neanche_per_errore_del_chiamante():
    key = "AIzaSyA1234567890abcdefghijklmnop"
    everything = frozenset({"api_key", "token", "credential", "private_key", "env_line", "env_file", "secrets_dir", "ssh_material"})
    for text in (key, "leggi .env", "ssh C:\\x\\.ssh\\id_rsa", "password: hunter2hunter2", "secrets/db.txt", "FOO_TOKEN=abcdefghij"):
        assert dc.privacy_block_reason(text, everything) is not None, text
