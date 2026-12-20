"use client";

import React, { useEffect, useState } from "react";
import { cn } from "@/lib/utils";
import { useKnowledgeStore } from "@/store/knowledge";
import { hasActiveSources } from "@/lib/knowledge";
import SourcesPanel from "./SourcesPanel";
import GraphPanel from "./GraphPanel";
import GeneratePanel from "./GeneratePanel";

const TABS = [
  { id: "sources", label: "Fonti" },
  { id: "graph", label: "Grafo" },
  { id: "generate", label: "Genera" },
] as const;
type TabId = (typeof TABS)[number]["id"];

const POLL_MS = 2000;

/** Studio: fonti del grafo (con indicizzazione a costo dichiarato), grafo visivo e generazione di quiz/flashcard. */
export default function StudyView() {
  const [tab, setTab] = useState<TabId>("sources");
  const sources = useKnowledgeStore((s) => s.sources);
  const loadSources = useKnowledgeStore((s) => s.loadSources);
  const loadGraph = useKnowledgeStore((s) => s.loadGraph);
  const active = hasActiveSources(sources);

  useEffect(() => {
    void loadSources();
  }, [loadSources]);

  // Finché una fonte è in indicizzazione si rilegge lo stato; a lavoro finito il grafo mostrato si aggiorna.
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => void loadSources(), POLL_MS);
    return () => {
      clearInterval(timer);
      const { graphSourceId, graph } = useKnowledgeStore.getState();
      if (graph) void loadGraph(graphSourceId);
    };
  }, [active, loadSources, loadGraph]);

  return (
    <div className="mx-auto flex h-full w-full max-w-4xl flex-col gap-4 overflow-y-auto p-4 sm:p-6">
      <div className="flex gap-1 rounded-lg bg-surface-overlay p-1" role="tablist" aria-label="Sezioni dello Studio">
        {TABS.map((t) => (
          <button
            key={t.id}
            role="tab"
            id={`study-tab-${t.id}`}
            aria-selected={tab === t.id}
            aria-controls={`study-panel-${t.id}`}
            onClick={() => setTab(t.id)}
            className={cn(
              "flex-1 rounded-md px-3 py-1.5 text-sm font-medium transition-colors duration-150",
              tab === t.id ? "bg-accent-muted text-text-primary" : "text-text-muted hover:text-text-secondary"
            )}
          >
            {t.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`study-panel-${tab}`} aria-labelledby={`study-tab-${tab}`} className="min-h-0 flex-1">
        {tab === "sources" && <SourcesPanel />}
        {tab === "graph" && <GraphPanel />}
        {tab === "generate" && <GeneratePanel />}
      </div>
    </div>
  );
}
