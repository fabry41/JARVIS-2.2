"""Blocco 8.1: il router deve dare all'agente gli strumenti handoff/source_read e riconoscere le richieste relative."""
import pytest

from app.core.config import Settings
from app.services import router
from app.services.router import AGENT, RouteContext

S = Settings(_env_file=None)
NEW = {"handoff_map", "handoff_extract", "source_read"}


def ctx(**kw):
    base = dict(terminal_blocked=False, filesystem_blocked=False, knowledge_blocked=False)
    return RouteContext(**{**base, **kw})


def test_new_tools_are_in_the_agent_whitelist():
    assert NEW <= set(router.LOCAL_AGENT_TOOLS)


def test_forced_agent_receives_the_new_tools():
    d = router.force(AGENT, ctx(), S)
    assert NEW <= set(d.allowed_tools)


def test_filesystem_block_removes_handoff_tools_and_knowledge_block_removes_source_read():
    fs = set(router.force(AGENT, ctx(filesystem_blocked=True), S).allowed_tools)
    assert not ({"handoff_map", "handoff_extract"} & fs) and "source_read" in fs
    kn = set(router.force(AGENT, ctx(knowledge_blocked=True), S).allowed_tools)
    assert "source_read" not in kn and {"handoff_map", "handoff_extract"} <= kn


@pytest.mark.parametrize("message", [
    "Mappa l'handoff JARVIS_22_handoff_fase4.md",
    "mappami i file dell'handoff",
    "preleva il file main.py dall'handoff JARVIS_22_handoff_fase4.md",
    "Estrai i file dal handoff_fase4.md e mostrami il primo",
    "leggi le righe 100-140 di main.py",
    "dammi le pagine 12-14 del libro",
])
def test_handoff_requests_route_to_the_agent_with_the_new_tools(message):
    d = router.decide(message, ctx(terminal_blocked=True), S)
    assert d.route == AGENT, (d.route, d.scores, d.degraded_reason)
    assert NEW <= set(d.allowed_tools)
    assert router.HANDOFF_REASON in d.reasons


def test_plain_chat_is_not_affected():
    d = router.decide("Spiegami cos'è un handoff in un progetto software", ctx(), S)
    assert d.route != AGENT
