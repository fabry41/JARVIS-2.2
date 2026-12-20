"use client";

import React, { useEffect, useRef, useState } from "react";
import { Monitor, Check, ChevronRight, CircleAlert, Clock, Loader2, ShieldQuestion, Ban } from "lucide-react";
import { cn } from "@/lib/utils";
import { RISK_TEXT, hostRunInfo, isHostTool } from "@/lib/hostTerminal";
import { EXPLANATION_KEY, actionOutput, argsSummary, errorMessage, explanationOf, toolLabel, type ActionState, type ActionStatus } from "@/lib/agui";

const STATUS_TEXT: Record<ActionStatus, string> = {
  proposed: "In coda",
  awaiting_approval: "In attesa di approvazione",
  running: "In esecuzione",
  success: "Riuscita",
  failed: "Fallita",
  rejected: "Rifiutata",
  expired: "Approvazione scaduta",
  cancelled: "Annullata",
};

function StatusIcon({ status }: { status: ActionStatus }) {
  const cls = "h-4 w-4 flex-shrink-0";
  if (status === "success") return <Check className={cn(cls, "text-status-ok")} aria-hidden />;
  if (status === "failed") return <CircleAlert className={cn(cls, "text-status-error")} aria-hidden />;
  if (status === "awaiting_approval") return <ShieldQuestion className={cn(cls, "text-status-warn")} aria-hidden />;
  if (status === "running") return <Loader2 className={cn(cls, "animate-spin text-accent-hover")} aria-hidden />;
  if (status === "rejected" || status === "expired" || status === "cancelled") return <Ban className={cn(cls, "text-text-muted")} aria-hidden />;
  return <Clock className={cn(cls, "text-text-muted")} aria-hidden />;
}

function Stream({ label, text, truncated, tone, live }: { label: "stdout" | "stderr"; text: string; truncated: boolean; tone: "plain" | "error"; live: boolean }) {
  const ref = useRef<HTMLPreElement>(null);
  // In diretta il riquadro segue l'ultima riga, a meno che l'utente sia risalito a leggere.
  const stick = useRef(true);
  useEffect(() => {
    const el = ref.current;
    if (el && live && stick.current) el.scrollTop = el.scrollHeight;
  }, [text, live]);
  return (
    <div data-testid={`action-${label}`}>
      <div className="mb-1 flex items-center gap-2 text-[11px] font-medium uppercase tracking-wide text-text-muted">
        {label}
        {live && <span className="inline-flex items-center gap-1 normal-case text-status-ok" data-testid={`live-${label}`}><span className="h-1.5 w-1.5 animate-pulse rounded-full bg-status-ok" />in diretta</span>}
        {truncated && <span className="rounded bg-status-warn/15 px-1.5 py-px normal-case text-status-warn">troncato</span>}
      </div>
      <pre
        ref={ref}
        onScroll={(e) => {
          const el = e.currentTarget;
          stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
        }}
        className={cn(
          "max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-black/30 p-2.5 font-mono text-xs leading-relaxed",
          tone === "error" ? "text-red-300" : "text-text-secondary"
        )}
      >
        {text}
      </pre>
    </div>
  );
}

function seconds(ms?: number): string {
  if (ms === undefined) return "";
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}

/**
 * Una azione dell'agente. Il corpo è un accordion: chiuso di default, ma si apre da solo quando l'azione fallisce
 * (così lo stderr si vede subito); se l'utente lo apre/chiude a mano vince la sua scelta.
 * Il terminale mostra stdout/stderr IN DIRETTA mentre l'azione gira (`action_output`); a fine azione compare il
 * risultato definitivo (completo, con codice di uscita) al posto dell'output provvisorio.
 */
export default function ActionCard({ action }: { action: ActionState }) {
  const [userOpen, setUserOpen] = useState<boolean | null>(null);
  const out = actionOutput(action);
  // Si apre da sola se fallisce (stderr subito visibile) o se sta già producendo output in diretta.
  // Una card aperta perché stava mostrando output in diretta non si richiude quando l'azione finisce.
  const sawLive = useRef(false);
  if (out?.live === true) sawLive.current = true;
  const open = userOpen ?? (action.status === "failed" || sawLive.current);
  const host = isHostTool(action.tool);
  const hostInfo = host ? hostRunInfo(action) : null;
  const explanation = explanationOf(action);
  const shownArgs = Object.fromEntries(Object.entries(action.arguments).filter(([k]) => k !== EXPLANATION_KEY));
  const hasArgs = Object.keys(shownArgs).length > 0;
  const bodyId = `action-body-${action.id}`;

  return (
    <div
      data-testid="action-card"
      data-status={action.status}
      data-environment={host ? "windows_host" : undefined}
      className={cn(
        "overflow-hidden rounded-lg border bg-surface-raised/60",
        host && "border-l-2 border-l-status-warn",
        action.status === "failed" ? "border-status-error/40" : action.status === "awaiting_approval" ? "border-status-warn/50" : "border-border"
      )}
    >
      <button
        type="button"
        onClick={() => setUserOpen(!open)}
        aria-expanded={open}
        aria-controls={bodyId}
        className="flex w-full items-center gap-2.5 px-3 py-2 text-left transition-colors duration-150 hover:bg-white/[0.03]"
      >
        <ChevronRight className={cn("h-3.5 w-3.5 flex-shrink-0 text-text-muted transition-transform duration-200 ease-out-strong", open && "rotate-90")} aria-hidden />
        <StatusIcon status={action.status} />
        <span className="flex min-w-0 flex-1 flex-col">
          <span className="flex items-center gap-1.5">
            <span className="truncate text-sm font-medium text-text-primary">{toolLabel(action.tool)}</span>
            {host && (
              <span data-testid="host-badge" className="inline-flex items-center gap-1 rounded-full border border-status-warn/40 bg-status-warn/10 px-1.5 py-0.5 text-2xs font-medium text-status-warn">
                <Monitor className="h-3 w-3" aria-hidden />
                Windows
              </span>
            )}
            {hostInfo?.risk && (
              <span data-testid="host-risk" className="rounded-full border border-white/10 px-1.5 py-0.5 text-2xs text-text-muted">
                {RISK_TEXT[hostInfo.risk]}
              </span>
            )}
          </span>
            {action.preRetrieval && (
              <span data-testid="pre-retrieval" title="Cercato da JARVIS prima del primo passo dell'agente" className="rounded-full border border-white/10 px-1.5 py-0.5 text-2xs text-text-muted">
                ricerca preventiva
              </span>
            )}
          {explanation ? (
            <span className="truncate text-xs text-text-secondary" data-testid="action-explanation">{explanation}</span>
          ) : (
            hasArgs && <span className="truncate font-mono text-xs text-text-muted">{argsSummary(action.arguments)}</span>
          )}
        </span>
        <span className="flex-shrink-0 text-xs text-text-muted">
          {STATUS_TEXT[action.status]}
          {action.durationMs !== undefined && ` · ${seconds(action.durationMs)}`}
        </span>
      </button>

      {open && (
        <div id={bodyId} className="space-y-3 border-t border-border px-3 py-3" data-testid="action-body">
          {hostInfo?.approval && (
            <p className="text-xs text-text-muted" data-testid="host-approval">
              Approvazione: {hostInfo.approval}
            </p>
          )}
          {hostInfo?.warnings.map((w) => (
            <p key={w} className="text-xs text-status-warn" data-testid="host-warning">
              {w}
            </p>
          ))}
          {action.status === "running" && !out && <p className="text-xs text-text-muted">In esecuzione… in attesa di output.</p>}
          {action.status === "proposed" && <p className="text-xs text-text-muted">In attesa di essere eseguita.</p>}
          {hasArgs && (
            <div>
              <div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-text-muted">Argomenti</div>
              <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-black/30 p-2.5 font-mono text-xs text-text-secondary">
                {JSON.stringify(shownArgs, null, 2)}
              </pre>
            </div>
          )}
          {action.error && (
            <p className="text-xs text-status-error" data-testid="action-error">
              {errorMessage(action.error.code, action.error.message)}
              {action.error.message && action.error.message !== errorMessage(action.error.code, action.error.message) && (
                <span className="text-text-muted"> — {action.error.message}</span>
              )}
            </p>
          )}
          {out ? (
            <>
              {!out.live && (out.exitCode !== null || out.timedOut) && (
                <p className="text-xs text-text-muted" data-testid="action-exit">
                  Codice di uscita: <span className={out.exitCode === 0 ? "text-status-ok" : "text-status-error"}>{out.exitCode ?? "—"}</span>
                  {out.timedOut && " · tempo scaduto"}
                </p>
              )}
              {out.stdout ? <Stream label="stdout" text={out.stdout} truncated={out.stdoutTruncated} tone="plain" live={out.live} /> : null}
              {out.stderr ? <Stream label="stderr" text={out.stderr} truncated={out.stderrTruncated} tone="error" live={out.live} /> : null}
              {!out.stdout && !out.stderr && !out.live && <p className="text-xs text-text-muted">Nessun output.</p>}
            </>
          ) : (
            action.result !== undefined &&
            action.result !== null && (
              <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-black/30 p-2.5 font-mono text-xs text-text-secondary" data-testid="action-result">
                {typeof action.result === "string" ? action.result : JSON.stringify(action.result, null, 2)}
              </pre>
            )
          )}
        </div>
      )}
    </div>
  );
}
