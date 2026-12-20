"use client";

import React, { useEffect } from "react";
import { ShieldAlert, ShieldCheck } from "lucide-react";
import { useJarvisStore } from "@/store";
import { useToolsStore } from "@/store/tools";
import { activeCategories, killSwitchInfo } from "@/lib/tools";
import { cn } from "@/lib/utils";

/** Semaforo nell'intestazione: dice a colpo d'occhio se l'agente ha strumenti attivi e porta alla vista Progetti. */
export default function ToolsStatusChip() {
  const token = useJarvisStore((s) => s.token);
  const setView = useJarvisStore((s) => s.setView);
  const policy = useToolsStore((s) => s.policy);
  const policyState = useToolsStore((s) => s.policyState);
  const loadPolicy = useToolsStore((s) => s.loadPolicy);

  useEffect(() => {
    if (token) void loadPolicy();
  }, [token, loadPolicy]);

  if (!token || (policyState !== "ready" && policyState !== "error")) return null;

  const active = activeCategories(policy);
  const unknown = policy === null;
  const label = unknown ? "Strumenti: stato sconosciuto" : active.length === 0 ? "Strumenti bloccati" : `Strumenti attivi: ${active.map((n) => killSwitchInfo(n).label).join(", ")}`;

  return (
    <button
      onClick={() => setView("projects")}
      data-testid="tools-chip"
      title={label}
      aria-label={label}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-2xs font-medium",
        "transition-[transform,background-color,color,border-color] duration-150 ease-out-strong active:scale-95",
        unknown && "border-white/10 bg-white/5 text-text-muted hover:text-text-primary",
        !unknown && active.length === 0 && "border-status-ok/20 bg-status-ok/10 text-status-ok hover:bg-status-ok/15",
        !unknown && active.length > 0 && "border-status-warn/30 bg-status-warn/10 text-status-warn hover:bg-status-warn/15"
      )}
    >
      {!unknown && active.length === 0 ? <ShieldCheck className="h-3 w-3" aria-hidden /> : <ShieldAlert className="h-3 w-3" aria-hidden />}
      <span className="hidden sm:inline">{unknown ? "Sconosciuto" : active.length === 0 ? "Bloccati" : `${active.length} attivi`}</span>
    </button>
  );
}
