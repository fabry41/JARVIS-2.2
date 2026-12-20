"use client";

import React, { useEffect, useRef, useState } from "react";
import { ChevronRight } from "lucide-react";
import { cn } from "@/lib/utils";

interface ReasoningBlockProps {
  /** Testo del ragionamento del modello. */
  text: string;
  /** true finché il modello sta ancora ragionando (nessuna risposta è ancora iniziata). */
  thinking: boolean;
}

/**
 * Blocco "Ragionamento" a scomparsa.
 * Mentre il modello pensa è aperto e mostra il pensiero in diretta; appena inizia la risposta si chiude da solo.
 * Se l'utente lo apre o lo chiude a mano, la sua scelta vince sulla regola automatica.
 */
export default function ReasoningBlock({ text, thinking }: ReasoningBlockProps) {
  const [userOpen, setUserOpen] = useState<boolean | null>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  const open = userOpen ?? thinking;

  // Durante il pensiero in diretta il riquadro segue l'ultima riga.
  useEffect(() => {
    const el = bodyRef.current;
    if (el && thinking && open) el.scrollTop = el.scrollHeight;
  }, [text, thinking, open]);

  return (
    <div className="w-full">
      <button
        type="button"
        onClick={() => setUserOpen(!open)}
        aria-expanded={open}
        className="group/reason flex items-center gap-1.5 rounded-md py-0.5 pr-1.5 text-xs text-text-muted transition-colors duration-150 hover:text-text-secondary"
      >
        <ChevronRight
          className={cn("h-3.5 w-3.5 transition-transform duration-200 ease-out-strong", open && "rotate-90")}
        />
        {thinking ? (
          <span className="animate-shimmer bg-[linear-gradient(110deg,#71717a_30%,#f4f4f5_50%,#71717a_70%)] bg-[length:250%_100%] bg-clip-text text-transparent">
            Sto ragionando…
          </span>
        ) : (
          <span>Ragionamento</span>
        )}
      </button>

      {/* Apertura/chiusura animata dell'altezza (grid-rows 0fr → 1fr): niente altezze misurate in JS */}
      <div
        className={cn(
          "grid transition-[grid-template-rows,opacity] duration-300 ease-out-expo",
          open ? "grid-rows-[1fr] opacity-100" : "grid-rows-[0fr] opacity-0"
        )}
      >
        <div className="min-h-0 overflow-hidden">
          <div
            ref={bodyRef}
            className="mt-1.5 max-h-56 overflow-y-auto whitespace-pre-wrap break-words border-l border-border-strong pl-3 text-[0.8125rem] leading-relaxed text-text-muted"
          >
            {text.trim()}
          </div>
        </div>
      </div>
    </div>
  );
}
