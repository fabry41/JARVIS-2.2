"use client";

import React from "react";
import { AlertTriangle, OctagonAlert } from "lucide-react";
import { detectStruggle, runProblem, type RunState } from "@/lib/agui";

/**
 * Avvisi sull'esecuzione:
 * - riquadro ROSSO (role=alert) per errori, loop di correzione e passi esauriti;
 * - banner ambra mentre l'agente sbaglia ma si sta ancora correggendo (2+ fallimenti di fila, nessun loop ancora).
 */
export default function AgentErrorBox({ run }: { run: RunState | null }) {
  const problem = runProblem(run);
  const struggle = detectStruggle(run);

  if (problem) {
    return (
      <div role="alert" data-testid="agent-error" data-kind={problem.kind} className="flex items-start gap-3 rounded-lg border border-status-error/40 bg-status-error/10 px-3.5 py-3">
        <OctagonAlert className="mt-0.5 h-4 w-4 flex-shrink-0 text-status-error" aria-hidden />
        <div className="min-w-0 text-sm">
          <p className="font-medium text-status-error">{problem.title}</p>
          <p className="mt-0.5 text-text-secondary">{problem.message}</p>
          {problem.detail && (
            <p className="mt-1 max-h-32 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px] text-text-muted" data-testid="agent-error-detail">
              {problem.detail}
            </p>
          )}
          {problem.code && <p className="mt-1 font-mono text-[11px] text-text-muted">codice: {problem.code}</p>}
        </div>
      </div>
    );
  }

  if (run && run.status === "running" && struggle.level === "correcting") {
    return (
      <div role="status" data-testid="agent-struggling" className="flex items-start gap-3 rounded-lg border border-status-warn/40 bg-status-warn/10 px-3.5 py-2.5">
        <AlertTriangle className="mt-0.5 h-4 w-4 flex-shrink-0 text-status-warn" aria-hidden />
        <p className="text-sm text-text-secondary">
          L'agente ha sbagliato {struggle.consecutiveFailures} azioni di fila e sta provando a correggersi. Se continua, lo fermo.
        </p>
      </div>
    );
  }
  return null;
}
