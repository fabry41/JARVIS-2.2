"""
Host-Bridge (Fase 8, Blocco 8.2): costruzione della riga di comando ed esecuzione dei comandi sull'host.

Il «Windows» è un vero server SSH in-process: i test decidono cosa risponde (stdout, stderr, codice di uscita, silenzi,
flussi infiniti) e contano connessioni e sessioni. Quello che NON si può provare qui — che PowerShell reale interpreti
lo script — lo prova `POST /tools/host/selftest` sul PC vero (collaudo del blocco).
"""
import asyncio
import base64
import json
import re

import asyncssh
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.services import host_bridge as hb
from app.services.host_bridge import HostBridge, HostBridgeError, build_remote_command
from tests.test_host_bridge import (  # noqa: F401 - le fixture si importano per nome
    PASSPHRASE, _known_hosts_line, api, audit_events, world,
)

pytestmark = pytest.mark.filterwarnings("ignore:Warning. bcrypt.kdf:UserWarning")


def decode_script(command: str) -> str:
    payload = command.split("-EncodedCommand ", 1)[1]
    return base64.b64decode(payload).decode("utf-16-le")


async def until(predicate, timeout=5.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "condizione non raggiunta in tempo"
        await asyncio.sleep(0.02)


@pytest.fixture
def host(world):
    """Un HostBridge pronto, con sessioni consentite e un registro dei comandi ricevuti dal «Windows» finto."""
    _install_use(world)
    world.bridge = lambda **overrides: HostBridge(world.make_settings(**overrides))
    return world


# --------------------------------------------------------------------------- costruzione della riga di comando

def test_powershell_command_carries_the_code_only_inside_base64():
    command = build_remote_command("powershell", "Get-Process | Sort-Object WorkingSet", 2000)
    assert command.startswith("powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -OutputFormat Text -EncodedCommand ")
    payload = command.split("-EncodedCommand ", 1)[1]
    assert payload.replace("+", "").replace("/", "").replace("=", "").isalnum()
    assert "Get-Process" not in command
    script = decode_script(command)
    assert "Get-Process | Sort-Object WorkingSet" in script
    assert script.startswith("$ProgressPreference='SilentlyContinue'")
    assert "UTF8Encoding($false)" in script and "exit $__rc" in script


@pytest.mark.parametrize("code", [
    "Write-Output 'a'; Remove-Item x & calc.exe", 'echo "virgolette" `backtick` $(subshell) > file',
    "riga1\nriga2\r\nriga3", "perché è già così € 日本語 😀", "'; exit 99; '", '" & del /s /q C:\\ & "',
])
def test_powershell_code_cannot_escape_the_encoding(code):
    command = build_remote_command("powershell", code, 2000)
    head, _, payload = command.partition(" -EncodedCommand ")
    assert head + " -EncodedCommand " == hb._POWERSHELL_HEAD
    assert re.fullmatch(r"[A-Za-z0-9+/=]+", payload)
    assert "&" not in command and '"' not in command
    assert code.replace("\r\n", "\n") in decode_script(command)


def test_powershell_normalizes_line_endings():
    script = decode_script(build_remote_command("powershell", "a\r\nb\rc", 2000))
    assert "a\nb\nc" in script and "\r" not in script


def test_cmd_command_uses_utf8_codepage_and_single_line():
    assert build_remote_command("cmd", "dir C:\\", 2000) == 'cmd.exe /d /s /c "chcp 65001>nul & dir C:\\"'


@pytest.mark.parametrize("language,code,expected", [
    ("bash", "ls", hb.BAD_LANGUAGE), ("", "ls", hb.BAD_LANGUAGE), ("PowerShell", "ls", hb.BAD_LANGUAGE),
    ("powershell", "", hb.BAD_CODE), ("powershell", "   \n ", hb.BAD_CODE), ("cmd", "", hb.BAD_CODE),
    ("powershell", "a\x00b", hb.BAD_CODE), ("cmd", "a\x00b", hb.BAD_CODE),
    ("cmd", "dir\nformat c:", hb.BAD_CODE), ("cmd", "dir\r& calc", hb.BAD_CODE), ("cmd", "dir\x1b[31m", hb.BAD_CODE),
    ("powershell", "\ud800", hb.BAD_CODE),
    ("powershell", "x" * 2001, hb.CODE_TOO_LONG), ("cmd", "x" * 2001, hb.CODE_TOO_LONG),
    ("powershell", "😀" * 2000, hb.COMMAND_TOO_LONG),
])
def test_unacceptable_commands_are_rejected_with_a_stable_code(language, code, expected):
    with pytest.raises(HostBridgeError) as exc:
        build_remote_command(language, code, 2000)
    assert exc.value.code == expected


def test_the_longest_plain_ascii_command_fits_the_windows_command_line():
    command = build_remote_command("powershell", "a" * 2000, 2000)
    assert len(command) < hb.MAX_COMMAND_LINE
    assert len(build_remote_command("cmd", "a" * 2000, 2000)) < hb.MAX_COMMAND_LINE


def test_the_char_limit_follows_the_setting():
    build_remote_command("powershell", "a" * 50, 50)
    with pytest.raises(HostBridgeError) as exc:
        build_remote_command("powershell", "a" * 51, 50)
    assert exc.value.code == hb.CODE_TOO_LONG


# ----------------------------------------------------------------------------------------------- impostazioni

def test_execution_settings_defaults_and_limits():
    s = Settings(_env_file=None)
    assert (s.HOST_TERMINAL_TIMEOUT_S, s.HOST_TERMINAL_MAX_TIMEOUT_S) == (30, 120)
    assert s.HOST_TERMINAL_MAX_OUTPUT_BYTES == 65536 and s.HOST_TERMINAL_MAX_CODE_CHARS == 10_000 and s.AGENT_MAX_STEPS == 16


@pytest.mark.parametrize("overrides", [
    {"HOST_TERMINAL_TIMEOUT_S": 0}, {"HOST_TERMINAL_MAX_TIMEOUT_S": 0}, {"HOST_TERMINAL_MAX_OUTPUT_BYTES": 0},
    {"HOST_TERMINAL_MAX_CODE_CHARS": 0}, {"HOST_TERMINAL_TIMEOUT_S": 200, "HOST_TERMINAL_MAX_TIMEOUT_S": 100},
    {"HOST_TERMINAL_MAX_CODE_CHARS": 20_001},
])
def test_execution_settings_reject_bad_values(overrides):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **overrides)


def test_timeout_is_clamped_between_one_second_and_the_maximum():
    bridge = HostBridge(Settings(_env_file=None))
    assert bridge.clamp_timeout(None) == 30.0
    assert bridge.clamp_timeout(0.2) == 1.0 and bridge.clamp_timeout(-5) == 1.0
    assert bridge.clamp_timeout(50) == 50.0 and bridge.clamp_timeout(9999) == 120.0


# ------------------------------------------------------------------------------------------------ esecuzione

async def test_run_returns_stdout_stderr_and_exit_code_over_one_session(host):
    async def handler(process):
        process.stdout.write("fuori\n".encode())
        process.stderr.write("dentro\n".encode())
        process.exit(3)

    host.use(handler)
    result = await host.bridge().run("powershell", "Get-Date")
    assert (result.exit_code, result.stdout, result.stderr) == (3, "fuori\n", "dentro\n")
    assert result.ok is False and not (result.timed_out or result.truncated or result.overflow or result.aborted)
    assert (host.stats.connections, host.stats.sessions, host.stats.auth_ok) == (1, 1, 1)
    assert decode_script(host.commands[0]).count("Get-Date") == 1


async def test_run_exit_zero_is_ok(host):
    async def handler(process):
        process.stdout.write(b"x")
        process.exit(0)

    host.use(handler)
    assert (await host.bridge().run("cmd", "echo x")).ok is True


async def test_run_gives_the_command_an_empty_stdin(host):
    async def handler(process):
        data = await asyncio.wait_for(process.stdin.read(), 3)
        process.stdout.write(repr(data).encode())
        process.exit(0)

    host.use(handler)
    assert (await host.bridge().run("powershell", "Read-Host")).stdout == "b''"


async def test_run_reassembles_utf8_characters_split_across_reads_and_streams_them_live(host):
    async def handler(process):
        raw = "perché €".encode()
        for i in range(0, len(raw), 1):
            process.stdout.write(raw[i:i + 1])
            await process.stdout.drain()
            await asyncio.sleep(0.005)
        process.exit(0)

    host.use(handler)
    live = []
    result = await host.bridge().run("powershell", "x", on_output=lambda stream, text: live.append((stream, text)))
    assert result.stdout == "perché €"
    assert "".join(t for s, t in live if s == "stdout") == "perché €"
    assert all(s == "stdout" for s, _ in live)


async def test_run_strips_a_leading_utf8_bom(host):
    async def handler(process):
        process.stdout.write(b"\xef\xbb\xbfciao")
        process.stderr.write(b"\xef\xbb\xbferr")
        process.exit(0)

    host.use(handler)
    result = await host.bridge().run("powershell", "x")
    assert (result.stdout, result.stderr) == ("ciao", "err")


async def test_run_decodes_invalid_bytes_without_failing(host):
    async def handler(process):
        process.stdout.write(b"ok \xff\xfe fine")
        process.exit(0)

    host.use(handler)
    result = await host.bridge().run("powershell", "x")
    assert result.stdout.startswith("ok ") and result.stdout.endswith(" fine") and result.exit_code == 0


async def test_a_failing_output_listener_does_not_break_the_command(host):
    async def handler(process):
        process.stdout.write(b"abc")
        process.exit(0)

    host.use(handler)

    def broken(stream, text):
        raise RuntimeError("boom")

    result = await host.bridge().run("powershell", "x", on_output=broken)
    assert result.stdout == "abc" and result.exit_code == 0


async def test_output_over_the_cap_is_truncated_with_a_notice(host):
    async def handler(process):
        process.stdout.write(b"a" * 3000)
        process.stderr.write(b"b" * 1500)
        process.exit(0)

    host.use(handler)
    result = await host.bridge(HOST_TERMINAL_MAX_OUTPUT_BYTES=1024).run("powershell", "x")
    assert result.truncated is True and result.overflow is False and result.exit_code == 0
    assert result.stdout.startswith("a" * 1024) and "output troncato: 3000 byte" in result.stdout
    assert result.stderr.startswith("b" * 1024) and "output troncato: 1500 byte" in result.stderr
    assert (result.stdout_bytes, result.stderr_bytes) == (3000, 1500)
    assert result.stdout.split("\n")[0] == "a" * 1024


async def test_endless_output_cuts_the_connection(host):
    async def handler(process):
        try:
            for _ in range(400):
                process.stdout.write(b"z" * 4096)
                await process.stdout.drain()
        except (BrokenPipeError, ConnectionError, asyncssh.Error):
            pass

    host.use(handler)
    started = asyncio.get_running_loop().time()
    result = await host.bridge(HOST_TERMINAL_MAX_OUTPUT_BYTES=1024).run("powershell", "x")
    assert result.overflow is True and result.truncated is True and result.exit_code is None and result.ok is False
    assert result.stdout_bytes > 1024 * hb.OVERFLOW_FACTOR
    assert result.stdout_bytes < 400 * 4096          # non si è aspettato la fine del flusso
    assert asyncio.get_running_loop().time() - started < 10
    assert host.bridge().running == 0


async def test_run_times_out_and_closes_the_connection(host):
    closed = asyncio.Event()

    async def handler(process):
        try:
            await process.wait_closed()
        finally:
            closed.set()

    host.use(handler)
    bridge = host.bridge()
    started = asyncio.get_running_loop().time()
    result = await bridge.run("powershell", "Start-Sleep 99", timeout_s=1)
    assert result.timed_out is True and result.exit_code is None and result.ok is False
    assert 0.9 < asyncio.get_running_loop().time() - started < 6
    await asyncio.wait_for(closed.wait(), 3)         # il «Windows» ha visto cadere la connessione
    assert bridge.running == 0


async def test_requested_timeout_is_capped_by_the_setting(host):
    async def handler(process):
        await process.wait_closed()

    host.use(handler)
    started = asyncio.get_running_loop().time()
    result = await host.bridge(HOST_TERMINAL_TIMEOUT_S=1, HOST_TERMINAL_MAX_TIMEOUT_S=2).run("powershell", "x", timeout_s=3600)
    assert result.timed_out is True
    assert asyncio.get_running_loop().time() - started < 6


async def test_abort_all_stops_running_commands_immediately(host):
    async def handler(process):
        await process.wait_closed()

    host.use(handler)
    bridge = host.bridge()
    task = asyncio.create_task(bridge.run("powershell", "Start-Sleep 99", timeout_s=60))
    await until(lambda: bridge.running == 1 and host.stats.sessions == 1)
    assert bridge.abort_all() == 1
    result = await asyncio.wait_for(task, 5)
    assert result.aborted is True and result.exit_code is None and result.ok is False and result.timed_out is False
    assert bridge.running == 0 and bridge.abort_all() == 0


async def test_cancelling_the_request_closes_the_connection_and_frees_the_slot(host):
    closed = asyncio.Event()

    async def handler(process):
        try:
            await process.wait_closed()
        finally:
            closed.set()

    host.use(handler)
    bridge = host.bridge()
    task = asyncio.create_task(bridge.run("powershell", "Start-Sleep 99", timeout_s=60))
    await until(lambda: bridge.running == 1 and host.stats.sessions == 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(closed.wait(), 3)
    assert bridge.running == 0 and bridge._slots._value == hb.MAX_CONCURRENT_RUNS


async def test_too_many_simultaneous_commands_are_refused_without_connecting(host):
    async def handler(process):
        await process.wait_closed()

    host.use(handler)
    bridge = host.bridge()
    tasks = [asyncio.create_task(bridge.run("powershell", "Start-Sleep 99", timeout_s=60)) for _ in range(hb.MAX_CONCURRENT_RUNS)]
    await until(lambda: bridge.running == hb.MAX_CONCURRENT_RUNS and host.stats.sessions == hb.MAX_CONCURRENT_RUNS)
    connections = host.stats.connections
    with pytest.raises(HostBridgeError) as exc:
        await bridge.run("powershell", "Get-Date")
    assert exc.value.code == hb.BUSY and host.stats.connections == connections
    bridge.abort_all()
    await asyncio.gather(*tasks)
    # Liberati i posti, si può di nuovo eseguire.
    async def quick(process):
        process.exit(0)
    host.use(quick)
    assert (await bridge.run("powershell", "Get-Date")).exit_code == 0


async def test_unacceptable_requests_never_open_a_connection(host):
    host.use(lambda process: asyncio.sleep(0))
    bridge = host.bridge()
    for language, code in (("bash", "ls"), ("powershell", ""), ("cmd", "a\nb"), ("powershell", "x" * 10_001)):
        with pytest.raises(HostBridgeError):
            await bridge.run(language, code)
    assert host.stats.connections == 0 and bridge._slots._value == hb.MAX_CONCURRENT_RUNS


async def test_run_never_executes_on_an_impostor_host(host):
    host.use(lambda process: asyncio.sleep(0))
    host.known.write_text(_known_hosts_line(f"[127.0.0.1]:{host.port}", asyncssh.generate_private_key("ssh-ed25519")), encoding="utf-8")
    bridge = host.bridge()
    with pytest.raises(HostBridgeError) as exc:
        await bridge.run("powershell", "Get-Date")
    assert exc.value.code == hb.HOST_KEY_MISMATCH
    assert host.commands == [] and host.stats.sessions == 0
    assert bridge._slots._value == hb.MAX_CONCURRENT_RUNS and bridge.running == 0


async def test_connection_lost_mid_command_is_a_clear_error(host):
    async def handler(process):
        process.channel.get_connection().abort()      # il «Windows» stacca la spina

    host.use(handler)
    bridge = host.bridge()
    with pytest.raises(HostBridgeError) as exc:
        await bridge.run("powershell", "Get-Date")
    assert exc.value.code == hb.CONNECTION_FAILED and bridge.running == 0
    assert "Traceback" not in exc.value.message


# --------------------------------------------------------------------------------------------------- selftest

class _Proc:
    """La sessione vista dal «Windows» finto: `command` senza il prefisso con l'id; il resto è quello vero."""

    def __init__(self, process, command):
        self._process, self.command = process, command

    def __getattr__(self, name):
        return getattr(self._process, name)


_MARKER = re.compile(r"^set JARVIS_RUN=([0-9a-f]{16})& ")


def _install_use(world):
    """
    Il «Windows» finto: registra i comandi (senza il prefisso `set JARVIS_RUN=<id>&`, di cui tiene gli id in
    `world.run_ids`) e risponde da solo alle richieste di arresto (`world.kills` = id fermati). Ogni test sceglie il
    comportamento per i comandi normali con `world.use(handler)`.
    """
    world.state.allow_sessions = True
    world.commands = []
    world.run_ids = []
    world.kills = []
    world.kill_behaviour = "ok"          # "ok" | "fail" | "hang"

    def use(handler):
        async def wrapped(process):
            command = process.command
            if "-EncodedCommand " in command and "taskkill.exe" in decode_script(command):
                if getattr(world, "on_kill", None):
                    world.on_kill()
                m = re.search(r"JARVIS_RUN=([0-9a-f]{16})", decode_script(command))
                world.kills.append(m.group(1))
                if world.kill_behaviour == "hang":
                    await asyncio.sleep(60)
                elif world.kill_behaviour == "fail":
                    process.stderr.write(b"errore\r\n")
                    process.exit(1)
                else:
                    process.stdout.write(b"killed=1\r\n")
                    process.exit(0)
                return
            m = _MARKER.match(command)
            if m:
                world.run_ids.append(m.group(1))
                command = command[m.end():]
            world.commands.append(command)
            await handler(_Proc(process, command))
        world.state.handler = wrapped

    world.use = use


def _windows_emulator(host, *, wrong_exit_codes=False):
    if not hasattr(host, "use"):
        _install_use(host)
    async def handler(process):
        command = process.command
        if command.startswith("powershell.exe") and len(command) < 1000 and "OpenStandardInput" in decode_script(command):
            data = await asyncio.wait_for(process.stdin.read(), 3)      # comando lungo: lo script arriva da stdin
            if b"lungo-ok" in data:
                process.stdout.write("lungo-ok-è\r\n".encode())
                process.exit(0 if not wrong_exit_codes else 3)
            else:
                process.exit(99)
        elif command.startswith("powershell.exe"):
            script = decode_script(command)
            if "perché è già così €" in script:
                process.stdout.write("perché è già così €\r\n".encode())
                process.exit(0)
            elif "errore-di-prova" in script:
                process.stderr.write(b"errore-di-prova\r\n")
                process.exit(0 if wrong_exit_codes else 7)
            elif "PING.EXE" in script:
                process.stdout.write(b"0\r\n")
                process.exit(0)
            elif "jarvis-non-esiste-xyz" in script:
                process.stderr.write(b"Cannot find path 'C:\\jarvis-non-esiste-xyz'\r\n")
                process.exit(0 if wrong_exit_codes else 1)
            else:
                process.exit(99)
        elif command.startswith("cmd.exe") and "ping -n 29 -l 17" in command:
            await process.wait_closed()
        elif command.startswith("cmd.exe") and "ciao-cmd" in command:
            process.stdout.write(b"ciao-cmd \r\n")
            process.exit(0 if wrong_exit_codes else 5)
        else:
            process.exit(99)

    host.use(handler)


async def test_selftest_passes_when_windows_behaves(host):
    _windows_emulator(host)
    result = await host.bridge().selftest()
    assert result["ok"] is True
    assert [c["name"] for c in result["checks"]] == [
        "powershell_utf8", "powershell_stderr_e_codice", "powershell_errore_di_cmdlet",
        "powershell_comando_lungo", "cmd_stdout_e_codice", "timeout_ferma_i_processi",
    ]
    assert all(c["ok"] for c in result["checks"]) and len(host.commands) == 7 and len(host.kills) == 1


async def test_selftest_reports_which_check_failed_without_stopping_the_others(host):
    _windows_emulator(host, wrong_exit_codes=True)
    result = await host.bridge().selftest()
    assert result["ok"] is False
    by_name = {c["name"]: c["ok"] for c in result["checks"]}
    assert by_name == {
        "powershell_utf8": True, "powershell_stderr_e_codice": False,
        "powershell_errore_di_cmdlet": False, "powershell_comando_lungo": False, "cmd_stdout_e_codice": False,
            "timeout_ferma_i_processi": True,
    }
    assert len(host.commands) == 7


# --------------------------------------------------------------------------------------------------------- API

async def test_selftest_endpoint_requires_authentication():
    import httpx
    from app.main import app
    app.dependency_overrides.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/tools/host/selftest")).status_code in (401, 403)


async def test_selftest_endpoint_is_refused_by_the_kill_switch_without_touching_the_host(api):
    api.world.state.allow_sessions = True
    resp = await api.client.post("/tools/host/selftest")
    assert resp.status_code == 409 and "kill switch" in resp.json()["message"].lower()
    assert api.world.stats.connections == 0
    assert all(e["tool"] != "policy.host_selftest" for e in audit_events(api))


async def test_selftest_endpoint_runs_the_fixed_commands_and_audits_them(api):
    host = api.world
    host.state.allow_sessions = True
    host.commands = []
    _windows_emulator(host)
    api.runtime.policy.set_blocked("host_terminal", False)
    resp = await api.client.post("/tools/host/selftest")
    assert resp.status_code == 200 and resp.json()["ok"] is True
    events = [e for e in audit_events(api) if e["tool"] == "policy.host_selftest"]
    assert [e["outcome"] for e in events] == ["started", "ok"]
    assert events[-1]["summary"] == {
        "powershell_utf8": True, "powershell_stderr_e_codice": True, "powershell_errore_di_cmdlet": True, "powershell_comando_lungo": True, "cmd_stdout_e_codice": True,
        "timeout_ferma_i_processi": True,
    }
    assert len(host.commands) == 7


async def test_selftest_endpoint_reports_a_failed_check_as_error_in_the_audit(api):
    host = api.world
    host.state.allow_sessions = True
    host.commands = []
    _windows_emulator(host, wrong_exit_codes=True)
    api.runtime.policy.set_blocked("host_terminal", False)
    resp = await api.client.post("/tools/host/selftest")
    assert resp.status_code == 200 and resp.json()["ok"] is False
    assert [e["outcome"] for e in audit_events(api) if e["tool"] == "policy.host_selftest"] == ["started", "error"]


async def test_selftest_endpoint_runs_nothing_if_the_audit_cannot_be_written(api, monkeypatch):
    from app.services.tool_audit import AuditWriteError
    api.world.state.allow_sessions = True
    api.runtime.policy.set_blocked("host_terminal", False)

    def broken(**kwargs):
        raise AuditWriteError("disco pieno")

    monkeypatch.setattr(api.runtime.auditor, "record", broken)
    assert (await api.client.post("/tools/host/selftest")).status_code == 503
    assert api.world.stats.connections == 0


async def test_selftest_endpoint_is_rate_limited_and_maps_setup_errors(api, monkeypatch):
    api.runtime.policy.set_blocked("host_terminal", False)
    monkeypatch.setattr(api.runtime.limiter, "allow", lambda: False)
    assert (await api.client.post("/tools/host/selftest")).status_code == 429
    monkeypatch.undo()
    import os
    os.remove(api.world.known)
    resp = await api.client.post("/tools/host/selftest")
    assert resp.status_code == 409 and "known_hosts" in resp.json()["message"]
    assert api.world.stats.connections == 0


async def test_blocking_the_host_terminal_interrupts_a_running_command_at_once(api):
    host = api.world
    _install_use(host)

    async def handler(process):
        await process.wait_closed()

    host.use(handler)
    api.runtime.policy.set_blocked("host_terminal", False)
    task = asyncio.create_task(api.runtime.host.run("powershell", "Start-Sleep 99", timeout_s=60))
    await until(lambda: api.runtime.host.running == 1 and host.stats.sessions == 1)
    resp = await api.client.put("/tools/kill-switches", json={"host_terminal": True})
    assert resp.status_code == 200 and resp.json()["kill_switches"]["host_terminal"] is True
    result = await asyncio.wait_for(task, 5)
    assert result.aborted is True and api.runtime.host.running == 0
    last = audit_events(api)[-1]
    assert last["tool"] == "policy.kill_switch" and "1 comando/i sull'host interrotto/i" in last["message"]


async def test_unblocking_or_other_switches_do_not_interrupt_host_commands(api):
    host = api.world
    _install_use(host)

    async def handler(process):
        await process.wait_closed()

    host.use(handler)
    api.runtime.policy.set_blocked("host_terminal", False)
    task = asyncio.create_task(api.runtime.host.run("powershell", "Start-Sleep 99", timeout_s=60))
    await until(lambda: api.runtime.host.running == 1)
    assert (await api.client.put("/tools/kill-switches", json={"terminal": True, "host_terminal": False})).status_code == 200
    assert api.runtime.host.running == 1
    api.runtime.host.abort_all()
    assert (await asyncio.wait_for(task, 5)).aborted is True



# ---------------------------------------------------------------- arresto dei processi remoti (8.3 fix)

def test_the_run_id_travels_in_clear_and_the_kill_command_never_carries_it_in_clear():
    command = build_remote_command("powershell", "Get-Date", 2000, "0123456789abcdef")
    assert command.startswith("set JARVIS_RUN=0123456789abcdef& powershell.exe ")
    cmd = build_remote_command("cmd", "dir", 2000, "0123456789abcdef")
    assert cmd.startswith("set JARVIS_RUN=0123456789abcdef& cmd.exe /d /s /c ")
    kill = hb.build_kill_command("0123456789abcdef")
    assert "0123456789abcdef" not in kill and "JARVIS_RUN" not in kill          # non può fermare sé stesso
    script = decode_script(kill)
    assert "JARVIS_RUN=0123456789abcdef" in script and "taskkill.exe /F /T /PID" in script
    assert "$p.ProcessId -ne $PID" in script                                      # lo script non può uccidere sé stesso
    for bad in ("", "xyz", "0123456789ABCDEF", "0123456789abcde", "0123456789abcdef; calc", "0123456789abcdef\n"):
        with pytest.raises(HostBridgeError) as exc:
            hb.build_kill_command(bad)
        assert exc.value.code == "bad_code"
        with pytest.raises(HostBridgeError):
            build_remote_command("powershell", "Get-Date", 2000, bad)


async def _long_running(host):
    state = {"closed": False}

    async def handler(process):
        await process.wait_closed()
        state["closed"] = True

    host.use(handler)
    return state


async def test_timeout_stops_the_remote_processes_BEFORE_closing_the_connection(host):
    state = await _long_running(host)
    seen = []
    host.on_kill = lambda: seen.append(state["closed"])
    result = await host.bridge().run("cmd", "ping -n 45 127.0.0.1", timeout_s=1)
    assert result.timed_out and result.exit_code is None and result.orphan_risk is False
    assert host.kills == host.run_ids and len(host.kills) == 1       # fermato proprio l'id di quell'esecuzione
    assert seen == [False]                                           # la connessione era ancora aperta: il kill è arrivato prima


async def test_a_command_that_finishes_by_itself_never_triggers_a_kill(host):
    async def handler(process):
        process.stdout.write(b"ok\r\n")
        process.exit(0)

    host.use(handler)
    bridge = host.bridge()
    for _ in range(3):
        assert (await bridge.run("cmd", "echo ok")).ok
    assert host.kills == [] and len(set(host.run_ids)) == 3          # id diversi a ogni esecuzione


async def test_a_failed_kill_is_reported_as_orphan_risk_but_the_run_still_returns(host):
    await _long_running(host)
    host.kill_behaviour = "fail"
    result = await host.bridge().run("cmd", "ping -n 45 127.0.0.1", timeout_s=1)
    assert result.timed_out and result.orphan_risk is True and host.kills == host.run_ids


async def test_a_kill_that_hangs_is_given_up_after_its_own_timeout(host, monkeypatch):
    await _long_running(host)
    host.kill_behaviour = "hang"
    monkeypatch.setattr(hb, "KILL_TIMEOUT_S", 0.5)
    started = asyncio.get_running_loop().time()
    result = await host.bridge().run("cmd", "ping -n 45 127.0.0.1", timeout_s=1)
    assert result.timed_out and result.orphan_risk is True
    assert asyncio.get_running_loop().time() - started < 5


async def test_unreachable_host_during_the_kill_is_orphan_risk_not_an_exception(host, monkeypatch):
    await _long_running(host)
    bridge = host.bridge()

    async def refuse():
        raise HostBridgeError("tcp_unreachable", "no")

    original = bridge.connect
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            return await original()
        return await refuse()

    monkeypatch.setattr(bridge, "connect", flaky)
    result = await bridge.run("cmd", "ping -n 45 127.0.0.1", timeout_s=1)
    assert result.timed_out and result.orphan_risk is True and host.kills == []


async def test_endless_output_also_stops_the_remote_processes(host):
    async def handler(process):
        for _ in range(2000):
            process.stdout.write(b"x" * 4096)
            await asyncio.sleep(0)
        await process.wait_closed()

    host.use(handler)
    result = await host.bridge(HOST_TERMINAL_MAX_OUTPUT_BYTES=1024).run("cmd", "type big.txt", timeout_s=30)
    assert result.overflow and host.kills == host.run_ids and len(host.kills) == 1


async def test_abort_all_stops_the_remote_processes_too(host):
    await _long_running(host)
    state = await _long_running(host)
    seen = []
    host.on_kill = lambda: seen.append(state["closed"])
    bridge = host.bridge()
    task = asyncio.create_task(bridge.run("cmd", "ping -n 45 127.0.0.1", timeout_s=60))
    await until(lambda: bridge.running == 1 and host.stats.sessions == 1)
    assert bridge.abort_all() == 1
    assert bridge.abort_all() == 1            # un secondo Kill Switch ravvicinato non lancia un secondo kill
    result = await asyncio.wait_for(task, 5)
    assert result.aborted and result.exit_code is None
    await until(lambda: host.kills == host.run_ids and len(host.kills) == 1)
    await asyncio.sleep(0.3)
    assert len(host.kills) == 1 and seen == [False]   # un solo arresto, a connessione ancora aperta


async def test_cancelling_the_request_stops_the_remote_processes_in_background(host):
    await _long_running(host)
    bridge = host.bridge()
    task = asyncio.create_task(bridge.run("cmd", "ping -n 45 127.0.0.1", timeout_s=60))
    await until(lambda: bridge.running == 1 and host.stats.sessions == 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await until(lambda: len(host.kills) == 1 and host.kills == host.run_ids)


async def test_a_connection_that_drops_mid_command_still_asks_the_host_to_stop_it(host):
    async def handler(process):
        process.stdout.write(b"partial\r\n")
        process.channel.get_connection().abort()      # il «Windows» chiude la connessione senza avvisare

    host.use(handler)
    with pytest.raises(HostBridgeError):
        await host.bridge().run("cmd", "ping -n 45 127.0.0.1", timeout_s=30)
    await until(lambda: len(host.kills) == 1)


async def test_the_selftest_fails_when_the_kill_leaves_a_process_behind(host):
    _windows_emulator(host)
    host.kill_behaviour = "fail"
    result = await host.bridge().selftest()
    by_name = {c["name"]: c for c in result["checks"]}
    assert result["ok"] is False and by_name["timeout_ferma_i_processi"]["ok"] is False
    assert "orfani_non_confermati=True" in by_name["timeout_ferma_i_processi"]["detail"]


# ----------------------------------------------------------------------------- comandi lunghi (stdin)

def test_long_powershell_goes_through_stdin_and_never_on_the_command_line():
    code = "Write-Output 'è'\n" * 400            # ~7000 caratteri: troppo per la riga di comando
    inv = hb.build_remote_invocation("powershell", code, 10_000, "0123456789abcdef")
    assert inv.stdin is not None and code.strip().encode() in inv.stdin
    assert inv.command.startswith("set JARVIS_RUN=0123456789abcdef& " + hb._POWERSHELL_HEAD)
    assert len(inv.command) < 1000
    assert "Write-Output" not in inv.command and "Write-Output" not in decode_script(inv.command)
    assert inv.stdin.decode("utf-8").startswith(hb._PS_PREFIX)


def test_short_commands_keep_the_command_line_path():
    inv = hb.build_remote_invocation("powershell", "Get-Date", 10_000, "0123456789abcdef")
    assert inv.stdin is None and inv.command == build_remote_command("powershell", "Get-Date", 10_000, "0123456789abcdef")


def test_long_limits_still_apply():
    with pytest.raises(HostBridgeError) as e:
        hb.build_remote_invocation("powershell", "x" * 10_001, 10_000)
    assert e.value.code == hb.CODE_TOO_LONG
    with pytest.raises(HostBridgeError) as e:
        hb.build_remote_invocation("cmd", "a" * 9000, 10_000)       # cmd non ha il percorso stdin
    assert e.value.code == hb.COMMAND_TOO_LONG
    with pytest.raises(HostBridgeError) as e:
        hb.build_remote_invocation("powershell", "\ud800" * 9000, 10_000)
    assert e.value.code == hb.BAD_CODE


async def test_run_sends_a_long_script_on_stdin(host):
    seen = {}

    async def handler(process):
        seen["cmd"] = process.command
        seen["stdin"] = await asyncio.wait_for(process.stdin.read(), 3)
        process.stdout.write(b"ok")
        process.exit(0)

    host.use(handler)
    code = "# " + "è" * 6000 + "\nWrite-Output ok"
    result = await host.bridge().run("powershell", code)
    assert result.ok and result.stdout == "ok"
    assert code.encode("utf-8") in seen["stdin"] and len(seen["cmd"]) < 1000
