"""Diagnosi 2 (sola lettura): il modello scrive la chiamata ma qualcosa la toglie? Prova la STESSA richiesta con formati diversi.
Uso:  type diag_format.py | docker compose exec -T backend python - Ultimate-code"""
import asyncio
import sys

from app.core.config import get_settings
from app.services.agent import OmniRouteLlm

MODEL = sys.argv[1] if len(sys.argv) > 1 else "auto"
ASK = "Controlla con il terminale host quali container Docker sono in esecuzione e mostrami nome e stato."
JSON = '{"name":"host_terminal_run","arguments":{"language":"powershell","code":"docker ps"}}'
FORMATS = {
    "A <tool_call>…</tool_call> (attuale)": f"Rispondi SOLO con la chiamata allo strumento host_terminal_run in questo formato esatto: <tool_call>{JSON}</tool_call>",
    "B blocco ```json": f"Rispondi SOLO con la chiamata allo strumento host_terminal_run come blocco di codice json, cosi:\n```json\n{JSON}\n```",
    "C parentesi [[CHIAMATA]]": f"Rispondi SOLO con la chiamata allo strumento host_terminal_run racchiusa tra [[CHIAMATA]] e [[/CHIAMATA]], cosi: [[CHIAMATA]]{JSON}[[/CHIAMATA]]",
    "D JSON nudo": f"Rispondi SOLO con il JSON della chiamata allo strumento host_terminal_run, senza altro testo: {JSON}",
    "E frase normale": "Rispondi con una frase in italiano che dica quale comando PowerShell useresti per elencare i container Docker.",
}


async def main() -> None:
    llm = OmniRouteLlm(get_settings())
    print(f"Modello: {MODEL}")
    for name, system in FORMATS.items():
        ok = 0
        sample = ""
        for _ in range(3):
            try:
                r = await llm.complete([{"role": "system", "content": system}, {"role": "user", "content": ASK}], MODEL)
            except Exception as exc:  # noqa: BLE001
                sample = f"ERRORE {type(exc).__name__}"
                continue
            if (r.text or "").strip():
                ok += 1
                sample = sample or r.text[:90].replace("\n", " ")
            elif not sample:
                sample = f"(solo ragionamento, {len(r.reasoning or '')} car.)"
        print(f"  {name:38s} testo ricevuto {ok}/3   es: {sample!r}")

asyncio.run(main())
