"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Loader2, RefreshCw, Zap } from "lucide-react";
import { Button, Card, SectionLabel } from "@/components/ui/primitives";
import { apiDecisionStats, apiDecisionTest } from "@/lib/api";
import {
  BREAKER_TEXT, fallbackText, millis, percent, topPairs,
  type DecisionEvent, type DecisionStats, type DecisionTestResult,
} from "@/lib/decision";
import { routeName } from "@/lib/route";
import { cn } from "@/lib/utils";

function Stat({ label, value, hint, tone }: { label: string; value: string; hint?: string; tone?: "warn" | "ok" }) {
  return (
    <div className="rounded-lg border border-white/5 bg-surface-sunken px-3 py-2" title={hint}>
      <p className="text-2xs text-text-muted">{label}</p>
      <p className={cn("text-sm font-medium", tone === "warn" ? "text-status-warn" : tone === "ok" ? "text-status-ok" : "text-text-primary")}>{value}</p>
    </div>
  );
}

function CountList({ title, items, label }: { title: string; items: [string, number][]; label?: (key: string) => string }) {
  if (items.length === 0) return null;
  return (
    <div>
      <p className="mb-1 text-2xs uppercase tracking-wide text-text-muted">{title}</p>
      <ul className="flex flex-col gap-0.5">
        {items.map(([key, n]) => (
          <li key={key} className="flex justify-between gap-3 text-xs text-text-secondary">
            <span className="truncate">{label ? label(key) : key}</span>
            <span className="tabular-nums text-text-muted">{n}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

const arrow = (pair: string) => pair.split("→").map(routeName).join(" → ");

function eventText(e: DecisionEvent): string {
  if (e.kind === "correction") return `Correzione: ${routeName(e.auto_route ?? "")} → ${routeName(e.manual_route ?? "")}`;
  if (e.kind === "fallback") return `Euristica (${fallbackText(e.reason)})`;
  return `Disaccordo: euristica ${routeName(e.heuristic_route ?? "")} · modello ${routeName(e.model_route ?? "")}${e.final_route && e.final_route !== e.model_route ? ` · finale ${routeName(e.final_route)}` : ""}`;
}

/** Diagnostica di Gemini Decision 1: stato, interruttore, latenze, fallback per motivo, disaccordi e correzioni (dal riavvio). */
export default function DecisionPanel() {
  const [stats, setStats] = useState<DecisionStats | null>(null);
  const [failed, setFailed] = useState(false);
  const [loading, setLoading] = useState(false);
  const [testing, setTesting] = useState(false);
  const [test, setTest] = useState<DecisionTestResult | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setStats(await apiDecisionStats());
      setFailed(false);
    } catch {
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const runTest = useCallback(async () => {
    setTesting(true);
    setTest(null);
    try {
      setTest(await apiDecisionTest());
    } catch {
      setTest({ ok: false, reason: "internal_error", detail: "Il backend non ha risposto", http_status: null, latency_ms: null, tokens: null, route: null, confidence: null });
    } finally {
      setTesting(false);
      void load();
    }
  }, [load]);

  const c = stats?.client;
  const r = stats?.routing;
  const state = !c ? null : !c.enabled ? "Disattivato" : !c.configured ? "Chiave assente" : BREAKER_TEXT[c.breaker.state];
  const stateTone = !c ? undefined : !c.enabled || !c.configured || c.breaker.state !== "closed" ? "warn" : "ok";

  return (
    <Card className="p-5" data-testid="decision-panel">
      <div className="mb-4 flex items-center justify-between gap-2">
        <SectionLabel>Gemini Decision 1 (router)</SectionLabel>
        <div className="flex items-center gap-1.5">
          <Button variant="ghost" size="sm" onClick={runTest} disabled={testing || !stats} aria-label="Prova Decision 1">
            {testing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Zap className="h-3.5 w-3.5" />}
            Prova
          </Button>
          <Button variant="ghost" size="sm" onClick={load} disabled={loading} aria-label="Aggiorna contatori Decision 1">
            {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
          </Button>
        </div>
      </div>

      {failed && !stats && <p className="text-xs text-status-error">Impossibile leggere i contatori di Decision 1.</p>}

      {test && (
        <p data-testid="decision-test" className={cn("mb-3 rounded-lg px-3 py-2 text-xs", test.ok ? "bg-status-ok/10 text-status-ok" : "bg-status-error/10 text-status-error")}>
          {test.ok
            ? `Funziona: rotta «${routeName(test.route ?? "")}» con confidenza ${test.confidence?.toFixed(2).replace(".", ",")} in ${millis(test.latency_ms)}.`
            : `Non funziona: ${fallbackText(test.reason)}${test.http_status ? ` (HTTP ${test.http_status})` : ""}${test.detail ? ` — ${test.detail}` : ""}.`}
        </p>
      )}

      {c && r && stats && (
        <div className="flex flex-col gap-4">
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Stat label="Stato" value={state ?? "—"} tone={stateTone} hint={`Modello ${c.model}`} />
            <Stat label="Latenza p50 / p95" value={`${millis(c.latency_ms.p50)} / ${millis(c.latency_ms.p95)}`} hint={`${c.latency_ms.samples} chiamate riuscite misurate`} />
            <Stat label="Decise dal modello" value={`${r.by_source["decision"] ?? 0} / ${r.total}`} hint="Richieste di /chat/auto decise da Decision 1 sul totale" />
            <Stat label="Ripiego euristico" value={percent(r.fallback_rate)} tone={r.fallback_rate > 0.2 ? "warn" : undefined} hint="Quota di richieste decise dall'euristica perché il modello non ha deciso" />
            <Stat label="Accordo con l'euristica" value={percent(r.agreement_rate)} hint="Quante volte la rotta finale coincide con quella dell'euristica" />
            <Stat label="Correzioni manuali" value={`${r.corrections}`} hint={`${r.corrections_on_decision} su decisioni del modello, ${r.corrections_on_fallback} su ripiego`} tone={r.corrections > 0 ? "warn" : undefined} />
            <Stat label="Chiamate riuscite" value={`${c.successes} / ${c.attempts}`} />
            <Stat label="Token di input" value={`${c.input_tokens}`} hint="0 token in output: la Decisions API non genera testo" />
          </div>

          {c.breaker.state !== "closed" && (
            <p className="text-xs text-status-warn">
              Interruttore {c.breaker.state === "open" ? "aperto" : "in mezza apertura"} dopo {c.breaker.consecutive_failures} errori consecutivi
              {c.breaker.retry_in_s > 0 ? `: nuova prova tra ${Math.ceil(c.breaker.retry_in_s)} s` : ""}.
            </p>
          )}
          {c.last_error && (
            <p className="text-xs text-text-muted" data-testid="decision-last-error">
              Ultimo errore: {fallbackText(c.last_error.reason)}{c.last_error.detail ? ` — ${c.last_error.detail}` : ""}
            </p>
          )}

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <CountList title="Ripiego per motivo" items={topPairs(r.fallback_by_reason, 8)} label={fallbackText} />
            <CountList title="Disaccordi (euristica → finale)" items={topPairs(r.disagreements)} label={arrow} />
            <CountList title="Correzioni (automatica → manuale)" items={topPairs(r.corrections_by_pair)} label={arrow} />
            <CountList title="Chiamate non partite" items={topPairs(c.skipped_by_reason)} label={fallbackText} />
          </div>

          {r.recent.length > 0 && (
            <div>
              <p className="mb-1 text-2xs uppercase tracking-wide text-text-muted">Ultimi eventi</p>
              <ul className="flex flex-col gap-1" data-testid="decision-recent">
                {r.recent.slice(0, 8).map((e, i) => (
                  <li key={i} className="rounded-md bg-surface-sunken px-2.5 py-1.5 text-2xs text-text-secondary">
                    <span>{eventText(e)}</span>
                    {e.message && <span className="ml-2 text-text-muted">«{e.message}»</span>}
                  </li>
                ))}
              </ul>
            </div>
          )}
          <p className="text-2xs text-text-muted">I contatori si azzerano al riavvio del backend; gli eventi restano nel registro <code>decision_events.jsonl</code>.</p>
        </div>
      )}
    </Card>
  );
}
