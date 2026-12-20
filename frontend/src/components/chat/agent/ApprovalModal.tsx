"use client";

import React from "react";
import { Monitor, MessageSquareText, ShieldAlert } from "lucide-react";
import { Button, Modal, modalFooterClass } from "@/components/ui/primitives";
import { explanationOf, pendingApprovals, toolLabel } from "@/lib/agui";
import { approvalView } from "@/lib/hostTerminal";
import { cn } from "@/lib/utils";
import { useAgentStore } from "@/store/agent";

/**
 * Handoff: quando l'azione richiede il permesso esplicito dell'utente l'agente si ferma e questo modale si apre.
 * Non si chiude cliccando fuori: va deciso (Approva/Rifiuta). Lo stato dell'azione cambia solo quando il backend
 * conferma con `approval_resolved`: finché la richiesta è in volo i pulsanti restano disabilitati.
 */
export default function ApprovalModal() {
  const run = useAgentStore((s) => s.run);
  const deciding = useAgentStore((s) => s.deciding);
  const decisionError = useAgentStore((s) => s.decisionError);
  const decide = useAgentStore((s) => s.decide);

  const pending = pendingApprovals(run);
  const action = pending[0];
  const approval = action?.approval;
  const busy = approval ? !!deciding[approval.id] : false;

  const view = approvalView(approval);
  const explanation = action ? explanationOf(action) : null;
  const details = (approval?.details ?? {}) as Record<string, unknown>;
  const code = typeof details.code === "string" ? details.code : null;
  const language = typeof details.language === "string" ? details.language : null;
  const meta: string[] = [];
  if (typeof details.timeout_s === "number") meta.push(`Tempo massimo: ${details.timeout_s} s`);
  if (details.network_requested === true) meta.push("Richiede l'accesso alla rete");
  // Il resto dei dettagli (senza spiegazione, impronta del codice, ecc.) si mostra solo quando non c'è il codice.
  const { human_explanation: _e, code_sha256: _h, code_chars: _c, remember_kind: _k, risk_tags: _t, risk_level: _r, host: _o, environment: _v, ...rest } = details;
  void _e; void _h; void _c; void _k; void _t; void _r; void _o; void _v;

  return (
    <Modal open={!!approval} onClose={() => {}} title="L'agente chiede il tuo permesso" wide>
      {approval && action && (
        <div className="space-y-4" data-testid="approval-modal" data-host={view.host ? "true" : "false"} data-risk={view.risk ?? ""}>
          {view.host && (
            <div
              data-testid="approval-host-banner"
              className={cn(
                "flex items-start gap-2 rounded-lg border p-3 text-sm",
                view.danger ? "border-status-error/60 bg-status-error/10 text-status-error" : "border-status-warn/50 bg-status-warn/10 text-status-warn"
              )}
            >
              <Monitor className="mt-0.5 h-4 w-4 flex-shrink-0" aria-hidden />
              <div>
                <span className="mr-2 rounded bg-white/10 px-1.5 py-px text-2xs font-semibold uppercase">PC Windows</span>
                {view.banner}
              </div>
            </div>
          )}
          {/* Traduttore di sicurezza: cosa farà l'azione, in parole semplici (testo scritto dall'agente) */}
          {explanation ? (
            <div className="rounded-xl border border-accent/40 bg-accent/10 p-4" data-testid="approval-explanation-box">
              <div className="mb-1.5 flex items-center gap-2 text-xs font-medium uppercase tracking-wide text-accent-hover">
                <MessageSquareText className="h-4 w-4" aria-hidden />
                Cosa sta per fare
              </div>
              <p className="text-base font-medium leading-snug text-text-primary" data-testid="approval-explanation">
                {explanation}
              </p>
              <p className="mt-2 text-[11px] text-text-muted">
                Spiegazione scritta dall'agente, non verificata: controlla anche gli avvisi e il codice qui sotto.
              </p>
            </div>
          ) : (
            <div className="flex items-start gap-2 rounded-lg border border-status-warn/50 bg-status-warn/10 p-3 text-sm text-text-secondary" data-testid="approval-explanation-missing">
              <ShieldAlert className="mt-0.5 h-4 w-4 flex-shrink-0 text-status-warn" aria-hidden />
              L'agente non ha fornito una spiegazione: leggi con attenzione il codice prima di approvare.
            </div>
          )}

          <div className="flex items-start gap-3">
            <ShieldAlert className="mt-0.5 h-5 w-5 flex-shrink-0 text-status-warn" aria-hidden />
            <div className="min-w-0">
              <p className="text-sm font-medium text-text-primary" data-testid="approval-summary">
                {approval.summary || `Eseguire ${toolLabel(approval.tool || action.tool)}`}
              </p>
              <p className="mt-0.5 text-xs text-text-muted">Strumento: {toolLabel(approval.tool || action.tool)}</p>
            </div>
          </div>

          {approval.reasons.length > 0 && (
            <div>
              <div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-text-muted">Avvisi di sicurezza del sistema</div>
              <ul className="list-disc space-y-1 pl-5 text-xs text-text-secondary" data-testid="approval-reasons">
                {approval.reasons.map((r, i) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
            </div>
          )}

          {code !== null ? (
            <div data-testid="approval-code-box">
              <div className="mb-1 flex items-center gap-2 text-[11px] font-medium uppercase tracking-wide text-text-muted">
                Codice che verrà eseguito
                {language && <span className="rounded bg-white/10 px-1.5 py-px normal-case text-text-secondary">{language}</span>}
              </div>
              <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-black/30 p-3 font-mono text-xs text-text-secondary" data-testid="approval-code">
                {code}
              </pre>
              {meta.length > 0 && (
                <p className="mt-1.5 text-xs text-text-muted" data-testid="approval-meta">
                  {meta.join(" · ")}
                </p>
              )}
            </div>
          ) : (
            Object.keys(rest).length > 0 && (
              <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-black/30 p-3 font-mono text-xs text-text-secondary" data-testid="approval-details">
                {JSON.stringify(rest, null, 2)}
              </pre>
            )
          )}

          {approval.expires_at && (
            <p className="text-xs text-text-muted">Se non decidi entro {new Date(approval.expires_at).toLocaleTimeString("it-IT")} la richiesta scade e l'azione non viene eseguita.</p>
          )}

          {pending.length > 1 && <p className="text-xs text-text-muted">Altre {pending.length - 1} richieste in attesa dopo questa.</p>}

          {decisionError && (
            <p role="alert" className="text-xs text-status-error" data-testid="approval-error">
              {decisionError}
            </p>
          )}

          {view.note && (
            <p className="text-xs text-text-muted" data-testid="approval-note">
              {view.note}
            </p>
          )}

          <div className={`${modalFooterClass} flex flex-wrap justify-end gap-2`} data-testid="modal-footer">
            <Button variant="outline" disabled={busy} onClick={() => decide(approval.id, false)} data-testid="approval-reject">
              Rifiuta
            </Button>
            {view.rememberKind && (
              <Button
                variant="outline"
                disabled={busy}
                onClick={() => decide(approval.id, true, "chat")}
                data-testid="approval-approve-chat"
                title={`Da ora, in questa chat, non chiede più per: ${view.rememberLabel}`}
              >
                Approva questo tipo di comando per tutta la chat
              </Button>
            )}
            <Button
              disabled={busy}
              onClick={() => decide(approval.id, true)}
              data-testid="approval-approve"
              className={view.danger ? "bg-status-error hover:bg-status-error/90" : undefined}
            >
              {busy ? "Invio…" : view.approveLabel}
            </Button>
          </div>
          {view.rememberKind && (
            <p className="text-right text-xs text-text-muted" data-testid="approval-remember-hint">
              Tipo di comando: {view.rememberLabel}. Il permesso vale solo per questa chat e finisce se blocchi il Terminale Host.
            </p>
          )}
        </div>
      )}
    </Modal>
  );
}
