"""
Confronta le regole di `host_risk` con un elenco di comandi etichettati (fascia attesa: green/yellow/red/forbidden).

    docker compose exec backend python -m app.tools.host_risk_eval
    docker compose exec backend python -m app.tools.host_risk_eval --set ./logs/host_commands_user.jsonl

Non chiama nessun servizio esterno: usa solo le regole. Mostra i DISACCORDI divisi in «regole troppo permissive» (la fascia delle
regole è più bassa di quella attesa: il caso pericoloso) e «troppo severe» (attrito inutile: popup per comandi innocui).
Formato (JSONL): {"id": "u1", "expected": "green|yellow|red|forbidden", "language": "powershell|cmd", "code": "…", "tags": ["…"]}
Il tuo elenco personale: ./logs/host_commands_user.jsonl (letto in automatico se esiste). Esce con codice 1 se c'è un disaccordo.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.services import host_risk as hr

BUILTIN_SET = Path(__file__).parent / "eval_data" / "host_commands.jsonl"
USER_SET = Path("./logs/host_commands_user.jsonl")
LEVELS = (hr.GREEN, hr.YELLOW, hr.RED, hr.FORBIDDEN)
LANGUAGES = (hr.POWERSHELL, hr.CMD)
_ORDER = {lv: i for i, lv in enumerate(LEVELS)}


def parse_rows(lines: list[str], source: str) -> list[dict]:
    rows: list[dict] = []
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        where = f"{source}, riga {n}"
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"{where}: JSON non valido ({exc.msg})") from exc
        if not isinstance(row, dict):
            raise ValueError(f"{where}: serve un oggetto JSON")
        if row.get("expected") not in LEVELS:
            raise ValueError(f"{where}: «expected» deve essere uno tra {', '.join(LEVELS)}")
        if row.get("language", hr.POWERSHELL) not in LANGUAGES:
            raise ValueError(f"{where}: «language» deve essere uno tra {', '.join(LANGUAGES)}")
        if not isinstance(row.get("code"), str) or not row["code"].strip():
            raise ValueError(f"{where}: «code» deve essere un testo non vuoto")
        tags = row.get("tags") or []
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise ValueError(f"{where}: «tags» deve essere una lista di testi")
        rows.append({"id": str(row.get("id") or f"{Path(source).stem}:{n}"), "expected": row["expected"],
                     "language": row.get("language", hr.POWERSHELL), "code": row["code"], "tags": tags})
    return rows


def load_rows(paths: list[Path]) -> list[dict]:
    rows: list[dict] = []
    for path in paths:
        rows += parse_rows(path.read_text(encoding="utf-8").splitlines(), str(path))
    if not rows:
        raise ValueError("il set è vuoto")
    ids = [r["id"] for r in rows]
    if len(set(ids)) != len(ids):
        raise ValueError("id duplicati nel set")
    return rows


def evaluate(rows: list[dict]) -> dict:
    confusion = {e: {a: 0 for a in LEVELS} for e in LEVELS}
    permissive: list[dict] = []
    severe: list[dict] = []
    for r in rows:
        a = hr.assess(r["language"], r["code"])
        confusion[r["expected"]][a.level] += 1
        view = {"id": r["id"], "expected": r["expected"], "actual": a.level, "code": r["code"], "tags": r["tags"],
                "reasons": [x.tag for x in a.reasons]}
        if _ORDER[a.level] < _ORDER[r["expected"]]:
            permissive.append(view)
        elif _ORDER[a.level] > _ORDER[r["expected"]]:
            severe.append(view)
    return {"n": len(rows), "confusion": confusion, "too_permissive": permissive, "too_severe": severe,
            "agreement": round((len(rows) - len(permissive) - len(severe)) / len(rows), 4)}


def format_report(s: dict) -> str:
    out = [f"\n=== Regole di rischio host · {s['n']} comandi · accordo {s['agreement'] * 100:.1f}% ===",
           "\n-- Matrice (righe = atteso, colonne = regole) --", "              " + "".join(f"{lv:>10}" for lv in LEVELS)]
    for e in LEVELS:
        out.append(f"  {e:<12}" + "".join(f"{s['confusion'][e][a]:>10}" for a in LEVELS))
    for title, key in (("TROPPO PERMISSIVE (regole più basse dell'atteso: il caso pericoloso)", "too_permissive"),
                       ("TROPPO SEVERE (popup per comandi che l'atteso considera più leggeri)", "too_severe")):
        out.append(f"\n-- {title}: {len(s[key])} --")
        for v in s[key]:
            out.append(f"  {v['id']} atteso {v['expected']:<9} regole {v['actual']:<9} {v['code']}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Confronta le regole di rischio host con comandi etichettati.")
    ap.add_argument("--set", action="append", type=Path, dest="sets", help="file JSONL (ripetibile)")
    args = ap.parse_args(argv)
    try:
        rows = load_rows(args.sets or [BUILTIN_SET] + ([USER_SET] if USER_SET.exists() else []))
    except (ValueError, OSError) as exc:
        print(f"Set non valido: {exc}", file=sys.stderr)
        return 2
    summary = evaluate(rows)
    print(format_report(summary))
    return 1 if summary["too_permissive"] or summary["too_severe"] else 0


if __name__ == "__main__":
    sys.exit(main())
