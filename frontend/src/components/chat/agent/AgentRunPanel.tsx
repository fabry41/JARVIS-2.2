"use client";

import StudioArtifact from "@/components/study/StudioArtifact";
import React, { useState } from "react";
import { ChevronRight } from "lucide-react";
import { cn } from "@/lib/utils";
import { runProblem, type RunState } from "@/lib/agui";
import ActionCard from "./ActionCard";
import AgentErrorBox from "./AgentErrorBox";
import AgentStatus from "./AgentStatus";
import ApprovalModal from "./ApprovalModal";
import KnowledgeGapCard from "./KnowledgeGapCard";
import GeneratedFileCard from "./GeneratedFileCard";
import PlanChecklist from "./PlanChecklist";
import SaveToolButton from "./SaveToolButton";

function summary(run: RunState): string {
  const n = run.actions.length;
  const parts = [n === 0 ? "Nessuna azione" : n === 1 ? "1 azione" : `${n} azioni`];
  if (run.finish && run.finish.durationMs > 0) parts.push(`${(run.finish.durationMs / 1000).toFixed(1)} s`);
  if (run.status === "stopped") parts.push("interrotto");
  return parts.join(" · ");
}

/**
 * Pannello dell'esecuzione dell'agente, sotto/accanto alla risposta: stato (Orb), ragionamento, azioni con accordion,
 * avvisi/errori e — fuori dal flusso — il modale di approvazione. A esecuzione finita si richiude in un riepilogo
 * (resta aperto se c'è un problema). La scelta manuale dell'utente vince sempre.
 */
export default function AgentRunPanel({ run, replay = false }: { run: RunState | null; replay?: boolean }) {
  const [userOpen, setUserOpen] = useState<boolean | null>(null);
  if (!run) return null;
  const running = run.status === "running";
  const open = userOpen ?? (running || runProblem(run) !== null);
  const reasoning = run.steps.filter((s) => s.reasoning);

  return (
    <div className="ml-10 mr-4 space-y-2.5 pb-3" data-testid={replay ? "agent-panel-saved" : "agent-panel"}>
      {!replay && <ApprovalModal />}
      {!replay && <KnowledgeGapCard run={run} />}

      {running ? (
        <AgentStatus run={run} />
      ) : (
        <button
          type="button"
          onClick={() => setUserOpen(!open)}
          aria-expanded={open}
          className="flex items-center gap-1.5 rounded-md py-0.5 pr-1.5 text-xs text-text-muted transition-colors duration-150 hover:text-text-secondary"
        >
          <ChevronRight className={cn("h-3.5 w-3.5 transition-transform duration-200 ease-out-strong", open && "rotate-90")} aria-hidden />
          Attività dell'agente · {summary(run)}
        </button>
      )}

      {open && (
        <>
          {run.plan && <PlanChecklist plan={run.plan} runStatus={run.status} />}
          {reasoning.length > 0 && (
            <details className="text-xs text-text-muted" data-testid="agent-reasoning">
              <summary className="cursor-pointer select-none py-0.5 hover:text-text-secondary">Ragionamento</summary>
              <div className="mt-1 max-h-48 space-y-2 overflow-auto whitespace-pre-wrap rounded-md border border-border bg-black/20 p-2.5">
                {reasoning.map((s) => (
                  <p key={s.step}>{s.reasoning}</p>
                ))}
              </div>
            </details>
          )}
          {run.actions.map((a) => (
            <React.Fragment key={a.id}>
              <ActionCard action={a} />
              {!running && <SaveToolButton action={a} chatId={run.chatId} />}
            </React.Fragment>
          ))}
          {run.warnings.map((w, i) => (
            <p key={i} className="text-xs text-status-warn" data-testid="agent-warning">
              {w.message}
            </p>
          ))}
        </>
      )}
      {run.artifacts.map((a, i) => (
        <StudioArtifact key={`${a.actionId}-${i}`} raw={a.artifact} />
      ))}
      {(run.files ?? []).map((f) => (
        <GeneratedFileCard key={f.file.id} file={f.file} />
      ))}
      <AgentErrorBox run={run} />
    </div>
  );
}
