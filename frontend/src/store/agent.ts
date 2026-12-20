"use client";

import { create } from "zustand";
import { apiDecideApproval } from "@/lib/api";
import { applyAguiEvent, type AguiEvent, type RunState } from "@/lib/agui";

export interface RouteInfo {
  route: string;
  stream: "completions" | "agui";
  confidence?: number;
  degradedReason?: string | null;
}

interface AgentStore {
  run: RunState | null;
  route: RouteInfo | null;
  /** Richieste di approvazione con una decisione in volo (id → true): bloccano i doppi click. */
  deciding: Record<string, boolean>;
  decisionError: string | null;

  /** Nuova domanda: azzera l'esecuzione precedente. */
  begin: () => void;
  dispatch: (event: AguiEvent) => void;
  /** Approva/rifiuta. NON aggiorna la card: lo stato cambia solo quando il backend manda `approval_resolved`. */
  decide: (approvalId: string, approve: boolean, scope?: "once" | "chat") => Promise<void>;
  clearDecisionError: () => void;
  /** Il flusso si è chiuso senza `run_finished` (stop dell'utente): l'esecuzione risulta «stopped», le azioni a metà «annullate». */
  markStopped: () => void;
  /** Errore fuori dal flusso AG-UI (rete, HTTP 4xx/5xx): lo mostra nello stesso riquadro rosso, anche se non è mai partita un'esecuzione. */
  failLocally: (code: string, message: string) => void;
  reset: () => void;
}

const EMPTY = { run: null, route: null, deciding: {}, decisionError: null } as const;

export const useAgentStore = create<AgentStore>()((set, get) => ({
  ...EMPTY,

  begin: () => set({ ...EMPTY, deciding: {} }),

  dispatch: (event) => {
    if (event.event === "route_decided") {
      const stream = event.stream === "agui" ? "agui" : "completions";
      set({
        route: {
          route: typeof event.route === "string" ? event.route : "",
          stream,
          confidence: typeof event.confidence === "number" ? event.confidence : undefined,
          degradedReason: typeof event.degraded_reason === "string" ? event.degraded_reason : null,
        },
      });
      return;
    }
    set((s) => ({ run: applyAguiEvent(s.run, event) }));
  },

  decide: async (approvalId, approve, scope = "once") => {
    if (get().deciding[approvalId]) return;
    set((s) => ({ deciding: { ...s.deciding, [approvalId]: true }, decisionError: null }));
    try {
      await apiDecideApproval(approvalId, approve, undefined, scope);
    } catch (err) {
      set({ decisionError: err instanceof Error && err.message ? err.message : "Impossibile inviare la decisione." });
    } finally {
      set((s) => {
        const next = { ...s.deciding };
        delete next[approvalId];
        return { deciding: next };
      });
    }
  },

  clearDecisionError: () => set({ decisionError: null }),

  markStopped: () => {
    if (get().run?.status === "running") get().dispatch({ event: "run_finished", status: "stopped" });
  },

  failLocally: (code, message) => {
    if (!get().run) get().dispatch({ event: "run_started", run_id: "local" });
    get().dispatch({ event: "run_error", code, message });
    get().dispatch({ event: "run_finished", status: "failed" });
  },
  reset: () => set({ ...EMPTY, deciding: {} }),
}));
