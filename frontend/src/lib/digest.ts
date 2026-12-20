import { apiRequest } from "@/lib/api";

export interface DigestCoverage {
  files_total: number;
  digested: number;
  complete: number;
  partial_count: number;
  stale_count: number;
  missing_count: number;
  failed_count: number;
  skipped_count: number;
  percent: number;
  note: string;
}

export interface DigestItem {
  path: string;
  state: string;
  partial: boolean;
  ts: string | null;
  error: string | null;
  preview: string;
  summary: string;
}

export interface DigestReport {
  path: string;
  model: string;
  coverage: DigestCoverage;
  to_do: number;
  in_this_run: number;
  per_run_limit: number;
  calls_estimate: number;
  max_calls_suggested: number;
  tokens_in_estimate: number;
  tokens_out_estimate: number;
  partial_files: number;
  running: boolean;
  started?: boolean;
  message?: string;
  items?: DigestItem[];
}

const json = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const apiDigestEstimate = (path: string) => apiRequest<DigestReport>("/knowledge/digest/estimate", json({ path }));
export const apiDigestState = (path: string) => apiRequest<DigestReport>(`/knowledge/digest?path=${encodeURIComponent(path)}`);
export const apiDigestRun = (path: string, maxCalls: number, force = false) =>
  apiRequest<DigestReport>("/knowledge/digest/run", json({ path, consent: true, max_calls: maxCalls, force }));
/** Documenti caricati con un Digest pronto (`done`) o in corso (`running`): per badge e pulsanti della lista. */
export const apiDigestDocuments = () => apiRequest<{ done: string[]; running: string[] }>("/knowledge/digest/documents");
export const apiDigestCancel = (path: string) => apiRequest<void>("/knowledge/digest/cancel", json({ path }));

/** «12 richieste · ~3.400 token in · ~2.000 token out · modello m». */
export function digestCost(r: Pick<DigestReport, "calls_estimate" | "tokens_in_estimate" | "tokens_out_estimate" | "model">): string {
  const n = (v: number) => v.toLocaleString("it-IT");
  return `${n(r.calls_estimate)} ${r.calls_estimate === 1 ? "richiesta" : "richieste"} · ~${n(r.tokens_in_estimate)} token in · ~${n(r.tokens_out_estimate)} token out · modello ${r.model}`;
}

/** «7 di 10 file riassunti (70%) · 1 parziale · 2 cambiati dopo il digest · 1 in errore». */
export function coverageLine(c: DigestCoverage): string {
  const parts = [`${c.digested} di ${c.files_total} file riassunti (${Math.round(c.percent)}%)`];
  if (c.partial_count) parts.push(`${c.partial_count} parziali`);
  if (c.stale_count) parts.push(`${c.stale_count} cambiati dopo il digest`);
  if (c.missing_count) parts.push(`${c.missing_count} da fare`);
  if (c.failed_count) parts.push(`${c.failed_count} in errore`);
  if (c.skipped_count) parts.push(`${c.skipped_count} esclusi`);
  return parts.join(" · ");
}

/** Il tetto scritto dall'utente: intero ≥ stima, altrimenti null. */
export function parseDigestCap(raw: string, calls: number): number | null {
  const v = Number(raw.trim());
  return Number.isInteger(v) && v >= Math.max(1, calls) && v <= 100000 ? v : null;
}
