"use client";

import React, { useEffect, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { cn } from "@/lib/utils";

const EASE_OUT: [number, number, number, number] = [0.23, 1, 0.32, 1];

type OrbSize = "sm" | "md" | "lg";
const ORB_PX: Record<OrbSize, number> = { sm: 28, md: 44, lg: 76 };

/** Colore dell'Orb: ragiona (indaco/ciano), usa uno strumento (verde acqua), attende te (ambra), errore (rosso). */
export type OrbTone = "think" | "tool" | "wait" | "error";

const TONE_HALO: Record<OrbTone, string> = {
  think: "bg-[radial-gradient(circle,rgba(99,102,241,0.55),transparent_65%)]",
  tool: "bg-[radial-gradient(circle,rgba(16,185,129,0.5),transparent_65%)]",
  wait: "bg-[radial-gradient(circle,rgba(245,158,11,0.55),transparent_65%)]",
  error: "bg-[radial-gradient(circle,rgba(239,68,68,0.55),transparent_65%)]",
};
const TONE_CONIC: Record<OrbTone, string> = {
  think: "bg-[conic-gradient(from_0deg,#6366f1,#22d3ee,#a78bfa,#f472b6,#6366f1)]",
  tool: "bg-[conic-gradient(from_0deg,#10b981,#22d3ee,#34d399,#06b6d4,#10b981)]",
  wait: "bg-[conic-gradient(from_0deg,#f59e0b,#fbbf24,#fb923c,#f59e0b,#f59e0b)]",
  error: "bg-[conic-gradient(from_0deg,#ef4444,#f97316,#dc2626,#f472b6,#ef4444)]",
};

interface ThinkingOrbProps {
  size?: OrbSize;
  /** true = l'IA sta ragionando/scrivendo (gradiente che ruota, alone che respira). false = sfera calma. */
  active?: boolean;
  /** Colore dello stato (default: ragionamento). */
  tone?: OrbTone;
  className?: string;
}

/**
 * Sfera di vetro che rappresenta JARVIS.
 * - attiva: gradiente conico che ruota dietro a una lente di vetro, riflesso che vaga, alone che respira;
 * - a riposo: sfera statica a costo zero (nessun filtro blur), così decine di avatar nello storico non pesano.
 * Animazioni solo con transform/opacity (GPU) e definite in CSS: nessun JS per frame.
 */
export function ThinkingOrb({ size = "sm", active = false, tone = "think", className }: ThinkingOrbProps) {
  const px = ORB_PX[size];
  return (
    <span
      aria-hidden
      data-orb-tone={active ? tone : undefined}
      className={cn("relative inline-block flex-shrink-0", className)}
      style={{ width: px, height: px }}
    >
      {active && (
        <span className={cn("absolute -inset-[40%] animate-orb-breathe rounded-full blur-md", TONE_HALO[tone])} />
      )}
      <span className="absolute inset-0 overflow-hidden rounded-full bg-[#12122a] shadow-[inset_0_0_0_1px_rgba(255,255,255,0.14)]">
        {active ? (
          <>
            <span className={cn("absolute -inset-1/2 animate-orb-spin opacity-90 blur-[6px]", TONE_CONIC[tone])} />
            <span className="absolute -left-[15%] -top-[10%] h-[65%] w-[65%] animate-orb-drift rounded-full bg-[radial-gradient(circle,rgba(255,255,255,0.7),transparent_70%)] blur-[3px]" />
          </>
        ) : (
          <span className="absolute inset-0 bg-[radial-gradient(circle_at_30%_25%,#c7d2fe,#6366f1_45%,#312e81_100%)]" />
        )}
        {/* Riflesso di vetro: dà volume alla sfera */}
        <span className="absolute inset-0 rounded-full bg-[radial-gradient(circle_at_30%_22%,rgba(255,255,255,0.4),transparent_42%)]" />
      </span>
    </span>
  );
}

const PHRASES = ["Sto pensando", "Ragiono sulla richiesta", "Metto insieme la risposta"];

function ThinkingLabel() {
  const [i, setI] = useState(0);

  useEffect(() => {
    const t = setInterval(() => setI((v) => (v + 1) % PHRASES.length), 2600);
    return () => clearInterval(t);
  }, []);

  return (
    <span role="status" aria-live="polite" className="inline-flex h-7 items-center overflow-hidden text-sm">
      <AnimatePresence mode="wait" initial={false}>
        <motion.span
          key={i}
          className="animate-shimmer bg-[linear-gradient(110deg,#71717a_30%,#f4f4f5_50%,#71717a_70%)] bg-[length:250%_100%] bg-clip-text text-transparent"
          initial={{ opacity: 0, y: 6 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: -6 }}
          transition={{ duration: 0.22, ease: EASE_OUT }}
        >
          {PHRASES[i]}…
        </motion.span>
      </AnimatePresence>
    </span>
  );
}

/**
 * Riga "JARVIS sta ragionando": stessa geometria di un messaggio dell'assistente (orb 28px nella
 * stessa posizione dell'avatar), così quando arriva il primo testo l'orb resta dov'è e cambia solo il contenuto.
 */
export function ThinkingIndicator() {
  return (
    <motion.div
      className="flex w-full gap-3 px-4 py-4"
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.25, ease: EASE_OUT }}
    >
      <div className="mt-0.5 flex-shrink-0">
        <ThinkingOrb size="sm" active />
      </div>
      <ThinkingLabel />
    </motion.div>
  );
}
