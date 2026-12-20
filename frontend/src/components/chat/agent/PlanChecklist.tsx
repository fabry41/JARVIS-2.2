"use client";

import React from "react";
import { CheckCircle2, Circle, Loader2, MinusCircle, XCircle } from "lucide-react";
import { cn } from "@/lib/utils";
import { planProgress, type PlanState, type PlanStepStatus, type RunStatus } from "@/lib/agui";

const LABEL: Record<PlanStepStatus, string> = {
  pending: "da fare",
  in_progress: "in corso",
  done: "fatto",
  failed: "non riuscito",
  skipped: "saltato",
};

function Icon({ status, live }: { status: PlanStepStatus; live: boolean }) {
  const cls = "mt-0.5 h-4 w-4 flex-shrink-0";
  if (status === "done") return <CheckCircle2 className={cn(cls, "text-status-ok")} aria-hidden />;
  if (status === "failed") return <XCircle className={cn(cls, "text-status-error")} aria-hidden />;
  if (status === "skipped") return <MinusCircle className={cn(cls, "text-text-muted")} aria-hidden />;
  if (status === "in_progress") return <Loader2 className={cn(cls, "text-accent-hover", live && "animate-spin")} aria-hidden />;
  return <Circle className={cn(cls, "text-text-muted")} aria-hidden />;
}

/**
 * Piano di lavoro dell'agente: voci con stato (da fare / in corso / fatto / non riuscito / saltato). Se il piano è stato
 * rivisto mostra anche il perché. A esecuzione finita una voce «in corso» non gira più: resta ferma, senza spinner.
 */
export default function PlanChecklist({ plan, runStatus }: { plan: PlanState; runStatus: RunStatus }) {
  const live = runStatus === "running";
  const progress = planProgress(plan);
  return (
    <section aria-label="Piano dell'agente" data-testid="agent-plan" className="rounded-lg border border-border bg-surface-raised px-3.5 py-3">
      <header className="mb-2 flex items-center justify-between text-xs">
        <span className="font-medium text-text-secondary">
          Piano{plan.revision > 1 ? ` · rivisto ${plan.revision - 1} ${plan.revision - 1 === 1 ? "volta" : "volte"}` : ""}
        </span>
        {progress && (
          <span data-testid="plan-progress" className="text-text-muted">
            {progress.done} / {progress.total}
          </span>
        )}
      </header>
      {plan.reason && plan.revision > 1 && (
        <p data-testid="plan-reason" className="mb-2 rounded-md bg-status-warn/10 px-2.5 py-1.5 text-xs text-text-secondary">
          Piano cambiato: {plan.reason}
        </p>
      )}
      <ol className="space-y-1.5">
        {plan.steps.map((step, i) => (
          <li key={i} data-testid="plan-step" data-status={step.status} className="flex items-start gap-2 text-sm">
            <Icon status={step.status} live={live} />
            <span className={cn("min-w-0 flex-1 break-words", step.status === "done" || step.status === "skipped" ? "text-text-muted" : "text-text-primary", step.status === "skipped" && "line-through")}>
              {step.title}
            </span>
            <span className="sr-only">{LABEL[step.status]}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}
