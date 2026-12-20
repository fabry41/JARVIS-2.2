"use client";

import React from "react";
import { ThinkingOrb, type OrbTone } from "../ThinkingOrb";
import { currentPhase, detectStruggle, phaseLabel, type RunState } from "@/lib/agui";

/** Tono dell'Orb in base a ciò che l'agente sta facendo: ragiona, usa uno strumento, aspetta te, si sta correggendo. */
export function orbTone(run: RunState | null): OrbTone {
  const phase = currentPhase(run);
  if (phase === "awaiting_approval") return "wait";
  if (detectStruggle(run).level !== "none") return "error";
  if (phase === "running_tool") return "tool";
  return "think";
}

/** Riga di stato dell'agente (sostituisce lo spinner): Orb colorato + cosa sta facendo, annunciata agli screen reader. */
export default function AgentStatus({ run }: { run: RunState | null }) {
  const finished = !!run && run.status !== "running";
  return (
    <div className="flex items-center gap-3" data-testid="agent-status">
      <ThinkingOrb size="sm" active={!finished} tone={orbTone(run)} />
      <span role="status" aria-live="polite" className="text-sm text-text-secondary">
        {phaseLabel(run)}
        {!finished && "…"}
      </span>
    </div>
  );
}
