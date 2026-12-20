/**
 * JARVIS 2.2 — Store dello Studio (Fase 7, Blocco 7.5): fonti del grafo, grafo disegnato e ultima generazione.
 * Stato di lavoro, NON persistito: la verità è sul backend. Una risposta più vecchia non sovrascrive una più recente.
 */
"use client";

import { create } from "zustand";
import {
  apiKgCancel, apiKgDelete, apiKgGraph, apiKgSources, knowledgeErrorMessage,
  type GenKind, type GenResult, type KgGraph, type KgSource,
} from "@/lib/knowledge";

interface KnowledgeState {
  sources: KgSource[];
  sourcesLoaded: boolean;
  sourcesError: string | null;
  graph: KgGraph | null;
  graphSourceId: string | null;
  graphLoading: boolean;
  graphError: string | null;
  result: { kind: GenKind; data: GenResult } | null;
  actionError: string | null;
  busy: Record<string, boolean>;

  loadSources: () => Promise<void>;
  loadGraph: (sourceId: string | null) => Promise<void>;
  cancelSource: (id: string) => Promise<boolean>;
  deleteSource: (id: string) => Promise<boolean>;
  setResult: (result: { kind: GenKind; data: GenResult } | null) => void;
  clearActionError: () => void;
  reset: () => void;
}

const EMPTY = {
  sources: [] as KgSource[], sourcesLoaded: false, sourcesError: null as string | null,
  graph: null as KgGraph | null, graphSourceId: null as string | null, graphLoading: false, graphError: null as string | null,
  result: null as { kind: GenKind; data: GenResult } | null, actionError: null as string | null, busy: {} as Record<string, boolean>,
};

let sourcesSeq = 0;
let graphSeq = 0;

export const useKnowledgeStore = create<KnowledgeState>()((set, get) => ({
  ...EMPTY,

  loadSources: async () => {
    const seq = ++sourcesSeq;
    try {
      const sources = await apiKgSources();
      if (seq === sourcesSeq) set({ sources, sourcesLoaded: true, sourcesError: null });
    } catch (err) {
      if (seq === sourcesSeq) set({ sourcesLoaded: true, sourcesError: knowledgeErrorMessage(err) });
    }
  },

  loadGraph: async (sourceId) => {
    const seq = ++graphSeq;
    set({ graphLoading: true, graphSourceId: sourceId, graphError: null });
    try {
      const graph = await apiKgGraph(sourceId);
      if (seq === graphSeq) set({ graph, graphLoading: false });
    } catch (err) {
      if (seq === graphSeq) set({ graph: null, graphLoading: false, graphError: knowledgeErrorMessage(err) });
    }
  },

  cancelSource: async (id) => {
    if (get().busy[id]) return false;
    set((s) => ({ busy: { ...s.busy, [id]: true }, actionError: null }));
    try {
      await apiKgCancel(id);
      await get().loadSources();
      return true;
    } catch (err) {
      set({ actionError: knowledgeErrorMessage(err) });
      return false;
    } finally {
      set((s) => ({ busy: Object.fromEntries(Object.entries(s.busy).filter(([k]) => k !== id)) }));
    }
  },

  deleteSource: async (id) => {
    if (get().busy[id]) return false;
    set((s) => ({ busy: { ...s.busy, [id]: true }, actionError: null }));
    try {
      await apiKgDelete(id);
      await get().loadSources();
      if (get().graphSourceId === id) await get().loadGraph(null);
      return true;
    } catch (err) {
      set({ actionError: knowledgeErrorMessage(err) });
      return false;
    } finally {
      set((s) => ({ busy: Object.fromEntries(Object.entries(s.busy).filter(([k]) => k !== id)) }));
    }
  },

  setResult: (result) => set({ result }),
  clearActionError: () => set({ actionError: null }),
  reset: () => {
    sourcesSeq++;
    graphSeq++;
    set({ ...EMPTY, busy: {} });
  },
}));
