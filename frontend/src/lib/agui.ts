/**
 * JARVIS 2.2 — Motore AG-UI (frontend).
 *
 * Tutta la logica è in funzioni PURE (nessun React, nessuna rete): `applyAguiEvent` porta lo stato di un'esecuzione
 * dell'agente da un evento SSE al successivo; gli helper derivano ciò che la UI mostra (fase, loop, errori).
 * Così ogni regola si verifica con un test unitario, senza montare componenti.
 */

// ---------------------------------------------------------------------------------------------- tipi

export type ApprovalStatus = "pending" | "approved" | "rejected" | "expired" | "cancelled";

export interface ApprovalInfo {
  id: string;
  tool: string;
  summary: string;
  reasons: string[];
  details: Record<string, unknown>;
  actor?: string;
  chat_id?: string | null;
  status: ApprovalStatus;
  created_at?: string;
  expires_at?: string | null;
  decided_by?: string | null;
  decided_at?: string | null;
  note?: string | null;
}

export type ActionStatus =
  | "proposed"
  | "awaiting_approval"
  | "running"
  | "success"
  | "failed"
  | "rejected"
  | "expired"
  | "cancelled";

export const TERMINAL_ACTION_STATUSES: readonly ActionStatus[] = ["success", "failed", "rejected", "expired", "cancelled"];

export function isActionFinal(status: ActionStatus): boolean {
  return TERMINAL_ACTION_STATUSES.includes(status);
}

export interface ActionState {
  id: string;
  step: number;
  tool: string;
  category: string;
  arguments: Record<string, unknown>;
  mayRequireApproval: boolean;
  /** Ricerca fatta dal sistema prima del primo passo dell'agente (Retrieve-Then-Act), non scelta dal modello. */
  preRetrieval?: boolean;
  status: ActionStatus;
  approval?: ApprovalInfo;
  durationMs?: number;
  auditId?: string | null;
  result?: unknown;
  error?: { code: string; message: string; recoverable: boolean };
  /** Output del terminale ricevuto mentre l'azione gira (`action_output`). Il `result` finale lo sostituisce. */
  live?: LiveOutput;
}

export interface LiveOutput {
  stdout: string;
  stderr: string;
  /** Il backend ha smesso di inviare frammenti (tetto raggiunto): il testo completo arriva col risultato. */
  truncated: boolean;
}

/** Tetto per flusso dell'output in diretta tenuto in memoria nel browser (si conserva la CODA: gli errori stanno in fondo). */
export const LIVE_MAX_CHARS = 200_000;

export interface StepState {
  step: number;
  reasoning: string;
  /** Testo in arrivo token per token (provvisorio: lo sostituisce l'evento `message`/`thought`). */
  text: string;
  thought?: string;
  message?: string;
}

export type RunStatus = "running" | "completed" | "max_steps" | "failed" | "stopped";

export type PlanStepStatus = "pending" | "in_progress" | "done" | "failed" | "skipped";

export const PLAN_STEP_STATUSES: readonly PlanStepStatus[] = ["pending", "in_progress", "done", "failed", "skipped"];
/** Tetto di sicurezza alle voci del piano mostrate (il backend ne accetta al massimo 10). */
export const PLAN_MAX_STEPS = 12;

export interface PlanStepState {
  title: string;
  status: PlanStepStatus;
}

/** Piano di lavoro registrato dal modello (`plan`): ogni evento porta il piano COMPLETO, non un delta. */
export interface PlanState {
  revision: number;
  steps: PlanStepState[];
  /** Perché il piano è cambiato (solo dalla revisione 2 in poi). */
  reason?: string;
}

export interface RunWarning {
  code: string;
  message: string;
}

export interface RunErrorInfo {
  code: string;
  message: string;
}

export interface RunFinish {
  status: Exclude<RunStatus, "running">;
  steps: number;
  toolCalls: number;
  durationMs: number;
  /** Solo con `max_steps`: `max_attempts` = troppi tentativi falliti di seguito (non passi esauriti). */
  reason?: string;
}

/** Artefatto interattivo (quiz/flashcard) arrivato con l'evento `artifact` (Blocco 7.6). Il contenuto va convalidato con `parseArtifact`. */
export interface ArtifactState {
  actionId: string;
  kind: string;
  artifact: unknown;
}

/** File o immagine creati dall'agente (evento `file`, Fase 9.12): si scaricano con GET /files/{id}. */
export interface GeneratedFile {
  id: string;
  name: string;
  mime: string;
  size: number;
  kind: "file" | "image";
  created: number;
  expires: number;
}

export interface FileState {
  actionId: string;
  file: GeneratedFile;
}

export interface RunState {
  runId: string;
  chatId: string | null;
  model: string;
  maxSteps: number;
  tools: string[];
  mode?: string;
  status: RunStatus;
  steps: StepState[];
  actions: ActionState[];
  artifacts: ArtifactState[];
  files: FileState[];
  plan?: PlanState;
  warnings: RunWarning[];
  error?: RunErrorInfo;
  finish?: RunFinish;
  lastSeq: number;
}

/** Forma minima di un evento AG-UI ricevuto dal backend. */
export interface AguiEvent {
  event: string;
  run_id?: string;
  chat_id?: string;
  seq?: number;
  ts?: string;
  [key: string]: unknown;
}

// ----------------------------------------------------------------------------------------- utilità

function str(v: unknown, fallback = ""): string {
  return typeof v === "string" ? v : fallback;
}

function num(v: unknown, fallback = 0): number {
  return typeof v === "number" && Number.isFinite(v) ? v : fallback;
}

function obj(v: unknown): Record<string, unknown> {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
}

function parseApproval(v: unknown): ApprovalInfo | undefined {
  const a = obj(v);
  const id = str(a.id);
  if (!id) return undefined;
  const status = str(a.status, "pending") as ApprovalStatus;
  return {
    id,
    tool: str(a.tool),
    summary: str(a.summary),
    reasons: Array.isArray(a.reasons) ? a.reasons.filter((r): r is string => typeof r === "string") : [],
    details: obj(a.details),
    actor: typeof a.actor === "string" ? a.actor : undefined,
    chat_id: typeof a.chat_id === "string" ? a.chat_id : null,
    status,
    created_at: typeof a.created_at === "string" ? a.created_at : undefined,
    expires_at: typeof a.expires_at === "string" ? a.expires_at : null,
    decided_by: typeof a.decided_by === "string" ? a.decided_by : null,
    decided_at: typeof a.decided_at === "string" ? a.decided_at : null,
    note: typeof a.note === "string" ? a.note : null,
  };
}

/** Piano da un evento `plan`; null se non contiene nemmeno una voce valida. Tollerante: stato sconosciuto → «pending». */
function parsePlan(ev: AguiEvent): PlanState | null {
  const raw = Array.isArray(ev.steps) ? ev.steps : [];
  const steps: PlanStepState[] = [];
  for (const item of raw) {
    const o = obj(item);
    const title = str(o.title).trim();
    if (!title) continue;
    const status = PLAN_STEP_STATUSES.includes(o.status as PlanStepStatus) ? (o.status as PlanStepStatus) : "pending";
    steps.push({ title, status });
    if (steps.length >= PLAN_MAX_STEPS) break;
  }
  if (steps.length === 0) return null;
  const reason = str(ev.reason).trim();
  return { revision: Math.max(1, num(ev.revision, 1)), steps, ...(reason ? { reason } : {}) };
}

/** Voci concluse (fatte o saltate di proposito) sul totale: «2 / 4». */
export function planProgress(plan: PlanState | undefined): { done: number; total: number } | null {
  if (!plan || plan.steps.length === 0) return null;
  return { done: plan.steps.filter((p) => p.status === "done" || p.status === "skipped").length, total: plan.steps.length };
}

function withStep(steps: StepState[], step: number, patch: (s: StepState) => StepState): StepState[] {
  const idx = steps.findIndex((s) => s.step === step);
  if (idx === -1) {
    const created = patch({ step, reasoning: "", text: "" });
    return [...steps, created].sort((a, b) => a.step - b.step);
  }
  const next = steps.slice();
  next[idx] = patch(steps[idx]);
  return next;
}

function withAction(actions: ActionState[], id: string, patch: (a: ActionState) => ActionState): ActionState[] {
  const idx = actions.findIndex((a) => a.id === id);
  if (idx === -1) return actions; // evento per un'azione mai proposta: si ignora, non si inventa
  const next = actions.slice();
  next[idx] = patch(actions[idx]);
  return next;
}

// --------------------------------------------------------------------------------------- reducer

export function newRun(ev: AguiEvent): RunState {
  return {
    runId: str(ev.run_id),
    chatId: typeof ev.chat_id === "string" ? ev.chat_id : null,
    model: str(ev.model),
    maxSteps: num(ev.max_steps),
    tools: Array.isArray(ev.tools) ? ev.tools.map((t) => (typeof t === "string" ? t : str(obj(t).name))).filter(Boolean) : [],
    mode: typeof ev.mode === "string" ? ev.mode : undefined,
    status: "running",
    steps: [],
    actions: [],
    artifacts: [],
    files: [],
    warnings: [],
    lastSeq: typeof ev.seq === "number" ? ev.seq : 0,
  };
}

/**
 * Applica un evento AG-UI allo stato. Non muta mai l'input.
 * - `run_started` apre una nuova esecuzione (ignorando quella precedente);
 * - gli altri eventi si applicano solo se `run_id` coincide e `seq` è nuovo (duplicati/ritardatari scartati);
 * - un'azione in stato finale non torna indietro (es. un `action_running` tardivo non riapre un'azione già conclusa).
 */
export function applyAguiEvent(state: RunState | null, ev: AguiEvent): RunState | null {
  if (ev.event === "run_started") return newRun(ev);
  if (!state) return state;
  if (ev.run_id && state.runId && ev.run_id !== state.runId) return state;
  if (typeof ev.seq === "number") {
    if (ev.seq <= state.lastSeq) return state;
    state = { ...state, lastSeq: ev.seq };
  }
  const step = num(ev.step, 0);

  switch (ev.event) {
    case "reasoning_delta":
      return { ...state, steps: withStep(state.steps, step, (s) => ({ ...s, reasoning: s.reasoning + str(ev.content) })) };
    case "reasoning":
      return { ...state, steps: withStep(state.steps, step, (s) => ({ ...s, reasoning: str(ev.content) })) };
    case "text_delta":
      return { ...state, steps: withStep(state.steps, step, (s) => ({ ...s, text: s.text + str(ev.content) })) };
    case "text_reset":
      return { ...state, steps: withStep(state.steps, step, (s) => ({ ...s, text: "" })) };
    case "thought":
      return { ...state, steps: withStep(state.steps, step, (s) => ({ ...s, thought: str(ev.content), text: "" })) };
    case "message":
      return { ...state, steps: withStep(state.steps, step, (s) => ({ ...s, message: str(ev.content), text: "" })) };

    case "action_proposed": {
      const id = str(ev.action_id);
      if (!id || state.actions.some((a) => a.id === id)) return state;
      const action: ActionState = {
        id,
        step,
        tool: str(ev.tool),
        category: str(ev.category),
        arguments: obj(ev.arguments),
        mayRequireApproval: ev.may_require_approval === true,
        ...(ev.pre_retrieval === true ? { preRetrieval: true } : {}),
        status: "proposed",
      };
      return { ...state, actions: [...state.actions, action] };
    }
    case "action_running":
      return {
        ...state,
        actions: withAction(state.actions, str(ev.action_id), (a) => (isActionFinal(a.status) ? a : { ...a, status: "running" })),
      };
    case "human_approval_required": {
      const approval = parseApproval(ev.approval);
      return {
        ...state,
        actions: withAction(state.actions, str(ev.action_id), (a) =>
          isActionFinal(a.status) ? a : { ...a, status: "awaiting_approval", approval }
        ),
      };
    }
    case "approval_resolved": {
      const approval = parseApproval(ev.approval);
      return {
        ...state,
        actions: withAction(state.actions, str(ev.action_id), (a) => {
          if (isActionFinal(a.status)) return { ...a, approval: approval ?? a.approval };
          const decided = approval?.status;
          if (decided === "approved") return { ...a, status: "running", approval };
          if (decided === "rejected" || decided === "expired" || decided === "cancelled") {
            return { ...a, status: decided, approval };
          }
          return { ...a, approval: approval ?? a.approval };
        }),
      };
    }
    case "action_output": {
      const stream = ev.stream === "stderr" ? "stderr" : "stdout";
      const content = str(ev.content);
      return {
        ...state,
        actions: withAction(state.actions, str(ev.action_id), (a) => {
          if (isActionFinal(a.status) || a.status === "awaiting_approval") return a; // fuori tempo: il risultato finale è completo
          const live: LiveOutput = a.live ?? { stdout: "", stderr: "", truncated: false };
          const joined = live[stream] + content;
          return {
            ...a,
            status: "running",
            live: {
              ...live,
              [stream]: joined.length > LIVE_MAX_CHARS ? joined.slice(joined.length - LIVE_MAX_CHARS) : joined,
              truncated: live.truncated || ev.truncated === true,
            },
          };
        }),
      };
    }
    case "action_success":
      return {
        ...state,
        actions: withAction(state.actions, str(ev.action_id), (a) =>
          a.status === "rejected" || a.status === "expired" || a.status === "cancelled"
            ? a
            : { ...a, status: "success", durationMs: num(ev.duration_ms), auditId: typeof ev.audit_id === "string" ? ev.audit_id : null, result: ev.result }
        ),
      };
    case "action_failed":
      return {
        ...state,
        actions: withAction(state.actions, str(ev.action_id), (a) => {
          const error = { code: str(ev.code, "error"), message: str(ev.message), recoverable: ev.recoverable === true };
          const common = {
            durationMs: num(ev.duration_ms),
            auditId: typeof ev.audit_id === "string" ? ev.audit_id : null,
            result: ev.result,
            error,
          };
          // Rifiutata/scaduta/annullata dall'utente: resta com'è (è già lo stato più preciso), si aggiunge solo l'errore.
          if (a.status === "rejected" || a.status === "expired" || a.status === "cancelled") return { ...a, error };
          return { ...a, ...common, status: "failed" };
        }),
      };

    case "plan": {
      const plan = parsePlan(ev);
      if (!plan) return state;
      if (state.plan && plan.revision < state.plan.revision) return state; // revisione più vecchia arrivata in ritardo
      return { ...state, plan };
    }

    case "artifact": {
      const artifact = obj(ev.artifact);
      if (Object.keys(artifact).length === 0) return state;
      const actionId = str(ev.action_id);
      const rest = state.artifacts.filter((a) => a.actionId !== actionId || !actionId);
      return { ...state, artifacts: [...rest, { actionId, kind: str(ev.kind, str(artifact.type)), artifact }] };
    }

    case "file": {
      const f = obj(ev.file);
      const id = str(f.id);
      if (!id) return state;
      const file: GeneratedFile = {
        id, name: str(f.name, "file"), mime: str(f.mime), size: num(f.size),
        kind: f.kind === "image" ? "image" : "file", created: num(f.created), expires: num(f.expires),
      };
      const rest = (state.files ?? []).filter((x) => x.file.id !== id);
      return { ...state, files: [...rest, { actionId: str(ev.action_id), file }] };
    }

    case "warning":
      return { ...state, warnings: [...state.warnings, { code: str(ev.code), message: str(ev.message) }] };
    case "run_error":
      return { ...state, error: { code: str(ev.code, "error"), message: str(ev.message) } };
    case "run_finished": {
      const status = (["completed", "max_steps", "failed", "stopped"].includes(str(ev.status)) ? str(ev.status) : "failed") as RunFinish["status"];
      return {
        ...state,
        status,
        // Azioni rimaste a metà: l'esecuzione è finita, non possono più avanzare (niente spinner eterni).
        actions: state.actions.map((a) => (isActionFinal(a.status) ? a : { ...a, status: "cancelled" as const })),
        finish: {
          status, steps: num(ev.steps), toolCalls: num(ev.tool_calls), durationMs: num(ev.duration_ms),
          ...(typeof ev.reason === "string" && ev.reason ? { reason: ev.reason } : {}),
        },
      };
    }
    default:
      return state;
  }
}

// ------------------------------------------------------------------------------------ derivati UI

export type AgentPhase = "starting" | "reasoning" | "writing" | "running_tool" | "awaiting_approval" | "finished";

/** Cosa sta facendo l'agente adesso (guida l'Orb e l'etichetta di stato). */
export function currentPhase(run: RunState | null): AgentPhase {
  if (!run) return "starting";
  if (run.status !== "running") return "finished";
  if (run.actions.some((a) => a.status === "awaiting_approval")) return "awaiting_approval";
  if (run.actions.some((a) => a.status === "running")) return "running_tool";
  const last = run.steps[run.steps.length - 1];
  if (last && last.text && !last.message) return "writing";
  if (last && last.reasoning && !last.text) return "reasoning";
  if (run.actions.some((a) => a.status === "proposed")) return "running_tool";
  return run.steps.length === 0 && run.actions.length === 0 ? "starting" : "reasoning";
}

export function phaseLabel(run: RunState | null): string {
  const phase = currentPhase(run);
  if (phase === "awaiting_approval") return "In attesa della tua approvazione";
  if (phase === "running_tool") {
    const active = run?.actions.find((a) => a.status === "running") ?? run?.actions.find((a) => a.status === "proposed");
    return active ? `Eseguo ${toolLabel(active.tool)}` : "Eseguo un'azione";
  }
  if (phase === "writing") return "Scrivo la risposta";
  if (phase === "reasoning") return "Ragiono";
  if (phase === "finished") return "Completato";
  return "Mi preparo";
}

export function toolLabel(tool: string): string {
  if (tool === "host_terminal_run") return "Terminale host (Windows)";
  if (tool === "knowledge_gap") return "Scelta della fonte";
  if (tool === "saved_tool_list") return "Strumenti salvati";
  if (tool === "saved_tool_run") return "Strumento salvato";
  if (tool === "saved_tool_save") return "Salvataggio di uno strumento";
  return tool.replace(/[._:-]+/g, " ").trim() || tool;
}

/** Testo da mostrare come risposta: l'ultimo `message` canonico, altrimenti il testo provvisorio dell'ultimo passo. */
export function finalText(run: RunState | null): string {
  if (!run) return "";
  for (let i = run.steps.length - 1; i >= 0; i--) {
    if (run.steps[i].message) return run.steps[i].message as string;
  }
  const last = run.steps[run.steps.length - 1];
  return last && !last.thought ? last.text : "";
}

/** Testo provvisorio del passo in corso (token in arrivo), da mostrare nella bolla mentre si scrive. */
export function liveText(run: RunState | null): string {
  if (!run || run.status !== "running") return "";
  const last = run.steps[run.steps.length - 1];
  return last && !last.message ? last.text : "";
}

/** Richiesta speciale (10.4): i documenti non bastano, l'utente sceglie tra web e soli documenti. Non è un permesso di sicurezza. */
export const KNOWLEDGE_GAP_TOOL = "knowledge_gap";

export function isKnowledgeGap(action: ActionState): boolean {
  return action.tool === KNOWLEDGE_GAP_TOOL || action.approval?.tool === KNOWLEDGE_GAP_TOOL;
}

function pendingAll(run: RunState | null): ActionState[] {
  return run ? run.actions.filter((a) => a.status === "awaiting_approval" && a.approval?.status === "pending") : [];
}

/** Permessi di sicurezza in attesa (modale). Esclude la scelta «web o documenti», che ha la sua card nella chat. */
export function pendingApprovals(run: RunState | null): ActionState[] {
  return pendingAll(run).filter((a) => !isKnowledgeGap(a));
}

export function pendingKnowledgeGaps(run: RunState | null): ActionState[] {
  return pendingAll(run).filter(isKnowledgeGap);
}

export interface StruggleInfo {
  level: "none" | "correcting" | "loop";
  /** Fallimenti consecutivi (le azioni riuscite azzerano il conteggio). */
  consecutiveFailures: number;
  /** Quante volte compare la stessa chiamata (tool + argomenti) fra le azioni fallite. */
  repeatedCalls: number;
}

export const CORRECTING_AT = 2;
export const LOOP_AT = 3;

export const EXPLANATION_KEY = "human_explanation";

/**
 * Spiegazione in italiano semplice scritta dall'agente («Traduttore di sicurezza»). La si legge dalla richiesta di
 * approvazione o dagli argomenti dell'azione. ATTENZIONE: è testo del modello, non una verifica: la UI la presenta come
 * tale e mostra sempre anche il codice e gli avvisi calcolati dal sistema.
 */
export function explanationOf(action: ActionState): string | null {
  const fromApproval = action.approval?.details?.[EXPLANATION_KEY];
  const raw = typeof fromApproval === "string" && fromApproval.trim() ? fromApproval : action.arguments[EXPLANATION_KEY];
  return typeof raw === "string" && raw.trim() ? raw.trim() : null;
}

function argsKey(a: ActionState): string {
  const entries = Object.entries(a.arguments).filter(([k]) => k !== EXPLANATION_KEY).sort(([x], [y]) => (x < y ? -1 : x > y ? 1 : 0));
  return `${a.tool}:${JSON.stringify(entries)}`;
}

/**
 * Il modello sta faticando? Conta i fallimenti consecutivi (rifiuti dell'utente esclusi: non sono errori dell'agente)
 * e le chiamate identiche fallite. 2 fallimenti = «si sta correggendo»; 3 (o la stessa chiamata fallita 3 volte,
 * o il codice `repeated_call`/`loop_detected` dal backend) = «loop».
 */
export function detectStruggle(run: RunState | null): StruggleInfo {
  if (!run) return { level: "none", consecutiveFailures: 0, repeatedCalls: 0 };
  let consecutive = 0;
  for (let i = run.actions.length - 1; i >= 0; i--) {
    const a = run.actions[i];
    if (a.status === "failed") consecutive++;
    else if (a.status === "rejected" || a.status === "expired" || a.status === "cancelled") continue;
    else break;
  }
  const counts = new Map<string, number>();
  let repeated = 0;
  for (const a of run.actions) {
    if (a.status !== "failed") continue;
    const k = argsKey(a);
    const n = (counts.get(k) ?? 0) + 1;
    counts.set(k, n);
    repeated = Math.max(repeated, n);
  }
  const backendLoop =
    run.error?.code === "loop_detected" || run.actions.some((a) => a.error?.code === "repeated_call");
  let level: StruggleInfo["level"] = "none";
  if (consecutive >= LOOP_AT || repeated >= LOOP_AT || backendLoop) level = "loop";
  else if (consecutive >= CORRECTING_AT) level = "correcting";
  return { level, consecutiveFailures: consecutive, repeatedCalls: repeated };
}

const ERROR_TEXT: Record<string, string> = {
  loop_detected: "L'agente continua a ripetere la stessa chiamata senza risultato: l'ho fermato.",
  repeated_call: "L'agente ha ripetuto la stessa azione già fallita.",
  run_timeout: "L'esecuzione ha superato il tempo massimo.",
  llm_timeout: "Il modello non ha risposto in tempo.",
  omniroute_timeout: "OmniRoute non ha risposto in tempo.",
  omniroute_unreachable: "Non riesco a raggiungere OmniRoute.",
  omniroute_http_error: "OmniRoute ha restituito un errore.",
  omniroute_inband_error: "OmniRoute ha segnalato un errore (quota, costo o guardia di sicurezza).",
  omniroute_invalid_reply: "OmniRoute ha restituito una risposta non valida.",
  exit_nonzero: "Lo script è terminato con un errore.",
  timeout: "Lo script ha superato il tempo massimo ed è stato interrotto.",
  output_limit: "Lo script produceva troppo output ed è stato interrotto.",
  killed_by_signal: "Lo script è stato terminato da un segnale.",
  terminal_blocked: "Il terminale è bloccato dal Kill Switch.",
  host_terminal_blocked: "Il Terminale Host è bloccato dal Kill Switch.",
  command_forbidden: "Comando vietato: non viene mai eseguito sul tuo PC.",
  approval_rejected: "Hai rifiutato il comando.",
  approval_expired: "Approvazione scaduta: il comando non è stato eseguito.",
  approval_cancelled: "Approvazione annullata: il comando non è stato eseguito.",
  output_overflow: "Il comando produceva troppo output ed è stato interrotto.",
  no_exit_code: "Il comando è terminato senza un codice di uscita.",
  not_configured: "Il collegamento al PC Windows non è configurato.",
  timeout_too_long: "Il tempo massimo richiesto supera il limite consentito.",
  code_too_long: "Il comando è troppo lungo.",
  filesystem_blocked: "Il filesystem è bloccato dal Kill Switch.",
  external_blocked: "Gli strumenti esterni sono bloccati dal Kill Switch.",
  knowledge_blocked: "La ricerca nella conoscenza è bloccata dal Kill Switch.",
  knowledge_disabled: "Il grafo della conoscenza è disattivato nel backend.",
  tool_blocked: "Questo strumento è bloccato.",
  path_invalid: "Percorso non valido o fuori dalle cartelle consentite.",
  approval_required: "L'azione richiede la tua approvazione.",
  sandbox_unavailable: "La sandbox non è disponibile.",
  cancelled: "Esecuzione annullata.",
  stream_error: "Connessione con il backend interrotta.",
  invalid_model_output: "Il modello non è riuscito a scrivere una chiamata valida allo strumento.",
};

/** Messaggio leggibile per un codice d'errore del backend; se sconosciuto usa il testo del backend. */
export function errorMessage(code: string, fallback: string): string {
  return ERROR_TEXT[code] ?? (fallback || `Errore (${code})`);
}

export interface RunProblem {
  kind: "error" | "loop" | "max_steps" | "max_attempts";
  title: string;
  message: string;
  code?: string;
  /** Testo originale del backend quando aggiunge informazioni oltre al messaggio tradotto (es. l'ultima risposta del modello). */
  detail?: string;
}

/**
 * Il riquadro rosso: compare per `run_error`, per un loop di correzione e per i passi esauriti; mai per un'esecuzione
 * fermata dall'utente (stopped) né per un semplice «mi sto correggendo» (quello è un avviso a parte).
 */
export function runProblem(run: RunState | null): RunProblem | null {
  if (!run) return null;
  const s = detectStruggle(run);
  if (run.error) {
    const loop = run.error.code === "loop_detected";
    return {
      kind: loop ? "loop" : "error",
      title: loop ? "Loop di correzione" : "Errore dell'agente",
      message: errorMessage(run.error.code, run.error.message),
      code: run.error.code,
      ...(ERROR_TEXT[run.error.code] && run.error.message && run.error.message !== ERROR_TEXT[run.error.code]
        ? { detail: run.error.message }
        : {}),
    };
  }
  if (run.status === "stopped") return null;
  if (run.status === "max_steps" && run.finish?.reason === "max_attempts") {
    return {
      kind: "max_attempts",
      title: "Tentativi esauriti",
      message: "L'agente ha provato più volte a eseguire lo script senza riuscirci e si è fermato: nella sua risposta trovi cosa non ha funzionato.",
    };
  }
  if (s.level === "loop") {
    return {
      kind: "loop",
      title: "Loop di correzione",
      message:
        s.repeatedCalls >= 2
          ? "L'agente ha riprovato la stessa azione senza successo."
          : `L'agente ha sbagliato ${s.consecutiveFailures} azioni di fila senza riuscire a correggersi.`,
    };
  }
  if (run.status === "max_steps") {
    return { kind: "max_steps", title: "Passi esauriti", message: "L'agente ha raggiunto il numero massimo di passi senza completare il compito." };
  }
  if (run.status === "failed") {
    return { kind: "error", title: "Esecuzione fallita", message: "L'esecuzione dell'agente è terminata con un errore." };
  }
  return null;
}

// ----------------------------------------------------------------------------- risultato terminale

export interface TerminalOutput {
  stdout: string;
  stderr: string;
  exitCode: number | null;
  timedOut: boolean;
  stdoutTruncated: boolean;
  stderrTruncated: boolean;
}

/** Estrae stdout/stderr da `result` di un'azione (formato del sandbox). `null` se non è un risultato da terminale. */
export function terminalOutput(result: unknown): TerminalOutput | null {
  const r = obj(result);
  if (typeof r.stdout !== "string" && typeof r.stderr !== "string") return null;
  return {
    stdout: str(r.stdout),
    stderr: str(r.stderr),
    exitCode: typeof r.exit_code === "number" ? r.exit_code : null,
    timedOut: r.timed_out === true,
    // Il terminale host segnala un solo flag generico `truncated` (riguarda l'output).
    stdoutTruncated: r.stdout_truncated === true || r.truncated === true,
    stderrTruncated: r.stderr_truncated === true,
  };
}

/**
 * Cosa mostrare dell'output di un'azione: a azione conclusa il risultato definitivo (completo, con codice di uscita);
 * mentre gira, ciò che è arrivato finora in diretta (`live`, senza codice di uscita).
 */
export function actionOutput(action: ActionState): (TerminalOutput & { live: boolean }) | null {
  const final = terminalOutput(action.result);
  if (final) return { ...final, live: false };
  if (action.live && !isActionFinal(action.status)) {
    return {
      stdout: action.live.stdout,
      stderr: action.live.stderr,
      exitCode: null,
      timedOut: false,
      stdoutTruncated: action.live.truncated,
      stderrTruncated: false,
      live: true,
    };
  }
  return null;
}

/** Riassunto a una riga degli argomenti di un'azione (per la card chiusa). */
export function argsSummary(args: Record<string, unknown>, max = 90): string {
  const preferred = ["command", "cmd", "code", "script", "path", "query", "url"];
  const key = preferred.find((k) => typeof args[k] === "string" && args[k]) ?? Object.keys(args).find((k) => typeof args[k] === "string");
  let text = key ? String(args[key]) : JSON.stringify(args);
  text = text.replace(/\s+/g, " ").trim();
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

/**
 * Ricostruisce un'esecuzione da una lista di eventi salvati (cronologia). Se il salvataggio è avvenuto prima di `run_finished`
 * l'esecuzione risulta comunque conclusa («completed»): nessuno spinner eterno su una risposta vecchia. Null senza eventi utili.
 */
export function runFromEvents(events: AguiEvent[], chatId: string | null = null): RunState | null {
  let run: RunState | null = null;
  for (const ev of events) run = applyAguiEvent(run, ev);
  if (!run) return null;
  if (!run.chatId && chatId) run = { ...run, chatId };
  if (run.status === "running") run = applyAguiEvent(run, { event: "run_finished", status: "completed", run_id: run.runId });
  return run;
}
