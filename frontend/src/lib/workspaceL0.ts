import { apiRequest } from "@/lib/api";

export type L0State = "indexed" | "stale" | "missing" | "failed";

export interface L0File {
  /** Id del documento «workspace»: con questo si usano livelli, Mappa, Digest `doc:<id>` e Grafo come per i Documenti. */
  document_id: string;
  path: string;
  display?: string | null;
  state: L0State;
  chunks: number;
  size: number;
  indexed_at: string;
  detail: string | null;
}

export interface L0Plan {
  root: string;
  root_display?: string | null;
  new: number;
  changed: number;
  unchanged: number;
  missing: number;
  to_do: number;
  skipped: Record<string, number>;
  too_large: string[];
  truncated: boolean;
  changed_files: string[];
  new_files: string[];
  missing_files: string[];
}

export interface L0Job {
  state: "idle" | "running" | "done" | "cancelled" | "failed";
  done: number;
  total: number;
  current: string;
  result: { indexed: number; unchanged: number; removed: number; chunks: number; failed: { path: string; reason: string }[] } | null;
  error: string | null;
}

export const apiL0Plan = (path: string) => apiRequest<L0Plan>("/knowledge/workspace/plan", { method: "POST", body: JSON.stringify({ path }) });
export const apiL0Index = (path: string, removeMissing = false) =>
  apiRequest<{ started: boolean } & L0Job>("/knowledge/workspace/index", { method: "POST", body: JSON.stringify({ path, remove_missing: removeMissing }) });
export const apiL0State = (path: string) => apiRequest<L0Job>(`/knowledge/workspace/state?path=${encodeURIComponent(path)}`);
export const apiL0Files = () => apiRequest<L0File[]>("/knowledge/workspace/files");
export const apiL0Remove = (path: string) => apiRequest<void>(`/knowledge/workspace/files?path=${encodeURIComponent(path)}`, { method: "DELETE" });

export const L0_LABEL: Record<L0State, string> = { indexed: "aggiornato", stale: "modificato", missing: "sparito dal disco", failed: "errore" };

export function baseName(path: string): string {
  return path.split(/[\\/]/).filter(Boolean).pop() ?? path;
}

export function planSummary(p: L0Plan): string {
  const parts = [`${p.new} nuovi`, `${p.changed} modificati`, `${p.unchanged} invariati`];
  if (p.missing) parts.push(`${p.missing} spariti dal disco`);
  return parts.join(" · ");
}
