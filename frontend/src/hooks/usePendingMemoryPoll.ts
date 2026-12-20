/**
 * JARVIS 2.2 — Tiene aggiornato il numero di proposte di memoria in attesa (badge «Memoria N» e toast).
 * - all'avvio e ogni `intervalMs` mentre la scheda è visibile (con la vista Memoria aperta rilegge l'intera lista);
 * - dopo ogni risposta (fine dello streaming) ricontrolla dopo pochi secondi: il Reflection Worker lavora in background
 *   e le proposte nuove devono comparire subito, non al prossimo giro.
 */
"use client";

import { useEffect, useRef } from "react";
import { useJarvisStore } from "@/store";
import { useUserMemoryStore } from "@/store/userMemory";

export const PENDING_POLL_MS = 30_000;
/** Ricontrolli dopo una risposta: il worker può impiegare qualche secondo (un giro di LLM). */
export const AFTER_ANSWER_DELAYS_MS: readonly number[] = [4_000, 12_000];

export function usePendingMemoryPoll(
  enabled: boolean,
  memoryViewOpen: boolean,
  intervalMs: number = PENDING_POLL_MS,
  afterAnswerDelays: readonly number[] = AFTER_ANSWER_DELAYS_MS,
) {
  const isStreaming = useJarvisStore((s) => s.isStreaming);
  const wasStreaming = useRef(false);

  useEffect(() => {
    if (!enabled) {
      useUserMemoryStore.getState().reset(); // sessione chiusa: nessun dato dell'utente precedente
      return;
    }
    const tick = () => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      const store = useUserMemoryStore.getState();
      void (memoryViewOpen ? store.load() : store.refreshPendingCount());
    };
    void useUserMemoryStore.getState().refreshPendingCount();
    const id = setInterval(tick, intervalMs);
    return () => clearInterval(id);
  }, [enabled, memoryViewOpen, intervalMs]);

  useEffect(() => {
    const finished = wasStreaming.current && !isStreaming;
    wasStreaming.current = isStreaming;
    if (!enabled || !finished) return;
    const timers = afterAnswerDelays.map((ms) =>
      setTimeout(() => {
        const store = useUserMemoryStore.getState();
        void (memoryViewOpen ? store.load() : store.refreshPendingCount());
      }, ms),
    );
    return () => timers.forEach(clearTimeout);
  }, [isStreaming, enabled, memoryViewOpen, afterAnswerDelays]);
}
