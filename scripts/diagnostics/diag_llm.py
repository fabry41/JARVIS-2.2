"""Diagnosi in SOLA LETTURA delle risposte vuote: manda al modello la stessa richiesta dell'agente e mostra COSA torna davvero da OmniRoute.
Uso:  Get-Content diag_llm.py | docker compose exec -T backend python - auto
(l'argomento è il modello/combo da provare; di base «auto»). Fa poche chiamate di prova (qualche centinaio di token ciascuna); non modifica nulla."""
import asyncio
import json
import sys

import httpx

from app.core.config import get_settings
from app.services.agent import OmniRouteLlm, build_agent_instructions
from app.services.omniroute_compat import omniroute_headers

MODEL = sys.argv[1] if len(sys.argv) > 1 else "auto"
ASK = "Controlla con il terminale host quali container Docker sono in esecuzione e mostrami nome e stato."
TOOLS = [{
    "name": "host_terminal_run", "description": "Esegue un comando sul PC Windows dell'utente (PowerShell).", "category": "host_terminal",
    "mayRequireApproval": True, "blocked": False,
    "inputSchema": {"type": "object", "properties": {"language": {"type": "string", "enum": ["powershell", "cmd"]}, "code": {"type": "string"},
                                                      "human_explanation": {"type": "string"}}, "required": ["language", "code"]},
}]


def show(label, reply):
    t, r = reply.text or "", reply.reasoning or ""
    print(f"  {label}: finish={reply.finish_reason} testo={len(t)} car. ragionamento={len(r)} car. contiene_tool_call={'<tool_call>' in t}")
    if t:
        print(f"    testo: {t[:160]!r}")
    elif r:
        print(f"    (solo ragionamento) {r[:160]!r}")


async def main() -> None:
    s = get_settings()
    llm = OmniRouteLlm(s)
    system = "Sei JARVIS, un assistente personale." + build_agent_instructions(TOOLS)
    full = [{"role": "system", "content": system}, {"role": "user", "content": ASK}]
    tiny = [{"role": "system", "content": "Rispondi SOLO con un blocco <tool_call>{\"name\":\"host_terminal_run\",\"arguments\":{\"language\":\"powershell\",\"code\":\"...\"}}</tool_call>."},
            {"role": "user", "content": ASK}]
    filler = ("Appunti dell'utente: studio informatica, sviluppo di JARVIS con FastAPI, Next.js, Docker e OmniRoute. "
              "Preferisce risposte complete e in italiano. Lavora su Windows con WSL2. ") * 260
    long_ctx = [{"role": "system", "content": system + "\n\nContesto della conversazione e memoria:\n" + filler}, {"role": "user", "content": ASK}]
    print(f"Modello: {MODEL}  | CHAT_MAX_TOKENS={s.CHAT_MAX_TOKENS}  | lunghezza prompt agente={len(system)} car.")
    print(f"Contesto lungo di prova: {len(long_ctx[0]['content'])} car. (la chat reale ne usava ~51000)")
    for name, msgs in (("PROMPT REALE", full), ("PROMPT REALE + CONTESTO LUNGO", long_ctx), ("PROMPT MINIMO", tiny)):
        print(f"\n== {name} ==")
        for i in range(3):
            try:
                show(f"senza streaming #{i + 1}", await llm.complete(msgs, MODEL))
            except Exception as exc:  # noqa: BLE001
                print(f"  senza streaming #{i + 1}: ERRORE {type(exc).__name__}: {exc}")
        for i in range(2):
            try:
                show(f"con streaming    #{i + 1}", await llm.stream(msgs, MODEL, lambda *_: None))
            except Exception as exc:  # noqa: BLE001
                print(f"  con streaming    #{i + 1}: ERRORE {type(exc).__name__}: {exc}")
    # risposta grezza (una sola), per vedere in quali campi scrive il modello
    async with httpx.AsyncClient(base_url=s.OMNIROUTE_BASE_URL, headers=omniroute_headers(s.OMNIROUTE_API_KEY), timeout=90) as c:
        r = await c.post("/chat/completions", json={"model": MODEL, "messages": full, "stream": False, "max_tokens": s.CHAT_MAX_TOKENS})
        msg = ((r.json().get("choices") or [{}])[0].get("message")) or {}
        print("\n== RISPOSTA GREZZA (campi del messaggio) ==")
        print("  HTTP", r.status_code, "| campi:", {k: (len(v) if isinstance(v, str) else type(v).__name__) for k, v in msg.items()})
        print("  usage:", json.dumps(r.json().get("usage")))

asyncio.run(main())
