"""Sandbox del terminale (Blocco 5.2): esecuzioni REALI con processi veri, utente non privilegiato, limiti, rete."""
import asyncio
import json
import os
import shutil
import time

import pytest

from app.services import sandbox as sandbox_module
from app.services.sandbox import Capabilities, HeadTailBuffer, Sandbox, SandboxError, directory_size, session_key
from tests.sandbox_support import (
    REAL_CAPS, live_processes, new_base, requires_sandbox, sandbox_settings,
)

SANDBOX_UID = 65534


@pytest.fixture
def make_box():
    bases = []

    def factory(**overrides):
        base = new_base()
        bases.append(base)
        return Sandbox(sandbox_settings(base, **overrides))

    yield factory
    for base in bases:
        shutil.rmtree(base, ignore_errors=True)


async def run(box, language, code, *, chat="c1", timeout=10, network=False, **kw):
    return await box.run(language, code, chat_id=chat, timeout_s=timeout, allow_network=network, **kw)


# --------------------------------------------------------------------------------------------- unità pure

def test_session_key_never_allows_traversal():
    assert session_key(None) == "default" and session_key("") == "default"
    assert session_key("0b7c-4f_AA") == "0b7c-4f_AA"
    for evil in ("../../etc", "a/b", "..", ".", "x" * 65, "chat id", "é"):
        key = session_key(evil)
        assert key.startswith("x-") and "/" not in key and "." not in key and len(key) == 18
    assert session_key("../../etc") != session_key("../../etd")  # chiavi diverse per input diversi


def test_head_tail_buffer_keeps_the_end():
    buf = HeadTailBuffer(100)
    for i in range(50):
        buf.add(f"riga{i:02d}\n".encode())
    text = buf.render()
    assert buf.truncated and buf.total == 350
    assert text.startswith("riga00") and text.rstrip().endswith("riga49")  # inizio e fine, mai il centro
    assert "byte omessi" in text and "riga25" not in text
    small = HeadTailBuffer(100)
    small.add(b"breve")
    assert small.render() == "breve" and not small.truncated


def test_head_tail_buffer_is_exact_across_chunk_boundaries():
    data = bytes(range(256)) * 40
    buf = HeadTailBuffer(1000)
    for i in range(0, len(data), 37):
        buf.add(data[i:i + 37])
    assert buf.total == len(data)
    assert bytes(buf._head) == data[:250] and bytes(buf._tail) == data[-750:]


def test_directory_size_does_not_follow_symlinks(tmp_path):
    big = tmp_path / "big"
    big.mkdir()
    (big / "f").write_bytes(b"x" * 5000)
    work = tmp_path / "w"
    work.mkdir()
    (work / "a").write_bytes(b"y" * 100)
    os.symlink(big, work / "link")
    os.symlink(big / "f", work / "flink")
    assert directory_size(work) == 100  # i collegamenti non gonfiano né deviano il conteggio


# ------------------------------------------------------------------------------------------ esecuzione

@pytest.mark.asyncio
@requires_sandbox
async def test_python_and_bash_run_and_return_output(make_box):
    box = make_box()
    py = await run(box, "python", "import sys\nprint('ciao')\nprint('err', file=sys.stderr)")
    assert py.succeeded and py.exit_code == 0 and py.stdout == "ciao\n" and py.stderr == "err\n"
    assert py.network == "blocked" and py.uid_dropped is True and py.signal is None and not py.timed_out
    sh = await run(box, "bash", "echo uno; echo due >&2; exit 0")
    assert sh.succeeded and sh.stdout == "uno\n" and sh.stderr == "due\n"


@pytest.mark.asyncio
@requires_sandbox
async def test_failures_are_reported_not_raised(make_box):
    box = make_box()
    res = await run(box, "bash", "echo prima; echo guasto >&2; exit 3")
    assert res.exit_code == 3 and not res.succeeded and res.stdout == "prima\n" and res.stderr == "guasto\n"
    boom = await run(box, "python", "raise ValueError('rotto')")
    assert boom.exit_code == 1 and "ValueError: rotto" in boom.stderr and "Traceback" in boom.stderr
    syntax = await run(box, "python", "def f(:\n  pass")
    assert syntax.exit_code == 1 and "SyntaxError" in syntax.stderr  # l'agente può leggere l'errore e correggere
    assert (await run(box, "bash", "nonesiste_cmd")).exit_code == 127


@pytest.mark.asyncio
@requires_sandbox
async def test_runs_as_an_unprivileged_user_and_owns_only_its_files(make_box):
    box = make_box()
    res = await run(box, "python", "import os\nprint(os.getuid(), os.getgid(), os.geteuid())\nopen('mio.txt','w').write('x')")
    assert res.stdout.split() == [str(SANDBOX_UID)] * 3
    owner = os.stat(os.path.join(box.session_path("c1"), "mio.txt")).st_uid
    assert owner == SANDBOX_UID
    assert os.stat(box.session_path("c1")).st_mode & 0o777 == 0o700  # nessun altro utente la apre


@pytest.mark.asyncio
@requires_sandbox
async def test_environment_is_clean_and_secrets_do_not_leak(make_box, monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "sk-segretissima")
    monkeypatch.setenv("JWT_SECRET_KEY", "jwt-segreto")
    box = make_box()
    res = await run(box, "bash", "env | sort")
    assert "segret" not in res.stdout and "sk-" not in res.stdout
    keys = {line.split("=", 1)[0] for line in res.stdout.splitlines()}
    assert keys <= {"PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "PYTHONIOENCODING", "PYTHONUNBUFFERED",
                    "PYTHONDONTWRITEBYTECODE", "TERM", "JARVIS_SANDBOX_RUN", "PWD", "SHLVL", "_", "OLDPWD"}
    assert f"HOME={box.session_path('c1')}" in res.stdout


@pytest.mark.asyncio
@requires_sandbox
async def test_cannot_read_the_backend_process_environment_or_signal_it(make_box, monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "sk-segretissima")
    box = make_box()
    code = (
        "import os, signal\n"
        f"try:\n    open('/proc/{os.getpid()}/environ','rb').read(); print('LETTO')\n"
        "except PermissionError: print('environ-negato')\n"
        f"try:\n    os.kill({os.getpid()}, signal.SIGTERM); print('SEGNALATO')\n"
        "except PermissionError: print('kill-negato')\n"
    )
    res = await run(box, "python", code)
    assert res.stdout.split() == ["environ-negato", "kill-negato"]


@pytest.mark.asyncio
@requires_sandbox
async def test_cannot_write_outside_the_workdir(make_box):
    box = make_box()
    victim = f"/tmp/vittima-{os.getpid()}.txt"
    code = (
        "import os\n"
        f"for p in ('/etc/jarvis-test', '/usr/jarvis-test', '/app-test', '{victim}', '/root/x'):\n"
        "    try:\n        open(p,'w').write('x'); print('SCRITTO', p)\n"
        "    except OSError as e: print('negato', e.errno)\n"
    )
    try:
        res = await run(box, "python", code)
        written = [line for line in res.stdout.splitlines() if line.startswith("SCRITTO")]
        # /tmp è scrivibile da tutti (come per qualunque utente): è l'unico posto previsto fuori dalla cartella di lavoro
        assert written == [f"SCRITTO {victim}"]
        assert not os.path.exists("/etc/jarvis-test") and not os.path.exists("/usr/jarvis-test")
    finally:
        if os.path.exists(victim):
            os.unlink(victim)


# ----------------------------------------------------------------------------------------------- limiti

@pytest.mark.asyncio
@requires_sandbox
async def test_timeout_kills_the_whole_process_tree(make_box):
    box = make_box()
    started = time.monotonic()
    res = await run(box, "bash", "sleep 71 & sleep 72; echo mai", timeout=1)
    assert res.timed_out and res.killed_reason == "timeout" and res.signal == "SIGKILL" and res.exit_code is None
    assert time.monotonic() - started < 6
    assert "mai" not in res.stdout
    assert live_processes("sleep 71") == [] and live_processes("sleep 72") == []


@pytest.mark.asyncio
@requires_sandbox
async def test_detached_background_processes_are_reaped(make_box):
    box = make_box()
    res = await run(box, "bash", "setsid sleep 73 >/dev/null 2>&1 &\nnohup sleep 74 >/dev/null 2>&1 &\necho avviati")
    assert res.succeeded and res.stdout == "avviati\n"
    assert live_processes("sleep 73") == [] and live_processes("sleep 74") == []  # nessun demone sopravvive
    assert res.reaped >= 2


@pytest.mark.asyncio
@requires_sandbox
async def test_a_process_that_clears_its_environment_is_still_reaped(make_box):
    box = make_box()
    res = await run(box, "bash", "setsid env -i /bin/sleep 75 >/dev/null 2>&1 &\necho ok")
    assert res.succeeded
    assert live_processes("sleep 75") == []  # senza marker ma dell'utente sandbox: preso dal reaper


@pytest.mark.asyncio
@requires_sandbox
async def test_memory_limit(make_box):
    box = make_box(TERMINAL_MEMORY_MB=128)
    res = await run(box, "python", "x = bytearray(600 * 1024 * 1024)\nprint('allocato')")
    assert not res.succeeded and "allocato" not in res.stdout and "MemoryError" in res.stderr
    ok = await run(box, "python", "x = bytearray(20 * 1024 * 1024)\nprint('allocato')")
    assert ok.stdout == "allocato\n"


@pytest.mark.asyncio
@requires_sandbox
async def test_process_limit_stops_fork_bombs(make_box):
    box = make_box(TERMINAL_MAX_PROCESSES=25)
    code = (
        "import os, time\n"
        "ok = fail = 0\n"
        "for _ in range(120):\n"
        "    try:\n"
        "        pid = os.fork()\n"
        "    except OSError:\n"
        "        fail += 1\n"
        "        continue\n"
        "    if pid == 0:\n"
        "        time.sleep(3); os._exit(0)\n"
        "    ok += 1\n"
        "print(ok, fail)\n"
    )
    res = await run(box, "python", code, timeout=15)
    ok, fail = (int(x) for x in res.stdout.split())
    assert fail > 0 and ok < 25 and ok + fail == 120  # il tetto ha bloccato i fork successivi
    assert live_processes("jarvis-sbx-test") == []


@pytest.mark.asyncio
@requires_sandbox
async def test_file_size_limit(make_box):
    box = make_box(TERMINAL_MAX_FILE_MB=1)
    res = await run(box, "python", "f = open('grande.bin','wb')\nfor _ in range(5):\n    f.write(b'x' * 1024 * 1024)\n    f.flush()\nprint('finito')")
    assert not res.succeeded and "finito" not in res.stdout
    assert os.path.getsize(os.path.join(box.session_path("c1"), "grande.bin")) <= 1024 * 1024


@pytest.mark.asyncio
@requires_sandbox
async def test_output_is_truncated_keeping_the_traceback_at_the_end(make_box):
    box = make_box(TERMINAL_MAX_OUTPUT_BYTES=2000)
    code = "import sys\nprint('A' * 100000)\nraise RuntimeError('ERRORE-FINALE')"
    res = await run(box, "python", code)
    assert res.stdout_truncated and len(res.stdout) < 2400 and "byte omessi" in res.stdout
    assert res.stdout.startswith("AAAA") and res.stdout_bytes == 100001
    assert "RuntimeError: ERRORE-FINALE" in res.stderr and not res.stderr_truncated


@pytest.mark.asyncio
@requires_sandbox
async def test_output_flood_is_cut_off(make_box):
    box = make_box(TERMINAL_MAX_OUTPUT_BYTES=1000)
    started = time.monotonic()
    res = await run(box, "bash", "yes riga", timeout=20)
    assert res.killed_reason == "output_limit" and not res.succeeded and res.signal == "SIGKILL"
    assert time.monotonic() - started < 10  # non ha aspettato il timeout
    assert res.stdout_truncated and len(res.stdout) < 1500
    assert live_processes("riga") == []


# ------------------------------------------------------------------------------------------------ rete

@pytest.mark.asyncio
@requires_sandbox
async def test_network_is_blocked_by_default(make_box):
    box = make_box()
    code = (
        "import socket, errno\n"
        "for fam in (socket.AF_INET, socket.AF_INET6):\n"
        "    try:\n        socket.socket(fam, socket.SOCK_STREAM); print('creato')\n"
        "    except OSError as e: print('negato', errno.errorcode[e.errno])\n"
        "a, b = socket.socketpair(); print('unix-ok')\n"
        "try:\n    socket.create_connection(('127.0.0.1', 9), timeout=1)\n"
        "except OSError: print('connessione-negata')\n"
    )
    res = await run(box, "python", code)
    assert res.stdout.split() == ["negato", "EPERM", "negato", "EPERM", "unix-ok", "connessione-negata"]
    assert res.network == "blocked"
    bash = await run(box, "bash", "echo x > /dev/tcp/127.0.0.1/9 && echo CONNESSO || echo bloccato")
    assert "CONNESSO" not in bash.stdout and "bloccato" in bash.stdout


@pytest.mark.asyncio
@requires_sandbox
async def test_network_is_available_only_when_explicitly_allowed(make_box):
    box = make_box()
    code = "import socket\ns = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\nprint('socket-creato')"
    blocked = await run(box, "python", code)
    assert "socket-creato" not in blocked.stdout and blocked.network == "blocked"
    allowed = await run(box, "python", code, network=True)
    assert allowed.stdout == "socket-creato\n" and allowed.network == "allowed"
    again = await run(box, "python", code)  # il permesso non è «rimasto acceso»
    assert "socket-creato" not in again.stdout


@pytest.mark.asyncio
@requires_sandbox
async def test_io_uring_cannot_be_used_to_bypass_the_network_filter(make_box):
    box = make_box()
    code = (
        "import ctypes, errno\n"
        "libc = ctypes.CDLL(None, use_errno=True)\n"
        "params = ctypes.create_string_buffer(120)\n"
        "r = libc.syscall(425, 4, params)\n"
        "print(r, errno.errorcode.get(ctypes.get_errno()))\n"
    )
    res = await run(box, "python", code)
    assert res.stdout.split() == ["-1", "EPERM"]


# --------------------------------------------------------------------------------- cartella di lavoro

@pytest.mark.asyncio
@requires_sandbox
async def test_workdir_persists_per_chat_and_is_isolated_between_chats(make_box):
    box = make_box()
    await run(box, "bash", "echo dati > nota.txt; mkdir sub", chat="chat-A")
    again = await run(box, "bash", "cat nota.txt; ls", chat="chat-A")
    assert again.stdout.startswith("dati\n") and "nota.txt" in again.stdout
    assert {f["name"]: f["type"] for f in again.files} == {"nota.txt": "file", "sub": "dir"}  # lo script temporaneo non compare
    assert next(f for f in again.files if f["name"] == "nota.txt")["size"] == 5
    other = await run(box, "bash", "ls -A", chat="chat-B")
    assert "nota.txt" not in other.stdout and other.session == "chat-B"
    assert not any(n.startswith(".jarvis-run-") for n in os.listdir(box.session_path("chat-A")))  # script ripulito


@pytest.mark.asyncio
@requires_sandbox
async def test_wipe_and_status(make_box):
    box = make_box()
    await run(box, "bash", "head -c 3000 /dev/zero > z.bin", chat="chat-A")
    status = box.status()
    assert status["active_runs"] == 0 and {s["session"] for s in status["sessions"]} == {"chat-A"}
    assert next(s for s in status["sessions"] if s["session"] == "chat-A")["bytes"] == 3000
    assert status["limits"]["memory_mb"] == 512 and status["require_uid_drop"] is True
    assert box.wipe("chat-A") is True
    assert not os.path.exists(box.session_path("chat-A"))
    assert box.wipe("chat-A") is False


@pytest.mark.asyncio
@requires_sandbox
async def test_workdir_quota_blocks_further_runs_until_wiped(make_box):
    box = make_box(TERMINAL_WORKDIR_MAX_MB=1)
    await run(box, "bash", "head -c 1500000 /dev/zero > pieno.bin")  # un solo file entra nel limite di 20 MB per file
    with pytest.raises(SandboxError) as info:
        await run(box, "bash", "echo altro")
    assert info.value.code == "workdir_full" and "piena" in info.value.message
    assert (await run(box, "bash", "echo altro", chat="altra")).stdout == "altro\n"  # altre chat non risentono
    box.wipe("c1")
    assert (await run(box, "bash", "echo ok")).stdout == "ok\n"


@pytest.mark.asyncio
@requires_sandbox
async def test_symlink_planted_in_the_workdir_cannot_make_root_overwrite_files(make_box, tmp_path):
    box = make_box()
    victim = f"/tmp/vittima-root-{os.getpid()}.txt"
    with open(victim, "w") as fh:
        fh.write("INTATTO")
    try:
        run_id = "abc123def456"
        await run(box, "bash", f"ln -s {victim} .jarvis-run-{run_id}.sh", run_id="seed00000001")
        # Il sandbox ha preparato un collegamento con il nome che lo script avrà: il backend NON deve seguirlo.
        with pytest.raises(SandboxError) as info:
            await run(box, "bash", f"ln -s {victim} .jarvis-run-{run_id}.sh && echo preparato", run_id=run_id)
        assert info.value.code == "workdir_unsafe"
    finally:
        content = open(victim).read()
        os.unlink(victim)
    assert content == "INTATTO"


# ------------------------------------------------------------------------- concorrenza e cancellazione

@pytest.mark.asyncio
@requires_sandbox
async def test_concurrency_limit(make_box):
    box = make_box(TERMINAL_MAX_CONCURRENT=1)
    first = asyncio.create_task(run(box, "bash", "sleep 2; echo primo"))
    await asyncio.sleep(0.4)
    with pytest.raises(SandboxError) as info:
        await run(box, "bash", "echo secondo", chat="c2")
    assert info.value.code == "busy"
    assert (await first).stdout == "primo\n"
    assert (await run(box, "bash", "echo terzo")).stdout == "terzo\n"
    assert box.status()["active_runs"] == 0


@pytest.mark.asyncio
@requires_sandbox
async def test_a_finishing_run_does_not_kill_a_concurrent_one(make_box):
    box = make_box(TERMINAL_MAX_CONCURRENT=2)
    slow = asyncio.create_task(run(box, "bash", "sleep 2; echo lento-finito", chat="slow"))
    await asyncio.sleep(0.4)
    fast = await run(box, "bash", "echo veloce", chat="fast")
    assert fast.stdout == "veloce\n"
    res = await slow
    assert res.succeeded and res.stdout == "lento-finito\n"  # il reaper della prima non ha toccato la seconda


@pytest.mark.asyncio
@requires_sandbox
async def test_cancellation_kills_the_process_and_frees_the_slot(make_box):
    box = make_box(TERMINAL_MAX_CONCURRENT=1)
    task = asyncio.create_task(run(box, "bash", "sleep 76 & sleep 77", timeout=30))
    await asyncio.sleep(0.6)
    assert live_processes("sleep 77")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert live_processes("sleep 76") == [] and live_processes("sleep 77") == []
    assert box.status()["active_runs"] == 0
    assert (await run(box, "bash", "echo libero")).stdout == "libero\n"


# --------------------------------------------------------------------------------------------- fail-closed

@pytest.mark.asyncio
async def test_refuses_to_run_without_privilege_separation_when_required(make_box):
    box = make_box()
    box._caps = Capabilities(is_root=False, uid_drop=False, seccomp_net=True, arch="x86_64", notes=("non root",))
    with pytest.raises(SandboxError) as info:
        await run(box, "bash", "echo non-deve-partire")
    assert info.value.code == "sandbox_unavailable" and "TERMINAL_REQUIRE_UID_DROP" in info.value.message
    assert not os.path.exists(box.session_path("c1"))  # nemmeno la cartella di lavoro è stata creata


@pytest.mark.asyncio
async def test_refuses_to_run_without_network_isolation_unless_network_is_approved(make_box):
    box = make_box()
    box._caps = Capabilities(is_root=True, uid_drop=True, seccomp_net=False, arch="x86_64", notes=())
    with pytest.raises(SandboxError) as info:
        await run(box, "bash", "echo no")
    assert info.value.code == "sandbox_unavailable" and "TERMINAL_REQUIRE_NET_ISOLATION" in info.value.message


@pytest.mark.asyncio
@requires_sandbox
async def test_network_requirement_can_be_relaxed_explicitly_and_it_is_declared(make_box):
    box = make_box(TERMINAL_REQUIRE_NET_ISOLATION=False)
    box._caps = Capabilities(is_root=True, uid_drop=True, seccomp_net=False, arch="x86_64", notes=())
    res = await run(box, "python", "import socket\nsocket.socket(socket.AF_INET)\nprint('rete-aperta')")
    assert res.stdout == "rete-aperta\n" and res.network == "unprotected"  # non finge di essere isolato


@pytest.mark.asyncio
@requires_sandbox
async def test_setup_failure_never_runs_the_script(make_box, monkeypatch):
    box = make_box()
    marker = f"/tmp/non-deve-esistere-{os.getpid()}"
    monkeypatch.setattr(Sandbox, "_rlimits", lambda self, t: {"NOPE": 1})
    with pytest.raises(SandboxError) as info:
        await run(box, "bash", f"touch {marker}")
    assert info.value.code == "sandbox_setup_failed" and "RLIMIT_NOPE" in info.value.message
    assert not os.path.exists(marker)


@pytest.mark.asyncio
@requires_sandbox
async def test_unsafe_base_directory_is_refused(make_box, tmp_path):
    box = make_box()
    link_target = tmp_path / "altrove"
    link_target.mkdir()
    os.symlink(link_target, box._base)  # la base è un collegamento simbolico piazzato da altri
    with pytest.raises(SandboxError) as info:
        await run(box, "bash", "echo no")
    assert info.value.code == "sandbox_unavailable" and "normale" in info.value.message
    os.unlink(box._base)


@pytest.mark.asyncio
async def test_probe_explains_untraversable_parent_directories(make_box, tmp_path):
    box = Sandbox(sandbox_settings(str(tmp_path / "w")))  # tmp_path di pytest è 0700: l'utente sandbox non può entrarci
    caps = await box.capabilities()
    if REAL_CAPS.is_root:
        assert caps.uid_drop is False and any("attraversare" in n for n in caps.notes)


@pytest.mark.asyncio
async def test_capabilities_are_cached_and_serialisable(make_box):
    box = make_box()
    first = await box.capabilities()
    assert await box.capabilities() is first
    assert (await box.capabilities(refresh=True)) is not first
    d = first.to_dict()
    assert set(d) == {"is_root", "uid_drop", "seccomp_net", "arch", "notes"} and isinstance(d["notes"], list)


def test_zombie_and_init_helpers_do_not_crash():
    assert sandbox_module.pid1_reaps_orphans() in (True, False, None)
    assert sandbox_module.count_zombies(SANDBOX_UID) >= 0


def test_sandbox_capabilities_are_present_when_required():
    from tests.sandbox_support import CAN_SANDBOX, MUST_SANDBOX
    if MUST_SANDBOX:
        assert CAN_SANDBOX, REAL_CAPS.to_dict()  # se fallisce il sandbox non è utilizzabile qui: non è uno skip
    else:
        pytest.skip("JARVIS_REQUIRE_SANDBOX_TESTS non impostata")


# ------------------------------------------------------------ compatibilità con uvloop (regressione, Blocco 5.2.1)

@requires_sandbox
def test_sandbox_works_under_uvloop_like_in_production(make_box):
    """uvicorn[standard] usa uvloop, che NON supporta user=/group=/extra_groups= di asyncio: il cambio utente
    deve avvenire nel launcher. Questo test gira davvero sotto uvloop."""
    uvloop = pytest.importorskip("uvloop")
    box = make_box()

    async def scenario():
        assert isinstance(asyncio.get_running_loop(), uvloop.Loop)
        ok = await run(box, "python", "import os\nprint(os.getuid(), os.getgid(), os.getgroups())")
        slow = await run(box, "bash", "sleep 81 & sleep 82", timeout=1)
        return ok, slow

    ok, slow = uvloop.run(scenario())
    assert ok.succeeded and ok.stdout == f"{SANDBOX_UID} {SANDBOX_UID} []\n" and ok.uid_dropped is True
    assert slow.timed_out and live_processes("sleep 81") == [] and live_processes("sleep 82") == []


@requires_sandbox
async def test_spawn_uses_only_arguments_every_event_loop_supports(make_box, monkeypatch):
    seen = []
    real = asyncio.create_subprocess_exec

    async def spy(*args, **kwargs):
        seen.append(set(kwargs))
        return await real(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    box = make_box()
    await run(box, "bash", "echo ok")
    assert seen, "nessun processo avviato"
    supported = {"stdin", "stdout", "stderr", "cwd", "env", "start_new_session"}
    assert all(kw <= supported for kw in seen), seen  # niente user/group/extra_groups/preexec_fn


def _launcher(config, *program):
    import subprocess
    import sys
    from app.services import sandbox_launcher
    return subprocess.run(
        [sys.executable, "-I", sandbox_launcher.__file__, json.dumps(config), *program],
        capture_output=True, text=True, timeout=20,
    )


@pytest.mark.parametrize("config", [{"uid": 0, "gid": 0}, {"uid": 0, "gid": 65534}, {"uid": 65534, "gid": 0},
                                    {"uid": 65534}, {"uid": "x", "gid": 1}, {"uid": -5, "gid": -5}])
def test_launcher_refuses_root_or_incomplete_identity(config):
    res = _launcher(config, "/bin/echo", "NON-DEVE-PARTIRE")
    assert res.returncode == 125 and "JARVIS_SANDBOX_SETUP_FAILED:" in res.stderr
    assert "NON-DEVE-PARTIRE" not in res.stdout


@pytest.mark.skipif(os.geteuid() == 0, reason="da non-root il cambio utente fallisce: è il caso da verificare")
def test_launcher_fails_closed_when_it_cannot_change_user():
    res = _launcher({"uid": 65534, "gid": 65534}, "/bin/echo", "NON-DEVE-PARTIRE")
    assert res.returncode == 125 and "cambio utente non riuscito" in res.stderr and "NON-DEVE-PARTIRE" not in res.stdout
