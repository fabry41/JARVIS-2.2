/**
 * Grafo della conoscenza e generazione di quiz/flashcard (Fase 7): tipi, chiamate al backend e funzioni pure
 * (stato delle fonti, costi, disposizione dei nodi) usate dal pannello Studio.
 */
import { ApiError, apiRequest } from "@/lib/api";

// ------------------------------------------------------------------------------------------------ tipi

export type KgSourceKind = "document" | "workspace";
export type KgSourceStatus = "pending" | "indexing" | "ready" | "failed" | "cancelled" | "partial" | string;

export interface KgSource {
  id: string;
  kind: KgSourceKind;
  ref: string;
  title: string;
  status: KgSourceStatus;
  detail: string | null;
  model: string | null;
  segments_total: number;
  segments_done: number;
  segments_failed: number;
  llm_calls: number;
  cached_segments: number;
  tokens_in: number;
  tokens_out: number;
  entity_count: number;
  relation_count: number;
  has_graph: boolean;
  updated_at: string;
}

/** Stima dell'indicizzazione (documento o cartella/file del workspace). */
export interface KgEstimate {
  segments: number;
  cached_segments: number;
  calls_estimate: number;
  max_calls_suggested: number;
  tokens_in_estimate: number;
  tokens_out_estimate: number;
  model: string;
  title?: string;
  up_to_date?: boolean;
  already_indexed?: boolean;
  running?: boolean;
  // solo workspace
  to_index?: number;
  unchanged?: number;
  too_large?: unknown[];
  truncated?: boolean;
  missing?: string[];
}

export interface KgNode {
  id: string;
  name: string;
  type: string;
  mentions: number;
  description: string;
}
export interface KgEdge {
  id: string;
  source: string;
  target: string;
  weight: number;
  keywords: string;
  description: string;
}
export interface KgGraph {
  nodes: KgNode[];
  edges: KgEdge[];
  total_entities: number;
  total_relations: number;
}

export type GenKind = "quiz" | "flashcards";
export type Difficulty = "facile" | "media" | "difficile";

export interface GenRequest {
  source_id?: string;
  topic?: string;
  count: number;
  difficulty: Difficulty;
  language: string;
  options?: number;
}

export interface GenEstimate {
  kind: GenKind;
  model: string;
  count: number;
  pieces: number;
  material_chars: number;
  tokens_in_estimate: number;
  tokens_out_estimate: number;
  calls_typical: number;
  max_calls: number;
  tainted: boolean;
  material: { kind: "source" | "topic"; title?: string; topic?: string };
}

export interface PieceSource {
  title: string;
  where: string;
}
export interface QuizQuestion {
  id: string;
  prompt: string;
  options: { id: string; text: string }[];
  correct_option_id: string;
  explanation: string;
  hint?: string;
  source?: PieceSource;
}
export interface Flashcard {
  id: string;
  front: string;
  back: string;
  hint?: string;
  source?: PieceSource;
}
export interface GenMeta {
  requested: number;
  returned: number;
  dropped: number;
  problems: string[];
  model: string;
  calls: number;
  tokens_in: number;
  tokens_out: number;
  tainted: boolean;
  taint_reasons: string[];
}
export interface QuizResult {
  type: "quiz";
  version: number;
  title: string;
  language: string;
  difficulty: Difficulty;
  questions: QuizQuestion[];
  meta: GenMeta;
}
export interface FlashcardsResult {
  type: "flashcards";
  version: number;
  title: string;
  language: string;
  difficulty: Difficulty;
  cards: Flashcard[];
  meta: GenMeta;
}
export type GenResult = QuizResult | FlashcardsResult;

// ------------------------------------------------------------------------------------------ chiamate

const json = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const apiKgSources = () => apiRequest<KgSource[]>("/knowledge/sources");
export const apiKgEstimate = (kind: KgSourceKind, ref: string) => apiRequest<KgEstimate>("/knowledge/estimate", json({ kind, ref }));
export const apiKgIndex = (kind: KgSourceKind, ref: string, maxCalls: number, removeMissing = false) =>
  apiRequest<unknown>(
    "/knowledge/index",
    json({ kind, ref, consent: true, max_calls: maxCalls, ...(kind === "workspace" && removeMissing ? { remove_missing: true } : {}) })
  );
export const apiKgCancel = (id: string) => apiRequest<unknown>(`/knowledge/sources/${encodeURIComponent(id)}/cancel`, { method: "POST" });
export const apiKgDelete = (id: string) => apiRequest<void>(`/knowledge/sources/${encodeURIComponent(id)}`, { method: "DELETE" });
export const apiKgGraph = (sourceId: string | null, limit = 60) => {
  const params = new URLSearchParams({ limit: String(limit) });
  if (sourceId) params.set("source_id", sourceId);
  return apiRequest<KgGraph>(`/knowledge/graph?${params.toString()}`);
};
export const apiGenEstimate = (kind: GenKind, body: GenRequest) => apiRequest<GenEstimate>(`/generate/estimate?kind=${kind}`, json(body));
export const apiGenerate = (kind: GenKind, body: GenRequest, maxCalls?: number) =>
  apiRequest<GenResult>(kind === "quiz" ? "/generate/quiz" : "/generate/flashcard", json({ ...body, consent: true, ...(maxCalls ? { max_calls: maxCalls } : {}) }));

// ------------------------------------------------------------------------------------- funzioni pure

/** Messaggio leggibile per un errore delle API del grafo/generazione (con spiegazione dei codici più comuni). */
export function knowledgeErrorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 423) return err.message || "Bloccato da un Kill Switch: sbloccalo da Progetti → Kill Switch.";
    if (err.status === 503) return "Il grafo della conoscenza è disattivato sul server (KNOWLEDGE_ENABLED=false).";
    if (err.status === 429) return "Troppe generazioni in corso: riprova tra poco.";
    return err.message || `Errore ${err.status}`;
  }
  return err instanceof Error && err.message ? err.message : "Operazione non riuscita.";
}

const STATUS_LABELS: Record<string, string> = {
  pending: "In coda",
  indexing: "Indicizzazione…",
  ready: "Pronta",
  failed: "Fallita",
  cancelled: "Annullata",
  partial: "Parziale",
};
export const statusLabel = (status: string): string => STATUS_LABELS[status] ?? status;
export const isActiveStatus = (status: string): boolean => status === "pending" || status === "indexing";
/** Una fonte non attiva con qualcosa da recuperare: segmenti saltati, indicizzazione fallita o annullata. */
export function canRetry(source: Pick<KgSource, "status" | "segments_failed">): boolean {
  if (isActiveStatus(source.status)) return false;
  return source.status === "failed" || source.status === "cancelled" || source.status === "partial" || source.segments_failed > 0;
}
export const hasActiveSources = (sources: KgSource[]): boolean => sources.some((s) => isActiveStatus(s.status));

/** Avanzamento 0–100 di una fonte (segmenti elaborati su totali). */
export function sourceProgress(source: Pick<KgSource, "segments_done" | "segments_failed" | "segments_total" | "status">): number {
  if (source.status === "ready") return 100;
  if (source.segments_total <= 0) return 0;
  return Math.max(0, Math.min(100, Math.round(((source.segments_done + source.segments_failed) / source.segments_total) * 100)));
}

/** «12 richieste · ~3.400 token in · ~2.000 token out · modello m» (dichiarazione del costo, mai nascosta). */
export function costSummary(e: Pick<KgEstimate, "calls_estimate" | "tokens_in_estimate" | "tokens_out_estimate" | "model">): string {
  const n = (v: number) => v.toLocaleString("it-IT");
  return `${n(e.calls_estimate)} ${e.calls_estimate === 1 ? "richiesta" : "richieste"} · ~${n(e.tokens_in_estimate)} token in · ~${n(e.tokens_out_estimate)} token out · modello ${e.model}`;
}

/** Tetto di richieste da proporre: il suggerito (stima + margine), mai sotto la stima. */
export function defaultMaxCalls(e: Pick<KgEstimate, "calls_estimate" | "max_calls_suggested">): number {
  return Math.max(e.calls_estimate, e.max_calls_suggested, 1);
}

/** Il tetto scritto dall'utente: intero ≥ stima, altrimenti null (il backend lo rifiuterebbe con 409). */
export function parseMaxCalls(raw: string, estimate: Pick<KgEstimate, "calls_estimate">): number | null {
  const value = Number(raw.trim());
  if (!Number.isInteger(value) || value < Math.max(1, estimate.calls_estimate) || value > 100000) return null;
  return value;
}

const TYPE_COLORS: Record<string, string> = {
  persona: "#f472b6",
  concetto: "#818cf8",
  formula: "#fbbf24",
  luogo: "#34d399",
  organizzazione: "#38bdf8",
  evento: "#fb923c",
  funzione: "#a78bfa",
  file: "#2dd4bf",
};
export const typeColor = (type: string): string => TYPE_COLORS[type] ?? "#a1a1aa";

export interface Placed {
  id: string;
  x: number;
  y: number;
}

/**
 * Disposizione deterministica a cerchi concentrici: il nodo più citato al centro, gli altri su anelli via via più
 * larghi in ordine di importanza. Stessi dati → stesse posizioni (il disegno non «salta» a ogni aggiornamento).
 */
export function layoutGraph(nodes: Pick<KgNode, "id" | "mentions" | "name">[], spacing = 150): Placed[] {
  const ordered = [...nodes].sort((a, b) => b.mentions - a.mentions || a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
  const placed: Placed[] = [];
  let index = 0;
  let ring = 0;
  while (index < ordered.length) {
    if (ring === 0) {
      placed.push({ id: ordered[index].id, x: 0, y: 0 });
      index += 1;
    } else {
      const radius = ring * spacing;
      const capacity = Math.max(6, Math.floor((2 * Math.PI * radius) / (spacing * 0.8)));
      const take = Math.min(capacity, ordered.length - index);
      for (let i = 0; i < take; i++) {
        const angle = (2 * Math.PI * i) / take + (ring % 2 ? 0 : Math.PI / take);
        placed.push({ id: ordered[index + i].id, x: Math.round(radius * Math.cos(angle)), y: Math.round(radius * Math.sin(angle)) });
      }
      index += take;
    }
    ring += 1;
  }
  return placed;
}

export interface NodeBox {
  /** Larghezza e altezza stimate del nodo disegnato (il testo va a capo, non si taglia mai). */
  w: number;
  h: number;
  /** Corpo del carattere: più grande = più citata. */
  font: number;
}

const MAX_NODE_WIDTH = 190;

/** Dimensioni di un nodo «a pillola» col nome INTERO: il corpo del testo cresce con le citazioni (11–15 px). */
export function nodeBox(name: string, mentions: number, max: number): NodeBox {
  const ratio = max > 1 ? Math.min(1, Math.max(0, (mentions - 1) / (max - 1))) : 0;
  const font = Math.round(11 + ratio * 4);
  const textWidth = name.length * font * 0.58;
  const w = Math.round(Math.min(MAX_NODE_WIDTH, Math.max(64, textWidth + 24)));
  const lines = Math.max(1, Math.ceil(textWidth / (w - 24)));
  return { w, h: Math.round(lines * font * 1.3 + 14), font };
}

/**
 * Disposizione a forze (Fruchterman–Reingold) DETERMINISTICA: i nodi collegati si avvicinano, gli altri si respingono e i
 * rettangoli non si sovrappongono. Parte dai cerchi concentrici di `layoutGraph`; stessi dati → stesse posizioni.
 */
export function forceLayout(
  nodes: { id: string; mentions: number; name: string; box: NodeBox }[],
  edges: { source: string; target: string; weight: number }[],
  iterations = 260
): Placed[] {
  const n = nodes.length;
  if (n === 0) return [];
  if (n === 1) return [{ id: nodes[0].id, x: 0, y: 0 }];
  const start = new Map(layoutGraph(nodes, 110 + Math.min(120, n * 2)).map((p) => [p.id, p]));
  const index = new Map(nodes.map((node, i) => [node.id, i]));
  const x = nodes.map((node, i) => (start.get(node.id)?.x ?? 0) + (i % 7) * 0.01);
  const y = nodes.map((node, i) => (start.get(node.id)?.y ?? 0) + (i % 5) * 0.01);
  const links = edges
    .map((e) => [index.get(e.source), index.get(e.target), e.weight] as const)
    .filter((l): l is readonly [number, number, number] => l[0] !== undefined && l[1] !== undefined && l[0] !== l[1]);
  const k = 150;
  let temperature = k * 1.2;
  for (let it = 0; it < iterations; it++) {
    const dx = new Array<number>(n).fill(0);
    const dy = new Array<number>(n).fill(0);
    for (let i = 0; i < n; i++) {
      for (let j = i + 1; j < n; j++) {
        let ex = x[i] - x[j];
        let ey = y[i] - y[j];
        let dist = Math.hypot(ex, ey);
        if (dist < 0.01) {
          ex = 0.01 * (1 + (i % 3));
          ey = 0.01 * (1 + (j % 3));
          dist = Math.hypot(ex, ey);
        }
        const push = (k * k) / dist;
        dx[i] += (ex / dist) * push;
        dy[i] += (ey / dist) * push;
        dx[j] -= (ex / dist) * push;
        dy[j] -= (ey / dist) * push;
      }
    }
    for (const [a, b, weight] of links) {
      const ex = x[a] - x[b];
      const ey = y[a] - y[b];
      const dist = Math.max(0.01, Math.hypot(ex, ey));
      const pull = ((dist * dist) / k) * (1 + Math.min(3, weight) * 0.15);
      dx[a] -= (ex / dist) * pull;
      dy[a] -= (ey / dist) * pull;
      dx[b] += (ex / dist) * pull;
      dy[b] += (ey / dist) * pull;
    }
    for (let i = 0; i < n; i++) {
      dx[i] -= x[i] * 0.4; // gravità leggera: le parti scollegate non vanno alla deriva
      dy[i] -= y[i] * 0.4;
      const len = Math.max(0.01, Math.hypot(dx[i], dy[i]));
      const step = Math.min(len, temperature);
      x[i] += (dx[i] / len) * step;
      y[i] += (dy[i] / len) * step;
    }
    temperature *= 0.985;
  }
  // Rifinitura: separa i rettangoli ancora sovrapposti (con un po' d'aria), spostando l'asse col minor attrito.
  const pad = 14;
  for (let pass = 0; pass < 80; pass++) {
    let moved = false;
    for (let i = 0; i < n; i++) {
      for (let j = i + 1; j < n; j++) {
        const overlapX = (nodes[i].box.w + nodes[j].box.w) / 2 + pad - Math.abs(x[i] - x[j]);
        const overlapY = (nodes[i].box.h + nodes[j].box.h) / 2 + pad - Math.abs(y[i] - y[j]);
        if (overlapX <= 0 || overlapY <= 0) continue;
        moved = true;
        if (overlapX < overlapY) {
          const dir = x[i] === x[j] ? (i < j ? -1 : 1) : Math.sign(x[i] - x[j]);
          x[i] += (dir * overlapX) / 2;
          x[j] -= (dir * overlapX) / 2;
        } else {
          const dir = y[i] === y[j] ? (i < j ? -1 : 1) : Math.sign(y[i] - y[j]);
          y[i] += (dir * overlapY) / 2;
          y[j] -= (dir * overlapY) / 2;
        }
      }
    }
    if (!moved) break;
  }
  return nodes.map((node, i) => ({ id: node.id, x: Math.round(x[i]), y: Math.round(y[i]) }));
}

/** Punto in cui la retta dal centro di un rettangolo verso `target` ne attraversa il bordo (per archi «flottanti»). */
export function rectBorderPoint(center: { x: number; y: number }, size: { w: number; h: number }, target: { x: number; y: number }): { x: number; y: number } {
  const dx = target.x - center.x;
  const dy = target.y - center.y;
  if (dx === 0 && dy === 0) return { ...center };
  const hw = size.w / 2;
  const hh = size.h / 2;
  const scale = Math.min(dx !== 0 ? hw / Math.abs(dx) : Infinity, dy !== 0 ? hh / Math.abs(dy) : Infinity);
  return { x: center.x + dx * scale, y: center.y + dy * scale };
}

/** Collegamenti di un nodo: l'altro estremo e la relazione, dal più forte al più debole. */
export function connectionsOf(
  nodeId: string,
  nodes: Pick<KgNode, "id" | "name">[],
  edges: KgEdge[]
): { id: string; other: string; keywords: string; description: string; weight: number }[] {
  const names = new Map(nodes.map((n) => [n.id, n.name]));
  return edges
    .filter((e) => e.source === nodeId || e.target === nodeId)
    .map((e) => ({ id: e.id, other: names.get(e.source === nodeId ? e.target : e.source) ?? "?", keywords: e.keywords, description: e.description, weight: e.weight }))
    .sort((a, b) => b.weight - a.weight || a.other.localeCompare(b.other));
}

/** Etichetta di una fonte per i menu: titolo, con il tipo se serve a distinguere. */
export function sourceOptionLabel(source: Pick<KgSource, "title" | "kind" | "entity_count">): string {
  return `${source.title} · ${source.kind === "workspace" ? "file" : "documento"} · ${source.entity_count} entità`;
}

/** Valida la richiesta di generazione: esattamente una tra fonte e argomento, numero di elementi nei limiti. */
export function validateGenRequest(input: { sourceId: string; topic: string; count: number }, maxItems = 20): string | null {
  const hasSource = input.sourceId.trim().length > 0;
  const hasTopic = input.topic.trim().length >= 2;
  if (hasSource === hasTopic) return "Scegli una fonte oppure scrivi un argomento (non entrambi).";
  if (!Number.isInteger(input.count) || input.count < 1 || input.count > maxItems) return `Il numero di elementi va da 1 a ${maxItems}.`;
  return null;
}

/** Corpo della richiesta di generazione dai campi del modulo. */
export function buildGenRequest(input: {
  sourceId: string;
  topic: string;
  count: number;
  difficulty: Difficulty;
  language: string;
}): GenRequest {
  const base = { count: input.count, difficulty: input.difficulty, language: input.language.trim() || "italiano" };
  return input.sourceId.trim() ? { ...base, source_id: input.sourceId.trim() } : { ...base, topic: input.topic.trim() };
}
