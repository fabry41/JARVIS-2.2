"use client";

import React, { useEffect, useState } from "react";
import { AlertTriangle, Loader2, OctagonX, RefreshCw, X } from "lucide-react";
import { MotionConfig } from "framer-motion";
import { Button, Card } from "@/components/ui/primitives";
import { activeCategories } from "@/lib/tools";
import { useToolsStore } from "@/store/tools";
import AllowlistPanel from "./AllowlistPanel";
import ConfirmDialog from "./ConfirmDialog";
import KillSwitchPanel from "./KillSwitchPanel";
import { AuditList, ExternalCard, HostCard, SandboxCard } from "./RuntimePanels";

export default function ProjectsView() {
  const policy = useToolsStore((s) => s.policy);
  const policyState = useToolsStore((s) => s.policyState);
  const policyError = useToolsStore((s) => s.policyError);
  const actionError = useToolsStore((s) => s.actionError);
  const busy = useToolsStore((s) => s.busy);
  const loadAll = useToolsStore((s) => s.loadAll);
  const blockAll = useToolsStore((s) => s.blockAll);
  const clearActionError = useToolsStore((s) => s.clearActionError);
  const [confirmingPanic, setConfirmingPanic] = useState(false);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const active = activeCategories(policy);
  const unknown = policy === null;
  const panicBusy = !!busy["kill:all"];

  return (
    <MotionConfig reducedMotion="user">
      <div className="h-full overflow-y-auto">
        <div className="mx-auto flex w-full max-w-4xl flex-col gap-6 px-4 py-6">
          <header className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h1 className="text-lg font-semibold tracking-tight text-text-primary">Progetti e strumenti</h1>
              <p className="mt-1 max-w-xl text-sm leading-relaxed text-text-secondary">
                Decidi cosa può fare l&apos;agente: quali strumenti sono attivi e quali cartelle può leggere. Tutto parte bloccato.
              </p>
            </div>
            <div className="flex items-center gap-2">
              <Button
                variant="ghost"
                size="sm"
                onClick={() => void loadAll()}
                aria-label="Ricarica lo stato"
                disabled={policyState === "loading"}
              >
                <RefreshCw className="h-3.5 w-3.5" aria-hidden />
                Ricarica
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="border-status-error/40 text-status-error hover:bg-status-error/10"
                onClick={() => setConfirmingPanic(true)}
                disabled={panicBusy || (!unknown && active.length === 0)}
                aria-label="Blocca tutti gli strumenti"
              >
                {panicBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <OctagonX className="h-3.5 w-3.5" aria-hidden />}
                Blocca tutto
              </Button>
            </div>
          </header>

          {actionError && (
            <div
              role="alert"
              data-testid="action-error"
              className="flex items-start gap-3 rounded-xl border border-status-error/30 bg-status-error/10 px-4 py-3 text-sm text-status-error"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 flex-shrink-0" aria-hidden />
              <p className="min-w-0 flex-1 break-words">{actionError}</p>
              <button
                onClick={clearActionError}
                className="rounded p-0.5 hover:bg-status-error/10"
                aria-label="Chiudi l'avviso"
              >
                <X className="h-4 w-4" aria-hidden />
              </button>
            </div>
          )}

          {unknown && policyState === "error" && (
            <Card className="flex flex-wrap items-center justify-between gap-3 border-status-error/30 p-4" data-testid="policy-error">
              <div>
                <p className="text-sm font-medium text-status-error">Impossibile leggere lo stato dei permessi.</p>
                <p className="mt-0.5 text-xs text-text-secondary">{policyError}</p>
                <p className="mt-0.5 text-xs text-text-muted">Per prudenza non viene mostrato alcuno stato: puoi comunque bloccare tutto.</p>
              </div>
              <Button size="sm" onClick={() => void loadAll()}>
                Riprova
              </Button>
            </Card>
          )}

          {!unknown && policyError && (
            <p role="status" className="text-xs text-status-warn" data-testid="policy-stale">
              Lo stato mostrato potrebbe non essere aggiornato: {policyError}
            </p>
          )}

          <KillSwitchPanel />
          <AllowlistPanel />

          <div className="grid gap-3 md:grid-cols-2">
            <HostCard />
            <SandboxCard />
            <ExternalCard />
          </div>

          <AuditList />
        </div>
      </div>

      <ConfirmDialog
        open={confirmingPanic}
        title="Bloccare tutti gli strumenti?"
        confirmLabel="Blocca tutto"
        tone="danger"
        busy={panicBusy}
        onConfirm={() => {
          setConfirmingPanic(false);
          void blockAll();
        }}
        onCancel={() => setConfirmingPanic(false)}
      >
        Terminale, file e strumenti esterni verranno bloccati subito. Le esecuzioni già in corso non vengono interrotte da questo comando:
        usa «Stop» nella chat per fermarle.
      </ConfirmDialog>
    </MotionConfig>
  );
}
