"use client";

import React from "react";
import { BookOpen, Globe } from "lucide-react";
import { Button } from "@/components/ui/primitives";
import { pendingKnowledgeGaps, type RunState } from "@/lib/agui";
import { useAgentStore } from "@/store/agent";

/**
 * Scelta «i documenti non bastano» (10.4): compare nella chat, senza coprire lo schermo, quando il controllo dice che i passaggi
 * trovati non rispondono alla domanda. «Cerca sul web» = approva; «Solo i miei documenti» = rifiuta (il web resta escluso per questa
 * risposta). Se non rispondi entro il tempo massimo si resta sui documenti: il web non parte mai senza un tuo sì.
 */
export default function KnowledgeGapCard({ run }: { run: RunState | null }) {
  const deciding = useAgentStore((s) => s.deciding);
  const decisionError = useAgentStore((s) => s.decisionError);
  const decide = useAgentStore((s) => s.decide);

  const action = pendingKnowledgeGaps(run)[0];
  const approval = action?.approval;
  if (!action || !approval) return null;
  const busy = !!deciding[approval.id];
  const options = (approval.details?.options ?? {}) as { approve?: string; reject?: string };

  return (
    <div className="rounded-xl border border-accent/40 bg-accent/10 p-4" role="group" aria-label="Scelta della fonte" data-testid="knowledge-gap-card">
      <p className="text-sm font-medium text-text-primary" data-testid="knowledge-gap-summary">
        {approval.summary || "Nei tuoi documenti non ho trovato abbastanza per rispondere."}
      </p>
      <p className="mt-1 text-xs text-text-muted">Come vuoi procedere?</p>
      <div className="mt-3 flex flex-wrap gap-2">
        <Button disabled={busy} onClick={() => decide(approval.id, true)} data-testid="knowledge-gap-web">
          <Globe className="mr-1.5 h-4 w-4" aria-hidden />
          {options.approve || "Cerca sul web"}
        </Button>
        <Button variant="outline" disabled={busy} onClick={() => decide(approval.id, false)} data-testid="knowledge-gap-docs">
          <BookOpen className="mr-1.5 h-4 w-4" aria-hidden />
          {options.reject || "Solo i miei documenti"}
        </Button>
      </div>
      {approval.expires_at && (
        <p className="mt-2 text-xs text-text-muted">
          Se non rispondi entro le {new Date(approval.expires_at).toLocaleTimeString("it-IT")} resto sui tuoi documenti.
        </p>
      )}
      {decisionError && (
        <p role="alert" className="mt-2 text-xs text-status-error" data-testid="knowledge-gap-error">
          {decisionError}
        </p>
      )}
    </div>
  );
}
