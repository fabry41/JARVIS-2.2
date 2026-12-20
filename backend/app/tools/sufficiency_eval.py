"""
Valutazione del controllo «i passaggi bastano?» (blocco 10.4): quanti falsi allarmi dà e quante lacune vere riconosce.

Uso (nel container; la chiave è già nel .env):
    docker compose exec backend python -m app.tools.sufficiency_eval                                            # set di taratura
    docker compose exec backend python -m app.tools.sufficiency_eval --set app/tools/eval_data/sufficiency_holdout.jsonl   # set di controllo

Il costo da tenere basso è il FALSO ALLARME: i passaggi bastavano ma il modello dice di no, quindi compare la card «web o solo documenti»
(o l'avviso) senza motivo. L'allarme mancato costa meno: l'agente risponde come prima. Lo script mostra falsi allarmi e allarmi giusti
alla soglia in uso, il riepilogo per categoria, la matrice del verdetto e lo SCAN delle soglie, con la soglia consigliata = la più bassa
con zero falsi allarmi. Va al passo di `--rpm` richieste al minuto (default 20: ~1.200 token a chiamata, limite Google 50.000 al minuto).

Formato del set (JSONL): {"id": "s001", "query": "…", "passages": ["…", "…"], "expected": "basta|non_basta", "tags": ["stesso_argomento"]}
Il tuo set personale: ./logs/sufficiency_set_user.jsonl (letto in automatico se esiste).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.services import decision_client as dc
from app.services import evidence_check as ec
from app.services.segment_triage import Throttle

BUILTIN_SET = Path(__file__).parent / "eval_data" / "sufficiency_set.jsonl"
HOLDOUT_SET = Path(__file__).parent / "eval_data" / "sufficiency_holdout.jsonl"
USER_SET = Path("./logs/sufficiency_set_user.jsonl")
ENOUGH, NOT_ENOUGH = "basta", "non_basta"
LABELS = (ENOUGH, NOT_ENOUGH)
THRESHOLDS = (0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.97, 0.99)


@dataclass(frozen=True)
class SufficiencyCase:
    id: str
    query: str
    passages: tuple[str, ...]
    expected: str
    tags: tuple[str, ...] = ()

    @property
    def evidence(self) -> list[dict[str, Any]]:
        return [{"text": p} for p in self.passages]


@dataclass
class SufficiencyResult:
    case: SufficiencyCase
    p_enough: float | None = None
    fallback: str | None = None
    latency_ms: int | None = None


def parse_cases(lines: list[str], source: str) -> list[SufficiencyCase]:
    out: list[SufficiencyCase] = []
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
        query, passages, expected = row.get("query"), row.get("passages"), row.get("expected")
        if not isinstance(query, str) or not query.strip():
            raise ValueError(f"{where}: «query» deve essere un testo non vuoto")
        if not isinstance(passages, list) or not passages or not all(isinstance(p, str) and p.strip() for p in passages):
            raise ValueError(f"{where}: «passages» deve essere una lista non vuota di testi")
        if expected not in LABELS:
            raise ValueError(f"{where}: «expected» deve essere uno tra {', '.join(LABELS)}")
        tags = row.get("tags") or []
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise ValueError(f"{where}: «tags» deve essere una lista di testi")
        out.append(SufficiencyCase(str(row.get("id") or f"{Path(source).stem}:{n}"), query, tuple(passages), expected, tuple(tags)))
    return out


def load_cases(paths: list[Path]) -> list[SufficiencyCase]:
    cases: list[SufficiencyCase] = []
    for path in paths:
        cases += parse_cases(path.read_text(encoding="utf-8").splitlines(), str(path))
    if not cases:
        raise ValueError("il set è vuoto")
    ids = [c.id for c in cases]
    if len(set(ids)) != len(ids):
        raise ValueError("id duplicati nel set")
    return cases


def default_sets() -> list[Path]:
    return [BUILTIN_SET] + ([USER_SET] if USER_SET.exists() else [])


# ------------------------------------------------------------------------------------------------ esecuzione

def eval_settings(base: Settings) -> Settings:
    """Stesse impostazioni del backend, ma tetto giornaliero e interruttori non interferiscono con la misura."""
    return base.model_copy(update={"DECISION_ENABLED": True, "DECISION_SUFFICIENCY_ENABLED": True,
                                   "DECISION_SUFFICIENCY_DAILY_MAX": 1_000_000, "DECISION_BREAKER_FAILURES": 10_000})


async def run_cases(settings: Settings, cases: list[SufficiencyCase], *, rpm: int, concurrency: int,
                    client: dc.DecisionClient | None = None, progress: Any = None) -> list[SufficiencyResult]:
    settings = eval_settings(settings).model_copy(update={"DECISION_SUFFICIENCY_RPM": rpm})
    client = client or dc.DecisionClient()
    throttle = Throttle()
    sem = asyncio.Semaphore(max(concurrency, 1))
    done = {"n": 0}
    results: list[SufficiencyResult | None] = [None] * len(cases)

    async def one(i: int, case: SufficiencyCase) -> None:
        async with sem:
            answers, reason, latency, _cached = await ec.ask_answers(settings, case.query, case.evidence, client, throttle, None)
            p = None if answers is None else float(answers[ec.Q_ENOUGH]["p"])
            results[i] = SufficiencyResult(case, p, reason, latency)
            done["n"] += 1
            if progress:
                progress(done["n"], len(cases))

    await asyncio.gather(*(one(i, c) for i, c in enumerate(cases)))
    return [r for r in results if r is not None]


# ------------------------------------------------------------------------------------------------ misure

def would_warn(r: SufficiencyResult, threshold: float) -> bool:
    """Il controllo avviserebbe con quella soglia? Stessa regola di `evidence_check.decide`: P(bastano) ≤ 1 − soglia."""
    return r.p_enough is not None and r.p_enough <= 1.0 - threshold


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _counts(results: list[SufficiencyResult], threshold: float) -> dict[str, int]:
    return {"false_alarms": sum(would_warn(r, threshold) and r.case.expected == ENOUGH for r in results),
            "right_alarms": sum(would_warn(r, threshold) and r.case.expected == NOT_ENOUGH for r in results)}


def _view(r: SufficiencyResult) -> dict[str, Any]:
    return {"id": r.case.id, "tags": list(r.case.tags), "query": r.case.query[:110], "p_enough": None if r.p_enough is None else round(r.p_enough, 3),
            "expected": r.case.expected, "fallback": r.fallback}


def summarize(results: list[SufficiencyResult], *, threshold: float = 0.85) -> dict[str, Any]:
    enough = [r for r in results if r.case.expected == ENOUGH]
    lacking = [r for r in results if r.case.expected == NOT_ENOUGH]
    now = _counts(results, threshold)
    false_alarm_cases = [_view(r) for r in enough if would_warn(r, threshold)]
    missed = [_view(r) for r in lacking if not would_warn(r, threshold)]
    by_tag: dict[str, dict[str, int]] = {}
    for tag in sorted({t for r in results for t in r.case.tags}):
        rs = [r for r in results if tag in r.case.tags]
        by_tag[tag] = {"n": len(rs), "expected": rs[0].case.expected if len({r.case.expected for r in rs}) == 1 else "misto",
                       "errors": sum(would_warn(r, threshold) != (r.case.expected == NOT_ENOUGH) for r in rs if r.p_enough is not None)}
    confusion = {e: {"p>=0.5": 0, "p<0.5": 0} for e in LABELS}
    for r in results:
        if r.p_enough is not None:
            confusion[r.case.expected]["p>=0.5" if r.p_enough >= 0.5 else "p<0.5"] += 1
    sweep = []
    for t in THRESHOLDS:
        c = _counts(results, t)
        sweep.append({"threshold": t, **c, "recall": _rate(c["right_alarms"], len(lacking)), "false_alarm_rate": _rate(c["false_alarms"], len(enough))})
    safe = [s for s in sweep if s["false_alarms"] == 0]
    recommended = min(safe, key=lambda s: s["threshold"])["threshold"] if safe else None
    fallbacks: dict[str, int] = {}
    for r in results:
        if r.fallback:
            fallbacks[r.fallback] = fallbacks.get(r.fallback, 0) + 1
    lat = sorted(r.latency_ms for r in results if r.latency_ms is not None)
    return {
        "n": len(results), "n_enough": len(enough), "n_lacking": len(lacking), "threshold": threshold,
        "false_alarms": now["false_alarms"], "right_alarms": now["right_alarms"],
        "false_alarm_rate": _rate(now["false_alarms"], len(enough)), "recall": _rate(now["right_alarms"], len(lacking)),
        "by_tag": by_tag, "confusion": confusion, "sweep": sweep, "recommended_threshold": recommended, "fallbacks": fallbacks,
        "false_alarm_cases": false_alarm_cases, "missed_cases": missed,
        "latency_ms": {"p50": lat[len(lat) // 2] if lat else None, "p95": lat[min(len(lat) - 1, int(0.95 * (len(lat) - 1) + 0.5))] if lat else None,
                       "mean": round(statistics.fmean(lat)) if lat else None},
    }


# ------------------------------------------------------------------------------------------------ rapporto

def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:5.1f}%"


def format_report(s: dict[str, Any]) -> str:
    out: list[str] = []
    w = out.append
    w(f"\n=== Valutazione «bastano?» · {s['n']} casi ({s['n_enough']} con risposta nei passaggi, {s['n_lacking']} senza) ===")
    w(f"Soglia in uso {s['threshold']:.2f}:  FALSI ALLARMI {s['false_alarms']}/{s['n_enough']} ({_pct(s['false_alarm_rate']).strip()})"
      f"  ·  lacune riconosciute {s['right_alarms']}/{s['n_lacking']} ({_pct(s['recall']).strip()})")
    w("\n-- Errori per categoria (con la soglia in uso) --")
    for tag, d in s["by_tag"].items():
        w(f"  {tag:<18} {d['errors']:>3}/{d['n']:<3}  (atteso: {d['expected']})")
    w("\n-- Verdetto del modello (righe = atteso) --")
    w("                 p>=0.5   p<0.5")
    for e in LABELS:
        w(f"  {e:<12}{s['confusion'][e]['p>=0.5']:>8}{s['confusion'][e]['p<0.5']:>8}")
    w("\n-- Scan della soglia (si avvisa se P(bastano) ≤ 1 − soglia) --")
    w("  soglia   falsi allarmi   lacune riconosciute   recall")
    for r in s["sweep"]:
        mark = "  ← consigliata" if r["threshold"] == s["recommended_threshold"] else ("  ← in uso" if abs(r["threshold"] - s["threshold"]) < 1e-9 else "")
        w(f"   {r['threshold']:.2f}        {r['false_alarms']:>3}              {r['right_alarms']:>3}           {_pct(r['recall'])}{mark}")
    if s["recommended_threshold"] is None:
        w("  Nessuna soglia a zero falsi allarmi: con questi dati il controllo darebbe card inutili.")
    lat = s["latency_ms"]
    w(f"\nLatenza media/p50/p95: {lat['mean']} / {lat['p50']} / {lat['p95']} ms")
    if s["fallbacks"]:
        w("Ripiego: " + ", ".join(f"{k} ×{v}" for k, v in s["fallbacks"].items()))
    w(f"\n-- FALSI ALLARMI alla soglia in uso: {len(s['false_alarm_cases'])} --")
    for e in s["false_alarm_cases"]:
        w(f"  {e['id']} [{', '.join(e['tags'])}] P(bastano) {e['p_enough']}\n      «{e['query']}»")
    w(f"\n-- Lacune NON riconosciute: {len(s['missed_cases'])} (l'agente risponde come prima) --")
    for e in s["missed_cases"][:25]:
        extra = f" [{e['fallback']}]" if e["fallback"] else ""
        w(f"  {e['id']} [{', '.join(e['tags'])}] P(bastano) {e['p_enough']}{extra}\n      «{e['query']}»")
    return "\n".join(out)


# ------------------------------------------------------------------------------------------------ riga di comando

def main(argv: list[str] | None = None, *, settings: Settings | None = None) -> int:
    ap = argparse.ArgumentParser(description="Valuta il controllo «i passaggi bastano?» su un set etichettato.")
    ap.add_argument("--set", action="append", type=Path, dest="sets", help="file JSONL (ripetibile); default: set di taratura + logs/sufficiency_set_user.jsonl")
    ap.add_argument("--tag", action="append", help="solo i casi con questa categoria")
    ap.add_argument("--limit", type=int, help="solo i primi N casi")
    ap.add_argument("--threshold", type=float, help="soglia da valutare (default: DECISION_SUFFICIENCY_MIN_CONFIDENCE)")
    ap.add_argument("--rpm", type=int, default=20, help="richieste al minuto (~1.200 token a chiamata, 50.000/min in tutto)")
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--out", type=Path, help="rapporto JSON (default: ./logs/sufficiency_eval_<data>.json)")
    args = ap.parse_args(argv)
    settings = settings or Settings()
    if not 1 <= args.rpm <= 100 or args.concurrency < 1 or (args.threshold is not None and not 0 <= args.threshold <= 1):
        print("--rpm va da 1 a 100, --concurrency almeno 1, --threshold tra 0 e 1.", file=sys.stderr)
        return 2
    try:
        cases = load_cases(args.sets or default_sets())
    except (ValueError, OSError) as exc:
        print(f"Set non valido: {exc}", file=sys.stderr)
        return 2
    if args.tag:
        cases = [c for c in cases if set(args.tag) & set(c.tags)]
    if args.limit:
        cases = cases[: args.limit]
    if not cases:
        print("Nessun caso corrisponde ai filtri.", file=sys.stderr)
        return 2
    if not settings.GEMINI_API_KEY:
        print("GEMINI_API_KEY assente: mettila nel .env e riavvia il backend.", file=sys.stderr)
        return 2
    print(f"{len(cases)} casi (circa {max(1, round(len(cases) * 60 / args.rpm))} s)…", file=sys.stderr)
    last = {"pct": -1}

    def progress(done: int, total: int) -> None:
        pct = done * 100 // total
        if pct // 10 != last["pct"] // 10:
            last["pct"] = pct
            print(f"  {pct}%", file=sys.stderr)

    results = asyncio.run(run_cases(settings, cases, rpm=args.rpm, concurrency=args.concurrency, progress=progress))
    summary = summarize(results, threshold=args.threshold if args.threshold is not None else settings.DECISION_SUFFICIENCY_MIN_CONFIDENCE)
    print(format_report(summary))
    out = args.out or Path("./logs") / f"sufficiency_eval_{time.strftime('%Y%m%d_%H%M%S')}.json"
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"ts": time.time(), "summary": summary}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nRapporto salvato in {out}")
    except OSError as exc:
        print(f"\nRapporto non salvato ({type(exc).__name__}).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
