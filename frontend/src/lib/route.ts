/**
 * Rotta della risposta (router `/chat/auto`): scelta manuale nel composer ed etichetta sotto la risposta.
 * Il backend usa quattro percorsi: direct, rag, web, agent (con lo strumento `knowledge_search`: documenti e grafo).
 */
export type RouteChoice = "auto" | "direct" | "rag" | "agent" | "web";

export const ROUTE_CHOICES: { id: RouteChoice; label: string; hint: string }[] = [
  { id: "auto", label: "Auto", hint: "Sceglie JARVIS in base alla domanda" },
  { id: "direct", label: "Diretta", hint: "Risposta del modello, senza documenti né strumenti" },
  { id: "rag", label: "RAG", hint: "Cerca nei documenti scelti per la chat" },
  { id: "agent", label: "Grafo+Agente", hint: "Agente con grafo della conoscenza, file e terminale (con approvazione)" },
  { id: "web", label: "Web", hint: "Ricerca sul web e risposta con le fonti" },
];

const ROUTE_NAMES: Record<string, string> = {
  direct: "Diretta",
  rag: "RAG",
  agent: "Grafo+Agente",
  web: "Web",
};

const DEGRADED_TEXT: Record<string, string> = {
  knowledge_blocked: "Kill Switch «Conoscenza» attivo",
  web_unavailable: "ricerca web non disponibile",
  external_blocked: "Kill Switch «Esterno» attivo",
  agent_tools_blocked: "strumenti dell'agente bloccati",
  terminal_blocked: "Kill Switch «Terminale» attivo",
  host_terminal_blocked: "Kill Switch «Terminale Host» attivo",
  low_confidence: "confidenza troppo bassa",
  images_attached: "immagini allegate",
};

/** Rotta come la mostra la UI (anche per un valore sconosciuto: mai un'etichetta vuota). */
export function routeName(route: string): string {
  return ROUTE_NAMES[route] ?? (route || "—");
}

/** Dato che accompagna una risposta (solo client: il backend non lo salva con il messaggio). */
export interface MessageRoute {
  route: string;
  /** `forced` = scelta manuale; `auto` = decisa dal router (euristiche o spareggio del modello). */
  origin: "auto" | "manual";
  degradedReason?: string | null;
  /** Percorso che il router avrebbe voluto, se diverso da quello eseguito. */
  suggested?: string | null;
  /** Asse dati del router: da dove vengono i documenti e se l'agente cerca già prima del primo passo. */
  data?: RouteData;
  /** Grafo usato dalla risposta RAG (evento `graph_context`). */
  graph?: GraphUsage;
  /** Chi ha deciso davvero (Fase 10): Gemini Decision 1 o l'euristica di ripiego, con il motivo. Assente per scelte manuali. */
  engine?: EngineInfo;
}

/** Motore decisionale della rotta (backend: `RouteDecision.engine`). */
export interface EngineInfo {
  source: "decision" | "heuristic-fallback";
  /** Solo per il ripiego: perché non ha deciso il modello (codice del backend, vedi `fallbackText`). */
  reason: string | null;
  /** Rotta proposta dal modello e sua confidenza (anche se il ripiego l'ha scartata per confidenza bassa). */
  modelRoute: string | null;
  modelConfidence: number | null;
  /** Rotta che avrebbe scelto l'euristica; `agree` = il modello e l'euristica concordavano (solo con source=decision). */
  heuristicRoute: string | null;
  agree: boolean | null;
  latencyMs: number | null;
}

export interface RouteData {
  documents: number;
  origin: "selected" | "named" | "corpus" | "none" | "graph_sources" | "all_graphs";
  /** Fonti del grafo scelte (file/cartelle di progetto) usate come perimetro. */
  sources: number;
  preRetrieval: boolean;
}

export interface GraphUsage {
  entities: number;
  relations: number;
  evidence: number;
}

/** Asse dati dall'evento `route_decided` (`decision.data`); null se assente o malformato. */
export function routeDataFrom(raw: unknown): RouteData | null {
  if (!raw || typeof raw !== "object") return null;
  const d = raw as { documents?: unknown; sources?: unknown; origin?: unknown; pre_retrieval?: unknown };
  const known = ["selected", "named", "corpus", "none", "graph_sources", "all_graphs"] as const;
  const origin = known.find((k) => k === d.origin) ?? null;
  if (!origin) return null;
  return {
    documents: Array.isArray(d.documents) ? d.documents.length : 0,
    sources: Array.isArray(d.sources) ? d.sources.length : 0,
    origin,
    preRetrieval: d.pre_retrieval === true,
  };
}

/** Evento SSE `graph_context` → dato mostrato sotto la risposta; null se il grafo non ha dato nulla. */
export function graphUsageFrom(ev: Record<string, unknown>): GraphUsage | null {
  const n = (v: unknown) => (typeof v === "number" && Number.isFinite(v) && v > 0 ? Math.floor(v) : 0);
  const entities = n(ev.entities);
  if (entities === 0) return null;
  return { entities, relations: n(ev.relations), evidence: n(ev.evidence) };
}

const ORIGIN_TEXT: Record<RouteData["origin"], string> = {
  selected: "documenti scelti per la chat",
  named: "documento citato nella domanda",
  corpus: "tutta la raccolta",
  none: "nessun documento",
  graph_sources: "fonti del grafo scelte",
  all_graphs: "tutti i grafi dei progetti",
};

/** Indicatori di trasparenza sotto la risposta: da dove sono venuti i dati e che cosa è stato usato. */
export function transparencyLabels(info: MessageRoute): string[] {
  const out: string[] = [];
  if (info.data && info.data.origin !== "none") {
    const n = info.data.origin === "graph_sources" ? info.data.sources : info.data.documents;
    out.push(`Dati: ${ORIGIN_TEXT[info.data.origin]}${n > 0 ? ` (${n})` : ""}`);
    if (info.data.sources > 0 && info.data.origin !== "graph_sources") out.push(`Fonti del grafo scelte (${info.data.sources})`);
  }
  if (info.data?.preRetrieval) out.push("Ricerca preventiva");
  if (info.graph) out.push(`Grafo usato (${info.graph.entities} entità)`);
  return out;
}

const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const str = (v: unknown): string | null => (typeof v === "string" && v ? v : null);

/** Motore dall'evento `route_decided` (`ev.engine`); null se assente o malformato. */
export function engineFrom(raw: unknown): EngineInfo | null {
  if (!raw || typeof raw !== "object") return null;
  const e = raw as Record<string, unknown>;
  if (e.source !== "decision" && e.source !== "heuristic-fallback") return null;
  return {
    source: e.source,
    reason: str(e.reason),
    modelRoute: str(e.model_route),
    modelConfidence: num(e.model_confidence),
    heuristicRoute: str(e.heuristic_route),
    agree: typeof e.agree === "boolean" ? e.agree : null,
    latencyMs: num(e.latency_ms),
  };
}

/** Etichetta del motore sotto la risposta: «Decision 1 · 0,99» oppure «Euristica · timeout». Null se non si applica (rotta manuale). */
export function engineBadge(info: MessageRoute): { text: string; title: string; fallback: boolean } | null {
  const e = info.engine;
  if (!e || info.origin === "manual") return null;
  if (e.source === "decision") {
    const conf = e.modelConfidence !== null ? ` · ${e.modelConfidence.toFixed(2).replace(".", ",")}` : "";
    const diff = e.agree === false && e.heuristicRoute ? ` L'euristica avrebbe scelto «${routeName(e.heuristicRoute)}».` : "";
    return { text: `Decision 1${conf}`, title: `Rotta decisa da Gemini Decision 1.${diff}`, fallback: false };
  }
  // «dati riservati»: il messaggio non è stato inviato a Google per tutela (resta così), ma NON si mostra nessuna etichetta:
  // l'utente l'ha chiesto più volte; il motivo resta visibile in Diagnostica.
  const why = fallbackLabel(e.reason);
  const proposed = e.modelRoute ? ` Il modello proponeva «${routeName(e.modelRoute)}».` : "";
  return { text: `Euristica · ${why}`, title: `Ha deciso l'euristica locale: ${why}.${proposed}`, fallback: true };
}

const FALLBACK_SHORT: Record<string, string> = {
  disabled: "Decision 1 spento",
  no_api_key: "chiave assente",
  breaker_open: "interruttore aperto",
  privacy_blocked: "dati riservati",
  empty_input: "messaggio vuoto",
  timeout: "timeout",
  network: "rete",
  rate_limited: "limite 429",
  auth: "chiave rifiutata",
  not_found: "modello non trovato",
  bad_request: "richiesta rifiutata",
  safety_block: "filtro di sicurezza",
  server_error: "errore 5xx",
  http_error: "risposta inattesa",
  invalid_response: "risposta non valida",
  internal_error: "errore interno",
  low_confidence: "confidenza bassa",
};

function fallbackLabel(reason: string | null): string {
  return reason ? FALLBACK_SHORT[reason] ?? reason : "motivo sconosciuto";
}

/** Costruisce il dato dall'evento `route_decided`. Restituisce null se l'evento non ha una rotta. */
export function messageRouteFrom(ev: Record<string, unknown>): MessageRoute | null {
  const route = typeof ev.route === "string" ? ev.route : "";
  if (!route) return null;
  const data = routeDataFrom(ev.data);
  const engine = engineFrom(ev.engine);
  return {
    route,
    origin: ev.source === "forced" ? "manual" : "auto",
    degradedReason: typeof ev.degraded_reason === "string" ? ev.degraded_reason : null,
    suggested: typeof ev.suggested === "string" && ev.suggested !== route ? ev.suggested : null,
    ...(data ? { data } : {}),
    ...(engine ? { engine } : {}),
  };
}

/** «Rotta: Grafo+Agente · auto»; se degradata: «Rotta: Diretta · auto (voleva Grafo+Agente: Kill Switch …)». */
export function routeLabel(info: MessageRoute): string {
  const base = `Rotta: ${routeName(info.route)} · ${info.origin === "manual" ? "manuale" : "auto"}`;
  if (!info.degradedReason) return base;
  const why = DEGRADED_TEXT[info.degradedReason] ?? info.degradedReason;
  return info.suggested ? `${base} (voleva ${routeName(info.suggested)}: ${why})` : `${base} (${why})`;
}

/** Valore da mandare come `force_route`: undefined per «Auto» (e per qualunque valore non valido). */
export function forceRouteFor(choice: RouteChoice | string | undefined): "direct" | "rag" | "agent" | "web" | undefined {
  return choice === "direct" || choice === "rag" || choice === "agent" || choice === "web" ? choice : undefined;
}

export function isRouteChoice(value: unknown): value is RouteChoice {
  return ROUTE_CHOICES.some((c) => c.id === value);
}

/** Le quattro rotte reali (il valore «auto» del selettore non è una rotta eseguita). */
export function isExecutedRoute(value: unknown): value is "direct" | "rag" | "agent" | "web" {
  return value === "direct" || value === "rag" || value === "agent" || value === "web";
}

/**
 * Correzione da registrare quando l'utente rigenera/modifica una risposta ottenuta in automatico scegliendo a mano
 * una rotta DIVERSA da quella eseguita. Null se non è una correzione (nessuna scelta manuale, stessa rotta, risposta già manuale).
 */
export function correctionFor(previous: MessageRoute | undefined, manualChoice: string | undefined): { auto_route: string; manual_route: string; engine_source?: string } | null {
  const manual = forceRouteFor(manualChoice);
  if (!previous || previous.origin !== "auto" || !manual || !isExecutedRoute(previous.route) || previous.route === manual) return null;
  return { auto_route: previous.route, manual_route: manual, ...(previous.engine ? { engine_source: previous.engine.source } : {}) };
}
