"use client";

import React, { useEffect, useRef, useState } from "react";
import { Loader2, RefreshCw, Trash2, XCircle } from "lucide-react";
import { Button, Modal, modalFooterClass } from "@/components/ui/primitives";
import MarkdownRenderer from "@/components/chat/MarkdownRenderer";
import { formatDate } from "@/lib/documents";
import type { DocumentAnalysis, DocumentItem, MapCoverage } from "@/types";

interface MapModalProps {
  /** Il documento da mostrare; null = chiusa. */
  doc: DocumentItem | null;
  onClose: () => void;
  loadMap: (docId: string) => Promise<DocumentAnalysis>;
  /** Apre «Approfondisci» per rigenerare la Mappa (con stima e consenso). */
  onRegenerate: (doc: DocumentItem) => void;
  /** Elimina la Mappa salvata. Può sollevare un errore con il messaggio da mostrare. */
  onDelete: (doc: DocumentItem) => Promise<void>;
}

/** Legge l'Mappa salvata di un documento: indice per pagina generato dal modello. */
export default function MapModal({ doc, onClose, loadMap, onRegenerate, onDelete }: MapModalProps) {
  const [data, setData] = useState<DocumentAnalysis | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [deleting, setDeleting] = useState(false);
  // Durante l'animazione di chiusura `doc` è già null: si ricorda l'ultimo per non svuotare il titolo.
  const last = useRef<DocumentItem | null>(null);
  if (doc) last.current = doc;
  const shown = doc ?? last.current;

  useEffect(() => {
    if (!doc) return;
    let cancelled = false;
    setData(null);
    setError("");
    setLoading(true);
    loadMap(doc.id)
      .then((result) => !cancelled && setData(result))
      .catch((err) => !cancelled && setError(err instanceof Error ? err.message : "Lettura della Mappa non riuscita."))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [doc?.id, doc?.analysis_at, loadMap]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleDelete = async () => {
    if (!doc) return;
    setDeleting(true);
    setError("");
    try {
      await onDelete(doc);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Eliminazione non riuscita.");
    } finally {
      setDeleting(false);
    }
  };

  const meta = [
    data?.model ? `Generata con ${data.model}` : null,
    data?.analyzed_at ? formatDate(data.analyzed_at) : null,
  ].filter(Boolean);

  return (
    <Modal open={doc !== null} onClose={() => !deleting && onClose()} title="Mappa del documento" wide>
      <p className="-mt-2 mb-3 truncate text-xs text-text-secondary" title={shown?.filename}>
        <span className="font-medium text-text-primary">{shown?.filename}</span>
        {meta.length > 0 && <span className="text-text-muted"> · {meta.join(" · ")}</span>}
      </p>

      <div
        className="max-h-[55vh] min-h-[8rem] overflow-y-auto rounded-lg border border-white/5 bg-surface px-4 py-3"
        aria-busy={loading}
      >
        {loading && (
          <div className="flex items-center gap-2 py-6 text-xs text-text-muted" role="status">
            <Loader2 className="h-4 w-4 animate-spin" />
            Carico la Mappa…
          </div>
        )}
        {!loading && data?.analysis && <CoverageBox coverage={data.coverage} />}
        {!loading && data?.analysis && <MarkdownRenderer content={data.analysis} />}
        {!loading && !error && data && !data.analysis && (
          <p className="py-6 text-sm text-text-muted">Questo documento non ha ancora una Mappa.</p>
        )}
      </div>

      {error && (
        <p role="alert" className="mt-3 flex items-start gap-1.5 text-xs text-status-error">
          <XCircle className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" />
          {error}
        </p>
      )}

      <p className="mt-3 text-2xs leading-relaxed text-text-muted">
        È un riassunto preparato dal modello: la chat lo usa per le domande sull&apos;intero documento. Per dettagli e
        citazioni esatte valgono sempre i passaggi del testo.
      </p>

      <div className={`${modalFooterClass} flex flex-wrap justify-end gap-2`} data-testid="modal-footer">
        <Button variant="danger" size="sm" onClick={handleDelete} disabled={deleting || loading || !data?.analysis}>
          {deleting ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-label="Eliminazione in corso" /> : <Trash2 className="h-3.5 w-3.5" />}
          Elimina Mappa
        </Button>
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            if (!doc) return;
            onClose();
            onRegenerate(doc);
          }}
          disabled={deleting}
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Rigenera
        </Button>
        <Button size="sm" onClick={onClose} disabled={deleting}>
          Chiudi
        </Button>
      </div>
    </Modal>
  );
}

/** Rapporto di copertura: quante pagine ha letto la Mappa e quali ha saltato (o «non registrata» per le Mappe più vecchie). */
export function CoverageBox({ coverage }: { coverage?: MapCoverage | null }) {
  if (!coverage) {
    return (
      <p data-testid="map-coverage" className="mb-3 rounded-md border border-[var(--border)] px-3 py-2 text-xs text-[var(--text-muted)]">
        Copertura non registrata (Mappa creata prima di questa funzione): rigenerandola vedrai quali pagine sono state lette.
      </p>
    );
  }
  const full = coverage.pages_skipped === 0 && !coverage.truncated;
  return (
    <div data-testid="map-coverage" className="mb-3 rounded-md border border-[var(--border)] px-3 py-2 text-xs">
      <p className="font-medium">
        Copertura: {coverage.pages_read} di {coverage.pages_total} pagine lette{full ? " — documento letto per intero." : "."}
      </p>
      {coverage.pages_skipped > 0 && (
        <p className="mt-1 text-[var(--text-muted)]">Pagine saltate (senza testo o oltre il limite): {coverage.skipped_ranges}</p>
      )}
      {coverage.truncated && (
        <p className="mt-1 text-[var(--text-muted)]">
          Lettura troncata dal limite di sicurezza: {coverage.chunks_read} passaggi su {coverage.chunks_total}.
        </p>
      )}
    </div>
  );
}
