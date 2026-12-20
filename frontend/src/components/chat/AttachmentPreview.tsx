"use client";

import React from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import { Cloud, ImageIcon, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { ATTACH_MODES, DIRECT_FOLLOWUP_HINT, VISION_ROUTER_MODEL, type AttachMode } from "@/lib/documents";
import type { PendingImage } from "@/hooks/useAttachments";

const EASE_OUT: [number, number, number, number] = [0.23, 1, 0.32, 1];

interface AttachmentPreviewProps {
  items: PendingImage[];
  onRemove: (id: string) => void;
  mode: AttachMode;
  onModeChange: (mode: AttachMode) => void;
  /** Con «Mostra al modello»: quale modello le guarda (`chat` = quello scelto nel composer). */
  directTarget: "chat" | "router";
  onDirectTargetChange: (target: "chat" | "router") => void;
  /** Nome del modello scelto per la chat, mostrato nella scelta. */
  chatModel: string;
  /** Durante il caricamento non si può cambiare nulla. */
  disabled?: boolean;
}

/**
 * Anteprima delle immagini allegate sopra il composer: miniatura con "X" per toglierla e, sotto, la scelta
 * esplicita di leggerle con la visione cloud (di base spenta: l'OCR locale non fa uscire nulla dal computer).
 * Il tasto "X" è sempre visibile (niente hover: sul telefono non esiste).
 */
export default function AttachmentPreview({
  items,
  onRemove,
  mode,
  onModeChange,
  directTarget,
  onDirectTargetChange,
  chatModel,
  disabled,
}: AttachmentPreviewProps) {
  const reduce = useReducedMotion();

  return (
    <AnimatePresence initial={false}>
      {items.length > 0 && (
        <motion.section
          key="attachments"
          aria-label="Immagini allegate"
          className="overflow-hidden"
          initial={reduce ? { opacity: 0 } : { opacity: 0, height: 0 }}
          animate={reduce ? { opacity: 1 } : { opacity: 1, height: "auto" }}
          exit={reduce ? { opacity: 0 } : { opacity: 0, height: 0 }}
          transition={{ duration: 0.2, ease: EASE_OUT }}
        >
          <div className="mb-2 rounded-2xl border border-border bg-surface-raised p-2.5">
            <ul className="flex flex-wrap gap-2">
              <AnimatePresence initial={false}>
                {items.map((item) => (
                  <motion.li
                    key={item.id}
                    layout={reduce ? false : "position"}
                    className="relative h-16 w-16 flex-shrink-0 list-none"
                    initial={reduce ? { opacity: 0 } : { opacity: 0, scale: 0.85 }}
                    animate={reduce ? { opacity: 1 } : { opacity: 1, scale: 1 }}
                    exit={reduce ? { opacity: 0 } : { opacity: 0, scale: 0.85 }}
                    transition={{ duration: 0.18, ease: EASE_OUT }}
                  >
                    <div className="h-full w-full overflow-hidden rounded-xl border border-white/10 bg-surface-overlay">
                      {item.url ? (
                        // eslint-disable-next-line @next/next/no-img-element -- anteprima locale (blob:), next/image non serve
                        <img src={item.url} alt={item.file.name} className="h-full w-full object-cover" draggable={false} />
                      ) : (
                        <div className="flex h-full w-full items-center justify-center" title={item.file.name}>
                          <ImageIcon className="h-5 w-5 text-text-muted" aria-hidden />
                        </div>
                      )}
                    </div>
                    <button
                      type="button"
                      onClick={() => onRemove(item.id)}
                      disabled={disabled}
                      aria-label={`Rimuovi ${item.file.name}`}
                      className={cn(
                        "absolute -right-1.5 -top-1.5 flex h-5 w-5 items-center justify-center rounded-full",
                        "border border-white/15 bg-surface-overlay text-text-secondary shadow-popover",
                        "transition-[transform,background-color,color] duration-150 ease-out-strong",
                        "hover:bg-status-error/20 hover:text-status-error active:scale-90 disabled:opacity-40"
                      )}
                    >
                      <X className="h-3 w-3" aria-hidden />
                    </button>
                  </motion.li>
                ))}
              </AnimatePresence>
            </ul>

            <fieldset className="mt-2.5 space-y-1" disabled={disabled}>
              <legend className="sr-only">Cosa fare con le immagini</legend>
              {ATTACH_MODES.map((m) => {
                const selected = mode === m.value;
                return (
                  <label
                    key={m.value}
                    className={cn(
                      "flex cursor-pointer items-start gap-2.5 rounded-xl px-2 py-1.5 text-xs transition-colors duration-150",
                      selected ? "bg-white/5" : "hover:bg-white/[0.03]",
                      disabled && "cursor-not-allowed opacity-60"
                    )}
                  >
                    <input
                      type="radio"
                      name="attach-mode"
                      value={m.value}
                      checked={selected}
                      onChange={() => onModeChange(m.value)}
                      className="mt-0.5 h-4 w-4 flex-shrink-0 cursor-pointer accent-indigo-500"
                    />
                    <span className="min-w-0">
                      <span className="flex items-center gap-1.5 font-medium text-text-primary">
                        {m.cloud && <Cloud className="h-3.5 w-3.5 text-accent-hover" aria-hidden />}
                        {m.label}
                      </span>
                      <span
                        className={cn("mt-0.5 block text-2xs leading-snug", selected && m.cloud ? "text-status-warn" : "text-text-muted")}
                        role={selected && m.cloud ? "note" : undefined}
                      >
                        {m.hint}
                      </span>
                    </span>
                  </label>
                );
              })}
            </fieldset>

            {mode === "direct" && (
              <div className="mt-1.5 space-y-1 px-2" role="group" aria-label="Modello che guarda l'immagine">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-text-secondary">
                  <span className="text-text-muted">Modello:</span>
                  <label className="flex cursor-pointer items-center gap-1.5">
                    <input
                      type="radio"
                      name="direct-target"
                      checked={directTarget === "chat"}
                      disabled={disabled}
                      onChange={() => onDirectTargetChange("chat")}
                      className="h-3.5 w-3.5 cursor-pointer accent-indigo-500"
                    />
                    <span>
                      Modello della chat <span className="font-mono">({chatModel || "—"})</span>
                    </span>
                  </label>
                  <label className="flex cursor-pointer items-center gap-1.5">
                    <input
                      type="radio"
                      name="direct-target"
                      checked={directTarget === "router"}
                      disabled={disabled}
                      onChange={() => onDirectTargetChange("router")}
                      className="h-3.5 w-3.5 cursor-pointer accent-indigo-500"
                    />
                    <span className="font-mono">{VISION_ROUTER_MODEL}</span>
                  </label>
                </div>
                <p className="text-2xs leading-snug text-text-muted">{DIRECT_FOLLOWUP_HINT}</p>
              </div>
            )}
          </div>
        </motion.section>
      )}
    </AnimatePresence>
  );
}
