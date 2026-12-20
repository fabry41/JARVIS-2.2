/**
 * Gemini Decision 1 (Fase 10, blocco 10.1): tipi delle statistiche, testi dei motivi di fallback e formattazione per la Diagnostica.
 * Il backend è la fonte di verità; qui si legge in modo tollerante (campo mancante = 0 / null, mai un errore).
 */

export interface DecisionClientStats {
  enabled: boolean;
  /** C'è una chiave Google nel backend (la chiave non viaggia mai fino al browser). */
  configured: boolean;
  model: string;
  attempts: number;
  successes: number;
  errors_by_reason: Record<string, number>;
  skipped_by_reason: Record<string, number>;
  latency_ms: { p50: number | null; p95: number | null; samples: number };
  input_tokens: number;
  last_error: { reason: string; detail: string | null; ts: number } | null;
  breaker: { state: "closed" | "open" | "half_open"; consecutive_failures: number; opens: number; retry_in_s: number };
}

export interface DecisionRoutingStats {
  total: number;
  by_source: Record<string, number>;
  fallback_rate: number;
  fallback_by_reason: Record<string, number>;
  agree: number;
  disagree: number;
  agreement_rate: number | null;
  disagreements: Record<string, number>;
  overrides: Record<string, number>;
  corrections: number;
  corrections_by_pair: Record<string, number>;
  corrections_on_decision: number;
  corrections_on_fallback: number;
  recent: DecisionEvent[];
}

export interface DecisionEvent {
  kind: "disagreement" | "fallback" | "correction";
  ts?: number;
  message?: string | null;
  heuristic_route?: string | null;
  model_route?: string | null;
  final_route?: string | null;
  model_confidence?: number | null;
  reason?: string | null;
  auto_route?: string | null;
  manual_route?: string | null;
}

export interface DecisionStats {
  client: DecisionClientStats;
  routing: DecisionRoutingStats;
  thresholds: { min_confidence: number; timeout_s: number; breaker_failures: number; breaker_cooldown_s: number };
}

export interface DecisionTestResult {
  ok: boolean;
  reason: string | null;
  detail: string | null;
  http_status: number | null;
  latency_ms: number | null;
  tokens: number | null;
  route: string | null;
  confidence: number | null;
}

/** Motivi per cui ha deciso l'euristica invece del modello (codici del backend). */
export const FALLBACK_TEXT: Record<string, string> = {
  disabled: "uso disattivato",
  no_api_key: "chiave Google assente",
  breaker_open: "interruttore aperto dopo errori",
  privacy_blocked: "messaggio con dati riservati (non inviato)",
  empty_input: "messaggio vuoto",
  timeout: "timeout",
  network: "rete non raggiungibile",
  rate_limited: "limite di richieste (429)",
  auth: "chiave Google rifiutata o non valida",
  not_found: "modello non trovato (404)",
  bad_request: "richiesta rifiutata (4xx)",
  safety_block: "bloccato dai filtri di sicurezza di Google",
  server_error: "errore di Google (5xx)",
  http_error: "risposta HTTP inattesa",
  invalid_response: "risposta non valida",
  internal_error: "errore interno",
  low_confidence: "confidenza sotto soglia",
};

export function fallbackText(reason: string | null | undefined): string {
  if (!reason) return "motivo sconosciuto";
  return FALLBACK_TEXT[reason] ?? reason;
}

export const BREAKER_TEXT: Record<DecisionClientStats["breaker"]["state"], string> = {
  closed: "Chiuso (normale)",
  open: "Aperto (si usa l'euristica)",
  half_open: "Mezzo aperto (prossima chiamata = prova)",
};

export function percent(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? `${Math.round(value * 100)}%` : "—";
}

export function millis(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? `${Math.round(value)} ms` : "—";
}

/** Coppie «a→b» ordinate per frequenza (le più frequenti prima), al massimo `limit`. */
export function topPairs(map: Record<string, number> | undefined, limit = 5): [string, number][] {
  return Object.entries(map ?? {}).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, limit);
}
