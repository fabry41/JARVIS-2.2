"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { motion, useReducedMotion } from "framer-motion";
import { Maximize2, Minus, Plus, X } from "lucide-react";
import { cn } from "@/lib/utils";

const EASE_OUT: [number, number, number, number] = [0.23, 1, 0.32, 1];
const MIN_ZOOM = 1;
const MAX_ZOOM = 4;
const STEP = 0.5;

interface LightboxProps {
  src: string;
  alt: string;
  onClose: () => void;
  /** Didascalia sotto l'immagine (es. «file.pdf · pagina 3»). */
  caption?: string;
}

const clamp = (z: number) => Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, z));

const CTRL_BTN =
  "flex h-9 w-9 items-center justify-center rounded-lg text-text-secondary " +
  "transition-[transform,background-color,color] duration-150 ease-out-strong " +
  "hover:bg-white/10 hover:text-text-primary active:scale-90 disabled:opacity-40 disabled:active:scale-100 " +
  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-hover/60";

/**
 * Immagine a tutto schermo con zoom. Si chiude con Esc, clic sullo sfondo o «Chiudi»; `+` `-` `0` e i pulsanti
 * cambiano lo zoom, il doppio clic alterna adattata/ingrandita, e da ingrandita si scorre trascinando.
 */
export default function Lightbox({ src, alt, onClose, caption }: LightboxProps) {
  const reduce = useReducedMotion();
  const [zoom, setZoom] = useState(1);
  const [mounted, setMounted] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const dragRef = useRef<{ x: number; y: number; left: number; top: number } | null>(null);
  const [dragging, setDragging] = useState(false);

  useEffect(() => setMounted(true), []);

  // Focus sul pulsante «Chiudi» e ritorno all'elemento che ha aperto la lightbox; sotto la pagina non scorre.
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    closeRef.current?.focus();
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = overflow;
      previous?.focus?.();
    };
  }, [mounted]);

  const zoomIn = useCallback(() => setZoom((z) => clamp(z + STEP)), []);
  const zoomOut = useCallback(() => setZoom((z) => clamp(z - STEP)), []);
  const fit = useCallback(() => setZoom(1), []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onClose();
      } else if (e.key === "+" || e.key === "=") zoomIn();
      else if (e.key === "-" || e.key === "_") zoomOut();
      else if (e.key === "0") fit();
      else if (e.key === "Tab") {
        // Il focus resta dentro la finestra: i controlli sono pochi e tutti nella barra.
        const nodes = Array.from(
          document.querySelectorAll<HTMLElement>('[data-lightbox] button:not([disabled])')
        );
        if (nodes.length === 0) return;
        const first = nodes[0];
        const last = nodes[nodes.length - 1];
        const active = document.activeElement;
        if (e.shiftKey && active === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && active === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, [onClose, zoomIn, zoomOut, fit]);

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    const el = scrollRef.current;
    if (!el || zoom <= 1) return;
    dragRef.current = { x: e.clientX, y: e.clientY, left: el.scrollLeft, top: el.scrollTop };
    setDragging(true);
    try {
      e.currentTarget.setPointerCapture?.(e.pointerId);
    } catch {
      /* ambienti senza pointer capture */
    }
  };
  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current;
    const el = scrollRef.current;
    if (!d || !el) return;
    el.scrollLeft = d.left - (e.clientX - d.x);
    el.scrollTop = d.top - (e.clientY - d.y);
  };
  const endDrag = () => {
    dragRef.current = null;
    setDragging(false);
  };

  if (!mounted) return null;

  return createPortal(
    <motion.div
      data-lightbox
      role="dialog"
      aria-modal="true"
      aria-label={caption ? `${alt} — ${caption}` : alt}
      className="fixed inset-0 z-[60] flex flex-col bg-black/85 backdrop-blur-sm"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      transition={{ duration: reduce ? 0 : 0.18, ease: EASE_OUT }}
      onClick={onClose}
    >
      {/* Barra dei comandi */}
      <div
        className="flex items-center justify-between gap-3 px-3 py-2.5"
        onClick={(e) => e.stopPropagation()}
      >
        <p className="min-w-0 truncate px-1 text-xs text-text-secondary">{caption ?? ""}</p>
        <div className="flex flex-shrink-0 items-center gap-1">
          <button type="button" className={CTRL_BTN} onClick={zoomOut} disabled={zoom <= MIN_ZOOM} aria-label="Riduci zoom">
            <Minus className="h-4 w-4" aria-hidden />
          </button>
          <span className="min-w-[3rem] text-center font-mono text-2xs text-text-muted" aria-live="polite">
            {Math.round(zoom * 100)}%
          </span>
          <button type="button" className={CTRL_BTN} onClick={zoomIn} disabled={zoom >= MAX_ZOOM} aria-label="Ingrandisci">
            <Plus className="h-4 w-4" aria-hidden />
          </button>
          <button type="button" className={CTRL_BTN} onClick={fit} disabled={zoom === 1} aria-label="Adatta alla finestra">
            <Maximize2 className="h-4 w-4" aria-hidden />
          </button>
          <button ref={closeRef} type="button" className={CTRL_BTN} onClick={onClose} aria-label="Chiudi">
            <X className="h-4 w-4" aria-hidden />
          </button>
        </div>
      </div>

      {/* Area dell'immagine: da ingrandita si scorre (anche trascinando) */}
      <div
        ref={scrollRef}
        data-testid="lightbox-viewport"
        className={cn(
          "min-h-0 flex-1 overflow-auto px-3 pb-4",
          zoom > 1 ? (dragging ? "cursor-grabbing" : "cursor-grab") : "cursor-default"
        )}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onClick={(e) => {
          if (e.target === e.currentTarget) onClose();
        }}
      >
        <div
          className="mx-auto flex min-h-full items-center justify-center"
          style={{ width: `${zoom * 100}%` }}
          onClick={(e) => {
            if (e.target === e.currentTarget) onClose();
          }}
        >
          {/* eslint-disable-next-line @next/next/no-img-element -- data-URI o blob: già in memoria */}
          <img
            src={src}
            alt={alt}
            draggable={false}
            onClick={(e) => e.stopPropagation()}
            onDoubleClick={() => setZoom((z) => (z > 1 ? 1 : 2))}
            className="max-h-[calc(100vh-5.5rem)] w-full select-none rounded-lg object-contain shadow-popover"
            style={zoom > 1 ? { maxHeight: "none" } : undefined}
          />
        </div>
      </div>
    </motion.div>,
    document.body
  );
}
