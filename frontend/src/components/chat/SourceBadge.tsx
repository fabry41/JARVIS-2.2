"use client";

import React, { createContext, useCallback, useContext, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { FileText, Maximize2, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { confidenceOf, pageLabel } from "@/lib/sources";
import Lightbox from "@/components/ui/Lightbox";
import { usePageImage } from "@/hooks/usePageImage";
import type { SourceRef } from "@/types";

/** Fonti del messaggio che si sta disegnando: i badge `[N]` dentro il Markdown le leggono da qui. */
export const SourcesContext = createContext<Map<number, SourceRef> | null>(null);

const POPOVER_WIDTH = 352; // 22rem
const GAP = 8;
const MARGIN = 12;

interface Placement {
  left: number;
  top?: number;
  bottom?: number;
  maxHeight: number;
}

/** Sotto il badge se c'è posto, altrimenti sopra; sempre dentro lo schermo (il popover vive in un portale). */
function place(rect: DOMRect): Placement {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const width = Math.min(POPOVER_WIDTH, vw - MARGIN * 2);
  const left = Math.max(MARGIN, Math.min(rect.left + rect.width / 2 - width / 2, vw - width - MARGIN));
  const below = vh - rect.bottom - GAP - MARGIN;
  const above = rect.top - GAP - MARGIN;
  if (below >= 220 || below >= above) {
    return { left, top: rect.bottom + GAP, maxHeight: Math.max(140, below) };
  }
  return { left, bottom: vh - rect.top + GAP, maxHeight: Math.max(140, above) };
}

const LEVEL_COLOR = {
  high: "bg-status-ok",
  medium: "bg-status-warn",
  low: "bg-status-error",
} as const;

function ConfidenceRow({ source }: { source: SourceRef }) {
  const c = confidenceOf(source);
  if (c.kind === "position") {
    return (
      <div className="flex flex-col gap-1">
        <span className="inline-flex w-fit items-center rounded-full border border-accent/20 bg-accent-muted px-2 py-0.5 text-2xs font-medium text-accent-hover">
          {c.label}
        </span>
        <p className="text-2xs leading-relaxed text-text-muted">
          Passaggio scelto per la sua posizione nel file (inizio, fine, panoramica o data), non per somiglianza con la
          domanda.
        </p>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-baseline justify-between text-2xs">
        <span className="font-medium text-text-secondary">{c.label}</span>
        <span className="font-mono text-text-primary">{c.percent}%</span>
      </div>
      <div
        role="meter"
        aria-label={c.label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={c.percent}
        className="h-1 overflow-hidden rounded-full bg-white/5"
      >
        <div className={cn("h-full rounded-full", LEVEL_COLOR[c.level ?? "low"])} style={{ width: `${c.percent}%` }} />
      </div>
    </div>
  );
}

/** Immagine della pagina da cui viene il passaggio: miniatura che si apre in una lightbox con zoom. Senza immagine non mostra nulla. */
function PageImage({ source }: { source: SourceRef }) {
  const page = usePageImage(source.doc_id, source.pagina);
  const [zoomed, setZoomed] = useState(false);
  if (page.status === "idle" || page.status === "none") return null;
  if (page.status === "loading") {
    return <div className="h-24 animate-pulse rounded-lg border border-white/5 bg-white/5" aria-label="Carico la pagina…" role="status" />;
  }
  if (page.status === "error") {
    return <p className="text-2xs text-text-muted">Immagine della pagina non disponibile.</p>;
  }
  if (page.status !== "ready") return null;
  const caption = `${source.filename} · ${pageLabel(source)}`;
  return (
    <>
      <button
        type="button"
        onClick={() => setZoomed(true)}
        aria-label={`Ingrandisci la pagina: ${caption}`}
        className="group relative block max-h-40 overflow-hidden rounded-lg border border-white/10 bg-white transition-transform duration-150 ease-out-strong active:scale-[0.99] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-hover/60"
      >
        {/* eslint-disable-next-line @next/next/no-img-element -- blob: locale con autenticazione */}
        <img src={page.url} alt={`Pagina ${source.pagina} di ${source.filename}`} className="w-full object-cover object-top" draggable={false} />
        <span className="absolute bottom-1.5 right-1.5 flex h-6 w-6 items-center justify-center rounded-md bg-black/60 text-white opacity-90">
          <Maximize2 className="h-3 w-3" aria-hidden />
        </span>
      </button>
      {zoomed && <Lightbox src={page.url} alt={`Pagina ${source.pagina} di ${source.filename}`} caption={caption} onClose={() => setZoomed(false)} />}
    </>
  );
}

function SourcePopover({
  source,
  anchor,
  onClose,
  id,
}: {
  source: SourceRef;
  anchor: HTMLElement;
  onClose: () => void;
  id: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<Placement>(() => place(anchor.getBoundingClientRect()));

  const reposition = useCallback(() => setPos(place(anchor.getBoundingClientRect())), [anchor]);

  useLayoutEffect(reposition, [reposition]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
        anchor.focus();
      }
    };
    const onPointer = (e: PointerEvent) => {
      const t = e.target as Node;
      // I clic dentro la lightbox (aperta da qui, ma in un portale) non devono chiudere il popover.
      if (!ref.current?.contains(t) && !anchor.contains(t) && !(t as Element).closest?.("[data-lightbox]")) onClose();
    };
    // Il badge si sposta con la pagina: si riposiziona quando scorre il messaggio o cambia la finestra.
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onPointer);
    window.addEventListener("resize", reposition);
    window.addEventListener("scroll", reposition, true);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onPointer);
      window.removeEventListener("resize", reposition);
      window.removeEventListener("scroll", reposition, true);
    };
  }, [anchor, onClose, reposition]);

  return createPortal(
    <div
      ref={ref}
      id={id}
      role="dialog"
      aria-label={`Fonte ${source.n}: ${source.filename}`}
      style={{
        position: "fixed",
        left: pos.left,
        top: pos.top,
        bottom: pos.bottom,
        width: Math.min(POPOVER_WIDTH, window.innerWidth - MARGIN * 2),
        maxHeight: pos.maxHeight,
      }}
      className="z-50 flex animate-fade-in flex-col gap-3 overflow-hidden rounded-xl border border-white/10 bg-surface-overlay p-3.5 shadow-panel"
    >
      <div className="flex items-start gap-2.5">
        <div className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-lg border border-white/10 bg-surface-raised">
          <FileText className="h-4 w-4 text-text-muted" />
        </div>
        <div className="min-w-0 flex-1">
          <p className="break-words text-sm font-medium leading-snug text-text-primary">{source.filename}</p>
          <p className="mt-0.5 text-2xs text-text-muted">
            {pageLabel(source)} · fonte [{source.n}]
          </p>
        </div>
        <button
          onClick={() => {
            onClose();
            anchor.focus();
          }}
          aria-label="Chiudi"
          className="flex-shrink-0 rounded-md p-1 text-text-muted transition-colors duration-150 hover:bg-white/5 hover:text-text-primary"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>

      <ConfidenceRow source={source} />

      <PageImage source={source} />

      <div className="min-h-0 flex-1 overflow-y-auto rounded-lg border border-white/5 bg-surface px-3 py-2.5">
        <p className="whitespace-pre-wrap break-words text-xs leading-relaxed text-text-secondary">{source.text}</p>
      </div>
    </div>,
    document.body
  );
}

interface SourceBadgeProps {
  n: number;
  /** Se manca il contesto (o il numero non esiste) il badge è solo testo. */
  source?: SourceRef;
  /** Etichetta estesa accanto al numero (usata nell'elenco in fondo alla risposta). */
  label?: string;
}

export function SourceBadge({ n, source, label }: SourceBadgeProps) {
  const [open, setOpen] = useState(false);
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const id = useId();
  const close = useCallback(() => setOpen(false), []);

  if (!source) return <span>[{n}]</span>;

  return (
    <>
      <button
        ref={setAnchor}
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-label={`Fonte ${n}: ${source.filename}, ${pageLabel(source)}`}
        title={`${source.filename}, ${pageLabel(source)}`}
        className={cn(
          "mx-1 inline-flex items-center gap-1 rounded-md border align-baseline text-2xs font-medium leading-none",
          "transition-[background-color,border-color,color,transform] duration-150 ease-out-strong active:scale-95",
          label ? "px-2 py-1" : "min-w-[1.25rem] justify-center px-1.5 py-[3px]",
          open
            ? "border-accent/50 bg-accent/25 text-text-primary"
            : "border-accent/20 bg-accent-muted text-accent-hover hover:border-accent/40 hover:bg-accent/20"
        )}
      >
        {n}
        {label && <span className="max-w-[16rem] truncate font-normal text-text-secondary">{label}</span>}
      </button>
      {open && anchor && <SourcePopover source={source} anchor={anchor} onClose={close} id={id} />}
    </>
  );
}

/** Badge usato dal renderer Markdown: legge la fonte dal contesto. */
export function ContextSourceBadge({ n }: { n: number }) {
  const sources = useContext(SourcesContext);
  return <SourceBadge n={n} source={sources?.get(n)} />;
}

/**
 * Fonti consultate ma non citate dal modello (capita spesso con un solo documento o una foto): una per pagina,
 * al massimo `limit`, nell'ordine in cui sono arrivate. Servono perché l'anteprima della pagina sta nel popover.
 */
export function consultedNumbers(sources: SourceRef[] | null | undefined, limit = 5): number[] {
  const seen = new Set<string>();
  const out: number[] = [];
  for (const s of sources ?? []) {
    const key = `${s.doc_id}:${s.pagina}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(s.n);
    if (out.length >= limit) break;
  }
  return out;
}

/** Elenco delle fonti citate, in fondo alla risposta: file e pagina a colpo d'occhio, ognuna apribile. */
export function SourcesFooter({
  sources,
  cited,
  title = "Fonti",
}: {
  sources: SourceRef[];
  cited: number[];
  title?: string;
}) {
  const byN = new Map(sources.map((s) => [s.n, s]));
  const items = cited.map((n) => byN.get(n)).filter((s): s is SourceRef => !!s);
  if (items.length === 0) return null;
  return (
    <div className="mt-1 flex w-full flex-wrap items-center gap-x-1 gap-y-1.5" aria-label="Fonti citate">
      <span className="mr-1 text-2xs font-medium uppercase tracking-wider text-text-muted">{title}</span>
      {items.map((s) => (
        <SourceBadge key={s.n} n={s.n} source={s} label={`${s.filename}${s.pagina > 0 ? ` · p. ${s.pagina}` : ""}`} />
      ))}
    </div>
  );
}
