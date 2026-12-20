"use client";

import React from "react";
import { Button, Modal } from "@/components/ui/primitives";
import type { UserMemoryConflictMode, UserMemoryItem } from "@/types";

interface Props {
  open: boolean;
  /** Voce già presente che la nuova sembra contraddire. */
  existing: UserMemoryItem | null;
  /** Testo che l'utente sta salvando. */
  incoming: string;
  busy: boolean;
  onChoose: (mode: Exclude<UserMemoryConflictMode, "ask">) => void;
  onCancel: () => void;
}

export default function ConflictDialog({ open, existing, incoming, busy, onChoose, onCancel }: Props) {
  return (
    <Modal open={open} onClose={busy ? () => undefined : onCancel} title="Esiste già una voce simile">
      <div className="space-y-3 text-sm">
        <div>
          <p className="mb-1 text-xs font-medium text-text-muted">Già in memoria</p>
          <p data-testid="conflict-existing" className="rounded-lg border border-border bg-surface-overlay px-3 py-2 text-text-secondary">
            {existing?.content}
          </p>
        </div>
        <div>
          <p className="mb-1 text-xs font-medium text-text-muted">Quella che stai salvando</p>
          <p data-testid="conflict-incoming" className="rounded-lg border border-accent/30 bg-accent/5 px-3 py-2 text-text-primary">
            {incoming}
          </p>
        </div>
      </div>
      <div className="mt-5 flex flex-wrap justify-end gap-2">
        <Button variant="ghost" disabled={busy} onClick={onCancel}>Annulla</Button>
        <Button variant="outline" disabled={busy} onClick={() => onChoose("keep_both")}>Tieni entrambe</Button>
        <Button disabled={busy} onClick={() => onChoose("replace")}>Sostituisci</Button>
      </div>
    </Modal>
  );
}
