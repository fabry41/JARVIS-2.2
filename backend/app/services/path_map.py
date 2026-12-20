"""
Mappa dei percorsi container ⇄ PC (`WORKSPACE_PATH_MAP`).

Nel container i file stanno sotto i punti di mount (es. `/workspace`); sul PC sono percorsi Windows (es. `C:\\Users\\te\\Progetti`).
La mappa lascia a tutto il backend i percorsi del container (sono la chiave di allowlist, indice e grafo) ma permette di
MOSTRARE quelli del PC e di ACCETTARE quelli del PC quando l'utente li scrive.

Formato: `contenitore=PC;contenitore=PC` — es. `/workspace=C:\\Users\\te\\Progetti;/mnt/d=D:\\`. Vuota = nessuna conversione.
Vince il prefisso più lungo; il confronto lato PC ignora maiuscole e tipo di barra.
"""
from __future__ import annotations

import re


def parse(raw: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for item in (raw or "").split(";"):
        if "=" not in item:
            continue
        cont, host = item.split("=", 1)
        cont, host = cont.strip().rstrip("/") or "/", host.strip()
        if cont and host:
            pairs.append((cont, host))
    return pairs


def _is_windows(host: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:", host)) or host.startswith("\\\\")


def _norm_host(text: str) -> str:
    return text.replace("\\", "/").rstrip("/").lower()


def to_display(path: str | None, raw_map: str) -> str | None:
    """Percorso del container → percorso del PC (invariato se nessuna regola corrisponde)."""
    if not path:
        return path
    best: tuple[str, str] | None = None
    for cont, host in parse(raw_map):
        if (path == cont or path.startswith(cont.rstrip("/") + "/")) and (best is None or len(cont) > len(best[0])):
            best = (cont, host)
    if best is None:
        return path
    cont, host = best
    rest = path[len(cont.rstrip("/")):]
    base = host.rstrip("/\\")
    if _is_windows(host):
        return base + rest.replace("/", "\\") if rest else base + ("\\" if len(base) == 2 else "")
    return base + rest


def to_container(text: str, raw_map: str) -> str:
    """Percorso scritto dall'utente (stile PC) → percorso del container (invariato se non corrisponde a nessuna regola)."""
    if not text:
        return text
    stripped = text.strip().strip('"')
    probe = _norm_host(stripped)
    best: tuple[str, str] | None = None
    for cont, host in parse(raw_map):
        h = _norm_host(host)
        if (probe == h or probe.startswith(h + "/")) and (best is None or len(h) > len(_norm_host(best[1]))):
            best = (cont, host)
    if best is None:
        return text
    cont, host = best
    rest = stripped.replace("\\", "/")[len(host.replace("\\", "/").rstrip("/")):].rstrip("/")
    return cont.rstrip("/") + rest if (cont.rstrip("/") + rest) else "/"
