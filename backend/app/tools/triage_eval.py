"""
Valutazione del triage dei segmenti (blocco 10.3): quanti segmenti di servizio si riconoscono e, soprattutto, QUANTI CONTENUTI si perderebbero.

Uso (nel container; la chiave è già nel .env):
    docker compose exec backend python -m app.tools.triage_eval                                          # set di taratura
    docker compose exec backend python -m app.tools.triage_eval --set app/tools/eval_data/triage_holdout.jsonl   # set di controllo

Il costo da tenere a zero è il FALSO SALTO (un segmento di contenuto scartato = conoscenza persa); il mancato salto costa solo una
richiesta di estrazione. Lo script mostra: falsi salti e salti giusti alla soglia in uso, il riepilogo per tipo e per categoria, la matrice
del tipo scelto dal modello e lo SCAN delle soglie (con e senza la conferma «concetti propri»), più la soglia consigliata = la più bassa
con zero falsi salti. Va al passo di `--rpm` richieste al minuto (default 30: il limite di Google sono i TOKEN, 50.000 al minuto, e un estratto
costa ~700 token).

Formato del set (JSONL): {"id": "t001", "expected": "contenuto|indice|bibliografia|note_legali|frontespizio|vuoto", "text": "…", "tags": ["difficile"]}
Il tuo set personale: ./logs/triage_set_user.jsonl (letto in automatico se esiste).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.services import decision_client as dc
from app.services import segment_triage as st
from app.services.kg_extract import Segment

BUILTIN_SET = Path(__file__).parent / "eval_data" / "triage_set.jsonl"
HOLDOUT_SET = Path(__file__).parent / "eval_data" / "triage_holdout.jsonl"
USER_SET = Path("./logs/triage_set_user.jsonl")
LABELS = (st.CONTENT, *st.SERVICE_KINDS)
THRESHOLDS = (0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.97, 0.99)


@dataclass(frozen=True)
class TriageCase:
    id: str
    text: str
    expected: str
    tags: tuple[str, ...] = ()

    @property
    def is_service(self) -> bool:
        return self.expected != st.CONTENT


@dataclass
class TriageResult:
    case: TriageCase
    answers: dict[str, dict[str, Any]] | None = None
    fallback: str | None = None        # motivo del ripiego (nessuna risposta del modello)
    local_empty: bool = False
    latency_ms: int | None = None
    tokens: int | None = None


def parse_cases(lines: list[str], source: str) -> list[TriageCase]:
    out: list[TriageCase] = []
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
        text, expected = row.get("text"), row.get("expected")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"{where}: «text» deve essere un testo non vuoto")
        if expected not in LABELS:
            raise ValueError(f"{where}: «expected» deve essere uno tra {', '.join(LABELS)}")
        tags = row.get("tags") or []
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise ValueError(f"{where}: «tags» deve essere una lista di testi")
        out.append(TriageCase(str(row.get("id") or f"{Path(source).stem}:{n}"), text, expected, tuple(tags)))
    return out


def load_cases(paths: list[Path]) -> list[TriageCase]:
    cases: list[TriageCase] = []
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
    """Stesse impostazioni del backend, ma il tetto giornaliero non interviene a metà misura."""
    return base.model_copy(update={"DECISION_ENABLED": True, "DECISION_TRIAGE_ENABLED": True, "DECISION_TRIAGE_DAILY_MAX": 1_000_000,
                                   "DECISION_BREAKER_FAILURES": 10_000})


async def run_cases(settings: Settings, cases: list[TriageCase], *, rpm: int, concurrency: int,
                    client: dc.DecisionClient | None = None, progress: Any = None) -> list[TriageResult]:
    settings = eval_settings(settings)
    client = client or dc.DecisionClient()
    throttle = st.Throttle()
    sem = asyncio.Semaphore(max(concurrency, 1))
    done = {"n": 0}
    results: list[TriageResult | None] = [None] * len(cases)

    async def one(i: int, case: TriageCase) -> None:
        async with sem:
            segment = Segment(0, "prova", f"[pagina 1]\n{case.text}")
            if st.is_blank(segment):
                results[i] = TriageResult(case, local_empty=True)
            else:
                answers, reason, latency, _cached = await st.ask_answers(settings, segment, client, throttle, None)
                results[i] = TriageResult(case, answers, reason, False, latency)
            done["n"] += 1
            if progress:
                progress(done["n"], len(cases))

    await asyncio.gather(*(one(i, c) for i, c in enumerate(cases)))
    return [r for r in results if r is not None]


# ------------------------------------------------------------------------------------------------ misure

def would_skip(r: TriageResult, threshold: float, own_max: float | None) -> bool:
    """Il triage salterebbe questo segmento con quella soglia? (`own_max=None`: senza la conferma «concetti propri».)"""
    if r.local_empty:
        return True
    if r.answers is None:
        return False
    p_service = max(0.0, 1.0 - r.answers[st.Q_KIND]["probabilities"].get(st.CONTENT, 0.0))
    return p_service >= threshold and (own_max is None or r.answers[st.Q_OWN]["p"] <= own_max)


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _counts(results: list[TriageResult], threshold: float, own_max: float | None) -> dict[str, int]:
    fp = sum(would_skip(r, threshold, own_max) and not r.case.is_service for r in results)
    tp = sum(would_skip(r, threshold, own_max) and r.case.is_service for r in results)
    return {"false_skips": fp, "right_skips": tp}


def summarize(results: list[TriageResult], *, threshold: float = 0.90) -> dict[str, Any]:
    n = len(results)
    service = [r for r in results if r.case.is_service]
    content = [r for r in results if not r.case.is_service]
    now = _counts(results, threshold, st.MAX_CONCEPTS_P)
    errors_fp = [{"id": r.case.id, "tags": list(r.case.tags), "text": r.case.text[:140].replace("\n", " / "),
                  "p_service": _p_service(r), "p_own": _p_own(r), "kind": _kind(r)}
                 for r in content if would_skip(r, threshold, st.MAX_CONCEPTS_P)]
    missed = [{"id": r.case.id, "expected": r.case.expected, "text": r.case.text[:100].replace("\n", " / "),
               "p_service": _p_service(r), "p_own": _p_own(r), "kind": _kind(r), "fallback": r.fallback}
              for r in service if not would_skip(r, threshold, st.MAX_CONCEPTS_P)]
    by_kind = {}
    for kind in LABELS[1:]:
        rs = [r for r in service if r.case.expected == kind]
        by_kind[kind] = {"n": len(rs), "skipped": sum(would_skip(r, threshold, st.MAX_CONCEPTS_P) for r in rs)}
    by_tag = {}
    for tag in sorted({t for r in content for t in r.case.tags}):
        rs = [r for r in content if tag in r.case.tags]
        by_tag[tag] = {"n": len(rs), "false_skips": sum(would_skip(r, threshold, st.MAX_CONCEPTS_P) for r in rs)}
    confusion = {e: {k: 0 for k in LABELS} for e in LABELS}
    for r in results:
        if r.answers is not None:
            confusion[r.case.expected][r.answers[st.Q_KIND]["choice"]] += 1
    sweep = []
    for t in THRESHOLDS:
        with_own, without = _counts(results, t, st.MAX_CONCEPTS_P), _counts(results, t, None)
        sweep.append({"threshold": t, "false_skips": with_own["false_skips"], "right_skips": with_own["right_skips"],
                      "recall": _rate(with_own["right_skips"], len(service)),
                      "false_skips_no_own_check": without["false_skips"], "right_skips_no_own_check": without["right_skips"]})
    safe = [s for s in sweep if s["false_skips"] == 0]
    recommended = min(safe, key=lambda s: s["threshold"])["threshold"] if safe else None
    fallbacks: dict[str, int] = {}
    for r in results:
        if r.fallback:
            fallbacks[r.fallback] = fallbacks.get(r.fallback, 0) + 1
    lat = sorted(r.latency_ms for r in results if r.latency_ms is not None)
    return {
        "n": n, "n_service": len(service), "n_content": len(content), "threshold": threshold,
        "false_skips": now["false_skips"], "right_skips": now["right_skips"], "recall": _rate(now["right_skips"], len(service)),
        "saved_share": _rate(now["right_skips"] + now["false_skips"], n),
        "by_kind": by_kind, "by_tag": by_tag, "confusion": confusion, "sweep": sweep, "recommended_threshold": recommended,
        "fallbacks": fallbacks, "false_skip_cases": errors_fp, "missed_cases": missed,
        "latency_ms": {"p50": lat[len(lat) // 2] if lat else None, "p95": lat[min(len(lat) - 1, int(0.95 * (len(lat) - 1) + 0.5))] if lat else None,
                       "mean": round(statistics.fmean(lat)) if lat else None},
    }


def _p_service(r: TriageResult) -> float | None:
    return None if r.answers is None else round(1.0 - r.answers[st.Q_KIND]["probabilities"].get(st.CONTENT, 0.0), 3)


def _p_own(r: TriageResult) -> float | None:
    return None if r.answers is None else round(r.answers[st.Q_OWN]["p"], 3)


def _kind(r: TriageResult) -> str | None:
    return None if r.answers is None else r.answers[st.Q_KIND]["choice"]


# ------------------------------------------------------------------------------------------------ rapporto

def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:5.1f}%"


def format_report(s: dict[str, Any]) -> str:
    out: list[str] = []
    w = out.append
    w(f"\n=== Valutazione triage · {s['n']} segmenti ({s['n_service']} di servizio, {s['n_content']} di contenuto) ===")
    w(f"Soglia in uso {s['threshold']:.2f}:  FALSI SALTI {s['false_skips']}  ·  salti giusti {s['right_skips']}/{s['n_service']} ({_pct(s['recall']).strip()})"
      f"  ·  richieste risparmiate {_pct(s['saved_share']).strip()} dei segmenti")
    w("\n-- Servizio riconosciuto per tipo --")
    for kind, d in s["by_kind"].items():
        w(f"  {kind:<13} {d['skipped']:>3}/{d['n']:<3}")
    w("\n-- Falsi salti per categoria di contenuto --")
    for tag, d in s["by_tag"].items():
        w(f"  {tag:<22} {d['false_skips']:>3}/{d['n']:<3}")
    labels = list(s["confusion"])
    w("\n-- Tipo scelto dal modello (righe = atteso) --")
    w("               " + "".join(f"{k[:9]:>10}" for k in labels))
    for e in labels:
        w(f"  {e:<13}" + "".join(f"{s['confusion'][e][k]:>10}" for k in labels))
    w("\n-- Scan della soglia (falsi salti = contenuti persi) --")
    w("  soglia   falsi salti   salti giusti   recall    | senza conferma «concetti propri»: falsi / giusti")
    for r in s["sweep"]:
        mark = "  ← consigliata" if r["threshold"] == s["recommended_threshold"] else ("  ← in uso" if abs(r["threshold"] - s["threshold"]) < 1e-9 else "")
        w(f"   {r['threshold']:.2f}        {r['false_skips']:>3}           {r['right_skips']:>3}       {_pct(r['recall'])}   |   {r['false_skips_no_own_check']:>3} / {r['right_skips_no_own_check']:<3}{mark}")
    if s["recommended_threshold"] is None:
        w("  Nessuna soglia a zero falsi salti: NON attivare il triage con questi dati.")
    lat = s["latency_ms"]
    w(f"\nLatenza media/p50/p95: {lat['mean']} / {lat['p50']} / {lat['p95']} ms")
    if s["fallbacks"]:
        w("Ripiego: " + ", ".join(f"{k} ×{v}" for k, v in s["fallbacks"].items()))
    w(f"\n-- FALSI SALTI alla soglia in uso: {len(s['false_skip_cases'])} --")
    for e in s["false_skip_cases"]:
        w(f"  {e['id']} [{', '.join(e['tags'])}] servizio {e['p_service']} · concetti propri {e['p_own']} · tipo {e['kind']}\n      «{e['text']}»")
    w(f"\n-- Servizio NON saltato: {len(s['missed_cases'])} (costano solo una richiesta) --")
    for e in s["missed_cases"][:25]:
        extra = f" [{e['fallback']}]" if e["fallback"] else ""
        w(f"  {e['id']} atteso {e['expected']} · servizio {e['p_service']} · concetti propri {e['p_own']} · tipo {e['kind']}{extra}\n      «{e['text']}»")
    return "\n".join(out)


# ------------------------------------------------------------------------------------------------ riga di comando

def main(argv: list[str] | None = None, *, settings: Settings | None = None) -> int:
    ap = argparse.ArgumentParser(description="Valuta il triage dei segmenti del Grafo su un set etichettato.")
    ap.add_argument("--set", action="append", type=Path, dest="sets", help="file JSONL (ripetibile); default: set di taratura + logs/triage_set_user.jsonl")
    ap.add_argument("--tag", action="append", help="solo i casi con questa categoria")
    ap.add_argument("--limit", type=int, help="solo i primi N casi")
    ap.add_argument("--threshold", type=float, help="soglia da valutare (default: DECISION_TRIAGE_MIN_CONFIDENCE)")
    ap.add_argument("--rpm", type=int, default=30, help="richieste al minuto (il limite sono i token: ~700 a chiamata, 50.000/min in tutto)")
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--out", type=Path, help="rapporto JSON (default: ./logs/triage_eval_<data>.json)")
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
    print(f"{len(cases)} segmenti (circa {max(1, round(len(cases) * 60 / args.rpm))} s)…", file=sys.stderr)
    last = {"pct": -1}

    def progress(done: int, total: int) -> None:
        pct = done * 100 // total
        if pct // 10 != last["pct"] // 10:
            last["pct"] = pct
            print(f"  {pct}%", file=sys.stderr)

    results = asyncio.run(run_cases(settings, cases, rpm=args.rpm, concurrency=args.concurrency, progress=progress))
    summary = summarize(results, threshold=args.threshold if args.threshold is not None else settings.DECISION_TRIAGE_MIN_CONFIDENCE)
    print(format_report(summary))
    out = args.out or Path("./logs") / f"triage_eval_{time.strftime('%Y%m%d_%H%M%S')}.json"
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"ts": time.time(), "summary": summary}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nRapporto salvato in {out}")
    except OSError as exc:
        print(f"\nRapporto non salvato ({type(exc).__name__}).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
