"""Supporto ai test del sandbox: cartella base valida, controllo delle capacità reali, ricerca di processi."""
import asyncio
import os
import shutil
import uuid

import pytest

from app.core.config import Settings
from app.services.sandbox import Sandbox

BASE_PARENT = "/tmp"  # attraversabile da tutti: la cartella di pytest (tmp_path) è 0700 e l'utente sandbox non ci entrerebbe


def new_base() -> str:
    return f"{BASE_PARENT}/jarvis-sbx-test-{uuid.uuid4().hex[:10]}"


def sandbox_settings(base: str, tmp_path=None, **overrides) -> Settings:
    values = dict(
        TERMINAL_WORK_DIR=base,
        TERMINAL_TIMEOUT_S=10,
        TERMINAL_MAX_TIMEOUT_S=30,
        TERMINAL_APPROVAL_TIMEOUT_S=5,
    )
    if tmp_path is not None:
        values.update(
            TOOLS_POLICY_FILE=str(tmp_path / "jarvis" / "policy.json"),
            TOOL_AUDIT_LOG_FILE=str(tmp_path / "jarvis" / "tool_audit.log"),
        )
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _probe():
    base = new_base()
    try:
        return asyncio.run(Sandbox(Settings(_env_file=None, TERMINAL_WORK_DIR=base)).capabilities())
    finally:
        shutil.rmtree(base, ignore_errors=True)


REAL_CAPS = _probe()
CAN_SANDBOX = REAL_CAPS.uid_drop and REAL_CAPS.seccomp_net

# Con JARVIS_REQUIRE_SANDBOX_TESTS=1 (CI, mutation testing) l'assenza delle capacità è un FALLIMENTO, non uno skip:
# altrimenti un sandbox rotto farebbe saltare tutti i test e la suite risulterebbe verde.
MUST_SANDBOX = os.environ.get("JARVIS_REQUIRE_SANDBOX_TESTS") == "1"

requires_sandbox = pytest.mark.skipif(
    not CAN_SANDBOX and not MUST_SANDBOX,
    reason=f"serve root con cambio utente e seccomp (capacità rilevate: {REAL_CAPS.to_dict()})",
)


def live_processes(needle: str) -> list[str]:
    """Righe di comando dei processi vivi (non zombie) che contengono `needle`."""
    found = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            with open(f"/proc/{pid}/stat", "rb") as fh:
                stat = fh.read()
            if stat[stat.rindex(b")") + 2:stat.rindex(b")") + 3] == b"Z":
                continue
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                cmd = fh.read().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        if needle in cmd and "pytest" not in cmd:  # esclude la riga di comando di chi sta lanciando i test
            found.append(cmd)
    return found
