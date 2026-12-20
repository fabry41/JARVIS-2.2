"""
Valutazione di Gemini Decision 1 come router primario (blocco 10.2).

Uso (nel container; la chiave è già nel .env del backend):
    docker compose exec backend python -m app.tools.decision_eval                 # set interno + eventuale set tuo
    docker compose exec backend python -m app.tools.decision_eval --heuristic-only   # solo euristica: nessuna chiamata a Google
    docker compose exec backend python -m app.tools.decision_eval --tag composito --tag ambiguo

Per ogni messaggio etichettato si misura:
  · la rotta dell'euristica (il ripiego di oggi);
  · la rotta finale del router primario (modello + regole di contesto + Kill Switch/soglie), con la confidenza del modello.
Poi si stampano: accuratezza, matrice di confusione, accuratezza per categoria e per fascia di confidenza (calibrazione),
ripiego, latenza e token, e uno SCAN DELLE SOGLIE che dice quale `DECISION_MIN_CONFIDENCE` conviene (senza altre chiamate).

Scenario di prova: tutti gli strumenti sbloccati (terminale, file, grafo, web, recupero unificato). Si misura la qualità
della SCELTA, non gli effetti dei Kill Switch: quelli hanno già i loro test. Ogni caso può attivare documenti selezionati,
cartella di lavoro attiva, fonti del grafo o documenti nominati (campo `ctx`).

Formato del set (una riga JSON per messaggio):
    {"id": "u001", "message": "…", "expected": "direct|rag|web|agent", "ctx": {"has_documents": true}, "tags": ["ambiguo"]}
`ctx` e `tags` sono facoltativi. Il tuo set personale: `./logs/decision_set_user.jsonl` (letto in automatico se esiste) oppure `--set`.
Le etichette dei casi «ambiguo» sono giudizi ragionevoli, non verità assolute: guarda l'elenco degli errori prima di fidarti.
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
from app.services import decision_router as dr
from app.services import router as route_logic

BUILTIN_SET = Path(__file__).parent / "eval_data" / "decision_set.jsonl"
USER_SET = Path("./logs/decision_set_user.jsonl")
CTX_KEYS = frozenset({"has_documents", "workdir_active", "graph_scope", "named_documents"})
BANDS = ((0.0, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 0.95), (0.95, 1.0001))
THRESHOLDS = (0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95)
MAX_TIMEOUT_S = 8.0


# ------------------------------------------------------------------------------------------------ set di prova

@dataclass(frozen=True)
class EvalCase:
    id: str
    message: str
    expected: str
    ctx: dict[str, Any] = field(default_factory=dict)
    tags: tuple[str, ...] = ()
    source: str = ""


def parse_cases(lines: list[str], source: str) -> list[EvalCase]:
    """Legge righe JSONL. Errore chiaro (con file e riga) su qualunque riga malformata: un'etichetta sbagliata falserebbe le misure."""
    out: list[EvalCase] = []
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
        message, expected = row.get("message"), row.get("expected")
        if not isinstance(message, str) or not message.strip():
            raise ValueError(f"{where}: «message» deve essere un testo non vuoto")
        if expected not in route_logic.ROUTES:
            raise ValueError(f"{where}: «expected» deve essere uno tra {', '.join(route_logic.ROUTES)}")
        ctx = row.get("ctx") or {}
        if not isinstance(ctx, dict) or set(ctx) - CTX_KEYS:
            raise ValueError(f"{where}: «ctx» ammette solo {', '.join(sorted(CTX_KEYS))}")
        tags = row.get("tags") or []
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise ValueError(f"{where}: «tags» deve essere una lista di testi")
        case_id = str(row.get("id") or f"{Path(source).stem}:{n}")
        out.append(EvalCase(case_id, message, expected, ctx, tuple(tags), Path(source).name))
    return out


def load_cases(paths: list[Path]) -> list[EvalCase]:
    cases: list[EvalCase] = []
    for path in paths:
        cases += parse_cases(path.read_text(encoding="utf-8").splitlines(), str(path))
    seen: set[str] = set()
    for c in cases:
        if c.id in seen:
            raise ValueError(f"id duplicato: {c.id}")
        seen.add(c.id)
    if not cases:
        raise ValueError("il set è vuoto")
    return cases


def build_context(case: EvalCase) -> route_logic.RouteContext:
    """Scenario «tutto sbloccato» + le condizioni del caso."""
    named = tuple(case.ctx.get("named_documents") or ())
    return route_logic.RouteContext(
        has_documents=bool(case.ctx.get("has_documents")), workdir_active=bool(case.ctx.get("workdir_active")),
        graph_scope=bool(case.ctx.get("graph_scope")), named_documents=named,
        terminal_blocked=False, host_terminal_blocked=False, filesystem_blocked=False, knowledge_blocked=False,
        external_blocked=False, external_available=True, unified_retrieval=True)


# ------------------------------------------------------------------------------------------------ esecuzione

@dataclass
class CaseResult:
    case: EvalCase
    heuristic_route: str
    final_route: str
    model_route: str | None = None
    model_confidence: float | None = None
    fallback_reason: str | None = None     # None = ha deciso il modello
    latency_ms: int | None = None
    tokens: int | None = None

    @property
    def used_model(self) -> bool:
        return self.model_confidence is not None and self.fallback_reason is None


def eval_settings(base: Settings) -> Settings:
    """Stesse impostazioni del backend, ma: nessuna soglia di confidenza (si scandisce dopo), timeout largo (più richieste insieme),
    interruttore praticamente disattivato (un errore isolato non deve falsare il resto della misura)."""
    return base.model_copy(update={
        "DECISION_ENABLED": True, "DECISION_MIN_CONFIDENCE": 0.0, "DECISION_BREAKER_FAILURES": 10_000,
        "DECISION_TIMEOUT_S": min(max(base.DECISION_TIMEOUT_S, 4.0), MAX_TIMEOUT_S),
    })


async def evaluate_case(settings: Settings, client: dc.DecisionClient, case: EvalCase, *, heuristic_only: bool) -> CaseResult:
    ctx = build_context(case)
    heuristic = route_logic.decide(case.message, ctx, settings)
    if heuristic_only:
        return CaseResult(case, heuristic.route, heuristic.route, fallback_reason="heuristic_only")
    final = await dr.decide_with_model(case.message, ctx, settings, client, heuristic, record=False)
    engine = final.engine or {}
    fallback = engine.get("reason") if engine.get("source") == "heuristic-fallback" else None
    return CaseResult(case, heuristic.route, final.route, engine.get("model_route"), engine.get("model_confidence"),
                      fallback, engine.get("latency_ms"), engine.get("tokens"))


async def run_cases(settings: Settings, cases: list[EvalCase], *, heuristic_only: bool, rpm: int, concurrency: int,
                    client: dc.DecisionClient | None = None, progress: Any = None) -> list[CaseResult]:
    """Esegue tutti i casi rispettando `rpm` (richieste al minuto) e `concurrency`. Mantiene l'ordine del set."""
    settings = eval_settings(settings)
    client = client or dc.DecisionClient()
    interval = 60.0 / max(rpm, 1)
    sem = asyncio.Semaphore(max(concurrency, 1))
    gate = asyncio.Lock()
    state = {"next": 0.0, "done": 0}
    results: list[CaseResult | None] = [None] * len(cases)

    async def one(i: int, case: EvalCase) -> None:
        async with sem:
            if not heuristic_only and interval > 0:
                async with gate:                      # cadenza minima tra due richieste a Google
                    now = time.monotonic()
                    wait = state["next"] - now
                    state["next"] = max(now, state["next"]) + interval
                if wait > 0:
                    await asyncio.sleep(wait)
            results[i] = await evaluate_case(settings, client, case, heuristic_only=heuristic_only)
            state["done"] += 1
            if progress:
                progress(state["done"], len(cases))

    await asyncio.gather(*(one(i, c) for i, c in enumerate(cases)))
    return [r for r in results if r is not None]


# ------------------------------------------------------------------------------------------------ misure

def _acc(hits: int, n: int) -> float | None:
    return round(hits / n, 4) if n else None


def _percentile(values: list[int], p: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(p * (len(ordered) - 1))))]


def summarize(results: list[CaseResult], *, min_confidence: float = 0.60) -> dict[str, Any]:
    """Tutte le misure, come dati puri (testabili). `min_confidence` = soglia oggi in uso, per il confronto nello scan."""
    privacy = [r for r in results if "privacy" in r.case.tags]
    everyone, results = results, [r for r in results if "privacy" not in r.case.tags]
    # I messaggi «privacy» NON devono arrivare a Google (ripiego previsto): restano fuori dalle accuratezze, si contano a parte.
    n = len(results)
    routes = route_logic.ROUTES
    h_hits = sum(r.heuristic_route == r.case.expected for r in results)
    f_hits = sum(r.final_route == r.case.expected for r in results)
    used = [r for r in results if r.used_model]

    confusion = {e: {p: 0 for p in routes} for e in routes}
    for r in results:
        confusion[r.case.expected][r.final_route] += 1

    by_tag: dict[str, dict[str, Any]] = {}
    for tag in sorted({t for r in results for t in r.case.tags}):
        rs = [r for r in results if tag in r.case.tags]
        by_tag[tag] = {"n": len(rs), "heuristic": _acc(sum(r.heuristic_route == r.case.expected for r in rs), len(rs)),
                       "final": _acc(sum(r.final_route == r.case.expected for r in rs), len(rs))}
    by_route = {}
    for route in routes:
        rs = [r for r in results if r.case.expected == route]
        by_route[route] = {"n": len(rs), "heuristic": _acc(sum(r.heuristic_route == route for r in rs), len(rs)),
                           "final": _acc(sum(r.final_route == route for r in rs), len(rs))}

    bands = []
    for lo, hi in BANDS:
        rs = [r for r in used if lo <= (r.model_confidence or 0.0) < hi]
        bands.append({"from": lo, "to": min(hi, 1.0), "n": len(rs),
                      "mean_confidence": round(statistics.fmean(r.model_confidence for r in rs), 3) if rs else None,
                      "model_accuracy": _acc(sum(r.model_route == r.case.expected for r in rs), len(rs)),
                      "final_accuracy": _acc(sum(r.final_route == r.case.expected for r in rs), len(rs)),
                      "heuristic_accuracy": _acc(sum(r.heuristic_route == r.case.expected for r in rs), len(rs))})

    sweep = []
    for t in THRESHOLDS:
        # sopra soglia decide il modello (rotta finale già calcolata), sotto soglia (o senza modello) l'euristica
        above = [r for r in used if (r.model_confidence or 0.0) >= t]
        hybrid = sum((r.final_route if r in above else r.heuristic_route) == r.case.expected for r in results)
        sweep.append({"threshold": t, "coverage": _acc(len(above), n),
                      "accuracy_when_model_decides": _acc(sum(r.final_route == r.case.expected for r in above), len(above)),
                      "heuristic_on_same": _acc(sum(r.heuristic_route == r.case.expected for r in above), len(above)),
                      "hybrid_accuracy": _acc(hybrid, n)})
    best = max(sweep, key=lambda s: (s["hybrid_accuracy"] or 0.0, -s["threshold"]))   # a parità, la soglia più bassa (più uso del modello)

    fallback: dict[str, int] = {}
    for r in everyone:
        if r.fallback_reason:
            fallback[r.fallback_reason] = fallback.get(r.fallback_reason, 0) + 1
    latencies = [r.latency_ms for r in everyone if r.latency_ms is not None]
    errors = [{"id": r.case.id, "message": r.case.message, "expected": r.case.expected, "heuristic": r.heuristic_route, "final": r.final_route,
               "model_route": r.model_route, "model_confidence": r.model_confidence, "fallback": r.fallback_reason, "tags": list(r.case.tags)}
              for r in results if r.final_route != r.case.expected]
    return {
        "n": n, "n_total": len(everyone), "heuristic_accuracy": _acc(h_hits, n), "final_accuracy": _acc(f_hits, n),
        "model_decided": len(used), "model_decided_rate": _acc(len(used), n),
        "fixed_by_model": sum(r.final_route == r.case.expected != r.heuristic_route for r in results),
        "broken_by_model": sum(r.heuristic_route == r.case.expected != r.final_route for r in results),
        "confusion": confusion, "by_route": by_route, "by_tag": by_tag, "bands": bands, "sweep": sweep,
        "current_threshold": min_confidence, "recommended_threshold": best["threshold"],
        "fallback": dict(sorted(fallback.items(), key=lambda kv: -kv[1])),
        "privacy": {"n": len(privacy), "blocked": sum(r.fallback_reason == dc.PRIVACY for r in privacy)},
        "latency_ms": {"p50": _percentile(latencies, 0.5), "p95": _percentile(latencies, 0.95), "max": max(latencies) if latencies else None},
        "tokens": sum(r.tokens or 0 for r in everyone), "errors": errors,
    }


# ------------------------------------------------------------------------------------------------ rapporto

def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:5.1f}%"


def format_report(s: dict[str, Any], *, heuristic_only: bool = False) -> str:
    out: list[str] = []
    w = out.append
    w(f"\n=== Valutazione router · {s['n']} messaggi valutati (+ {s['n_total'] - s['n']} «privacy» a parte) ===")
    w(f"Euristica sola:          {_pct(s['heuristic_accuracy'])}")
    if heuristic_only:
        w("(modalità --heuristic-only: nessuna chiamata a Google)")
    else:
        w(f"Router primario (finale): {_pct(s['final_accuracy'])}   · deciso dal modello {s['model_decided']}/{s['n']} ({_pct(s['model_decided_rate']).strip()})")
        w(f"Corretti grazie al modello: {s['fixed_by_model']}   ·   peggiorati dal modello: {s['broken_by_model']}")
    w("\n-- Per rotta attesa --          n   euristica   finale")
    for route, d in s["by_route"].items():
        w(f"  {route:<8}               {d['n']:>4}   {_pct(d['heuristic'])}   {_pct(d['final'])}")
    w("\n-- Per categoria --             n   euristica   finale")
    for tag, d in s["by_tag"].items():
        w(f"  {tag:<20}  {d['n']:>4}   {_pct(d['heuristic'])}   {_pct(d['final'])}")
    w("\n-- Matrice di confusione (righe = attesa, colonne = rotta finale) --")
    routes = list(s["confusion"])
    w("            " + "".join(f"{r:>8}" for r in routes))
    for e in routes:
        w(f"  {e:<9} " + "".join(f"{s['confusion'][e][p]:>8}" for p in routes))
    if not heuristic_only:
        w("\n-- Calibrazione: quanto ha ragione il modello per fascia di confidenza --")
        w("  fascia          n   conf.media   modello   finale   euristica")
        for b in s["bands"]:
            if b["n"]:
                w(f"  {b['from']:.2f}–{b['to']:.2f}   {b['n']:>4}      {b['mean_confidence']:.3f}    {_pct(b['model_accuracy'])}  {_pct(b['final_accuracy'])}   {_pct(b['heuristic_accuracy'])}")
        w("\n-- Scan della soglia DECISION_MIN_CONFIDENCE (sopra decide il modello, sotto l'euristica) --")
        w("  soglia   copertura   modello se decide   euristica sugli stessi   ibrido")
        for r in s["sweep"]:
            mark = "  ← consigliata" if r["threshold"] == s["recommended_threshold"] else ("  ← in uso" if abs(r["threshold"] - s["current_threshold"]) < 1e-9 else "")
            w(f"   {r['threshold']:.2f}     {_pct(r['coverage'])}        {_pct(r['accuracy_when_model_decides'])}              {_pct(r['heuristic_on_same'])}       {_pct(r['hybrid_accuracy'])}{mark}")
        lat = s["latency_ms"]
        w(f"\nLatenza p50/p95/max: {lat['p50']} / {lat['p95']} / {lat['max']} ms   ·   token di input: {s['tokens']}")
        w(f"Privacy: bloccati {s['privacy']['blocked']}/{s['privacy']['n']} messaggi che non devono andare a Google")
        if s["fallback"]:
            w("Ripiego sull'euristica: " + ", ".join(f"{k} ×{v}" for k, v in s["fallback"].items()))
    errors = s["errors"]
    w(f"\n-- Errori della rotta finale: {len(errors)} --")
    for e in errors:
        conf = f" {e['model_confidence']:.2f}" if e["model_confidence"] is not None else ""
        extra = f" [{e['fallback']}]" if e["fallback"] and e["fallback"] != "heuristic_only" else ""
        w(f"  {e['id']}: atteso {e['expected']}, finale {e['final']} (euristica {e['heuristic']}, modello {e['model_route']}{conf}){extra}")
        w(f"      «{e['message'][:110]}»")
    if not heuristic_only:
        w("\nN piccolo = soglia indicativa: usala come punto di partenza e riconfrontala dopo aver aggiunto i tuoi messaggi.")
    return "\n".join(out)


# ------------------------------------------------------------------------------------------------ riga di comando

def default_sets() -> list[Path]:
    return [BUILTIN_SET] + ([USER_SET] if USER_SET.exists() else [])


def main(argv: list[str] | None = None, *, settings: Settings | None = None) -> int:
    ap = argparse.ArgumentParser(description="Valuta Gemini Decision 1 come router primario su un set etichettato.")
    ap.add_argument("--set", action="append", type=Path, dest="sets", help="file JSONL (ripetibile); default: set interno + logs/decision_set_user.jsonl")
    ap.add_argument("--tag", action="append", help="solo i casi con questa categoria (ripetibile: basta una corrispondenza)")
    ap.add_argument("--limit", type=int, help="solo i primi N casi (dopo il filtro)")
    ap.add_argument("--hints", choices=("off", "workdir", "all"), help="riga di contesto per il modello (default: DECISION_CONTEXT_HINTS del backend)")
    ap.add_argument("--heuristic-only", action="store_true", help="solo euristica, nessuna chiamata a Google")
    ap.add_argument("--rpm", type=int, default=80, help="richieste al minuto verso Google. Morde il limite di TOKEN (50.000/min, ~400 a chiamata): oltre ~100 si rischia il 429")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--out", type=Path, help="dove salvare il rapporto JSON (default: ./logs/decision_eval_<data>.json)")
    args = ap.parse_args(argv)
    settings = settings or Settings()
    if args.hints:
        settings = settings.model_copy(update={"DECISION_CONTEXT_HINTS": args.hints})

    if args.rpm < 1 or args.rpm > 200 or args.concurrency < 1:
        print("--rpm va da 1 a 200 e --concurrency deve essere almeno 1.", file=sys.stderr)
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
    if not args.heuristic_only and not settings.GEMINI_API_KEY:
        print("GEMINI_API_KEY assente: mettila nel .env e riavvia il backend, oppure usa --heuristic-only.", file=sys.stderr)
        return 2

    est = "" if args.heuristic_only else f" (circa {max(1, round(len(cases) * 60 / args.rpm))} s)"
    print(f"{len(cases)} messaggi{est}…", file=sys.stderr)
    last = {"pct": -1}

    def progress(done: int, total: int) -> None:
        pct = done * 100 // total
        if pct // 10 != last["pct"] // 10:
            last["pct"] = pct
            print(f"  {pct}%", file=sys.stderr)

    results = asyncio.run(run_cases(settings, cases, heuristic_only=args.heuristic_only, rpm=args.rpm, concurrency=args.concurrency, progress=progress))
    summary = summarize(results, min_confidence=settings.DECISION_MIN_CONFIDENCE)
    print(format_report(summary, heuristic_only=args.heuristic_only))

    out = args.out or Path("./logs") / f"decision_eval_{time.strftime('%Y%m%d_%H%M%S')}.json"
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"ts": time.time(), "heuristic_only": args.heuristic_only, "summary": summary}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nRapporto salvato in {out}")
    except OSError as exc:
        print(f"\nRapporto non salvato ({type(exc).__name__}).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
