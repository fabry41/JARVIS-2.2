/**
 * JARVIS 2.2 — API Client
 * Tutti i metodi per comunicare col backend FastAPI.
 * Il token JWT viene letto dallo store Zustand tramite getToken().
 */
import { hydrateMessages } from "@/lib/activity";
import type { DecisionStats, DecisionTestResult } from "@/lib/decision";
import { createSseParser } from "@/lib/sse";
import type {
  ChatDocumentsResponse,
  ChatSession,
  ChatSessionDetail,
  ChatSessionUpdate,
  CompletionRequest,
  DiagnosticsResponse,
  DocumentItem,
  ExternalToolsStatus,
  IngestionEvent,
  KillSwitchName,
  MemoryCompactResponse,
  SessionMemory,
  SessionMemoryResponse,
  TerminalStatus,
  TokenResponse,
  ToolAuditEvent,
  ToolsPolicy,
  ChatSearchHit,
  HostCheckResult,
  HostGrants,
  HostSelftestResult,
  HostStatus,
  UploadMeta,
  UploadOptions,
  UserMemoryContextPreview,
  UserMemoryConflictMode,
  UserMemoryCreateResult,
  UserMemoryItem,
  UserMemoryList,
} from "@/types";

// Iniettata dall'esterno (store Zustand) per evitare import circolari
let _getToken: () => string | null = () => null;
export function setTokenProvider(fn: () => string | null) {
  _getToken = fn;
}

/**
 * Indirizzo del backend. L'URL scelto in fase di build (di solito http://localhost:8000) vale solo sul PC dove gira Docker:
 * da un altro dispositivo (telefono in Tailscale o in LAN) «localhost» è il dispositivo stesso. Se la pagina è aperta da un
 * altro host, si usa quell'host con la porta del backend configurata.
 */
export function apiBase(): string {
  const configured = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
  if (typeof window === "undefined") return configured;
  try {
    const url = new URL(configured);
    const here = window.location.hostname;
    const local = ["localhost", "127.0.0.1", "[::1]", "::1"];
    if (local.includes(url.hostname) && here && !local.includes(here)) {
      // Pagina in HTTPS (Tailscale, per le notifiche): il backend va chiamato in HTTPS, altrimenti il browser blocca la richiesta
      // (contenuto misto). `tailscale serve` espone il backend sulla porta HTTPS 8443 (configurabile con NEXT_PUBLIC_API_HTTPS_PORT).
      if (window.location.protocol === "https:") return `https://${here}:${process.env.NEXT_PUBLIC_API_HTTPS_PORT || "8443"}`;
      return `${window.location.protocol}//${here}:${url.port || (url.protocol === "https:" ? "443" : "80")}`;
    }
  } catch {
    /* URL non valido: si usa com'è */
  }
  return configured;
}

function baseUrl(): string {
  return apiBase();
}

async function request<T>(
  path: string,
  init: RequestInit = {},
  authenticated = true
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(init.headers as Record<string, string> | undefined),
  };
  if (authenticated) {
    const token = _getToken();
    if (token) headers["Authorization"] = `Bearer ${token}`;
  }
  const res = await fetch(`${baseUrl()}${path}`, { ...init, headers });

  // Token scaduto o non valido: pulisce lo store e forza il re-login
  // Non farlo per /auth/refresh (lo gestisce page.tsx direttamente)
  if (res.status === 401 && authenticated && !path.includes("/auth/refresh")) {
    if (typeof window !== "undefined") {
      localStorage.clear();
      window.location.reload();
    }
    throw new ApiError(401, "Sessione scaduta. Effettua nuovamente il login.");
  }

  if (!res.ok) {
    const body = await res.json().catch(() => ({ message: res.statusText }));
    throw new ApiError(res.status, errorText(body, res.statusText), body);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

/** `request` per i moduli che hanno le proprie chiamate (es. il grafo della conoscenza), senza duplicare auth e gestione errori. */
export const apiRequest = request;

/** Testo d'errore di una risposta del backend: `message` (formato JARVIS) oppure `detail` (formato FastAPI). */
export function errorText(body: unknown, fallback: string): string {
  if (body && typeof body === "object") {
    const b = body as { message?: unknown; detail?: unknown };
    if (typeof b.message === "string" && b.message) return b.message;
    if (typeof b.detail === "string" && b.detail) return b.detail;
    if (b.detail && typeof b.detail === "object" && !Array.isArray(b.detail) && typeof (b.detail as { message?: unknown }).message === "string") return (b.detail as { message: string }).message;
    if (Array.isArray(b.detail)) {
      const parts = b.detail
        .map((d) => (d && typeof d === "object" && typeof (d as { msg?: unknown }).msg === "string" ? (d as { msg: string }).msg : ""))
        .filter(Boolean);
      if (parts.length) return parts.join("; ");
    }
  }
  return fallback;
}

/** Scarica un file generato (richiede il token, quindi niente link diretto): → Blob. 404 = scaduto o non tuo. */
export async function apiFetchFile(fileId: string): Promise<Blob> {
  const token = _getToken();
  const res = await fetch(`${baseUrl()}/files/${encodeURIComponent(fileId)}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (res.status === 401) {
    if (typeof window !== "undefined") {
      localStorage.clear();
      window.location.reload();
    }
    throw new ApiError(401, "Sessione scaduta. Effettua nuovamente il login.");
  }
  if (res.status === 404) throw new ApiError(404, "File scaduto o non più disponibile.");
  if (!res.ok) throw new ApiError(res.status, "Impossibile scaricare il file.");
  return res.blob();
}

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
    /** Corpo JSON della risposta d'errore (es. `code` e `conflicts_with` della memoria), se c'era. */
    public readonly body?: unknown
  ) {
    super(message);
    this.name = "ApiError";
  }
}

// --- Auth ---
export async function apiLogin(
  username: string,
  password: string
): Promise<TokenResponse> {
  return request<TokenResponse>(
    "/auth/login",
    { method: "POST", body: JSON.stringify({ username, password }) },
    false
  );
}

export async function apiRefreshToken(): Promise<TokenResponse> {
  return request<TokenResponse>("/auth/refresh", { method: "POST" });
}

// --- Health / Diagnostics ---
export async function apiDiagnostics(): Promise<DiagnosticsResponse> {
  return request<DiagnosticsResponse>("/diagnostics");
}

// --- Gemini Decision 1 (Fase 10) ---
export async function apiDecisionStats(): Promise<DecisionStats> {
  return request<DecisionStats>("/router/decision");
}

/** Una chiamata vera a Decision 1 con una frase fissa (nessun dato dell'utente). */
export async function apiDecisionTest(): Promise<DecisionTestResult> {
  return request<DecisionTestResult>("/router/decision/test", { method: "POST" });
}

/** L'utente ha cambiato a mano la rotta dopo una decisione automatica (segnale di verità per valutare il modello). */
export async function apiRouteCorrection(body: {
  auto_route: string;
  manual_route: string;
  engine_source?: string;
  message?: string;
  chat_id?: string;
}): Promise<void> {
  await request<{ recorded: boolean }>("/router/corrections", { method: "POST", body: JSON.stringify(body) });
}

// --- Chats ---
export async function apiListChats(): Promise<ChatSession[]> {
  return request<ChatSession[]>("/chats");
}

export async function apiSearchChats(query: string, signal?: AbortSignal, limit = 30): Promise<ChatSearchHit[]> {
  const params = new URLSearchParams({ q: query, limit: String(limit) });
  return request<ChatSearchHit[]>(`/chats/search?${params.toString()}`, { signal });
}

export async function apiGetChat(chatId: string): Promise<ChatSessionDetail> {
  const detail = await request<ChatSessionDetail>(`/chats/${chatId}`);
  return { ...detail, messages: hydrateMessages(detail.messages) };
}

/** Elimina i messaggi dalla posizione `keep` in poi (modifica/rigenera). 409 se la cronologia lato server non coincide. */
export async function apiTruncateChat(chatId: string, body: { keep: number; expect_role?: string; expect_content?: string }): Promise<{ kept: number; deleted: number }> {
  return request<{ kept: number; deleted: number }>(`/chats/${chatId}/truncate`, { method: "POST", body: JSON.stringify(body) });
}

export async function apiUpdateChat(
  chatId: string,
  update: ChatSessionUpdate
): Promise<ChatSession> {
  return request<ChatSession>(`/chats/${chatId}`, {
    method: "PUT",
    body: JSON.stringify(update),
  });
}

export async function apiDeleteChat(chatId: string): Promise<void> {
  return request<void>(`/chats/${chatId}`, { method: "DELETE" });
}

// --- Chat Completions (SSE) ---
export function apiStreamCompletion(
  body: CompletionRequest,
  token: string,
  onChunk: (text: string) => void,
  onSessionReady: (chatId: string) => void,
  onDone: () => void,
  onError: (err: Error) => void,
  signal: AbortSignal,
  onReasoning?: (text: string) => void,
  /** Altri eventi del backend (documents_skipped, no_relevant_documents, documents_unavailable, sources…). */
  onEvent?: (event: Record<string, unknown> & { event: string }) => void
): void {
  fetch(`${baseUrl()}/chat/completions`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(body),
    signal,
  })
    .then(async (res) => {
      if (!res.ok || !res.body) {
        const msg = await res.json().catch(() => ({ message: res.statusText }));
        throw new ApiError(res.status, msg.message);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const line of lines) {
          if (!line.startsWith("data: ")) continue;
          const data = line.slice(6).trim();
          if (data === "[DONE]") {
            onDone();
            return;
          }
          try {
            const parsed = JSON.parse(data);
            if (parsed.event === "session_ready" && parsed.chat_id) {
              onSessionReady(parsed.chat_id);
              continue;
            }
            if (parsed.event === "stopped") {
              onDone();
              return;
            }
            // Ragionamento dei modelli "reasoning": evento a parte, mai mescolato alla risposta.
            if (parsed.event === "reasoning" && typeof parsed.content === "string") {
              if (parsed.content) onReasoning?.(parsed.content);
              continue;
            }
            // Eventi della ricerca nei documenti: li gestisce chi chiama; qui non sono mai testo.
            if (typeof parsed.event === "string") {
              onEvent?.(parsed);
              continue;
            }
            const content: string =
              parsed?.choices?.[0]?.delta?.content ?? "";
            if (content) onChunk(content);
          } catch {
            // chunk non-JSON, ignora
          }
        }
      }
      onDone();
    })
    .catch((err: Error) => {
      if (err.name === "AbortError") {
        onDone();
      } else {
        onError(err);
      }
    });
}

// --- Chat automatica (router + agente AG-UI) ---
export interface AutoChatBody {
  message: string;
  chat_id?: string;
  model?: string;
  system_prompt?: string;
  images?: string[];
  search_all?: boolean;
  doc_filters?: { doc_ids: string[] };
  graph_sources?: string[];
  search_all_graphs?: boolean;
  full_document_auto?: boolean;
  force_route?: string;
}

export type SseEvent = Record<string, unknown>;

/**
 * Stream di `/chat/auto`. Ogni riga `data:` JSON arriva a `onEvent` (compresi i chunk `choices` del percorso
 * classico); `[DONE]` o la fine del flusso chiamano `onDone` UNA sola volta. Un abort volontario è una chiusura normale.
 */
export function apiStreamAuto(
  body: AutoChatBody,
  token: string,
  onEvent: (event: SseEvent) => void,
  onDone: () => void,
  onError: (err: Error) => void,
  signal: AbortSignal
): void {
  let finished = false;
  const done = () => {
    if (finished) return;
    finished = true;
    onDone();
  };
  fetch(`${baseUrl()}/chat/auto`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify(body),
    signal,
  })
    .then(async (res) => {
      if (!res.ok || !res.body) {
        const msg = await res.json().catch(() => ({ message: res.statusText }));
        throw new ApiError(res.status, errorText(msg, res.statusText));
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      const parser = createSseParser((data) => {
        if (finished) return;
        if (data === "[DONE]") {
          done();
          return;
        }
        try {
          const parsed = JSON.parse(data);
          if (parsed && typeof parsed === "object") onEvent(parsed as SseEvent);
        } catch {
          // riga non-JSON: ignorata
        }
      });
      while (!finished) {
        const { done: eof, value } = await reader.read();
        if (eof) break;
        parser.push(decoder.decode(value, { stream: true }));
      }
      parser.push(decoder.decode());
      parser.flush();
      done();
    })
    .catch((err: Error) => {
      if (err.name === "AbortError") done();
      else if (!finished) {
        finished = true;
        onError(err);
      }
    });
}

/** Esecuzione dell'agente ancora viva nel backend (Blocco 11.2). */
export interface AgentRunInfo {
  run_id: string;
  chat_id: string;
  attached: number;
  last_seq: number;
  waiting_approval: boolean;
}

export async function apiAgentRuns(): Promise<AgentRunInfo[]> {
  const data = await request<{ runs?: AgentRunInfo[] }>("/agent/runs");
  return Array.isArray(data.runs) ? data.runs : [];
}

/**
 * Riattacca lo stream di un'esecuzione già avviata (iPhone tornato in primo piano): rilegge gli eventi con `seq > after`, poi segue
 * quelli nuovi. Stessa semantica di `apiStreamAuto`: `onDone` UNA volta alla chiusura (anche per abort volontario).
 */
export function apiStreamRunEvents(
  runId: string,
  after: number,
  token: string,
  onEvent: (event: SseEvent) => void,
  onDone: () => void,
  onError: (err: Error) => void,
  signal: AbortSignal
): void {
  let finished = false;
  const done = () => {
    if (finished) return;
    finished = true;
    onDone();
  };
  fetch(`${baseUrl()}/agent/runs/${encodeURIComponent(runId)}/events?after=${Math.max(0, Math.floor(after))}`, {
    headers: { Authorization: `Bearer ${token}` },
    signal,
  })
    .then(async (res) => {
      if (!res.ok || !res.body) {
        const msg = await res.json().catch(() => ({ message: res.statusText }));
        throw new ApiError(res.status, errorText(msg, res.statusText));
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      const parser = createSseParser((data) => {
        if (finished || data === "[DONE]") return;
        try {
          const parsed = JSON.parse(data);
          if (parsed && typeof parsed === "object") onEvent(parsed as SseEvent);
        } catch {
          // riga non-JSON: ignorata
        }
      });
      while (!finished) {
        const { done: eof, value } = await reader.read();
        if (eof) break;
        parser.push(decoder.decode(value, { stream: true }));
      }
      parser.push(decoder.decode());
      parser.flush();
      done();
    })
    .catch((err: Error) => {
      if (err.name === "AbortError") done();
      else if (!finished) {
        finished = true;
        onError(err);
      }
    });
}

export async function apiAgentStop(chatId: string): Promise<void> {
  return request<void>("/agent/stop", { method: "POST", body: JSON.stringify({ chat_id: chatId }) });
}

/** Decisione dell'utente su una richiesta di approvazione (`approve=false` = rifiuta). */
export async function apiDecideApproval(
  approvalId: string,
  approve: boolean,
  note?: string,
  scope: "once" | "chat" = "once"
): Promise<void> {
  await request<unknown>(`/tools/approvals/${encodeURIComponent(approvalId)}`, {
    method: "POST",
    body: JSON.stringify({ approve, ...(note ? { note } : {}), ...(scope === "chat" ? { scope } : {}) }),
  });
}

// --- Documenti (Fase 2) ---
export async function apiListDocuments(): Promise<DocumentItem[]> {
  return request<DocumentItem[]>("/documents");
}

/** File del workspace indicizzati (Studio): si possono scegliere nella chat come i documenti. */
export async function apiListWorkspaceDocuments(): Promise<DocumentItem[]> {
  return request<DocumentItem[]>("/documents?source=workspace");
}

export async function apiDeleteDocument(docId: string): Promise<void> {
  return request<void>(`/documents/${docId}`, { method: "DELETE" });
}

/** Accoda la reindicizzazione dei documenti "stale" (avviene in background: si segue con la lista). */
export async function apiReindexStale(): Promise<{ queued: number; document_ids: string[] }> {
  return request<{ queued: number; document_ids: string[] }>("/documents/reindex", { method: "POST" });
}

/** Legge uno stream SSE di eventi JSON `data: {...}` fino alla chiusura. */
async function readSseEvents<T>(res: Response, onEvent: (event: T) => void): Promise<void> {
  if (!res.body) return;
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() ?? "";
    for (const line of lines) {
      if (!line.startsWith("data: ")) continue;
      try {
        onEvent(JSON.parse(line.slice(6).trim()) as T);
      } catch {
        /* riga non-JSON, ignora */
      }
    }
  }
}

async function ingestionRequest<T = IngestionEvent>(
  path: string,
  init: RequestInit,
  onEvent: (event: T) => void
): Promise<void> {
  const token = _getToken();
  const headers: Record<string, string> = { ...(init.headers as Record<string, string> | undefined) };
  if (token) headers["Authorization"] = `Bearer ${token}`;
  const res = await fetch(`${baseUrl()}${path}`, { ...init, headers });
  if (res.status === 401) {
    if (typeof window !== "undefined") {
      localStorage.clear();
      window.location.reload();
    }
    throw new ApiError(401, "Sessione scaduta. Effettua nuovamente il login.");
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({ message: res.statusText }));
    throw new ApiError(res.status, body.message ?? body.detail ?? res.statusText);
  }
  await readSseEvents(res, onEvent);
}

/**
 * Carica un PDF (multipart) e ne segue l'ingestione. Il browser imposta da solo il Content-Type con il
 * boundary: non va impostato a mano. Errori HTTP (409 duplicato, 413 troppo grande, 415 non PDF, 422…)
 * diventano ApiError con il messaggio del backend.
 */
export async function apiUploadDocument(
  file: File,
  meta: UploadMeta,
  onEvent: (event: IngestionEvent) => void,
  signal?: AbortSignal,
  options: UploadOptions = {}
): Promise<void> {
  const form = new FormData();
  form.append("file", file);
  form.append("doc_type", meta.doc_type);
  for (const key of ["corso", "professore", "anno", "argomento"] as const) {
    const value = meta[key]?.trim();
    if (value) form.append(key, value);
  }
  if (options.vision) {
    // Lettura con il modello di visione (cloud): il backend la esegue solo con il consenso esplicito.
    form.append("consent", "true");
    form.append("scope", options.scope ?? "auto");
    return ingestionRequest("/upload/vision", { method: "POST", body: form, signal }, onEvent);
  }
  return ingestionRequest("/upload", { method: "POST", body: form, signal }, onEvent);
}

/** Rielabora un documento dal PDF originale (stessi eventi dell'upload). */
export async function apiReindexDocument(
  docId: string,
  onEvent: (event: IngestionEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  return ingestionRequest(`/documents/${docId}/reindex`, { method: "POST", signal }, onEvent);
}

// --- Memoria di sessione (Inspector) ---
export async function apiGetChatMemory(chatId: string): Promise<SessionMemoryResponse> {
  return request<SessionMemoryResponse>(`/chats/${chatId}/memory`);
}

export async function apiUpdateChatMemory(chatId: string, memory: SessionMemory): Promise<SessionMemoryResponse> {
  return request<SessionMemoryResponse>(`/chats/${chatId}/memory`, { method: "PUT", body: JSON.stringify({ memory }) });
}

/** Aggiorna subito la memoria con i messaggi non ancora assorbiti (stesso lavoro del compattatore automatico). */
export async function apiCompactChatMemory(chatId: string): Promise<MemoryCompactResponse> {
  return request<MemoryCompactResponse>(`/chats/${chatId}/memory/compact`, { method: "POST" });
}

// --- Documenti scelti per una chat ---
export async function apiGetChatDocuments(chatId: string): Promise<ChatDocumentsResponse> {
  return request<ChatDocumentsResponse>(`/chats/${chatId}/documents`);
}

export async function apiSetChatDocuments(chatId: string, docIds: string[]): Promise<ChatDocumentsResponse> {
  return request<ChatDocumentsResponse>(`/chats/${chatId}/documents`, {
    method: "PUT",
    body: JSON.stringify({ doc_ids: docIds }),
  });
}

// --- Chat Stop ---
export async function apiStopChat(chatId: string): Promise<void> {
  return request<void>("/chat/stop", {
    method: "POST",
    body: JSON.stringify({ chat_id: chatId }),
  });
}

// --- Models ---
export async function apiGetModels(): Promise<{ id: string; object: string }[]> {
  try {
    const data = await request<{ object: string; data: { id: string; object: string }[] }>(
      "/chat/models"
    );
    return data.data ?? [];
  } catch {
    return [
      { id: "auto", object: "model" },
      { id: "jarvis-worker", object: "model" },
    ];
  }
}

// --- WebSocket Logs ---
export function createLogsWebSocket(
  token: string,
  onMessage: (payload: { level: string; logger: string; message: string; ts: number }) => void,
  onClose: () => void
): WebSocket {
  const wsBase = apiBase().replace(/^http/, "ws");
  const ws = new WebSocket(`${wsBase}/ws/logs?token=${token}`);
  ws.onmessage = (ev) => {
    try {
      onMessage(JSON.parse(ev.data));
    } catch {
      /* noop */
    }
  };
  ws.onclose = onClose;
  return ws;
}

/**
 * Immagine (PNG) di una pagina del documento, per la fonte visiva. `null` se per quella pagina non esiste
 * (404: documenti testuali, pagine non salvate). L'endpoint richiede il token, quindi non si può usare un <img src>.
 */
export async function apiGetPageImage(docId: string, page: number, signal?: AbortSignal): Promise<Blob | null> {
  const headers: Record<string, string> = {};
  const token = _getToken();
  if (token) headers["Authorization"] = `Bearer ${token}`;
  const res = await fetch(`${baseUrl()}/documents/${encodeURIComponent(docId)}/pages/${page}`, { headers, signal });
  if (res.status === 404) return null;
  if (!res.ok) throw new ApiError(res.status, "Immagine della pagina non disponibile.");
  return await res.blob();
}


// --- Strumenti agentici (Fase 5): policy, kill switch, allowlist, sandbox ---
export async function apiToolsPolicy(): Promise<ToolsPolicy> {
  return request<ToolsPolicy>("/tools/policy");
}

/** `true` = categoria BLOCCATA. I campi omessi restano invariati. Restituisce la policy aggiornata. */
export async function apiSetKillSwitches(changes: Partial<Record<KillSwitchName, boolean>>): Promise<ToolsPolicy> {
  return request<ToolsPolicy>("/tools/kill-switches", { method: "PUT", body: JSON.stringify(changes) });
}

export async function apiAllowlistAdd(path: string): Promise<ToolsPolicy> {
  return request<ToolsPolicy>("/tools/allowlist", { method: "POST", body: JSON.stringify({ path }) });
}

export async function apiAllowlistRemove(path: string): Promise<ToolsPolicy> {
  return request<ToolsPolicy>(`/tools/allowlist?path=${encodeURIComponent(path)}`, { method: "DELETE" });
}

export async function apiTerminalStatus(): Promise<TerminalStatus> {
  return request<TerminalStatus>("/tools/terminal/status");
}

export async function apiExternalStatus(): Promise<ExternalToolsStatus> {
  return request<ExternalToolsStatus>("/tools/external/status");
}

export async function apiExternalRefresh(): Promise<ExternalToolsStatus> {
  return request<ExternalToolsStatus>("/tools/external/refresh", { method: "POST" });
}

// --- Terminale host Windows (Fase 8) ---
export async function apiHostStatus(): Promise<HostStatus> {
  return request<HostStatus>("/tools/host/status");
}

export async function apiHostCheck(): Promise<HostCheckResult> {
  return request<HostCheckResult>("/tools/host/check", { method: "POST" });
}

export async function apiHostSelftest(): Promise<HostSelftestResult> {
  return request<HostSelftestResult>("/tools/host/selftest", { method: "POST" });
}

export async function apiHostGrants(): Promise<HostGrants> {
  const data = await request<{ grants: HostGrants }>("/tools/host/grants");
  return data.grants ?? {};
}

/** Senza argomenti revoca tutti i permessi; con `chatId` quelli di una chat; con `kind` solo quella famiglia. */
export async function apiHostGrantsRevoke(chatId?: string, kind?: string): Promise<number> {
  const qs = new URLSearchParams();
  if (chatId) qs.set("chat_id", chatId);
  if (kind) qs.set("kind", kind);
  const suffix = qs.toString();
  const data = await request<{ revoked: number }>(`/tools/host/grants${suffix ? `?${suffix}` : ""}`, { method: "DELETE" });
  return data.revoked ?? 0;
}

export async function apiToolsAudit(limit = 30): Promise<ToolAuditEvent[]> {
  const data = await request<{ events: ToolAuditEvent[] }>(`/tools/audit?limit=${limit}`);
  return data.events;
}

// --- Memoria operativa dell'utente (Fase 6) ---
export async function apiListUserMemory(
  params: { category?: string; status?: string; q?: string } = {}
): Promise<UserMemoryList> {
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) if (value) qs.set(key, value);
  const suffix = qs.toString();
  return request<UserMemoryList>(`/memory${suffix ? `?${suffix}` : ""}`);
}

export async function apiCreateUserMemory(body: {
  category: string;
  content: string;
  topic: string | null;
  on_conflict?: UserMemoryConflictMode;
}): Promise<UserMemoryCreateResult> {
  return request<UserMemoryCreateResult>("/memory", { method: "POST", body: JSON.stringify(body) });
}

export async function apiUpdateUserMemory(
  id: string,
  body: { category?: string; content?: string; topic?: string | null; on_conflict?: UserMemoryConflictMode }
): Promise<UserMemoryItem> {
  return request<UserMemoryItem>(`/memory/${id}`, { method: "PUT", body: JSON.stringify(body) });
}

export async function apiDeleteUserMemory(id: string): Promise<void> {
  return request<void>(`/memory/${id}`, { method: "DELETE" });
}

export async function apiApproveUserMemory(id: string): Promise<UserMemoryItem> {
  return request<UserMemoryItem>(`/memory/${id}/approve`, { method: "POST" });
}

export async function apiRejectUserMemory(id: string): Promise<UserMemoryItem> {
  return request<UserMemoryItem>(`/memory/${id}/reject`, { method: "POST" });
}

export async function apiUserMemoryContext(): Promise<UserMemoryContextPreview> {
  return request<UserMemoryContextPreview>("/memory/context");
}


// ---------------------------------------------------------------------------
// Notifiche push (Blocco 11.3)
// ---------------------------------------------------------------------------
export interface PushStatus {
  enabled: boolean;
  background: boolean;
  devices: { endpoint: string; label: string; created_at: string; last_ok_at: string | null }[];
}

export async function apiPushPublicKey(): Promise<string> {
  return (await request<{ public_key: string }>("/push/public-key")).public_key;
}

export function apiPushStatus(): Promise<PushStatus> {
  return request<PushStatus>("/push/status");
}

export function apiPushSubscribe(body: { endpoint: string; p256dh: string; auth: string; label: string }): Promise<{ subscribed: boolean }> {
  return request("/push/subscribe", { method: "POST", body: JSON.stringify(body) });
}

export function apiPushUnsubscribe(endpoint: string): Promise<{ removed: number }> {
  return request("/push/unsubscribe", { method: "POST", body: JSON.stringify({ endpoint }) });
}

export function apiPushTest(): Promise<{ delivered: number; hint?: string }> {
  return request("/push/test", { method: "POST" });
}


// ---------------------------------------------------------------------------
// Strumenti salvati dall'agente (Blocco 11.4)
// ---------------------------------------------------------------------------
export interface SavedToolInfo {
  id: string;
  name: string;
  kind: "sandbox" | "host" | "recipe";
  description: string;
  language: string | null;
  body: string;
  enabled: boolean;
  use_count: number;
  created_at: string | null;
  last_used_at: string | null;
}

export function apiSavedTools(): Promise<{ tools: SavedToolInfo[]; max: number }> {
  return request("/saved-tools");
}

export function apiSavedToolEnable(id: string, enabled: boolean): Promise<{ enabled: boolean }> {
  return request(`/saved-tools/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify({ enabled }) });
}

export function apiSavedToolDelete(id: string): Promise<{ deleted: boolean }> {
  return request(`/saved-tools/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export function apiSavedToolsDisableAll(): Promise<{ disabled: number }> {
  return request("/saved-tools/disable-all", { method: "POST" });
}

/** «Salva come strumento» da un comando appena eseguito: il clic è l'approvazione; il backend rifà tutti i controlli. */
export function apiSavedToolCreate(body: { chat_id: string; name: string; kind: "sandbox" | "host"; description: string; language: string | null; body: string }): Promise<{ saved: boolean; tool: SavedToolInfo }> {
  return request("/saved-tools", { method: "POST", body: JSON.stringify(body) });
}

// ---------------------------------------------------------------------------------------------------- audio (Fase 7.7)
export interface AudioSide { provider: string; available: boolean; configured?: boolean; cloud?: boolean; reason?: string }
export interface AudioStatus { enabled: boolean; stt: AudioSide; tts: AudioSide; limits: { max_audio_bytes: number; max_tts_chars: number; tts_formats: string[] } }

export function apiAudioStatus(): Promise<AudioStatus> {
  return request("/audio/status");
}

async function audioFetch(path: string, init: RequestInit): Promise<Response> {
  const token = _getToken();
  const res = await fetch(`${baseUrl()}${path}`, { ...init, headers: { ...(init.headers as Record<string, string> | undefined), ...(token ? { Authorization: `Bearer ${token}` } : {}) } });
  if (res.status === 401) {
    if (typeof window !== "undefined") { localStorage.clear(); window.location.reload(); }
    throw new ApiError(401, "Sessione scaduta. Effettua nuovamente il login.");
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new ApiError(res.status, errorText(body, "Operazione audio non riuscita."), body);
  }
  return res;
}

/** Voce → testo. `consent`: con un provider in cloud l'audio esce dalla macchina e serve il consenso esplicito. */
export async function apiTranscribe(audio: Blob, filename: string, consent: boolean, language = "it"): Promise<{ text: string }> {
  const form = new FormData();
  form.append("file", audio, filename);
  form.append("language", language);
  form.append("consent", consent ? "true" : "false");
  return (await audioFetch("/audio/transcriptions", { method: "POST", body: form })).json();
}

/** Testo → voce: restituisce i byte audio (mp3). */
export async function apiSpeech(text: string, consent: boolean, language = "it"): Promise<Blob> {
  const res = await audioFetch("/audio/speech", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, format: "mp3", language, consent }),
  });
  return res.blob();
}

// ---------------------------------------------------------------------------------------------- automazioni (Blocco 12.2)
export type AutomationSchedule = { type: "daily"; time: string; weekdays?: number[] } | { type: "interval"; minutes: number };
export interface AutomationInfo {
  id: string; name: string; kind: "prompt" | "saved_tool"; prompt: string | null; tool_name: string | null; model: string;
  trigger: "schedule" | "event"; schedule: AutomationSchedule | null; schedule_text: string; event: string | null; event_text: string;
  notify: "always" | "problems" | "never"; enabled: boolean; next_run_at: string | null; last_run_at: string | null;
  last_status: "completed" | "problem" | "failed" | "skipped" | null; last_chat_id: string | null; run_count: number;
}
export interface AutomationInput {
  name: string; kind: "prompt" | "saved_tool"; prompt: string | null; tool_name: string | null; model: string;
  trigger: "schedule" | "event"; schedule: AutomationSchedule | null; event: string | null; notify: "always" | "problems" | "never"; enabled: boolean;
}
export interface AutomationList { automations: AutomationInfo[]; max: number; enabled: boolean; events: Record<string, string>; min_interval_min: number; timezone: string }

export const apiAutomations = (): Promise<AutomationList> => request("/automations");
export const apiAutomationCreate = (b: AutomationInput): Promise<{ automation: AutomationInfo }> => request("/automations", { method: "POST", body: JSON.stringify(b) });
export const apiAutomationUpdate = (id: string, b: AutomationInput): Promise<{ automation: AutomationInfo }> => request(`/automations/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify(b) });
export const apiAutomationEnable = (id: string, enabled: boolean): Promise<{ enabled: boolean }> => request(`/automations/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify({ enabled }) });
export const apiAutomationRun = (id: string): Promise<{ started: boolean }> => request(`/automations/${encodeURIComponent(id)}/run`, { method: "POST" });
export const apiAutomationDelete = (id: string): Promise<{ deleted: boolean }> => request(`/automations/${encodeURIComponent(id)}`, { method: "DELETE" });
export const apiAutomationsDisableAll = (): Promise<{ disabled: number }> => request("/automations/disable-all", { method: "POST" });
