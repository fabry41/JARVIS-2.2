"""Attività di una risposta (rotta + eventi AG-UI) salvata col messaggio dell'assistente, così sopravvive a nuovi messaggi,
ricaricamenti e cambi di chat. Il formato è un dato di sola presentazione: tollerante in lettura, con tetti rigidi in scrittura."""
from __future__ import annotations

import json
from typing import Any

ACTIVITY_VERSION = 1
ACTIVITY_MAX_BYTES = 400_000
_ROUTE_KEYS = ("stream", "route", "confidence", "reasons", "source", "suggested", "degraded_reason", "engine")
# Il testo finale è già nel messaggio; i pensieri sono del modello e non servono a rileggere ciò che è stato fatto.
_DROP = {"reasoning", "thought", "message"}
_DROP_FIRST = {"artifact"}


def _route(route: Any) -> dict[str, Any] | None:
    if not isinstance(route, dict) or not isinstance(route.get("route"), str):
        return None
    return {k: route[k] for k in _ROUTE_KEYS if k in route}


def _size(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))


def dump_activity(route: Any, events: list[dict[str, Any]] | None, *, max_bytes: int = ACTIVITY_MAX_BYTES) -> str | None:
    """JSON da salvare, oppure None se non c'è nulla da conservare. Sopra il tetto si scartano prima le schede interattive
    (rigenerabili), poi gli eventi: la rotta, che è piccola, si conserva sempre."""
    kept = [e for e in (events or []) if isinstance(e, dict) and e.get("event") not in _DROP]
    payload: dict[str, Any] = {"v": ACTIVITY_VERSION, "route": _route(route), "events": kept}
    if _size(payload) > max_bytes:
        payload["events"] = [e for e in kept if e.get("event") not in _DROP_FIRST]
        payload["truncated"] = True
    if _size(payload) > max_bytes:
        payload["events"] = []
    if payload["route"] is None and not payload["events"]:
        return None
    return json.dumps(payload, ensure_ascii=False, default=str)


def load_activity(raw: str | None) -> dict[str, Any] | None:
    """Attività salvata; dati rovinati o di forma strana danno None, mai un errore."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    events = [e for e in data.get("events", []) if isinstance(e, dict) and isinstance(e.get("event"), str)] if isinstance(data.get("events"), list) else []
    route = _route(data.get("route"))
    if route is None and not events:
        return None
    return {"route": route, "events": events, "truncated": bool(data.get("truncated"))}
