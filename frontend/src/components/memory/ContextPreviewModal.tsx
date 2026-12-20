"use client";

import React, { useEffect, useState } from "react";
import { Button, Modal } from "@/components/ui/primitives";
import { apiUserMemoryContext } from "@/lib/api";
import type { UserMemoryContextPreview } from "@/types";

interface Props {
  open: boolean;
  onClose: () => void;
}

export default function ContextPreviewModal({ open, onClose }: Props) {
  const [data, setData] = useState<UserMemoryContextPreview | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let alive = true;
    setData(null);
    setError(null);
    apiUserMemoryContext()
      .then((d) => alive && setData(d))
      .catch((e: unknown) => alive && setError(e instanceof Error ? e.message : "Errore sconosciuto."));
    return () => {
      alive = false;
    };
  }, [open]);

  return (
    <Modal open={open} onClose={onClose} title="Cosa vede il modello" wide>
      {error && <p role="alert" className="text-sm text-status-error">{error}</p>}
      {!error && !data && <p className="text-sm text-text-muted">Carico…</p>}
      {data && !data.enabled && (
        <p className="text-sm text-text-secondary">L'inserimento della memoria nelle conversazioni è disattivato: il modello non vede nulla.</p>
      )}
      {data && data.enabled && !data.text && (
        <p className="text-sm text-text-secondary">Nessuna voce attiva: il modello non riceve nulla dalla memoria.</p>
      )}
      {data && data.text && (
        <>
          <p className="mb-2 text-xs text-text-muted" data-testid="preview-stats">
            {data.shown} voci · {data.chars} / {data.max_chars} caratteri{data.omitted ? ` · ${data.omitted} non mostrate per limiti di spazio` : ""}
          </p>
          <pre data-testid="preview-text" className="max-h-80 overflow-auto whitespace-pre-wrap rounded-lg border border-border bg-surface-overlay p-3 text-xs leading-relaxed text-text-secondary">
            {data.text}
          </pre>
        </>
      )}
      <div className="mt-5 flex justify-end">
        <Button variant="ghost" onClick={onClose}>Chiudi</Button>
      </div>
    </Modal>
  );
}
