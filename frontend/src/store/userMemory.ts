/**
 * JARVIS 2.2 — Store della memoria operativa dell'utente (Fase 6.5), vista «Memoria JARVIS».
 *
 * Stato di lavoro, NON persistito: la verità è sul backend (users_memory.db).
 *
 * Regole:
 * - niente aggiornamenti ottimistici: dopo ogni scrittura riuscita si rilegge tutto (una sostituzione o un'approvazione
 *   può eliminare altre voci, e il contatore dei limiti è del server);
 * - una risposta più vecchia non sovrascrive una più recente (numero di sequenza per lettura);
 * - le voci ignorate (lapidi) non si leggono mai: la vista mostra solo voci attive e proposte in attesa;
 * - un errore di scrittura non cancella la lista: la scrittura che può contenere un conflitto restituisce l'esito al chiamante,
 *   che decide cosa chiedere all'utente (sostituire / tenere entrambe).
 */
"use client";

import { create } from "zustand";
import {
  apiApproveUserMemory,
  apiCreateUserMemory,
  apiDeleteUserMemory,
  apiListUserMemory,
  apiRejectUserMemory,
  apiUpdateUserMemory,
} from "@/lib/api";
import { failureOf, type MemoryFailure } from "@/lib/userMemory";
import type {
  UserMemoryCategory,
  UserMemoryConflictMode,
  UserMemoryCounts,
  UserMemoryInput,
  UserMemoryItem,
  UserMemoryOutcome,
} from "@/types";

export type LoadState = "idle" | "loading" | "ready" | "error";
export type WriteResult = { ok: true; outcome?: UserMemoryOutcome } | { ok: false; failure: MemoryFailure };

const EMPTY_COUNTS: Record<UserMemoryCategory, UserMemoryCounts> = {
  profilo: { active: 0, pending: 0 },
  progetti: { active: 0, pending: 0 },
  studio: { active: 0, pending: 0 },
};

interface UserMemoryState {
  active: UserMemoryItem[];
  pending: UserMemoryItem[];
  counts: Record<UserMemoryCategory, UserMemoryCounts>;
  pendingTotal: number;
  maxItems: number;
  maxItemChars: number;
  loadState: LoadState;
  loadError: string | null;
  /** Chiavi delle scritture in corso: «create», «update:ID», «delete:ID», «approve:ID», «reject:ID». */
  busy: Record<string, boolean>;
  /** Errore dell'ultima approvazione/ignora/eliminazione (le scritture con form riportano l'errore al chiamante). */
  actionError: string | null;
  /** Proposte nate durante la sessione che l'utente non ha ancora visto: alimentano il toast «Salva / Ignora». */
  toastQueue: UserMemoryItem[];

  load: () => Promise<void>;
  /** Solo il numero di proposte in attesa (badge della sidebar): una richiesta leggera, mai un errore visibile. */
  refreshPendingCount: () => Promise<void>;
  create: (input: UserMemoryInput, onConflict?: UserMemoryConflictMode) => Promise<WriteResult>;
  update: (id: string, patch: Partial<UserMemoryInput>, onConflict?: UserMemoryConflictMode) => Promise<WriteResult>;
  remove: (id: string) => Promise<boolean>;
  approve: (id: string) => Promise<boolean>;
  reject: (id: string) => Promise<boolean>;
  clearActionError: () => void;
  /** Chiude il toast: le proposte restano in attesa (badge nella sidebar). */
  dismissToast: () => void;
  reset: () => void;
}

let loadSeq = 0;
/** Proposte già annunciate (o già viste): non tornano nel toast. */
let announced = new Set<string>();
/** Il primo controllo dopo l'avvio fa da base: ciò che c'era prima di aprire l'app non appare come «novità». */
let baselineDone = false;

const INITIAL = {
  active: [] as UserMemoryItem[],
  pending: [] as UserMemoryItem[],
  counts: EMPTY_COUNTS,
  pendingTotal: 0,
  maxItems: 0,
  maxItemChars: 500,
  loadState: "idle" as LoadState,
  loadError: null as string | null,
  busy: {} as Record<string, boolean>,
  actionError: null as string | null,
  toastQueue: [] as UserMemoryItem[],
};

export const useUserMemoryStore = create<UserMemoryState>()((set, get) => {
  const setBusy = (key: string, on: boolean) =>
    set((s) => {
      const busy = { ...s.busy };
      if (on) busy[key] = true;
      else delete busy[key];
      return { busy };
    });

  /** Esegue una scrittura che restituisce l'esito al chiamante; dopo un successo rilegge la lista. */
  async function write(key: string, run: () => Promise<unknown>): Promise<WriteResult> {
    setBusy(key, true);
    try {
      const result = await run();
      await get().load();
      return { ok: true, outcome: (result as { outcome?: UserMemoryOutcome } | null | undefined)?.outcome };
    } catch (err) {
      return { ok: false, failure: failureOf(err) };
    } finally {
      setBusy(key, false);
    }
  }

  /** Scrittura senza form (approva, ignora, elimina): l'errore va nel banner; se la voce non c'è più si rilegge. */
  async function act(key: string, run: () => Promise<unknown>): Promise<boolean> {
    set({ actionError: null });
    setBusy(key, true);
    try {
      await run();
      await get().load();
      return true;
    } catch (err) {
      const failure = failureOf(err);
      set({ actionError: failure.message });
      if (failure.code === "not_found" || failure.code === "not_pending") await get().load();
      return false;
    } finally {
      setBusy(key, false);
    }
  }

  return {
    ...INITIAL,

    load: async () => {
      const seq = ++loadSeq;
      if (get().loadState !== "ready") set({ loadState: "loading", loadError: null });
      try {
        const [active, pending] = await Promise.all([
          apiListUserMemory({ status: "active" }),
          apiListUserMemory({ status: "pending" }),
        ]);
        if (seq !== loadSeq) return; // una lettura più recente ha già risposto
        for (const p of pending.items) announced.add(p.id); // chi guarda la lista non ha bisogno del toast
        baselineDone = true;
        set({
          toastQueue: get().toastQueue.filter((i) => pending.items.some((p) => p.id === i.id)),
          active: active.items,
          pending: pending.items,
          counts: active.counts,
          pendingTotal: active.pending_total,
          maxItems: active.max_items,
          maxItemChars: active.max_item_chars,
          loadState: "ready",
          loadError: null,
        });
      } catch (err) {
        if (seq !== loadSeq) return;
        set({ loadState: get().loadState === "ready" ? "ready" : "error", loadError: failureOf(err).message });
      }
    },

    refreshPendingCount: async () => {
      const seq = loadSeq;
      try {
        const res = await apiListUserMemory({ status: "pending" });
        if (seq !== loadSeq) return; // nel frattempo una lettura completa (o un reset) ha deciso
        const stillPending = new Set(res.items.map((i) => i.id));
        let queue = get().toastQueue.filter((i) => stillPending.has(i.id));
        if (baselineDone) {
          const fresh = res.items.filter((i) => !announced.has(i.id));
          queue = [...queue, ...fresh];
        }
        for (const i of res.items) announced.add(i.id);
        baselineDone = true;
        set({ pendingTotal: res.pending_total, toastQueue: queue });
      } catch {
        /* il badge resta com'è: non è un'azione dell'utente */
      }
    },

    create: (input, onConflict = "ask") =>
      write("create", () => apiCreateUserMemory({ ...input, on_conflict: onConflict })),

    update: (id, patch, onConflict = "ask") =>
      write(`update:${id}`, () => apiUpdateUserMemory(id, { ...patch, on_conflict: onConflict })),

    remove: (id) => act(`delete:${id}`, () => apiDeleteUserMemory(id)),
    approve: (id) => act(`approve:${id}`, () => apiApproveUserMemory(id)),
    reject: (id) => act(`reject:${id}`, () => apiRejectUserMemory(id)),

    clearActionError: () => set({ actionError: null }),
    dismissToast: () => set({ toastQueue: [] }),
    reset: () => {
      loadSeq++;
      announced = new Set();
      baselineDone = false;
      set({ ...INITIAL, busy: {} });
    },
  };
});
