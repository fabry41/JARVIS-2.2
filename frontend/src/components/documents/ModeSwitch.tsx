"use client";

import React from "react";
import { cn } from "@/lib/utils";

export type DeepenMode = "map" | "digest";

const OPTIONS: { id: DeepenMode; label: string; hint: string }[] = [
  { id: "map", label: "Mappa e Grafo", hint: "Per testi lunghi e discorsivi (libri, dispense): struttura per capitoli e grafo dei concetti." },
  { id: "digest", label: "Digest", hint: "Per documenti di lavoro (handoff, specifiche, note di progetto): un riassunto strutturato con scopo, elementi e attenzioni." },
];

/** Interruttore Mappa / Digest: due modi di approfondire lo stesso documento (si sceglie in base a cos'è il testo). */
export default function ModeSwitch({ mode, onChange }: { mode: DeepenMode; onChange: (m: DeepenMode) => void }) {
  return (
    <div data-testid="deepen-switch">
      <div className="flex gap-1 rounded-lg bg-surface-overlay p-1" role="tablist" aria-label="Come approfondire il documento">
        {OPTIONS.map((o) => (
          <button
            key={o.id}
            role="tab"
            aria-selected={mode === o.id}
            onClick={() => mode !== o.id && onChange(o.id)}
            className={cn(
              "flex-1 rounded-md px-3 py-1.5 text-xs font-medium transition-colors",
              mode === o.id ? "bg-accent-muted text-text-primary" : "text-text-muted hover:text-text-secondary"
            )}
          >
            {o.label}
          </button>
        ))}
      </div>
      <p className="mt-1.5 text-2xs leading-relaxed text-text-muted">{OPTIONS.find((o) => o.id === mode)?.hint}</p>
    </div>
  );
}
