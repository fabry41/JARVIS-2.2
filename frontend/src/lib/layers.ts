/**
 * Livelli di conoscenza di un documento (backend `api/layers.py`):
 *   L0 Base  = passaggi indicizzati per la ricerca (sempre al caricamento)
 *   L1 Mappa = lettura completa col modello: indice degli argomenti con pagine
 *   L2 Grafo = entità e relazioni (grafo della conoscenza)
 * L1 e L2 spediscono il TESTO al cloud (OmniRoute): solo dopo una stima visibile e un consenso esplicito.
 */
import { apiRequest } from "@/lib/api";
import type { DocumentAnalysis } from "@/types";

export type LayerId = "L0" | "L1" | "L2";
export type EnrichLayerId = "L1" | "L2";
export type LayerStatus = "none" | "running" | "ready" | "failed" | "stale";

export const LAYER_IDS: LayerId[] = ["L0", "L1", "L2"];
export const ENRICH_LAYERS: EnrichLayerId[] = ["L1", "L2"];

export const LAYER_NAME: Record<LayerId, string> = { L0: "Base", L1: "Mappa", L2: "Grafo" };
export const LAYER_HELP: Record<LayerId, string> = {
  L0: "Passaggi indicizzati per la ricerca: attivo appena il file è caricato.",
  L1: "Il modello legge tutto il file e ne ricava l'indice degli argomenti, con le pagine.",
  L2: "Entità e relazioni estratte dal testo: serve per le domande che collegano più punti.",
};

/** Riga di un livello in `GET /layers` e in `GET /documents/{id}/layers`. */
export interface LayerInfo {
  layer: LayerId;
  status: LayerStatus;
  label?: string;
  version?: number;
  model?: string | null;
  generated_at?: string | null;
  llm_calls?: number;
  tokens_in?: number;
  tokens_out?: number;
  enrichable?: boolean;
  /** Nota dell'ultima elaborazione (per L2 pronto: es. segmenti di servizio non analizzati dal triage). */
  detail?: string | null;
}

/** `GET /layers` (elenco di {document_id, layers:[{layer,status}]}): per ogni documento i livelli noti (sintesi per i badge). */
export type LayersSummary = Record<string, Partial<Record<LayerId, LayerStatus>>>;

export interface L1Estimate {
  label: string;
  already: boolean;
  running: boolean;
  /** Stesso file già analizzato in passato: la Mappa si recupera senza modello e senza costo. */
  cached?: boolean;
  cached_from?: string | null;
  calls: number;
  tokens_in: number;
  tokens_out: number | null;
  pages: number;
  chars: number;
  single_prompt: boolean;
  model: string | null;
}

export interface L2Estimate {
  label: string;
  already: boolean;
  running: boolean;
  calls: number;
  max_calls_suggested: number;
  tokens_in: number;
  tokens_out: number;
  cached_segments: number;
  segments: number;
  pages: number;
  chars: number;
  model: string | null;
}

export interface EnrichEstimate {
  layers: { L1?: L1Estimate; L2?: L2Estimate };
  total_calls: number;
  total_tokens_in: number;
}

export interface EnrichResult {
  layers?: unknown;
  started: string[];
  /** Livelli recuperati dalla cache (nessuna richiesta al modello). */
  restored?: string[];
  skipped: string[];
  refused: string[];
  estimate?: EnrichEstimate;
}

function toStatus(v: unknown): LayerStatus {
  return v === "running" || v === "ready" || v === "failed" || v === "stale" ? v : "none";
}

/** Stato di un livello per un documento (L0 è «ready» se il documento è indicizzato, anche senza riga in tabella). */
export function layerStatus(summary: LayersSummary | undefined, docId: string, layer: LayerId, indexed: boolean): LayerStatus {
  const s = summary?.[docId]?.[layer];
  if (s) return toStatus(s);
  return layer === "L0" && indexed ? "ready" : "none";
}

export const STATUS_TEXT: Record<LayerStatus, string> = {
  none: "non generato",
  running: "in corso",
  ready: "pronto",
  failed: "non riuscito",
  stale: "da rigenerare",
};

export function layerBadgeTitle(layer: LayerId, status: LayerStatus): string {
  return `${layer} ${LAYER_NAME[layer]} — ${STATUS_TEXT[status]}. ${LAYER_HELP[layer]}`;
}

/** Normalizza la sintesi: ignora righe malformate (mai un'eccezione per un dato inatteso). */
export function parseLayersSummary(raw: unknown): LayersSummary {
  const out: LayersSummary = {};
  const rows = Array.isArray(raw) ? raw : [];
  for (const r of rows) {
    if (!r || typeof r !== "object") continue;
    const row = r as { document_id?: unknown; layers?: unknown };
    if (typeof row.document_id !== "string") continue;
    const per: Partial<Record<LayerId, LayerStatus>> = {};
    const layers = Array.isArray(row.layers) ? row.layers : [];
    for (const l of layers) {
      if (!l || typeof l !== "object") continue;
      const { layer, status } = l as { layer?: unknown; status?: unknown };
      if (layer === "L0" || layer === "L1" || layer === "L2") per[layer] = toStatus(status);
    }
    out[row.document_id] = per;
  }
  return out;
}

export async function apiListLayers(): Promise<LayersSummary> {
  return parseLayersSummary(await apiRequest<unknown>("/layers"));
}

export async function apiGetDocumentLayers(docId: string): Promise<LayerInfo[]> {
  const raw = await apiRequest<{ layers?: LayerInfo[] }>(`/documents/${docId}/layers`);
  return Array.isArray(raw?.layers) ? raw.layers : [];
}

export async function apiEnrichEstimate(docId: string, layers: EnrichLayerId[], force = false): Promise<EnrichEstimate> {
  return apiRequest<EnrichEstimate>(`/documents/${docId}/enrich/estimate`, {
    method: "POST",
    body: JSON.stringify({ layers, force }),
  });
}

export async function apiEnrich(
  docId: string,
  body: { layers: EnrichLayerId[]; consent: boolean; max_calls: number; model: string | null; force?: boolean }
): Promise<EnrichResult> {
  return apiRequest<EnrichResult>(`/documents/${docId}/enrich`, {
    method: "POST",
    body: JSON.stringify({ force: false, ...body }),
  });
}

/** Testo della Mappa (L1) salvata. */
export async function apiGetMap(docId: string): Promise<DocumentAnalysis> {
  return apiRequest<DocumentAnalysis>(`/documents/${docId}/layers/L1`);
}

/** Elimina la Mappa salvata (la copia di recupero resta: rigenerarla è gratis). */
export async function apiDeleteMap(docId: string): Promise<void> {
  return apiRequest<void>(`/documents/${docId}/layers/L1`, { method: "DELETE" });
}

/** Annulla la Mappa in corso. */
export async function apiCancelMap(docId: string): Promise<void> {
  return apiRequest<void>(`/documents/${docId}/layers/L1/cancel`, { method: "POST" });
}

/** Livelli ancora da generare (o da rigenerare) e non già in corso: la scelta di partenza nella modale. */
export function defaultSelection(info: Partial<Record<LayerId, LayerStatus>> | undefined): EnrichLayerId[] {
  return ENRICH_LAYERS.filter((l) => {
    const s = info?.[l] ?? "none";
    return s !== "ready" && s !== "running";
  });
}

/** Livelli scelti che si recuperano gratis dalla cache (nessun testo va al cloud). */
export function cachedLayers(est: EnrichEstimate | null, selected: EnrichLayerId[], force: boolean): EnrichLayerId[] {
  if (!est || force) return [];
  return selected.filter((l) => l === "L1" && !!est.layers.L1?.cached && !est.layers.L1.running && !est.layers.L1.already);
}

/** Chiamate e token dei soli livelli scelti (non già pronti, salvo `force`). */
export function selectedTotals(est: EnrichEstimate | null, selected: EnrichLayerId[], force: boolean): { calls: number; tokensIn: number } {
  let calls = 0;
  let tokensIn = 0;
  if (!est) return { calls, tokensIn };
  for (const l of selected) {
    const e = est.layers?.[l];
    if (!e || e.running || (e.already && !force)) continue;
    calls += e.calls;
    tokensIn += e.tokens_in;
  }
  return { calls, tokensIn };
}

/** Tetto di chiamate proposto: il totale stimato (il backend rifiuta un tetto più basso). */
export function defaultCap(totalCalls: number): number {
  return Math.max(1, Math.ceil(totalCalls));
}

/** Valida il tetto digitato: intero ≥ chiamate stimate. Restituisce il valore o un messaggio d'errore. */
export function parseCap(raw: string, minCalls: number): { ok: true; value: number } | { ok: false; error: string } {
  const t = raw.trim();
  if (!/^\d+$/.test(t)) return { ok: false, error: "Scrivi un numero intero di chiamate." };
  const n = parseInt(t, 10);
  if (n < Math.max(1, minCalls)) return { ok: false, error: `Il tetto non può essere sotto le ${minCalls} chiamate stimate.` };
  return { ok: true, value: n };
}
