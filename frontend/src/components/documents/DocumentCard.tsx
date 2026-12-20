"use client";

import React from "react";
import { motion } from "framer-motion";
import { Check, Cloud, FileText, Image as ImageIcon, Loader2, MessageSquarePlus, RefreshCw, ScrollText, Sparkles, Trash2, X } from "lucide-react";
import { Button, Card, StatusDot } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import {
  DOC_STATUS_META, DOC_TYPE_LABEL, INGEST_STEPS, docMetaLine, formatBytes, formatDate, ingestStepIndex, isImageDoc, isUsable, statusHelp,
} from "@/lib/documents";
import type { DocumentItem } from "@/types";
import LayerBadges from "./LayerBadges";
import type { LayerId, LayerStatus } from "@/lib/layers";

interface DocumentCardProps {
  doc: DocumentItem;
  /** Avanzamento dell'elaborazione, se in corso in questa sessione. */
  progress?: { percent: number; message: string; stage?: string };
  /** Il documento è tra quelli scelti per la chat attiva. */
  inUse: boolean;
  onToggleUse: () => void;
  onReindex: () => void;
  /** «Errore OCR»: riapre il caricamento con la visione cloud già scelta (si riseleziona il file). */
  onRetryVision?: () => void;
  onDelete: () => void;
  /** Apre la lettura della Mappa (L1) salvata. */
  onOpenMap: () => void;
  /** Annulla la Mappa in corso. */
  onCancelMap: () => void;
  /** Stato dei livelli L0/L1/L2 (badge). */
  layerStatuses?: Record<LayerId, LayerStatus>;
  /** Apre la modale «Approfondisci» (Mappa e Grafo, con stima e consenso). */
  onEnrich?: () => void;
  /** Digest (L1 alternativo) già generato: compare il pulsante per leggerlo; in corso: se ne mostra lo stato. */
  hasDigest?: boolean;
  digestRunning?: boolean;
  onOpenDigest?: () => void;
}

const EASE_OUT: [number, number, number, number] = [0.23, 1, 0.32, 1];

/** Tempo trascorso da `since` (ms), aggiornato ogni secondo: «0:07», «1:23». */
export function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

function Elapsed({ since }: { since: number }) {
  const [now, setNow] = React.useState(() => Date.now());
  React.useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);
  return <span aria-label="Tempo trascorso" className="tabular-nums">{formatElapsed(now - since)}</span>;
}

function StatusPill({ doc }: { doc: DocumentItem }) {
  const meta = DOC_STATUS_META[doc.status];
  const help = statusHelp(doc.status, doc.ingest_mode);
  const tipId = `status-tip-${doc.id}`;
  const pill = (
    <span
      tabIndex={help ? 0 : undefined}
      aria-describedby={help ? tipId : undefined}
      className={cn("inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-2xs font-medium", {
        "border-status-ok/20 bg-status-ok/10 text-status-ok": meta.level === "ok",
        "border-status-warn/20 bg-status-warn/10 text-status-warn": meta.level === "warn",
        "border-status-error/20 bg-status-error/10 text-status-error": meta.level === "error",
        "border-accent/20 bg-accent-muted text-accent-hover": meta.level === "busy",
      })}
    >
      {meta.level === "busy" ? (
        <Loader2 className="h-3 w-3 animate-spin" />
      ) : (
        <StatusDot status={meta.level === "ok" ? "ok" : meta.level === "warn" ? "warn" : "error"} />
      )}
      {meta.label}
    </span>
  );
  if (!help) return pill;
  // Tooltip esplicativo: al passaggio del mouse e alla tastiera (focus); a capo, perché il testo è lungo.
  return (
    <span className="group relative inline-flex">
      {pill}
      <span
        id={tipId}
        role="tooltip"
        className={cn(
          "pointer-events-none absolute left-0 top-full z-20 mt-1.5 w-64 rounded-lg border border-border bg-surface-overlay p-2.5",
          "text-2xs font-normal leading-relaxed text-text-secondary shadow-popover",
          "opacity-0 transition-opacity duration-150 ease-out-strong",
          "group-hover:opacity-100 group-hover:delay-150 group-focus-within:opacity-100"
        )}
      >
        {help}
      </span>
    </span>
  );
}

/** Le quattro fasi dell'elaborazione: quelle già fatte, quella in corso e quelle che mancano. */
function IngestSteps({ stage }: { stage?: string }) {
  const current = ingestStepIndex(stage);
  if (current < 0) return null;
  return (
    <ol aria-label="Fasi dell'elaborazione" className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-2xs">
      {INGEST_STEPS.map((step, i) => (
        <li
          key={step.label}
          aria-current={i === current ? "step" : undefined}
          className={cn(
            "flex items-center gap-1.5",
            i < current && "text-text-secondary",
            i === current && "font-medium text-accent-hover",
            i > current && "text-text-muted/60"
          )}
        >
          {i > 0 && <span aria-hidden className="text-text-muted/40">→</span>}
          {i < current && <Check aria-hidden className="h-3 w-3" />}
          {step.label}
        </li>
      ))}
    </ol>
  );
}

export default function DocumentCard({
  doc, progress, inUse, onToggleUse, onReindex, onRetryVision, onDelete, onOpenMap, onCancelMap, layerStatuses, onEnrich, hasDigest, digestRunning, onOpenDigest,
}: DocumentCardProps) {
  const analyzing = layerStatuses?.L1 === "running";
  const processing = doc.status === "processing";
  const meta = docMetaLine(doc);
  const canReindex = !processing && doc.status !== "indexed";
  const stats = [
    doc.page_count > 0 ? `${doc.page_count} pagin${doc.page_count === 1 ? "a" : "e"}` : null,
    doc.chunk_count > 0 ? `${doc.chunk_count} passagg${doc.chunk_count === 1 ? "io" : "i"}` : null,
    formatBytes(doc.file_size),
    formatDate(doc.created_at),
  ].filter(Boolean);

  return (
    <motion.li
      layout="position"
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, scale: 0.98 }}
      transition={{ duration: 0.25, ease: EASE_OUT }}
      className="list-none"
    >
      <Card className="flex flex-col gap-3 p-4 sm:flex-row sm:items-start">
        <div className="flex h-10 w-10 flex-shrink-0 items-center justify-center rounded-xl border border-white/10 bg-surface-overlay">
          {isImageDoc(doc) ? <ImageIcon className="h-5 w-5 text-text-muted" /> : <FileText className="h-5 w-5 text-text-muted" />}
        </div>

        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <h3 className="min-w-0 max-w-full truncate text-sm font-medium text-text-primary" title={doc.filename}>
              {doc.filename}
            </h3>
            <span className="rounded-full border border-white/10 px-2 py-0.5 text-2xs text-text-muted">
              {DOC_TYPE_LABEL[doc.doc_type] ?? doc.doc_type}
            </span>
            <StatusPill doc={doc} />
            {doc.ingest_mode === "vision" && (
              <span
                className="inline-flex items-center gap-1 rounded-full border border-white/10 px-2 py-0.5 text-2xs text-text-muted"
                title="Letto dal modello di visione cloud (manoscritti, formule, lavagne)"
              >
                <Cloud className="h-3 w-3" aria-hidden />
                Visione
              </span>
            )}
            {layerStatuses && isUsable(doc) && <LayerBadges statuses={layerStatuses} />}
            {doc.has_analysis && !analyzing && !layerStatuses && (
              <span
                className="inline-flex items-center gap-1 rounded-full border border-accent/20 bg-accent-muted px-2 py-0.5 text-2xs font-medium text-accent-hover"
                title={doc.analysis_model ? `Analisi generata con ${doc.analysis_model}` : "Analisi disponibile"}
              >
                <Sparkles className="h-3 w-3" />
                Analizzato
              </span>
            )}
          </div>

          {meta && <p className="mt-1 truncate text-xs text-text-secondary">{meta}</p>}
          <p className="mt-1 text-2xs text-text-muted">{stats.join(" · ")}</p>

          {/* Avanzamento mentre il documento viene elaborato */}
          {processing && (
            <div className="mt-2.5 flex flex-col gap-1">
              <div
                role="progressbar"
                aria-label={`Elaborazione di ${doc.filename}`}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={progress?.percent ?? undefined}
                className="h-1 overflow-hidden rounded-full bg-white/5"
              >
                <motion.div
                  className={cn("h-full rounded-full bg-accent", !progress && "w-1/3 animate-pulse-dot")}
                  initial={false}
                  animate={progress ? { width: `${Math.max(2, Math.min(100, progress.percent))}%` } : undefined}
                  transition={{ duration: 0.4, ease: EASE_OUT }}
                />
              </div>
              <IngestSteps stage={progress?.stage} />
              <span className="text-2xs text-text-muted">{progress?.message ?? "Elaborazione in corso…"}</span>
            </div>
          )}

          {/* Perché non è utilizzabile (errore OCR, file corrotto, modello di embedding cambiato…) */}
          {!processing && doc.status !== "indexed" && doc.status_detail && (
            <p className="mt-2 text-xs leading-relaxed text-text-muted">{doc.status_detail}</p>
          )}
        </div>

        <div className="flex flex-shrink-0 items-center gap-1 sm:flex-col sm:items-end">
          {isUsable(doc) && (
            <Button
              variant={inUse ? "primary" : "outline"}
              size="sm"
              onClick={onToggleUse}
              aria-pressed={inUse}
              title={inUse ? "Togli dai documenti della chat" : "Usa questo documento nella chat"}
            >
              {inUse ? <Check className="h-3.5 w-3.5" /> : <MessageSquarePlus className="h-3.5 w-3.5" />}
              {inUse ? "In uso" : "Usa in chat"}
            </Button>
          )}
          {isUsable(doc) &&
            (analyzing ? (
              <Button variant="outline" size="sm" onClick={onCancelMap} title="Annulla la Mappa in corso">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                Annulla Mappa
              </Button>
            ) : doc.has_analysis ? (
              <Button variant="outline" size="sm" onClick={onOpenMap} title="Leggi la Mappa del documento">
                <ScrollText className="h-3.5 w-3.5" />
                Mappa
              </Button>
            ) : null)}
          {isUsable(doc) && digestRunning && (
            <Button variant="outline" size="sm" disabled title="Digest in corso">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              Digest in corso
            </Button>
          )}
          {isUsable(doc) && hasDigest && !digestRunning && onOpenDigest && (
            <Button variant="outline" size="sm" onClick={onOpenDigest} title="Leggi il Digest del documento">
              <ScrollText className="h-3.5 w-3.5" />
              Digest
            </Button>
          )}
          {isUsable(doc) && !analyzing && onEnrich && (
            <Button
              variant="outline"
              size="sm"
              onClick={onEnrich}
              title="Genera la Mappa e/o il Grafo del documento: mostra prima la stima e chiede il consenso"
            >
              <Sparkles className="h-3.5 w-3.5" />
              Approfondisci
            </Button>
          )}
          <div className="flex items-center gap-0.5">
            {onRetryVision && doc.status === "ocr_error" && doc.ingest_mode !== "vision" && (
              <Button
                variant="outline"
                size="sm"
                onClick={onRetryVision}
                aria-label={`Rileggi ${doc.filename} con visione`}
                title="Rileggi con la visione cloud: riseleziona il file dal computer"
              >
                <Cloud className="h-3.5 w-3.5" />
                Rileggi con visione
              </Button>
            )}
            {canReindex && (
              <Button variant="ghost" size="sm" onClick={onReindex} aria-label={`Reindicizza ${doc.filename}`} title="Reindicizza">
                <RefreshCw className="h-3.5 w-3.5" />
              </Button>
            )}
            <Button
              variant="danger"
              size="sm"
              onClick={onDelete}
              disabled={processing}
              aria-label={`Elimina ${doc.filename}`}
              title={processing ? "Attendi la fine dell'elaborazione" : "Elimina"}
            >
              <Trash2 className="h-3.5 w-3.5" />
            </Button>
          </div>
        </div>
      </Card>
    </motion.li>
  );
}
