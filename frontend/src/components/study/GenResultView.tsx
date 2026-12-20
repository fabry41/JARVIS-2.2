"use client";

import React from "react";
import StudioArtifact from "./StudioArtifact";
import type { GenResult } from "@/lib/knowledge";

/** Risultato della generazione: intestazione con i costi + scheda interattiva 3D (Blocco 7.6). */
export default function GenResultView({ result }: { result: GenResult }) {
  const { meta } = result;
  return (
    <section className="space-y-3" aria-label="Risultato della generazione">
      <header>
        <h3 className="text-sm font-semibold text-text-primary">{result.title}</h3>
        <p className="text-2xs text-text-muted">
          {meta.returned} su {meta.requested} richiesti{meta.dropped > 0 && `, ${meta.dropped} scartati perché non validi`} · {meta.calls} {meta.calls === 1 ? "richiesta" : "richieste"} · {(meta.tokens_in + meta.tokens_out).toLocaleString("it-IT")} token
        </p>
      </header>
      <StudioArtifact raw={result} />
    </section>
  );
}
