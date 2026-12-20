"use client";

import React from "react";
import { AnimatePresence, motion } from "framer-motion";
import { cn } from "@/lib/utils";

// Curva "out" forte (Emil Kowalski): parte subito, arriva morbida. Stessa di tailwind `ease-out-strong`.
const EASE_OUT: [number, number, number, number] = [0.23, 1, 0.32, 1];

// ---------------------------------------------------------------------------
// Button
// ---------------------------------------------------------------------------
interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "primary" | "ghost" | "danger" | "outline";
  size?: "sm" | "md" | "lg";
}

export function Button({
  variant = "primary",
  size = "md",
  className,
  children,
  ...props
}: ButtonProps) {
  return (
    <button
      className={cn(
        // active:scale-[0.97] = il bottone "risponde" al tocco. Solo transform/colori, mai `all`.
        "inline-flex items-center justify-center gap-2 rounded-lg font-medium",
        "transition-[transform,background-color,color,border-color,opacity] duration-150 ease-out-strong",
        "active:scale-[0.97] disabled:active:scale-100",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-hover/60 focus-visible:ring-offset-2 focus-visible:ring-offset-surface-raised",
        "disabled:opacity-40 disabled:cursor-not-allowed",
        {
          "bg-accent text-white shadow-inset-hi hover:bg-accent-hover": variant === "primary",
          "bg-transparent text-text-secondary hover:bg-white/5 hover:text-text-primary":
            variant === "ghost",
          "bg-transparent text-status-error hover:bg-status-error/10 hover:text-red-300":
            variant === "danger",
          "border border-border-strong text-text-secondary hover:bg-white/5 hover:text-text-primary":
            variant === "outline",
        },
        {
          "h-7 px-2.5 text-xs": size === "sm",
          "h-9 px-4 text-sm": size === "md",
          "h-11 px-6 text-base": size === "lg",
        },
        className
      )}
      {...props}
    >
      {children}
    </button>
  );
}

// ---------------------------------------------------------------------------
// Input
// ---------------------------------------------------------------------------
interface InputProps extends React.InputHTMLAttributes<HTMLInputElement> {
  label?: string;
  error?: string;
}

export function Input({ label, error, className, id, ...props }: InputProps) {
  const inputId = id ?? label?.toLowerCase().replace(/\s+/g, "-");
  return (
    <div className="flex flex-col gap-1.5">
      {label && (
        <label htmlFor={inputId} className="text-xs font-medium text-text-secondary">
          {label}
        </label>
      )}
      <input
        id={inputId}
        className={cn(
          "h-9 w-full rounded-lg border border-border bg-surface-overlay px-3 text-sm text-text-primary placeholder:text-text-muted",
          "transition-[border-color,box-shadow] duration-150 ease-out-strong",
          "hover:border-border-strong",
          "focus:border-accent/70 focus:outline-none focus:ring-2 focus:ring-accent/20",
          error && "border-status-error/70 focus:border-status-error focus:ring-status-error/20",
          className
        )}
        {...props}
      />
      {error && <p className="text-2xs text-status-error">{error}</p>}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Select (menu a tendina nativo, stesso aspetto degli Input: accessibile e usabile da tastiera/touch)
// ---------------------------------------------------------------------------
interface SelectProps extends React.SelectHTMLAttributes<HTMLSelectElement> {
  label?: string;
}

export function Select({ label, className, id, children, ...props }: SelectProps) {
  const selectId = id ?? label?.toLowerCase().replace(/\s+/g, "-");
  return (
    <div className="flex flex-col gap-1.5">
      {label && (
        <label htmlFor={selectId} className="text-xs font-medium text-text-secondary">
          {label}
        </label>
      )}
      <select
        id={selectId}
        className={cn(
          "h-9 w-full rounded-lg border border-border bg-surface-overlay px-3 text-sm text-text-primary",
          "transition-[border-color,box-shadow] duration-150 ease-out-strong",
          "hover:border-border-strong",
          "focus:border-accent/70 focus:outline-none focus:ring-2 focus:ring-accent/20",
          className
        )}
        {...props}
      >
        {children}
      </select>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Textarea
// ---------------------------------------------------------------------------
interface TextareaProps extends React.TextareaHTMLAttributes<HTMLTextAreaElement> {
  label?: string;
}

export function Textarea({ label, className, id, ...props }: TextareaProps) {
  const taId = id ?? label?.toLowerCase().replace(/\s+/g, "-");
  return (
    <div className="flex flex-col gap-1.5">
      {label && (
        <label htmlFor={taId} className="text-xs font-medium text-text-secondary">
          {label}
        </label>
      )}
      <textarea
        id={taId}
        className={cn(
          "w-full rounded-lg border border-border bg-surface-overlay px-3 py-2 text-sm text-text-primary placeholder:text-text-muted",
          "transition-[border-color,box-shadow] duration-150 ease-out-strong",
          "hover:border-border-strong",
          "focus:border-accent/70 focus:outline-none focus:ring-2 focus:ring-accent/20",
          "resize-none",
          className
        )}
        {...props}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Modal — stessa API di prima (open, onClose, title, children); ora con entrata/uscita animate.
// Il pannello nasce da scale 0.96 (mai da 0) e il fondale sfuma: niente "pop" brusco.
// ---------------------------------------------------------------------------
interface ModalProps {
  open: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
  /** Pannello più largo (es. per leggere un testo lungo). */
  wide?: boolean;
}

/**
 * Classe del contenitore dei pulsanti di una modale: resta incollato in fondo al riquadro mentre il contenuto scorre,
 * così [Approva]/[Salva] sono sempre raggiungibili anche su iPhone con modali lunghe. Si combina con le classi flex locali.
 */
export const modalFooterClass =
  "sticky bottom-0 z-10 -mx-6 -mb-6 mt-4 border-t border-white/5 bg-surface-raised px-6 py-4";

export function Modal({ open, onClose, title, children, wide = false }: ModalProps) {
  return (
    <AnimatePresence>
      {open && (
        <motion.div
          key="modal"
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          // Zone sicure dell'iPhone (notch, barra home): il riquadro non finisce mai sotto.
          style={{
            paddingTop: "max(1rem, env(safe-area-inset-top))",
            paddingBottom: "max(1rem, env(safe-area-inset-bottom))",
          }}
          onClick={onClose}
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.18, ease: EASE_OUT }}
        >
          <div className="absolute inset-0 bg-black/60 backdrop-blur-sm" />
          <motion.div
            data-testid="modal-panel"
            className={cn(
              // Colonna con altezza massima = schermo visibile: titolo fisso, corpo scorrevole.
              "relative z-10 flex max-h-[calc(100vh-2rem)] w-full flex-col overflow-hidden rounded-xl border border-border bg-surface-raised shadow-panel",
              wide ? "max-w-2xl" : "max-w-md"
            )}
            // 100dvh = altezza reale visibile su mobile (la riga sopra in vh è il ripiego per i browser vecchi).
            style={{
              maxHeight:
                "calc(100dvh - 2rem - env(safe-area-inset-top, 0px) - env(safe-area-inset-bottom, 0px))",
            }}
            onClick={(e) => e.stopPropagation()}
            initial={{ opacity: 0, scale: 0.96, y: 8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.98, y: 4 }}
            transition={{ duration: 0.22, ease: EASE_OUT }}
          >
            <h2 className="shrink-0 px-6 pb-4 pt-6 text-base font-semibold tracking-tight text-text-primary">{title}</h2>
            <div
              data-testid="modal-body"
              className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-6 pb-6 [-webkit-overflow-scrolling:touch]"
              style={{ touchAction: "pan-y" }}
            >
              {children}
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

// ---------------------------------------------------------------------------
// StatusDot (semaforo verde/giallo/rosso per diagnostica)
// ---------------------------------------------------------------------------
type StatusLevel = "ok" | "warn" | "error" | "unknown";

export function StatusDot({ status }: { status: StatusLevel }) {
  return (
    <span
      className={cn("inline-block h-2 w-2 rounded-full flex-shrink-0", {
        "bg-status-ok shadow-[0_0_8px_rgba(52,211,153,0.6)]": status === "ok",
        "bg-status-warn": status === "warn",
        "bg-status-error": status === "error",
        "bg-text-muted": status === "unknown",
      })}
    />
  );
}

// ---------------------------------------------------------------------------
// Tooltip semplice (CSS-only). Ritardo di 300ms all'apertura per non lampeggiare
// quando il mouse attraversa i controlli.
// ---------------------------------------------------------------------------
export function Tooltip({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="group relative inline-flex">
      {children}
      <div
        className={cn(
          "pointer-events-none absolute bottom-full left-1/2 mb-1.5 -translate-x-1/2 whitespace-nowrap rounded-md border border-border bg-surface-overlay px-2 py-1 text-2xs text-text-secondary shadow-popover",
          "opacity-0 transition-opacity duration-150 ease-out-strong",
          "group-hover:opacity-100 group-hover:delay-300"
        )}
      >
        {label}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Card — superficie standard (bordo sottile white/5 + riflesso interno in alto)
// ---------------------------------------------------------------------------
export function Card({ className, children, ...props }: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      className={cn("rounded-xl border border-white/5 bg-surface-raised shadow-inset-hi", className)}
      {...props}
    >
      {children}
    </div>
  );
}

// ---------------------------------------------------------------------------
// SectionLabel — titoletto maiuscolo di una sezione dentro una Card
// ---------------------------------------------------------------------------
export function SectionLabel({ children, className }: { children: React.ReactNode; className?: string }) {
  return (
    <p className={cn("text-2xs font-semibold uppercase tracking-[0.08em] text-text-muted", className)}>
      {children}
    </p>
  );
}

// ---------------------------------------------------------------------------
// StatusBadge — pillola con semaforo e testo ("Attivo", "Degradato", "Non raggiungibile")
// ---------------------------------------------------------------------------
const STATUS_LABEL: Record<StatusLevel, string> = {
  ok: "Attivo",
  warn: "Degradato",
  error: "Non raggiungibile",
  unknown: "Sconosciuto",
};

export function StatusBadge({ status }: { status: StatusLevel }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-2xs font-medium",
        {
          "border-status-ok/20 bg-status-ok/10 text-status-ok": status === "ok",
          "border-status-warn/20 bg-status-warn/10 text-status-warn": status === "warn",
          "border-status-error/20 bg-status-error/10 text-status-error": status === "error",
          "border-white/10 bg-white/5 text-text-muted": status === "unknown",
        }
      )}
    >
      <StatusDot status={status} />
      {STATUS_LABEL[status]}
    </span>
  );
}

// ---------------------------------------------------------------------------
// Meter — barra di utilizzo (RAM/CPU). La larghezza si anima; il colore avverte quando ci si avvicina al limite.
// ---------------------------------------------------------------------------
export function Meter({
  label,
  value,
  detail,
}: {
  label: string;
  value: number;
  detail?: string;
}) {
  const pct = Math.max(0, Math.min(100, Number.isFinite(value) ? value : 0));
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-baseline justify-between text-xs">
        <span className="font-medium text-text-secondary">{label}</span>
        <span className="font-mono text-text-primary">{pct.toFixed(0)}%</span>
      </div>
      <div
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        className="h-1.5 overflow-hidden rounded-full bg-white/5"
      >
        <motion.div
          className={cn("h-full rounded-full", {
            "bg-accent": pct < 70,
            "bg-status-warn": pct >= 70 && pct < 90,
            "bg-status-error": pct >= 90,
          })}
          initial={{ width: 0 }}
          animate={{ width: `${pct}%` }}
          transition={{ duration: 0.6, ease: EASE_OUT }}
        />
      </div>
      {detail && <span className="text-2xs text-text-muted">{detail}</span>}
    </div>
  );
}
