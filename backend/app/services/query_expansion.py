"""
Parole chiave generate dall'IA per la ricerca nei documenti.

Prima la ricerca partiva solo dalle parole dell'utente. Una richiesta come "dalle informazioni che hai
ottenuto mandami tutto il testo" non ha alcun aggancio semantico con il file, e il modello concludeva di
non avervi accesso. Qui un modello veloce (jarvis-worker) legge la conversazione recente, il catalogo e
l'analisi dei file e propone 2-4 ricerche brevi fatte di parole chiave del CONTENUTO; si cerca con quelle
in aggiunta alla domanda originale. Mai bloccante: se il modello non risponde, si cerca come prima.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import httpx

from app.core.logging_config import get_logger
from app.services.memory_compactor import _reply_text, extract_json_object

logger = get_logger("query_expansion")

RECENT_MESSAGES = 4
MESSAGE_CHARS = 500
ANALYSIS_CHARS_PER_DOC = 1500
ANALYSIS_CHARS_TOTAL = 4000
MAX_DOCS_IN_PROMPT = 8
MAX_QUERY_WORDS = 10
MAX_OUTPUT_TOKENS = 2000

SYSTEM_PROMPT = (
    "Sei il modulo di ricerca di un assistente che consulta i documenti dell'utente. Il tuo compito: dato "
    "l'ultimo messaggio dell'utente, la conversazione recente e l'elenco dei documenti (con eventuale "
    "analisi), scrivi le ricerche migliori da fare nel TESTO dei documenti.\n"
    "Regole:\n"
    "- scrivi tutte le ricerche che servono (da 2 a {max_queries}), in base a quante parti diverse del file "
    "servono per rispondere: una domanda su un solo punto ne richiede poche, una su tutto il documento o su "
    "molti argomenti ne richiede molte, una per parte; ognuna di 2-8 parole CHIAVE del contenuto (termini "
    "tecnici, nomi, argomenti, date, numeri), non frasi di conversazione;\n"
    "- se l'ultimo messaggio è un seguito ('dimmi di più', 'mandami il testo', 'e il secondo?'), ricava le "
    "parole chiave dall'argomento della conversazione e dall'analisi, non dalle parole del seguito;\n"
    "- usa la lingua dei documenti; includi sinonimi o termini correlati che potrebbero comparire nel file;\n"
    "- non inventare argomenti che non compaiono né nella conversazione né nei documenti;\n"
    '- "whole_document": true SOLO se per rispondere serve leggere TUTTO il documento (riassunto, panoramica, '
    "elenco o conteggio di tutti gli argomenti, confronto tra parti lontane); false per domande su un punto "
    "preciso o per richieste di dettaglio.\n"
    'Rispondi SOLO con JSON: {{"queries": ["...", "..."], "whole_document": false}}'
)


def _clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def build_expansion_messages(
    history: list[dict], last_user: str, docs: list, max_queries: int = 12, memory: str = "",
) -> list[dict]:
    """Messaggi per il modello: conversazione recente, documenti (metadati + inizio dell'analisi), richiesta."""
    lines: list[str] = []
    if memory.strip():
        lines.append(_clip(memory, 2000))
    recent = [m for m in history if m.get("content", "").strip()][-RECENT_MESSAGES:]
    if recent:
        lines.append("## Conversazione recente")
        for m in recent:
            who = "Utente" if m["role"] == "user" else "Assistente"
            lines.append(f"{who}: {_clip(m['content'], MESSAGE_CHARS)}")
    if docs:
        lines.append("## Documenti consultabili")
        analysis_left = ANALYSIS_CHARS_TOTAL
        for d in docs[:MAX_DOCS_IN_PROMPT]:
            meta = "; ".join(
                f"{label}: {value}"
                for label, value in (("categoria", d.corso), ("argomento", d.argomento), ("tipo", d.doc_type))
                if value
            )
            lines.append(f"- {d.filename}" + (f" ({meta})" if meta else ""))
            if d.analysis and analysis_left > 0:
                excerpt = _clip(d.analysis, min(ANALYSIS_CHARS_PER_DOC, analysis_left))
                analysis_left -= len(excerpt)
                lines.append(f"  Analisi: {excerpt}")
    lines.append("## Ultimo messaggio dell'utente")
    lines.append(_clip(last_user, 1200))
    return [
        {"role": "system", "content": SYSTEM_PROMPT.format(max_queries=max_queries)},
        {"role": "user", "content": "\n".join(lines)},
    ]


@dataclass
class Expansion:
    queries: list[str] = field(default_factory=list)
    whole_document: bool = False      # il modello giudica che serva leggere tutto il documento


def parse_whole_document(reply: str | None) -> bool:
    data = extract_json_object(reply) if reply else None
    return isinstance(data, dict) and data.get("whole_document") is True


def parse_queries(reply: str | None, max_queries: int) -> list[str]:
    """Ricerche valide dalla risposta del modello (JSON); scarta vuote, troppo lunghe, duplicate."""
    if not reply:
        return []
    data = extract_json_object(reply)
    raw = data.get("queries") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        query = re.sub(r"\s+", " ", item).strip(" \t\r\n\"'.,;:-")
        words = query.split()
        if not (1 <= len(words) <= MAX_QUERY_WORDS) or query.lower() in seen:
            continue
        seen.add(query.lower())
        out.append(query)
        if len(out) >= max_queries:
            break
    return out


async def expand_search(
    *, history: list[dict], last_user: str, docs: list, settings, client_factory=None,
    chat_model: str | None = None, memory: str = "",
) -> Expansion:
    """Parole chiave (e giudizio "serve tutto il documento") del modello. Non solleva mai: se fallisce, vuoto."""
    if not getattr(settings, "QUERY_EXPANSION_ENABLED", False) or not last_user.strip():
        return Expansion()
    max_queries = max(1, int(getattr(settings, "QUERY_EXPANSION_MAX_QUERIES", 12)))
    model = getattr(settings, "QUERY_EXPANDER_MODEL", "jarvis-worker")
    if model.strip().lower() == "chat" and chat_model:
        model = chat_model
    timeout = float(getattr(settings, "QUERY_EXPANSION_TIMEOUT_S", 15))
    factory = client_factory or (lambda: httpx.AsyncClient(
        base_url=settings.OMNIROUTE_BASE_URL, timeout=timeout, follow_redirects=True,
        headers={"Authorization": f"Bearer {settings.OMNIROUTE_API_KEY}"},
    ))
    try:
        async with factory() as client:
            response = await client.post(
                "/chat/completions",
                json={
                    "model": model,
                    "messages": build_expansion_messages(history, last_user, docs, max_queries, memory),
                    "stream": False,
                    "temperature": 0,
                    "max_tokens": MAX_OUTPUT_TOKENS,
                },
            )
        if response.status_code != 200:
            logger.warning("Parole chiave: OmniRoute ha risposto %s: %s", response.status_code, response.text[:200])
            return Expansion()
        reply = _reply_text(response.json())
        return Expansion(parse_queries(reply, max_queries), parse_whole_document(reply))
    except Exception as exc:  # noqa: BLE001 — rete, timeout, JSON: si cerca col testo dell'utente
        logger.warning("Parole chiave non disponibili (%s): %s", type(exc).__name__, exc)
        return Expansion()


async def expand_queries(**kwargs) -> list[str]:
    """Solo le parole chiave (vedi `expand_search`)."""
    return (await expand_search(**kwargs)).queries
