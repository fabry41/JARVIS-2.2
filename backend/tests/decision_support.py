"""Helper dei test di Gemini Decision 1 (Fase 10): trasporto HTTP finto che risponde come la vera Decisions API."""
from __future__ import annotations

import json

import httpx

from app.core.config import Settings


def decision_settings(tmp_path, **update) -> Settings:
    base = dict(GEMINI_API_KEY="AIza-test-key-0123456789abcdef", DECISION_ENABLED=True, DECISION_TIMEOUT_S=1.0,
                DECISION_LOG_FILE=str(tmp_path / "decision-events.jsonl"))
    base.update(update)
    return Settings(_env_file=None, **base)


def answers_for(body: dict, route: str = "direct", confidence: float = 0.95, web: float = 0.05, own: float = 0.05) -> dict:
    """Risposta valida per le domande ricevute: `route` vince con `confidence`, le altre opzioni si dividono il resto."""
    out: dict = {}
    for name, q in body["questions"].items():
        if q["type"] == "choice":
            options = list(q["criteria"])
            rest = (1.0 - confidence) / (len(options) - 1)
            out[name] = {"type": "choice", "choice": route, "confidence": confidence,
                         "probabilities": {o: (confidence if o == route else rest) for o in options}}
        else:
            p = web if name == "serve_web" else own
            out[name] = {"type": "noul", "noul": p, "confidence": max(p, 1 - p)}
    return {"answers": out, "usage": {"total_tokens": 190, "total_input_tokens": 190, "total_output_tokens": 0}}


class FakeDecisionApi:
    """MockTransport con registro delle richieste. `respond` può essere sostituito per simulare errori."""

    def __init__(self, route="direct", confidence=0.95, web=0.05, own=0.05) -> None:
        self.requests: list[httpx.Request] = []
        self.bodies: list[dict] = []
        self.route, self.confidence, self.web, self.own = route, confidence, web, own
        self.respond = None   # callable(request, body) -> httpx.Response | raises
        self.transport = httpx.MockTransport(self._handle)

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        self.requests.append(request)
        self.bodies.append(body)
        if self.respond is not None:
            result = self.respond(request, body)
            if hasattr(result, "__await__"):
                result = await result
            return result
        return httpx.Response(200, json=answers_for(body, self.route, self.confidence, self.web, self.own))
