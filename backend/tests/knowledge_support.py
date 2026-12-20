"""Fixture condivise dai test del grafo della conoscenza (Fase 7.1): database separato su file temporaneo e un
OmniRoute finto (httpx.MockTransport) che non esce mai in rete."""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from app.knowledge_db import init_knowledge_db, make_knowledge_engine, make_knowledge_session_factory
from app.services import kg_extract
from app.services.kg_extract import Segment

REAL_CLIENT = httpx.AsyncClient


def llm_content(entities=None, relations=None) -> str:
    return json.dumps({"entities": entities or [], "relations": relations or []}, ensure_ascii=False)


def ok_response(content: str, usage: bool = True) -> httpx.Response:
    body = {"choices": [{"message": {"content": content}}]}
    if usage:
        body["usage"] = {"prompt_tokens": 100, "completion_tokens": 50}
    return httpx.Response(200, json=body)


class FakeOmniRoute:
    """OmniRoute finto. `script(n, payload)` può restituire una httpx.Response per la richiesta n-esima (da 1) o None
    per la risposta di default: due entità, una dipendente dal testo del segmento, e una relazione."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.headers: list[httpx.Headers] = []
        self.script = None
        self.gate = None  # coroutine opzionale eseguita prima di rispondere (per i test di annullamento)

    def default(self, payload: dict) -> httpx.Response:
        user = payload["messages"][-1]["content"]
        label = user.split("POSIZIONE: ", 1)[1].split("\n", 1)[0] if "POSIZIONE: " in user else "generico"
        return ok_response(llm_content(
            [
                {"name": "Teorema di Pitagora", "type": "formula", "description": "Lega i lati di un triangolo rettangolo."},
                {"name": f"Concetto {label}", "type": "concetto", "description": f"Descrizione per {label}."},
            ],
            [{"source": "Teorema di Pitagora", "target": f"Concetto {label}", "keywords": "usa", "description": "Sono collegati."}],
        ))

    async def handler(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        self.requests.append(payload)
        self.headers.append(request.headers)
        if self.gate is not None:
            await self.gate()
        if self.script is not None:
            response = self.script(len(self.requests), payload)
            if response is not None:
                return response
        return self.default(payload)


@pytest.fixture
def fake_llm(monkeypatch):
    fake = FakeOmniRoute()
    monkeypatch.setattr(kg_extract, "RETRY_DELAY_S", 0)
    monkeypatch.setattr(
        kg_extract, "make_client",
        lambda settings, timeout_s=None: REAL_CLIENT(
            base_url="http://omni.test", transport=httpx.MockTransport(fake.handler),
            headers=kg_extract.omniroute_headers(settings.OMNIROUTE_API_KEY),
        ),
    )
    return fake


@pytest.fixture
def kg_settings(test_settings):
    return test_settings.model_copy(update={
        "KNOWLEDGE_ENABLED": True, "KG_SEGMENT_CHARS": 300, "KG_EXTRACT_CONCURRENCY": 2,
        "OMNIROUTE_API_KEY": "sk-test", "KG_EXTRACT_MODEL": "jarvis-worker",
    })


@pytest_asyncio.fixture
async def kg_engine(tmp_path):
    engine = make_knowledge_engine(f"sqlite+aiosqlite:///{tmp_path / 'knowledge_graph.db'}")
    await init_knowledge_db(engine)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def kg_factory(kg_engine):
    return make_knowledge_session_factory(kg_engine)


def pages(n: int, size: int = 250) -> list[tuple[int, str]]:
    """n pagine di ~size caratteri: con KG_SEGMENT_CHARS=300 ogni pagina è un segmento."""
    return [(i + 1, (f"Pagina {i + 1} sul teorema. " * 20)[:size]) for i in range(n)]


def segments_of(n: int, settings) -> list[Segment]:
    segments = kg_extract.segment_pages(pages(n), settings.KG_SEGMENT_CHARS)
    assert len(segments) == n
    return segments


__all__ = [
    "FakeOmniRoute", "fake_llm", "kg_settings", "kg_engine", "kg_factory", "pages", "segments_of",
    "llm_content", "ok_response", "SimpleNamespace", "pytest",
]
