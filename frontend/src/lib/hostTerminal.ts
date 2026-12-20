/**
 * JARVIS 2.2 — Fase 8.5: logica pura del Terminale Host (comandi sul Windows reale via SSH).
 * Nessuna rete e nessun React. La classificazione del rischio arriva dal backend: qui si decide solo COME mostrarla.
 */
import type { ActionState, ApprovalInfo } from "@/lib/agui";

export const HOST_TOOL = "host_terminal_run";

export function isHostTool(tool: string | undefined | null): boolean {
  return tool === HOST_TOOL;
}

export type HostRisk = "green" | "yellow" | "red";

function rec(v: unknown): Record<string, unknown> {
  return v !== null && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
}

function riskOf(v: unknown): HostRisk | null {
  return v === "green" || v === "yellow" || v === "red" ? v : null;
}

/** Il comando mostra «PC Windows» se lo dice l'azione/approvazione stessa (mai per deduzione dal solo nome). */
export function isHostApproval(approval: Pick<ApprovalInfo, "tool" | "details"> | null | undefined): boolean {
  if (!approval) return false;
  return isHostTool(approval.tool) || rec(approval.details).host === true;
}

export interface ApprovalView {
  host: boolean;
  risk: HostRisk | null;
  /** Rosso: pulsante di pericolo, nessuna scelta «per tutta la chat». */
  danger: boolean;
  /** Etichetta del tipo di comando offerto per «per tutta la chat», o null se non salvabile. */
  rememberLabel: string | null;
  rememberKind: string | null;
  banner: string | null;
  approveLabel: string;
  /** Nota sotto i pulsanti. */
  note: string | null;
}

const KIND_LABELS: Record<string, string> = {
  git_write: "git add / commit",
  git: "comandi git che modificano",
  docker_compose: "docker compose",
  docker: "comandi docker che modificano",
  mkdir: "creazione di cartelle",
  copy: "copia di file",
  npm_build: "npm run build",
  npm: "comandi npm",
  script: "esecuzione di script locali",
  python_script: "esecuzione di script Python locali",
  powershell_script: "esecuzione di script PowerShell locali",
};

/** Nome leggibile del «tipo di comando»; per un tipo sconosciuto mostra il valore grezzo (mai vuoto). */
export function rememberKindLabel(kind: string): string {
  if (kind.startsWith("script:")) return `lo script ${kind.slice("script:".length)}`;
  return KIND_LABELS[kind] ?? kind;
}

export function approvalView(approval: Pick<ApprovalInfo, "tool" | "details" | "summary"> | null | undefined): ApprovalView {
  const details = rec(approval?.details);
  const host = isHostApproval(approval);
  const risk = host ? riskOf(details.risk_level) : null;
  const kind = typeof details.remember_kind === "string" && details.remember_kind ? details.remember_kind : null;
  const danger = risk === "red";
  // Il rosso non è mai salvabile, anche se il backend (per errore) offrisse un tipo.
  const rememberKind = host && !danger ? kind : null;
  let banner: string | null = null;
  if (host) {
    banner =
      risk === "red"
        ? "ATTENZIONE: comando potenzialmente distruttivo sul tuo Windows reale (non nella sandbox)."
        : "Questo comando gira sul tuo Windows reale (non nella sandbox).";
  }
  return {
    host,
    risk,
    danger,
    rememberKind,
    rememberLabel: rememberKind ? rememberKindLabel(rememberKind) : null,
    banner,
    approveLabel: danger ? "Conferma ed esegui" : rememberKind ? "Approva questa volta" : "Approva",
    note: danger ? "Conferma singola: questo tipo di comando non può essere ricordato per la chat." : null,
  };
}

export const RISK_TEXT: Record<HostRisk, string> = {
  green: "Lettura",
  yellow: "Modifica",
  red: "Distruttivo",
};

export interface HostRunInfo {
  risk: HostRisk | null;
  /** «Auto» = verde senza domande; «Approvato» = una volta; «Per la chat» = permesso per tutta la chat. */
  approval: string | null;
  warnings: string[];
}

/** Dati di un'azione host ricavati dal risultato; `null` se l'azione non è dell'host. */
export function hostRunInfo(action: Pick<ActionState, "tool" | "result">): HostRunInfo | null {
  const r = rec(action.result);
  if (!isHostTool(action.tool) && r.host !== true) return null;
  const risk = riskOf(rec(r.risk).level);
  const ap = rec(r.approval);
  let approval: string | null = null;
  if (typeof ap.id === "string" && ap.id) {
    approval = ap.scope === "chat" ? "Approvato per la chat" : ap.approved_by === "grant" ? "Permesso della chat" : "Approvato da te";
  } else if (risk === "green") {
    approval = "Automatico (sola lettura)";
  }
  const warnings: string[] = [];
  if (r.orphan_risk === true) warnings.push("Non è stato possibile confermare che il processo sia stato fermato: controlla Gestione attività.");
  if (r.aborted === true) warnings.push("Esecuzione interrotta (Kill Switch o arresto).");
  if (r.overflow === true) warnings.push("Output troppo grande: il comando è stato interrotto.");
  if (r.timed_out === true) warnings.push("Tempo scaduto: il comando è stato fermato.");
  return { risk, approval, warnings };
}
