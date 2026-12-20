"""
Sonda di Gemini Decision 1: serve a FISSARE i formati non ancora osservati (blocco 10.1).

Uso (nel container, la chiave è già nel .env del backend):
    docker compose exec backend python -m app.tools.decision_probe

Fa quattro richieste e stampa stato HTTP e corpo grezzo (troncato) di ciascuna; la chiave NON viene mai stampata:
  1. «choice» + «noul»   → formato già verificato (controllo che il servizio risponda ancora così)
  2. «score»             → formato di richiesta NON verificato da noi (da documentazione di terzi: `criteria` = lista di livelli, dal più basso)
  3. chiave non valida   → forma dell'errore 401/403
  4. modello inesistente → forma dell'errore 404
Il 429 non si provoca (sarebbe un abuso del piano gratuito): si vedrà nei contatori della Diagnostica se capita.
Incolla l'output in chat: serve per decidere se supportare `score` (Studio, blocco successivo) e per i test degli errori.
"""
from __future__ import annotations

import asyncio
import json
import sys

import httpx

from app.core.config import Settings

MAX_BODY = 1500

ROUTE_REQUEST = {
    "input": "crea un pdf con il riassunto del capitolo 3",
    "questions": {
        "rotta": {"type": "choice", "instructions": "Quale rotta serve a questa richiesta?", "criteria": {
            "direct": "Risposta diretta di testo, senza strumenti.", "agent": "Serve un file, un'immagine, un comando o strumenti.",
            "web": "Servono informazioni aggiornate dal web."}},
        "serve_file": {"type": "noul", "instructions": "L'utente chiede di creare un file o un'immagine?"},
    },
}
SCORE_REQUEST = {
    "input": "La risposta dello studente: «La fotosintesi trasforma la luce in energia chimica nei cloroplasti.»",
    "questions": {
        "qualita": {"type": "score", "instructions": "Quanto è completa la risposta alla domanda «Che cos'è la fotosintesi?»",
                    "criteria": ["Sbagliata o fuori tema.", "Parziale: manca la maggior parte dei concetti.", "Corretta ma incompleta.", "Corretta e completa."]},
    },
}


def _show(title: str, response: httpx.Response, key: str) -> None:
    print(f"\n=== {title} ===\nHTTP {response.status_code}")
    try:
        body = json.dumps(response.json(), ensure_ascii=False, indent=2)
    except ValueError:
        body = response.text
    if key:
        body = body.replace(key, "***")          # DOPO la formattazione: vale per qualunque forma del corpo
    print(body[:MAX_BODY] + ("…" if len(body) > MAX_BODY else ""))


async def probe(settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> int:
    key = settings.GEMINI_API_KEY
    if not key:
        print("GEMINI_API_KEY assente: mettila nel .env e riavvia il backend (docker compose restart backend).")
        return 2
    url = f"{settings.DECISION_BASE_URL}/decisions"
    steps = [
        ("1. choice + noul (formato verificato)", key, {"model": settings.DECISION_MODEL, **ROUTE_REQUEST}),
        ("2. score (formato NON verificato)", key, {"model": settings.DECISION_MODEL, **SCORE_REQUEST}),
        ("3. chiave non valida", "chiave-non-valida-prova", {"model": settings.DECISION_MODEL, **ROUTE_REQUEST}),
        ("4. modello inesistente", key, {"model": "gemini-decision-inesistente", **ROUTE_REQUEST}),
    ]
    async with httpx.AsyncClient(transport=transport, timeout=15.0) as client:
        for title, k, body in steps:
            try:
                _show(title, await client.post(url, headers={"x-goog-api-key": k, "Content-Type": "application/json"}, json=body), key)
            except httpx.HTTPError as exc:
                print(f"\n=== {title} ===\nerrore di rete: {type(exc).__name__}")
    return 0


def main() -> int:
    return asyncio.run(probe(Settings()))


if __name__ == "__main__":
    sys.exit(main())
