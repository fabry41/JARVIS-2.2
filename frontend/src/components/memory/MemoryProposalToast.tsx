"use client";

import React, { useEffect } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Brain, X } from "lucide-react";
import { Button } from "@/components/ui/primitives";
import { useJarvisStore } from "@/store";
import { useUserMemoryStore } from "@/store/userMemory";

/** Dopo quanto il toast si ritira da solo: la proposta resta in attesa (badge nella sidebar). */
export const TOAST_MS = 20_000;

/**
 * Apprendimento proattivo: quando JARVIS deduce qualcosa di nuovo dalla conversazione lo propone qui con [Salva] / [Ignora].
 * Non compare nella vista Memoria (lì le proposte si vedono già). Una proposta alla volta, la più vecchia per prima.
 */
export default function MemoryProposalToast({ durationMs = TOAST_MS }: { durationMs?: number }) {
  const head = useUserMemoryStore((s) => s.toastQueue[0] ?? null);
  const more = useUserMemoryStore((s) => Math.max(0, s.toastQueue.length - 1));
  const busy = useUserMemoryStore((s) => (head ? !!s.busy[`approve:${head.id}`] || !!s.busy[`reject:${head.id}`] : false));
  const activeView = useJarvisStore((s) => s.activeView);
  const setView = useJarvisStore((s) => s.setView);
  const visible = !!head && activeView !== "memory";

  // Il timer riparte a ogni nuova proposta in testa.
  const headId = head?.id ?? null;
  useEffect(() => {
    if (!headId || !visible) return;
    const t = setTimeout(() => useUserMemoryStore.getState().dismissToast(), durationMs);
    return () => clearTimeout(t);
  }, [headId, visible, durationMs]);

  return (
    <div className="pointer-events-none fixed bottom-4 right-4 z-40 w-[min(24rem,calc(100vw-2rem))]">
      <AnimatePresence>
        {visible && head && (
          <motion.div
            key={head.id}
            role="status"
            data-testid="memory-toast"
            className="pointer-events-auto rounded-xl border border-accent/30 bg-surface-raised p-4 shadow-panel"
            initial={{ opacity: 0, y: 12, scale: 0.98 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 8 }}
            transition={{ duration: 0.2, ease: [0.23, 1, 0.32, 1] }}
          >
            <div className="flex items-start gap-2.5">
              <Brain className="mt-0.5 h-4 w-4 flex-shrink-0 text-accent-hover" aria-hidden />
              <div className="min-w-0 flex-1">
                <p className="text-xs font-medium text-text-secondary">JARVIS ha imparato qualcosa. Lo ricordo?</p>
                <p data-testid="toast-content" className="mt-1 break-words text-sm leading-snug text-text-primary">{head.content}</p>
                {head.supersedes_content && (
                  <p data-testid="toast-supersedes" className="mt-1.5 rounded-md bg-status-warn/10 px-2 py-1 text-xs text-text-secondary">
                    <span className="font-medium text-status-warn">Sostituirà:</span> {head.supersedes_content}
                  </p>
                )}
              </div>
              <button
                type="button"
                aria-label="Chiudi"
                onClick={() => useUserMemoryStore.getState().dismissToast()}
                className="rounded-md p-1 text-text-muted transition-colors hover:bg-white/5 hover:text-text-primary"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
            <div className="mt-3 flex items-center gap-2">
              <button
                type="button"
                onClick={() => { useUserMemoryStore.getState().dismissToast(); setView("memory"); }}
                className="text-xs text-text-muted underline-offset-2 hover:text-text-secondary hover:underline"
              >
                {more > 0 ? `Vedi tutte (+${more})` : "Apri Memoria"}
              </button>
              <span className="flex-1" />
              <Button size="sm" variant="outline" disabled={busy} onClick={() => void useUserMemoryStore.getState().reject(head.id)}>
                Ignora
              </Button>
              <Button size="sm" disabled={busy} onClick={() => void useUserMemoryStore.getState().approve(head.id)}>
                {head.supersedes_content ? "Salva e sostituisci" : "Salva"}
              </Button>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
