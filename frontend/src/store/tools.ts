/**
 * JARVIS 2.2 — Store degli strumenti agentici (Fase 5, Blocco 5.6).
 *
 * Stato di lavoro della vista Progetti e del semaforo nell'intestazione. NON persistito: la verità è sul backend.
 *
 * Regole:
 * - niente aggiornamenti ottimistici: lo stato dei kill switch mostrato è sempre quello confermato dal backend;
 * - se un'azione fallisce si rilegge la policy (lo stato reale può essere diverso da quello atteso);
 * - una risposta più vecchia non sovrascrive una più recente (numero di sequenza per richiesta);
 * - ogni sezione (policy, sandbox, esterni, audit) ha il proprio errore: un guasto non svuota le altre.
 */
"use client";

import { create } from "zustand";
import {
  apiAllowlistAdd,
  apiAllowlistRemove,
  apiExternalRefresh,
  apiExternalStatus,
  apiHostCheck,
  apiHostGrants,
  apiHostGrantsRevoke,
  apiHostSelftest,
  apiHostStatus,
  apiSetKillSwitches,
  apiTerminalStatus,
  apiToolsAudit,
  apiToolsPolicy,
} from "@/lib/api";
import { toolsErrorMessage } from "@/lib/tools";
import type {
  ExternalToolsStatus,
  HostCheckResult,
  HostGrants,
  HostSelftestResult,
  HostStatus,
  KillSwitchName,
  TerminalStatus,
  ToolAuditEvent,
  ToolsPolicy,
} from "@/types";

export type LoadState = "idle" | "loading" | "ready" | "error";

interface ToolsState {
  policy: ToolsPolicy | null;
  policyState: LoadState;
  policyError: string | null;
  terminal: TerminalStatus | null;
  terminalError: string | null;
  external: ExternalToolsStatus | null;
  externalError: string | null;
  /** Terminale host Windows (Fase 8): stato del collegamento, ultima prova di connessione/autotest, permessi per chat. */
  host: HostStatus | null;
  hostError: string | null;
  hostCheck: HostCheckResult | null;
  hostSelftest: HostSelftestResult | null;
  hostGrants: HostGrants;
  audit: ToolAuditEvent[];
  auditError: string | null;
  /** Chiavi delle azioni in corso: «kill:terminal», «kill:all», «root:add», «root:remove:/percorso», «external:refresh». */
  busy: Record<string, boolean>;
  actionError: string | null;

  loadPolicy: () => Promise<void>;
  loadAll: () => Promise<void>;
  setBlocked: (name: KillSwitchName, blocked: boolean) => Promise<boolean>;
  blockAll: () => Promise<boolean>;
  addRoot: (path: string) => Promise<boolean>;
  removeRoot: (path: string) => Promise<boolean>;
  refreshExternal: () => Promise<boolean>;
  /** Prova di login SSH (nessun comando): ferma dal Kill Switch. */
  checkHost: () => Promise<boolean>;
  /** Comandi fissi e innocui sull'host reale: accenti, codici di uscita, stderr e arresto dei processi al timeout. */
  selftestHost: () => Promise<boolean>;
  revokeHostGrants: (chatId?: string, kind?: string) => Promise<boolean>;
  clearActionError: () => void;
  reset: () => void;
}

const INITIAL = {
  policy: null,
  policyState: "idle" as LoadState,
  policyError: null,
  terminal: null,
  terminalError: null,
  external: null,
  externalError: null,
  host: null,
  hostError: null,
  hostCheck: null,
  hostSelftest: null,
  hostGrants: {} as HostGrants,
  audit: [] as ToolAuditEvent[],
  auditError: null,
  busy: {} as Record<string, boolean>,
  actionError: null,
};

// Numero di sequenza delle richieste che toccano la policy: vale l'ultima partita, non l'ultima arrivata.
let seq = 0;
let applied = 0;

export const useToolsStore = create<ToolsState>((set, get) => {
  const setBusy = (key: string, value: boolean) =>
    set((s) => {
      const busy = { ...s.busy };
      if (value) busy[key] = true;
      else delete busy[key];
      return { busy };
    });

  /** Applica una policy solo se la richiesta che l'ha prodotta è più recente di quella già applicata. */
  const applyPolicy = (policy: ToolsPolicy, mySeq: number) => {
    if (mySeq < applied) return;
    applied = mySeq;
    set({ policy, policyState: "ready", policyError: null });
  };

  const refreshSecondary = async () => {
    // Sandbox e strumenti esterni riportano anche `blocked`: si rileggono dopo ogni cambio di policy.
    const [terminal, external, audit, host, grants] = await Promise.allSettled([
      apiTerminalStatus(), apiExternalStatus(), apiToolsAudit(30), apiHostStatus(), apiHostGrants(),
    ]);
    set((s) => ({
      host: host.status === "fulfilled" ? host.value : s.host,
      hostError: host.status === "rejected" ? toolsErrorMessage(host.reason) : null,
      hostGrants: grants.status === "fulfilled" ? grants.value : s.hostGrants,
      terminal: terminal.status === "fulfilled" ? terminal.value : s.terminal,
      terminalError: terminal.status === "rejected" ? toolsErrorMessage(terminal.reason) : null,
      external: external.status === "fulfilled" ? external.value : s.external,
      externalError: external.status === "rejected" ? toolsErrorMessage(external.reason) : null,
      audit: audit.status === "fulfilled" ? audit.value : s.audit,
      auditError: audit.status === "rejected" ? toolsErrorMessage(audit.reason) : null,
    }));
  };

  /** Esegue una mutazione della policy con la gestione comune di occupato/errore/risincronizzazione. */
  const mutate = async (key: string, call: () => Promise<ToolsPolicy>): Promise<boolean> => {
    const mySeq = ++seq;
    setBusy(key, true);
    set({ actionError: null });
    try {
      applyPolicy(await call(), mySeq);
      void refreshSecondary();
      return true;
    } catch (err) {
      set({ actionError: toolsErrorMessage(err) });
      // Lo stato reale può essere diverso da quello atteso (es. modifica applicata ma audit non scrivibile): si rilegge.
      void get().loadPolicy();
      return false;
    } finally {
      setBusy(key, false);
    }
  };

  return {
    ...INITIAL,

    loadPolicy: async () => {
      const mySeq = ++seq;
      if (get().policy === null) set({ policyState: "loading" });
      try {
        applyPolicy(await apiToolsPolicy(), mySeq);
      } catch (err) {
        // Si conserva l'ultima policy nota ma si segnala l'errore: la UI non deve far credere che sia aggiornata.
        set((s) => ({ policyState: s.policy ? "ready" : "error", policyError: toolsErrorMessage(err) }));
      }
    },

    loadAll: async () => {
      await Promise.all([get().loadPolicy(), refreshSecondary()]);
    },

    setBlocked: (name, blocked) => mutate(`kill:${name}`, () => apiSetKillSwitches({ [name]: blocked })),

    blockAll: () =>
      mutate("kill:all", () => apiSetKillSwitches({ host_terminal: true, terminal: true, filesystem: true, external: true, knowledge: true })),

    addRoot: (path) => mutate("root:add", () => apiAllowlistAdd(path)),

    removeRoot: (path) => mutate(`root:remove:${path}`, () => apiAllowlistRemove(path)),

    refreshExternal: async () => {
      setBusy("external:refresh", true);
      set({ actionError: null });
      try {
        const external = await apiExternalRefresh();
        set({ external, externalError: null });
        return true;
      } catch (err) {
        set({ externalError: toolsErrorMessage(err) });
        return false;
      } finally {
        setBusy("external:refresh", false);
      }
    },

    checkHost: async () => {
      setBusy("host:check", true);
      set({ actionError: null, hostCheck: null });
      try {
        set({ hostCheck: await apiHostCheck() });
        return true;
      } catch (err) {
        set({ actionError: toolsErrorMessage(err) });
        return false;
      } finally {
        setBusy("host:check", false);
        void refreshSecondary();
      }
    },

    selftestHost: async () => {
      setBusy("host:selftest", true);
      set({ actionError: null, hostSelftest: null });
      try {
        set({ hostSelftest: await apiHostSelftest() });
        return true;
      } catch (err) {
        set({ actionError: toolsErrorMessage(err) });
        return false;
      } finally {
        setBusy("host:selftest", false);
        void refreshSecondary();
      }
    },

    revokeHostGrants: async (chatId, kind) => {
      setBusy("host:grants", true);
      set({ actionError: null });
      try {
        await apiHostGrantsRevoke(chatId, kind);
        return true;
      } catch (err) {
        set({ actionError: toolsErrorMessage(err) });
        return false;
      } finally {
        setBusy("host:grants", false);
        void refreshSecondary();
      }
    },

    clearActionError: () => set({ actionError: null }),

    reset: () => {
      seq = 0;
      applied = 0;
      set({ ...INITIAL });
    },
  };
});
