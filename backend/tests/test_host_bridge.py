"""
Host-Bridge (Fase 8, Blocco 8.1): configurazione, ispezione della chiave, diagnostica e connessione SSH.

I test di rete usano un VERO server SSH (asyncssh) in-process su 127.0.0.1: handshake, controllo dell'impronta
dell'host e autenticazione a chiave sono quelli reali. Il server conta connessioni, tentativi e sessioni aperte,
così si può dimostrare cosa NON succede (nessun comando, nessuna password, nessuna connessione col kill switch attivo).
"""
import asyncio
import json
import os
import socket
from dataclasses import dataclass, field
from types import SimpleNamespace

import asyncssh
import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.dependencies import require_auth
from app.main import app
from app.services import host_bridge as hb
from app.services.host_bridge import HostBridge, HostBridgeError
from app.services.local_tools import get_tool_runtime
from app.services.tool_audit import AuditWriteError
from app.services.tool_policy import KILL_SWITCH_NAMES, ToolPolicy
from tests.test_local_tools import make_runtime

pytestmark = pytest.mark.filterwarnings("ignore:Warning. bcrypt.kdf:UserWarning")   # chiavi di prova con pochi round: solo test

USER = "giovanni"
PASSPHRASE = "frase-segreta-di-prova"


# --------------------------------------------------------------------------------------- server SSH finto

@dataclass
class Stats:
    connections: int = 0
    pubkey_attempts: int = 0
    password_attempts: int = 0
    auth_ok: int = 0
    sessions: int = 0
    usernames: list[str] = field(default_factory=list)


class _Server(asyncssh.SSHServer):
    def __init__(self, stats: Stats, allowed_fingerprint: str, password_enabled: bool, state=None) -> None:
        self._stats = stats
        self._state = state
        self._allowed = allowed_fingerprint
        self._password_enabled = password_enabled

    def connection_made(self, conn) -> None:
        self._stats.connections += 1

    def begin_auth(self, username: str) -> bool:
        self._stats.usernames.append(username)
        return True

    def public_key_auth_supported(self) -> bool:
        return True

    def validate_public_key(self, username: str, key) -> bool:
        self._stats.pubkey_attempts += 1
        return key.get_fingerprint() == self._allowed

    def password_auth_supported(self) -> bool:
        return self._password_enabled

    def validate_password(self, username: str, password: str) -> bool:
        self._stats.password_attempts += 1
        return True

    def auth_completed(self) -> None:
        self._stats.auth_ok += 1

    def session_requested(self):
        self._stats.sessions += 1
        return bool(self._state is not None and self._state.allow_sessions)


def _open_session(stats, state, process):
    # Con `process_factory` asyncssh non chiama `session_requested`: le sessioni si contano qui.
    stats.sessions += 1
    return state.handler(process)


def _write_key(path, key, passphrase=None, mode=0o600) -> None:
    path.write_bytes(key.export_private_key("openssh", passphrase=passphrase, rounds=16))  # come ssh-keygen
    os.chmod(path, mode)


def _known_hosts_line(name: str, hostkey) -> str:
    return f"{name} {hostkey.export_public_key().decode().strip()}\n"


@pytest.fixture
async def world(tmp_path):
    """Server SSH in ascolto + chiave del client autorizzata + known_hosts corretto + impostazioni coerenti."""
    stats = Stats()
    host_key = asyncssh.generate_private_key("ssh-ed25519")
    client_key = asyncssh.generate_private_key("ssh-ed25519")
    # `allow_sessions`/`handler`: i test di esecuzione aprono le sessioni e decidono cosa fa il «Windows» finto.
    state = SimpleNamespace(password_enabled=False, allow_sessions=False, handler=None)
    server = await asyncssh.create_server(
        lambda: _Server(stats, client_key.get_fingerprint(), state.password_enabled, state),
        "127.0.0.1", 0, server_host_keys=[host_key],
        process_factory=lambda process: _open_session(stats, state, process), encoding=None,
    )
    port = server.sockets[0].getsockname()[1]
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    key_file = secrets / "id_ed25519"
    known = secrets / "known_hosts"
    _write_key(key_file, client_key, passphrase=PASSPHRASE)
    known.write_text(_known_hosts_line(f"[127.0.0.1]:{port}", host_key), encoding="utf-8")

    def make_settings(**overrides) -> Settings:
        values = dict(
            HOST_BRIDGE_HOST="127.0.0.1", HOST_BRIDGE_PORT=port, HOST_BRIDGE_USER=USER,
            HOST_BRIDGE_KEY_FILE=str(key_file), HOST_BRIDGE_KNOWN_HOSTS_FILE=str(known),
            HOST_BRIDGE_KEY_PASSPHRASE=PASSPHRASE, HOST_BRIDGE_CONNECT_TIMEOUT_S=3,
        )
        values.update(overrides)
        return Settings(_env_file=None, **values)

    yield SimpleNamespace(
        server=server, stats=stats, port=port, host_key=host_key, client_key=client_key, key_file=key_file,
        known=known, secrets=secrets, make_settings=make_settings, state=state, tmp=tmp_path,
    )
    server.close()
    await server.wait_closed()


# ------------------------------------------------------------------------------------ ispezione della chiave

def test_encryption_detection_reads_the_openssh_header(tmp_path):
    key = asyncssh.generate_private_key("ssh-ed25519")
    assert hb._is_encrypted(key.export_private_key("openssh")) is False
    assert hb._is_encrypted(key.export_private_key("openssh", passphrase="x", rounds=16)) is True
    assert hb._is_encrypted(b"non e' una chiave") is None
    assert hb._is_encrypted(b"-----BEGIN OPENSSH PRIVATE KEY-----\n!!!\n-----END OPENSSH PRIVATE KEY-----") is None


def test_inspect_key_plain_ed25519_exposes_only_the_public_fingerprint(tmp_path):
    key = asyncssh.generate_private_key("ssh-ed25519")
    path = tmp_path / "k"
    _write_key(path, key)
    info, loaded = hb.inspect_key(str(path), "")
    assert info.problem is None and info.encrypted is False and info.algorithm == "ssh-ed25519"
    assert info.fingerprint == key.get_fingerprint() and info.world_readable is False
    assert loaded is not None
    assert "PRIVATE" not in repr(info)


def test_inspect_key_encrypted_needs_the_right_passphrase(tmp_path):
    key = asyncssh.generate_private_key("ssh-ed25519")
    path = tmp_path / "k"
    _write_key(path, key, passphrase="giusta")
    assert hb.inspect_key(str(path), "")[0].problem == hb.KEY_NEEDS_PASSPHRASE
    assert hb.inspect_key(str(path), "sbagliata")[0].problem == hb.KEY_WRONG_PASSPHRASE
    info, loaded = hb.inspect_key(str(path), "giusta")
    assert info.problem is None and info.encrypted is True and loaded is not None


def test_inspect_key_rejects_anything_but_ed25519(tmp_path):
    path = tmp_path / "k"
    _write_key(path, asyncssh.generate_private_key("ecdsa-sha2-nistp256"))
    info, loaded = hb.inspect_key(str(path), "")
    assert info.problem == hb.KEY_NOT_ED25519 and info.algorithm == "ecdsa-sha2-nistp256" and loaded is None


def test_inspect_key_missing_unreadable_invalid_and_oversized(tmp_path):
    assert hb.inspect_key(str(tmp_path / "nope"), "")[0].problem == hb.KEY_MISSING
    junk = tmp_path / "junk"
    junk.write_bytes(b"questo non e' una chiave")
    assert hb.inspect_key(str(junk), "")[0].problem == hb.KEY_INVALID
    big = tmp_path / "big"
    big.write_bytes(b"A" * (hb._MAX_KEY_BYTES + 10))
    assert hb.inspect_key(str(big), "")[0].problem == hb.KEY_INVALID
    # Anche una chiave VALIDA, se il file supera il tetto, è rifiutata: un file così grande non è una chiave.
    padded = tmp_path / "padded"
    padded.write_bytes(asyncssh.generate_private_key("ssh-ed25519").export_private_key("openssh") + b"\n" * (hb._MAX_KEY_BYTES + 10))
    assert hb.inspect_key(str(padded), "")[0].problem == hb.KEY_INVALID
    assert hb.inspect_key(str(tmp_path), "")[0].problem == hb.KEY_MISSING  # una cartella non è una chiave


@pytest.mark.skipif(os.geteuid() == 0, reason="root legge qualunque file")
def test_inspect_key_unreadable_file(tmp_path):
    path = tmp_path / "k"
    _write_key(path, asyncssh.generate_private_key("ssh-ed25519"), mode=0o000)
    assert hb.inspect_key(str(path), "")[0].problem == hb.KEY_UNREADABLE


def test_inspect_key_flags_a_key_readable_by_others(tmp_path):
    key = asyncssh.generate_private_key("ssh-ed25519")
    open_path, closed_path = tmp_path / "open", tmp_path / "closed"
    _write_key(open_path, key, mode=0o644)
    _write_key(closed_path, key, mode=0o600)
    assert hb.inspect_key(str(open_path), "")[0].world_readable is True
    assert hb.inspect_key(str(closed_path), "")[0].world_readable is False
    # Conta il permesso di «altri» (il sandbox gira come altro utente), non quello del gruppo.
    group_only, other_only = tmp_path / "group", tmp_path / "other"
    _write_key(group_only, key, mode=0o640)
    _write_key(other_only, key, mode=0o604)
    assert hb.inspect_key(str(group_only), "")[0].world_readable is False
    assert hb.inspect_key(str(other_only), "")[0].world_readable is True


def test_known_hosts_inspection(tmp_path):
    assert hb.inspect_known_hosts(str(tmp_path / "nope"))["problem"] == hb.KNOWN_HOSTS_MISSING
    empty = tmp_path / "e"
    empty.write_text("\n   \n# solo un commento\n", encoding="utf-8")
    assert hb.inspect_known_hosts(str(empty)) == {"exists": True, "entries": 0, "problem": hb.KNOWN_HOSTS_EMPTY}
    good = tmp_path / "g"
    good.write_text("# nota\nhost.docker.internal ssh-ed25519 AAAA\n", encoding="utf-8")
    assert hb.inspect_known_hosts(str(good)) == {"exists": True, "entries": 1, "problem": None}


def test_known_hosts_name_follows_the_port():
    assert HostBridge(Settings(_env_file=None, HOST_BRIDGE_PORT=22)).known_hosts_name == "host.docker.internal"
    assert HostBridge(Settings(_env_file=None, HOST_BRIDGE_PORT=2222)).known_hosts_name == "[host.docker.internal]:2222"


# ------------------------------------------------------------------------------------------ configurazione

def test_settings_defaults_describe_a_bridge_that_is_not_configured():
    s = Settings(_env_file=None)
    assert s.HOST_BRIDGE_HOST == "host.docker.internal" and s.HOST_BRIDGE_PORT == 22
    assert s.HOST_BRIDGE_USER == "" and s.HOST_BRIDGE_KEY_PASSPHRASE == ""
    assert s.HOST_BRIDGE_KEY_FILE == "/run/secrets/host_bridge/id_ed25519"
    assert s.HOST_BRIDGE_KNOWN_HOSTS_FILE == "/run/secrets/host_bridge/known_hosts"
    assert HostBridge(s).configured is False


@pytest.mark.parametrize("overrides", [
    {"HOST_BRIDGE_PORT": 0}, {"HOST_BRIDGE_PORT": 70000}, {"HOST_BRIDGE_HOST": ""}, {"HOST_BRIDGE_HOST": "a b"},
    {"HOST_BRIDGE_HOST": "user@host"}, {"HOST_BRIDGE_HOST": "host/path"}, {"HOST_BRIDGE_HOST": " host"},
    {"HOST_BRIDGE_USER": "mario\nrossi"}, {"HOST_BRIDGE_USER": " giovanni"}, {"HOST_BRIDGE_USER": "x" * 129},
    {"HOST_BRIDGE_KEY_FILE": "id_ed25519"}, {"HOST_BRIDGE_KNOWN_HOSTS_FILE": "known_hosts"},
    {"HOST_BRIDGE_CONNECT_TIMEOUT_S": 0},
])
def test_settings_reject_unsafe_or_malformed_values(overrides):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **overrides)


def test_settings_accept_a_windows_user_with_a_space_or_a_domain():
    assert Settings(_env_file=None, HOST_BRIDGE_USER="Mario Rossi").HOST_BRIDGE_USER == "Mario Rossi"
    assert Settings(_env_file=None, HOST_BRIDGE_USER="PC\\giovanni").HOST_BRIDGE_USER == "PC\\giovanni"


# ------------------------------------------------------------------------------------------------ status

async def test_status_of_a_complete_setup_is_ready_and_never_connects_over_ssh(world):
    status = await HostBridge(world.make_settings()).status()
    assert status["ready"] is True and status["problems"] == []
    assert status["configured"] is True and status["user"] == USER
    assert status["key"]["fingerprint"] == world.client_key.get_fingerprint()
    assert status["key"]["algorithm"] == "ssh-ed25519" and status["key"]["encrypted"] is True
    assert status["key"]["passphrase_configured"] is True
    assert status["known_hosts"]["entries"] == 1 and status["known_hosts_name"] == f"[127.0.0.1]:{world.port}"
    assert status["dns"] == {"checked": True, "ok": True, "addresses": ["127.0.0.1"]}
    assert status["tcp"]["checked"] is True and status["tcp"]["ok"] is True
    # La porta è stata solo toccata: nessuna autenticazione, nessuna sessione.
    assert world.stats.pubkey_attempts == 0 and world.stats.password_attempts == 0 and world.stats.sessions == 0


async def test_status_never_leaks_the_passphrase_or_the_private_key(world):
    status = await HostBridge(world.make_settings()).status()
    blob = json.dumps(status)
    assert PASSPHRASE not in blob
    assert "PRIVATE KEY" not in blob and "b3BlbnNzaC1rZXktdjE" not in blob  # intestazione base64 di una chiave OpenSSH


async def test_status_not_configured_makes_no_network_attempt(world):
    status = await HostBridge(world.make_settings(HOST_BRIDGE_USER="")).status()
    assert status["configured"] is False and status["ready"] is False
    assert [p["code"] for p in status["problems"]] == [hb.NOT_CONFIGURED]
    assert status["dns"]["checked"] is False and status["tcp"]["checked"] is False
    assert world.stats.connections == 0


async def test_status_reports_each_missing_piece(world):
    os.remove(world.key_file)
    world.known.write_text("", encoding="utf-8")
    codes = {p["code"] for p in (await HostBridge(world.make_settings()).status())["problems"]}
    assert codes == {hb.KEY_MISSING, hb.KNOWN_HOSTS_EMPTY}


async def test_status_key_with_passphrase_but_no_passphrase_configured(world):
    status = await HostBridge(world.make_settings(HOST_BRIDGE_KEY_PASSPHRASE="")).status()
    assert status["ready"] is False
    assert [p["code"] for p in status["problems"]] == [hb.KEY_NEEDS_PASSPHRASE]
    status = await HostBridge(world.make_settings(HOST_BRIDGE_KEY_PASSPHRASE="sbagliata")).status()
    assert [p["code"] for p in status["problems"]] == [hb.KEY_WRONG_PASSPHRASE]


async def test_status_warns_about_a_world_readable_key_only_when_it_has_no_passphrase(world, tmp_path):
    plain = tmp_path / "plain_key"
    _write_key(plain, world.client_key, mode=0o644)
    status = await HostBridge(world.make_settings(HOST_BRIDGE_KEY_FILE=str(plain), HOST_BRIDGE_KEY_PASSPHRASE="")).status()
    warning = [p for p in status["problems"] if p["code"] == hb.KEY_WORLD_READABLE]
    assert len(warning) == 1 and warning[0]["severity"] == "warning"
    assert status["ready"] is True  # è un avviso, non un errore
    # La stessa chiave, ma con una passphrase configurata, non ha più motivo di allarme.
    enc = tmp_path / "enc_key"
    _write_key(enc, world.client_key, passphrase=PASSPHRASE, mode=0o644)
    status = await HostBridge(world.make_settings(HOST_BRIDGE_KEY_FILE=str(enc))).status()
    assert all(p["code"] != hb.KEY_WORLD_READABLE for p in status["problems"])


async def test_status_dns_failure_skips_the_tcp_probe(world):
    status = await HostBridge(world.make_settings(HOST_BRIDGE_HOST="no-such-host.invalid")).status()
    assert status["dns"]["ok"] is False and status["tcp"]["checked"] is False
    assert [p["code"] for p in status["problems"]] == [hb.DNS_FAILED]


async def test_status_tcp_unreachable(world):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]
    status = await HostBridge(world.make_settings(HOST_BRIDGE_PORT=closed_port)).status()
    assert status["dns"]["ok"] is True and status["tcp"] == {"checked": True, "ok": False, "latency_ms": None}
    assert hb.TCP_UNREACHABLE in [p["code"] for p in status["problems"]]
    assert status["ready"] is False


async def test_status_without_network_checks_only_local_files(world):
    status = await HostBridge(world.make_settings()).status(network=False)
    assert status["dns"]["checked"] is False and status["tcp"]["checked"] is False and status["ready"] is True
    assert world.stats.connections == 0


async def test_key_info_is_cached_until_the_file_changes(world, monkeypatch):
    bridge = HostBridge(world.make_settings())
    calls = []
    real = hb.inspect_key
    monkeypatch.setattr(hb, "inspect_key", lambda *a: calls.append(1) or real(*a))
    bridge.key_info()
    bridge.key_info()
    assert len(calls) == 1
    other = asyncssh.generate_private_key("ssh-ed25519")
    _write_key(world.key_file, other, passphrase=PASSPHRASE)   # file cambiato → nuova impronta, niente cache vecchia
    info = bridge.key_info()
    assert len(calls) == 2 and info.fingerprint == other.get_fingerprint()


# --------------------------------------------------------------------------------------------- connessione

async def test_check_logs_in_with_the_key_and_opens_no_session(world):
    result = await HostBridge(world.make_settings()).check()
    assert result["ok"] is True and result["host_key_fingerprint"] == world.host_key.get_fingerprint()
    assert result["server_version"].startswith("SSH-2.0-")
    assert world.stats.connections == 1 and world.stats.auth_ok == 1
    assert world.stats.usernames == [USER]
    assert world.stats.sessions == 0           # nessun comando, nemmeno una shell
    assert world.stats.password_attempts == 0


async def test_check_refuses_an_impostor_host_before_sending_any_credential(world):
    world.known.write_text(_known_hosts_line(f"[127.0.0.1]:{world.port}", asyncssh.generate_private_key("ssh-ed25519")), encoding="utf-8")
    with pytest.raises(HostBridgeError) as exc:
        await HostBridge(world.make_settings()).check()
    assert exc.value.code == hb.HOST_KEY_MISMATCH
    assert world.stats.pubkey_attempts == 0 and world.stats.auth_ok == 0    # la chiave non è stata nemmeno offerta


async def test_check_refuses_a_host_that_is_not_in_known_hosts(world):
    world.known.write_text(_known_hosts_line("[altro.host]:22", world.host_key), encoding="utf-8")
    with pytest.raises(HostBridgeError) as exc:
        await HostBridge(world.make_settings()).check()
    assert exc.value.code == hb.HOST_KEY_MISMATCH and world.stats.pubkey_attempts == 0


async def test_check_never_connects_without_a_known_hosts_file(world):
    os.remove(world.known)
    with pytest.raises(HostBridgeError) as exc:
        await HostBridge(world.make_settings()).check()
    assert exc.value.code == hb.KNOWN_HOSTS_MISSING and world.stats.connections == 0
    world.known.write_text("# vuoto\n", encoding="utf-8")
    with pytest.raises(HostBridgeError) as exc:
        await HostBridge(world.make_settings()).check()
    assert exc.value.code == hb.KNOWN_HOSTS_EMPTY and world.stats.connections == 0


async def test_check_never_connects_when_not_configured_or_the_key_is_unusable(world):
    for overrides, code in (
        ({"HOST_BRIDGE_USER": ""}, hb.NOT_CONFIGURED),
        ({"HOST_BRIDGE_KEY_PASSPHRASE": ""}, hb.KEY_NEEDS_PASSPHRASE),
        ({"HOST_BRIDGE_KEY_PASSPHRASE": "no"}, hb.KEY_WRONG_PASSPHRASE),
        ({"HOST_BRIDGE_KEY_FILE": "/nonexistent/key"}, hb.KEY_MISSING),
    ):
        with pytest.raises(HostBridgeError) as exc:
            await HostBridge(world.make_settings(**overrides)).check()
        assert exc.value.code == code
    assert world.stats.connections == 0


async def test_check_with_a_key_the_server_does_not_know_is_auth_failed(world):
    stranger = world.secrets / "stranger"
    _write_key(stranger, asyncssh.generate_private_key("ssh-ed25519"), passphrase=PASSPHRASE)
    with pytest.raises(HostBridgeError) as exc:
        await HostBridge(world.make_settings(HOST_BRIDGE_KEY_FILE=str(stranger))).check()
    assert exc.value.code == hb.AUTH_FAILED
    assert world.stats.pubkey_attempts == 1 and world.stats.auth_ok == 0


async def test_check_never_falls_back_to_a_password(world):
    """Anche se il server accetterebbe QUALUNQUE password, il bridge non ne offre: la chiave sbagliata resta un rifiuto."""
    world.server.close()
    await world.server.wait_closed()
    password_server = await asyncssh.create_server(
        lambda: _Server(world.stats, "SHA256:nessuna-chiave-corrisponde", True),
        "127.0.0.1", world.port, server_host_keys=[world.host_key],
    )
    try:
        with pytest.raises(HostBridgeError) as exc:
            await HostBridge(world.make_settings()).check()
        assert exc.value.code == hb.AUTH_FAILED
        assert world.stats.password_attempts == 0 and world.stats.auth_ok == 0
    finally:
        password_server.close()
        await password_server.wait_closed()


async def test_check_does_not_use_an_ssh_agent(world, monkeypatch):
    monkeypatch.setenv("SSH_AUTH_SOCK", str(world.tmp / "agente-finto.sock"))
    captured = {}
    real_connect = asyncssh.connect

    async def spy(*args, **kwargs):
        captured.update(kwargs)
        return await real_connect(*args, **kwargs)

    monkeypatch.setattr(asyncssh, "connect", spy)
    await HostBridge(world.make_settings()).check()
    assert captured["agent_path"] == "" and captured["config"] == []
    assert captured["known_hosts"] == str(world.known) and captured["known_hosts"] is not None
    assert captured["password_auth"] is False and captured["kbdint_auth"] is False and captured["host_based_auth"] is False
    assert captured["server_host_key_algs"] == ["ssh-ed25519"]
    assert captured["password"] is None and captured["passphrase"] is None


async def test_check_server_that_never_answers_ends_within_the_timeout(world):
    async def silent(reader, writer):
        await asyncio.sleep(30)

    mute = await asyncio.start_server(silent, "127.0.0.1", 0)
    try:
        port = mute.sockets[0].getsockname()[1]
        world.known.write_text(_known_hosts_line(f"[127.0.0.1]:{port}", world.host_key), encoding="utf-8")
        started = asyncio.get_running_loop().time()
        with pytest.raises(HostBridgeError) as exc:
            await HostBridge(world.make_settings(HOST_BRIDGE_PORT=port, HOST_BRIDGE_CONNECT_TIMEOUT_S=1)).check()
        assert exc.value.code in {hb.TIMEOUT, hb.CONNECTION_FAILED}   # quale dei due dipende dalla versione della libreria
        assert asyncio.get_running_loop().time() - started < 8
    finally:
        mute.close()


async def test_check_connection_refused_is_a_clear_connection_error(world):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]
    world.known.write_text(_known_hosts_line(f"[127.0.0.1]:{closed_port}", world.host_key), encoding="utf-8")
    with pytest.raises(HostBridgeError) as exc:
        await HostBridge(world.make_settings(HOST_BRIDGE_PORT=closed_port)).check()
    assert exc.value.code == hb.CONNECTION_FAILED
    assert "Traceback" not in exc.value.message and "Errno" not in exc.value.message


# ------------------------------------------------------------------------------------------------ policy

def test_the_host_terminal_kill_switch_is_the_fifth_and_blocked_by_default(tmp_path):
    assert KILL_SWITCH_NAMES == ("terminal", "filesystem", "external", "knowledge", "host_terminal")
    policy = ToolPolicy(tmp_path / "policy.json")
    assert policy.is_blocked("host_terminal") is True
    assert policy.snapshot()["kill_switches"]["host_terminal"] is True


def test_an_older_policy_file_without_host_terminal_keeps_it_blocked(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({
        "version": 1, "allowlist": [],
        "kill_switches": {"terminal": False, "filesystem": False, "external": False, "knowledge": False},
    }), encoding="utf-8")
    policy = ToolPolicy(path)
    assert policy.is_blocked("terminal") is False and policy.is_blocked("host_terminal") is True


def test_a_tampered_host_terminal_value_means_blocked(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({
        "version": 1, "allowlist": [],
        "kill_switches": {"terminal": True, "filesystem": False, "external": False, "knowledge": False, "host_terminal": "no"},
    }), encoding="utf-8")
    assert ToolPolicy(path).is_blocked("host_terminal") is True


def test_unblocking_the_host_terminal_persists_and_does_not_touch_the_others(tmp_path):
    path = tmp_path / "policy.json"
    policy = ToolPolicy(path)
    policy.set_blocked("host_terminal", False)
    again = ToolPolicy(path)
    assert again.snapshot()["kill_switches"] == {
        "terminal": True, "filesystem": False, "external": False, "knowledge": False, "host_terminal": False,
    }


# ------------------------------------------------------------------------------------------------- API

@pytest.fixture
def api(world):
    runtime = make_runtime(
        world.tmp, HOST_BRIDGE_HOST="127.0.0.1", HOST_BRIDGE_PORT=world.port, HOST_BRIDGE_USER=USER,
        HOST_BRIDGE_KEY_FILE=str(world.key_file), HOST_BRIDGE_KNOWN_HOSTS_FILE=str(world.known),
        HOST_BRIDGE_KEY_PASSPHRASE=PASSPHRASE, HOST_BRIDGE_CONNECT_TIMEOUT_S=3,
    )
    app.dependency_overrides[require_auth] = lambda: "giovanni"
    app.dependency_overrides[get_tool_runtime] = lambda: runtime
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    yield SimpleNamespace(client=client, runtime=runtime, world=world)
    app.dependency_overrides.clear()
    runtime.close()


def audit_events(api):
    path = api.runtime.auditor.path
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


@pytest.mark.parametrize("method,path", [("GET", "/tools/host/status"), ("POST", "/tools/host/check")])
async def test_host_endpoints_require_authentication(method, path):
    app.dependency_overrides.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.request(method, path)
    assert resp.status_code in (401, 403)


async def test_policy_endpoint_lists_the_five_switches_with_the_host_one_blocked(api):
    body = (await api.client.get("/tools/policy")).json()
    assert body["kill_switches"] == {
        "terminal": True, "filesystem": False, "external": False, "knowledge": False, "host_terminal": True,
    }


async def test_host_terminal_kill_switch_can_be_set_alone_and_is_audited(api):
    r = await api.client.put("/tools/kill-switches", json={"host_terminal": False})
    assert r.status_code == 200 and r.json()["kill_switches"]["host_terminal"] is False
    assert r.json()["kill_switches"]["terminal"] is True
    last = audit_events(api)[-1]
    assert last["tool"] == "policy.kill_switch" and last["args"] == {"host_terminal": False}
    assert (await api.client.put("/tools/kill-switches", json={"host_terminal": True})).json()["kill_switches"]["host_terminal"] is True


async def test_host_status_endpoint_reports_blocked_and_is_ready(api):
    body = (await api.client.get("/tools/host/status")).json()
    assert body["blocked"] is True and body["ready"] is True and body["key"]["fingerprint"]
    assert PASSPHRASE not in json.dumps(body)
    assert api.world.stats.pubkey_attempts == 0     # solo diagnostica: nessun login


async def test_host_check_is_refused_by_the_kill_switch_without_touching_the_network(api):
    assert api.runtime.policy.is_blocked("host_terminal")
    resp = await api.client.post("/tools/host/check")
    assert resp.status_code == 409 and "kill switch" in resp.json()["message"].lower()
    assert api.world.stats.connections == 0
    assert all(e["tool"] != "policy.host_check" for e in audit_events(api))


async def test_host_check_succeeds_when_unblocked_and_leaves_an_audit_trail(api):
    api.runtime.policy.set_blocked("host_terminal", False)
    resp = await api.client.post("/tools/host/check")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True and body["host_key_fingerprint"] == api.world.host_key.get_fingerprint()
    events = [e for e in audit_events(api) if e["tool"] == "policy.host_check"]
    assert [e["outcome"] for e in events] == ["started", "ok"]
    assert api.world.stats.sessions == 0


async def test_host_check_does_not_connect_if_the_audit_cannot_be_written(api, monkeypatch):
    api.runtime.policy.set_blocked("host_terminal", False)

    def broken(**kwargs):
        raise AuditWriteError("disco pieno")

    monkeypatch.setattr(api.runtime.auditor, "record", broken)
    resp = await api.client.post("/tools/host/check")
    assert resp.status_code == 503
    assert api.world.stats.connections == 0


async def test_host_check_maps_local_setup_problems_to_409_and_network_ones_to_502(api):
    api.runtime.policy.set_blocked("host_terminal", False)
    os.remove(api.world.known)
    resp = await api.client.post("/tools/host/check")
    assert resp.status_code == 409 and "known_hosts" in resp.json()["message"]
    api.world.known.write_text(_known_hosts_line(f"[127.0.0.1]:{api.world.port}", asyncssh.generate_private_key("ssh-ed25519")), encoding="utf-8")
    resp = await api.client.post("/tools/host/check")
    assert resp.status_code == 502 and "impronta" in resp.json()["message"]
    outcomes = [(e["outcome"], e.get("code")) for e in audit_events(api) if e["tool"] == "policy.host_check"]
    assert ("error", hb.KNOWN_HOSTS_MISSING) in outcomes and ("error", hb.HOST_KEY_MISMATCH) in outcomes


async def test_host_check_is_rate_limited(api, monkeypatch):
    api.runtime.policy.set_blocked("host_terminal", False)
    monkeypatch.setattr(api.runtime.limiter, "allow", lambda: False)
    assert (await api.client.post("/tools/host/check")).status_code == 429
    assert api.world.stats.connections == 0


async def test_the_only_host_tool_is_host_terminal_run_and_it_is_blocked_by_default(api):
    """Dal Blocco 8.3 l'unico strumento che tocca l'host è `host_terminal_run`, spento finché non sblocchi il Kill Switch."""
    tools = (await api.client.get("/tools")).json()["tools"]
    host = [t for t in tools if "host" in t["name"]]
    assert [t["name"] for t in host] == ["host_terminal_run"] and host[0]["blocked"] is True
