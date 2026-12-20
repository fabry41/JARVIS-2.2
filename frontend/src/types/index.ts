import type { RunState } from "@/lib/agui";
import type { MessageRoute } from "@/lib/route";

// ============================================================
// JARVIS 2.2 — Tipi TypeScript globali
// ============================================================

// --- Auth ---
export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
}

// --- Chat ---
export type MessageRole = "user" | "assistant" | "system" | "tool";

/** Passaggio citato in una risposta: `[n]` nel testo rimanda a questa fonte. */
export interface SourceRef {
  n: number;
  doc_id: string;
  filename: string;
  pagina: number;
  chunk_index: number;
  text: string;
  /** Coseno (0..1) tra domanda e passaggio; 0 per i passaggi letti per posizione. */
  similarity: number;
  /** Punteggio del reranker (0..1), se era attivo. */
  relevance?: number | null;
  /** Letto per posizione (inizio, fine, panoramica, data) invece che trovato per somiglianza. */
  by_position?: boolean;
}

export interface ChatMessage {
  id: string;
  role: MessageRole;
  content: string;
  created_at: string;
  /** Fonti dei documenti usate per questa risposta (salvate dal backend con il messaggio). */
  sources?: SourceRef[] | null;
  /** Ragionamento del modello (solo client: non è salvato nel database). */
  reasoning?: string;
  /** Immagini allegate al messaggio dell'utente (data-URI JPEG), mostrate al modello insieme alla domanda. */
  images?: string[] | null;
  /** Rotta con cui è stata prodotta la risposta (solo client: non è salvata dal backend, sparisce ricaricando la chat). */
  route?: MessageRoute;
  /** Attività dell'agente di questa risposta (azioni, schede interattive…): ricostruita dal backend al caricamento o attaccata a fine risposta. */
  agent?: { run: RunState };
  /** Solo dal backend: rotta + eventi salvati. `hydrateMessages` li trasforma in `route`/`agent` e li toglie. */
  activity?: { route: Record<string, unknown> | null; events: Record<string, unknown>[]; truncated?: boolean } | null;
}

export interface ChatSession {
  id: string;
  title: string;
  is_pinned: boolean;
  created_at: string;
  updated_at: string;
  message_count: number;
}

/** Esito della ricerca: la chat, se c'è nel titolo e/o nei messaggi, con l'anteprima del messaggio più recente trovato. */
export interface ChatSearchHit {
  id: string;
  title: string;
  is_pinned: boolean;
  updated_at: string;
  title_match: boolean;
  match_count: number;
  snippet: string | null;
  snippet_role: string | null;
  message_id: string | null;
}

export interface ChatSessionDetail extends ChatSession {
  messages: ChatMessage[];
  /** Documenti scelti per la chat (vuota = la chat non cerca nei documenti). */
  doc_ids?: string[];
}

export interface ChatSessionUpdate {
  title?: string;
  is_pinned?: boolean;
}

// Messaggio in-flight (aggiunto localmente durante lo streaming)
export interface StreamingMessage {
  role: MessageRole;
  content: string;
  isStreaming: boolean;
  /** Ragionamento ricevuto finora (modelli "reasoning"), separato dalla risposta. */
  reasoning?: string;
  /** Fonti arrivate prima dei token (evento `sources`). */
  sources?: SourceRef[];
}

// --- Completions ---
export interface CompletionMessage {
  role: "system" | "user" | "assistant";
  content: string;
}

export interface CompletionRequest {
  chat_id?: string;
  model: string;
  messages: CompletionMessage[];
  stream: boolean;
  system_prompt?: string;
  /** Documenti da consultare in questa richiesta (battono la scelta salvata della chat). */
  doc_filters?: { doc_ids: string[] };
  /** Ricerca globale solo per questa richiesta. Se c'è, `doc_filters` NON va mandato (vincerebbe). */
  search_all?: boolean;
  /** Interruttore «documento intero automatico»: false = la domanda globale usa solo passaggi + analisi. */
  full_document_auto?: boolean;
  /** Immagini (data-URI) da mostrare al modello insieme all'ultimo messaggio dell'utente. */
  images?: string[];
}

/** Opzioni di invio di un messaggio: immagini da mostrare al modello e, se serve, un modello diverso da quello scelto. */
export interface SendOptions {
  images?: string[];
  model?: string;
}

// --- Documenti (Fase 2) ---
export const DOC_TYPES = ["appunti", "libro", "slide", "esercizi", "altro"] as const;
export type DocType = (typeof DOC_TYPES)[number];
export type DocStatus = "processing" | "indexed" | "ocr_error" | "corrupted" | "failed" | "stale";

export interface DocumentItem {
  id: string;
  filename: string;
  file_size: number;
  mime_type: string;
  doc_type: DocType;
  corso: string | null;
  professore: string | null;
  anno: string | null;
  argomento: string | null;
  status: DocStatus;
  status_detail: string | null;
  page_count: number;
  chunk_count: number;
  embedding_model: string | null;
  /** "vision" = letto dal modello di visione cloud (POST /upload/vision); assente nei documenti più vecchi. */
  ingest_mode?: "standard" | "vision";
  /** "workspace" = file del workspace indicizzato dallo Studio (si sceglie solo nel selettore della chat). */
  source_kind?: "workspace" | null;
  source_path?: string | null;
  created_at: string;
  /** Analisi del documento (tasto "Analizza"): il testo si legge a parte, qui solo se esiste. */
  has_analysis?: boolean;
  analysis_model?: string | null;
  analysis_at?: string | null;
}

/** Opzioni di caricamento: `vision` = leggi con il modello di visione cloud (l'utente ne ha dato il consenso). */
export interface UploadOptions {
  vision?: boolean;
  /** "auto" = solo le pagine povere di testo, "all" = tutte (solo PDF). */
  scope?: "auto" | "all";
}

/** Esito del caricamento di un file (vedi `useDocuments().uploadFiles`). */
export interface UploadOutcome {
  file: File;
  uploadId: string;
  /** Il documento è stato creato (potrebbe poi risultare non leggibile: guarda `docId` nello store). */
  ok: boolean;
  docId?: string;
  error?: string;
}

/** Metadati scelti dall'utente al caricamento (`corso` = "Materia" nell'interfaccia). */
export interface UploadMeta {
  doc_type: DocType;
  corso?: string;
  professore?: string;
  anno?: string;
  argomento?: string;
}

/** Eventi SSE di /upload e /documents/{id}/reindex. */
export type IngestionEvent =
  | { event: "document_created" | "reindex_started"; document: DocumentItem }
  | { event: "progress"; document_id: string; stage: string; message: string; percent: number }
  | { event: "done"; document_id: string; document: DocumentItem }
  | { event: "error"; document_id: string; status: string; message: string; document?: DocumentItem };

/** Testo della Mappa (L1) salvata sul documento (GET /documents/{id}/layers/L1). */
export interface DocumentAnalysis {
  document_id: string;
  analysis: string | null;
  model: string | null;
  analyzed_at: string | null;
  /** Pagine lette/saltate dalla Mappa; null = non registrata (Mappa generata prima della copertura). */
  coverage?: MapCoverage | null;
}

export interface MapCoverage {
  pages_total: number;
  pages_read: number;
  pages_skipped: number;
  skipped_ranges: string;
  chunks_read: number;
  chunks_total: number | null;
  truncated: boolean;
}

/** Caricamento in corso o fallito PRIMA che il documento esista nel database (dopo, vale `docProgress`). */
export interface UploadItem {
  id: string;
  filename: string;
  status: "queued" | "uploading" | "error";
  error?: string;
}

export interface ChatDocumentsResponse {
  chat_id: string;
  doc_ids: string[];
  documents: { id: string; filename: string; status: string }[];
  searching: boolean;
  removed_ids: string[];
}

/** Avviso sopra il composer sull'uso dei documenti nell'ultima risposta. */
export interface DocsNotice {
  kind: "skipped" | "no_relevant" | "unavailable" | "error" | "full_document" | "info";
  message: string;
}

// --- Memoria di sessione (scratchpad della chat) ---
export interface SessionMemory {
  obiettivo: string;
  decisioni: string[];
  vincoli: string[];
  fatti: string[];
  da_fare: string[];
}

export interface CompactionInfo {
  last_status: string | null;
  last_detail: string | null;
  last_at: string | null;
  consecutive_failures: number;
  pending_messages: number;
  every: number;
  enabled: boolean;
  healthy: boolean;
}

export interface SessionMemoryResponse {
  chat_id: string;
  memory: SessionMemory;
  size_chars: number;
  max_chars: number;
  compaction: CompactionInfo | null;
}

export interface MemoryCompactResponse extends SessionMemoryResponse {
  status: string;
  detail: string | null;
}

// --- Diagnostics ---
export interface HardwareStatus {
  ram_total_mb: number;
  ram_used_mb: number;
  ram_percent: number;
  cpu_percent: number;
}

export interface ServiceStatus {
  status: "ok" | "degraded" | "unreachable" | "error";
  http_status?: number;
  detail?: string;
}

export interface DiagnosticsResponse {
  status: "ok" | "degraded";
  environment: string;
  timestamp: string;
  hardware: HardwareStatus;
  database: { status: string; detail?: string };
  services: {
    qdrant: ServiceStatus;
    searxng: ServiceStatus;
    omniroute: ServiceStatus;
  };
}

// --- Settings (persistite in localStorage) ---
export interface JarvisSettings {
  omnirouteUrl: string;
  omnirouteApiKey: string;
  systemPrompt: string;
  selectedModel: string;
  onboardingCompleted: boolean;
  /** Per le domande sull'intero documento, se entra nel contesto lo legge tutto il modello della chat. */
  fullDocumentAuto: boolean;
  /** Router automatico + agente (`/chat/auto`). Assente/true = attivo; false = solo la chat classica. */
  agentMode?: boolean;
}

export const DEFAULT_SETTINGS: JarvisSettings = {
  omnirouteUrl: "http://localhost:11500",
  omnirouteApiKey: "",
  systemPrompt:
    "Sei JARVIS, un assistente IA personale avanzato. Rispondi in modo preciso, conciso e utile.",
  selectedModel: "auto",
  onboardingCompleted: false,
  fullDocumentAuto: true,
};

// --- UI helpers ---
export type TabDiagnostics = "settings" | "diagnostics" | "backup";
export type NavView = "chat" | "documents" | "projects" | "study" | "memory" | "diagnostics";

// --- Strumenti agentici (Fase 5, Blocco 5.6): policy, kill switch, allowlist, sandbox ---
/** Categorie con kill switch. Sul backend `true` = BLOCCATA (fail-closed). */
export type KillSwitchName = "host_terminal" | "terminal" | "filesystem" | "external" | "knowledge";

export interface ToolsAllowedRoot {
  path: string; // percorso come lo vede il backend (nel container Docker)
  /** Percorso come lo vede il PC (se WORKSPACE_PATH_MAP è impostata). */
  display?: string | null;
  added_at: string;
  /** ok = utilizzabile · missing = la cartella non esiste più · changed = un componente è diventato un symlink */
  status: "ok" | "missing" | "changed";
}

export interface ToolsPolicy {
  kill_switches: Record<KillSwitchName, boolean>;
  allowlist: ToolsAllowedRoot[];
  limits: {
    fs_max_read_bytes: number;
    fs_max_list_entries: number;
    tool_timeout_s: number;
    rate_limit_per_min: number;
  };
}

/** Stato del collegamento all'host Windows (GET /tools/host/status): senza login SSH, solo file, DNS e porta. */
export interface HostProblem {
  code: string;
  severity: "error" | "warn" | string;
  message: string;
}

export interface HostStatus {
  configured: boolean;
  host: string;
  port: number;
  user: string | null;
  known_hosts_name: string | null;
  key: {
    path: string;
    exists: boolean;
    readable: boolean;
    encrypted: boolean | null;
    algorithm: string | null;
    fingerprint: string | null;
    world_readable: boolean;
    passphrase_configured: boolean;
  };
  known_hosts: { path: string; exists: boolean; entries: number };
  dns: { checked: boolean; ok: boolean | null; addresses: string[] };
  tcp: { checked: boolean; ok: boolean | null; latency_ms: number | null };
  problems: HostProblem[];
  ready: boolean;
  blocked: boolean;
}

export interface HostCheckResult {
  ok: boolean;
  server_version: string | null;
  host_key_fingerprint: string | null;
  latency_ms: number;
}

export interface HostSelftestCheck {
  name: string;
  ok: boolean;
  detail: string;
  duration_ms: number;
}

export interface HostSelftestResult {
  ok: boolean;
  checks: HostSelftestCheck[];
}

/** Tipi di comando approvati «per tutta la chat» sul terminale host: chat_id → famiglie. */
export type HostGrants = Record<string, string[]>;

export interface TerminalStatus {
  work_dir: string;
  active_runs: number;
  zombies: number;
  blocked: boolean;
  ready: boolean;
  require_uid_drop: boolean;
  require_net_isolation: boolean;
  sessions: { session: string; bytes: number }[];
  capabilities: { uid_drop?: boolean; seccomp_net?: boolean; [key: string]: unknown };
  limits: Record<string, number>;
}

export interface ExternalToolsStatus {
  configured: boolean;
  blocked: boolean;
  url: string;
  has_api_key: boolean;
  allowlist: string[];
  available: string[];
  missing: string[];
  catalog_loaded: boolean;
  last_error: string | null;
}

export interface ToolAuditEvent {
  id: string;
  ts: string;
  tool: string;
  outcome: string; // ok | denied | error | invalid | blocked | rate_limited | timeout | started | pending_approval …
  actor: string;
  origin: string;
  code?: string | null;
  message?: string | null;
  duration_ms?: number | null;
  chat_id?: string | null;
}

// ---------------------------------------------------------------------------
// Memoria operativa dell'utente (Fase 6) — database separato users_memory.db
// (da non confondere con `SessionMemory`: lo scratchpad di UNA conversazione)
// ---------------------------------------------------------------------------
export const USER_MEMORY_CATEGORIES = ["profilo", "progetti", "studio"] as const;
export type UserMemoryCategory = (typeof USER_MEMORY_CATEGORIES)[number];
export type UserMemoryStatus = "active" | "pending" | "rejected";
export type UserMemorySource = "manual" | "reflection";
/** Cosa fare se la voce ne contraddice un'altra: chiedere (409), sostituire quella esistente o tenerle entrambe. */
export type UserMemoryConflictMode = "ask" | "replace" | "keep_both";

export interface UserMemoryItem {
  id: string;
  category: UserMemoryCategory;
  content: string;
  topic: string | null;
  status: UserMemoryStatus;
  source: UserMemorySource;
  /** Solo per le proposte dedotte: quanto è sicuro il modello (0-1), perché l'ha dedotta e da quale chat. */
  confidence: number | null;
  evidence: string | null;
  source_chat_id: string | null;
  /** Proposta sostitutiva: se approvata elimina la voce attiva `supersedes_id` (il cui testo è `supersedes_content`). */
  supersedes_id: string | null;
  supersedes_content: string | null;
  created_at: string;
  updated_at: string;
}

export interface UserMemoryCounts {
  active: number;
  pending: number;
}

export interface UserMemoryList {
  items: UserMemoryItem[];
  counts: Record<UserMemoryCategory, UserMemoryCounts>;
  pending_total: number;
  max_items: number;
  max_item_chars: number;
}

export type UserMemoryOutcome = "created" | "updated" | "replaced" | "restored";
export interface UserMemoryCreateResult extends UserMemoryItem {
  outcome: UserMemoryOutcome;
}

export interface UserMemoryInput {
  category: UserMemoryCategory;
  content: string;
  topic: string | null;
}

/** Anteprima di ciò che il modello riceve: il blocco di memoria nel prompt di sistema (solo voci attive). */
export interface UserMemoryContextPreview {
  enabled: boolean;
  shown: number;
  omitted: number;
  chars: number;
  max_chars: number;
  text: string;
}
