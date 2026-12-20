"use client";

import React, { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, Route } from "lucide-react";
import { AnimatePresence, motion } from "framer-motion";
import { cn } from "@/lib/utils";
import { useJarvisStore } from "@/store";
import { ROUTE_CHOICES } from "@/lib/route";

/** Selettore manuale della rotta (Auto/Diretta/RAG/Grafo+Agente/Web) nella riga sopra al composer. */
export default function RouteSelector() {
  const choice = useJarvisStore((s) => s.routeChoice);
  const setChoice = useJarvisStore((s) => s.setRouteChoice);
  const routerOn = useJarvisStore((s) => s.settings.agentMode !== false);
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const current = ROUTE_CHOICES.find((c) => c.id === choice) ?? ROUTE_CHOICES[0];
  const manual = routerOn && current.id !== "auto";

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="relative" ref={ref}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        disabled={!routerOn}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`Rotta della risposta: ${routerOn ? current.label : "solo chat classica"}`}
        title={routerOn ? current.hint : "Il router è spento (Impostazioni): si usa solo la chat classica"}
        className={cn(
          "flex items-center gap-1.5 rounded-lg px-2 py-1 text-xs transition-[background-color,color,transform] duration-150 ease-out-strong active:scale-[0.97] disabled:opacity-40",
          manual ? "bg-accent-muted text-text-primary" : "text-text-muted hover:bg-white/5 hover:text-text-secondary"
        )}
      >
        <Route className="h-3 w-3 flex-shrink-0" aria-hidden />
        <span className="text-[0.7rem]">{routerOn ? current.label : "Classica"}</span>
        <ChevronDown className={cn("h-3 w-3 flex-shrink-0 transition-transform duration-200 ease-out-strong", open && "rotate-180")} />
      </button>
      <AnimatePresence>
        {open && routerOn && (
          <motion.div
            key="route-popover"
            role="listbox"
            aria-label="Rotta della risposta"
            className="absolute bottom-full left-0 z-20 mb-1.5 min-w-[260px] rounded-xl border border-border bg-surface-overlay p-1 shadow-popover"
            style={{ transformOrigin: "bottom left" }}
            initial={{ opacity: 0, scale: 0.95, y: 4 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.97, y: 2 }}
            transition={{ duration: 0.15, ease: [0.23, 1, 0.32, 1] }}
          >
            {ROUTE_CHOICES.map((c) => {
              const selected = c.id === choice;
              return (
                <button
                  key={c.id}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  onClick={() => {
                    setChoice(c.id);
                    setOpen(false);
                  }}
                  className={cn(
                    "flex w-full items-start gap-2 rounded-lg px-3 py-2 text-left transition-colors duration-150",
                    selected ? "bg-accent-muted text-text-primary" : "text-text-secondary hover:bg-white/5 hover:text-text-primary"
                  )}
                >
                  <span className="flex-1">
                    <span className="block text-xs font-medium">{c.label}</span>
                    <span className="block text-2xs text-text-muted">{c.hint}</span>
                  </span>
                  {selected && <Check className="mt-0.5 h-3.5 w-3.5 flex-shrink-0 text-accent-hover" />}
                </button>
              );
            })}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
