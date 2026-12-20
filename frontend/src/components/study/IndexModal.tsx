"use client";

import React, { useEffect, useMemo, useState } from "react";
import { AlertTriangle, Loader2 } from "lucide-react";
import { Button, Input, Modal, modalFooterClass } from "@/components/ui/primitives";
import { useJarvisStore } from "@/store";
import FolderBrowser from "./FolderBrowser";
import {
  apiKgEstimate, apiKgIndex, costSummary, defaultMaxCalls, knowledgeErrorMessage, parseMaxCalls,
  type KgEstimate, type KgSourceKind,
} from "@/lib/knowledge";

interface IndexModalProps {
  open: boolean;
  onClose: () => void;
  /** Dopo l'avvio dell'indicizzazione (il pannello ricarica le fonti e segue l'avanzamento). */
  onStarted: () => void;
  /** «Riprova»: fonte già nota. Salta la scelta e calcola subito il costo dei soli segmenti mancanti. */
  preset?: { kind: KgSourceKind; ref: string; title: string } | null;
}

/**
 * Indicizzazione in due passi: 1) stima del costo (nessuna richiesta al modello), 2) consenso esplicito con il tetto di
 * richieste. Il testo va al modello cloud di OmniRoute: lo si dice prima di chiedere il consenso.
 */
export default function IndexModal({ open, onClose, onStarted, preset = null }: IndexModalProps) {
  const [path, setPath] = useState("");
  const [removeMissing, setRemoveMissing] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const [estimate, setEstimate] = useState<KgEstimate | null>(null);
  const [maxCalls, setMaxCalls] = useState("");
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState<"estimate" | "index" | null>(null);
  const [error, setError] = useState("");

  // Nello Studio si indicizzano solo file e cartelle del workspace: i documenti caricati si approfondiscono da Documenti.
  const ref = preset ? preset.ref : path.trim();
  const activeKind: KgSourceKind = preset ? preset.kind : "workspace";

  useEffect(() => {
    if (!open) return;
    setEstimate(null);
    setConsent(false);
    setError("");
    if (preset) {
      void runEstimate(preset.kind, preset.ref);
      return;
    }
  }, [open, preset?.kind, preset?.ref]); // eslint-disable-line react-hooks/exhaustive-deps

  // Cambiare fonte invalida la stima e il consenso dati: il consenso vale per QUELLA stima.
  const invalidate = () => {
    setEstimate(null);
    setConsent(false);
    setError("");
  };

  const runEstimate = async (estimateKind: KgSourceKind = activeKind, estimateRef: string = ref) => {
    if (!estimateRef) return;
    setBusy("estimate");
    setError("");
    try {
      const data = await apiKgEstimate(estimateKind, estimateRef);
      setEstimate(data);
      setMaxCalls(String(defaultMaxCalls(data)));
      setConsent(false);
    } catch (err) {
      setEstimate(null);
      setError(knowledgeErrorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const cap = estimate ? parseMaxCalls(maxCalls, estimate) : null;
  const nothingToDo = !!estimate && estimate.calls_estimate === 0;
  const canStart = !!estimate && consent && !busy && (nothingToDo || cap !== null);

  const start = async () => {
    if (!estimate || !canStart) return;
    setBusy("index");
    setError("");
    try {
      await apiKgIndex(activeKind, ref, cap ?? Math.max(1, estimate.calls_estimate), activeKind === "workspace" && removeMissing);
      onStarted();
      onClose();
    } catch (err) {
      setError(knowledgeErrorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <Modal open={open} onClose={() => !busy && onClose()} title={preset ? "Riprova i segmenti mancanti" : "Indicizza nel grafo"} wide>
      <div className="space-y-4">
        {preset && (
          <p className="text-xs text-text-secondary">
            <span className="font-medium text-text-primary">{preset.title}</span>: i segmenti già estratti sono in cache e non si pagano di nuovo,
            si rileggono solo quelli falliti.
          </p>
        )}
        {preset ? null : (
          <div className="space-y-2">
            <Input
              label="Percorso (dentro la allowlist dei tool)"
              placeholder="/workspace/progetto/src"
              value={path}
              onChange={(e) => {
                setPath(e.target.value);
                invalidate();
              }}
            />
            <Button variant="outline" size="sm" onClick={() => setBrowsing((v) => !v)}>
              {browsing ? "Chiudi l'elenco" : "Sfoglia le cartelle autorizzate"}
            </Button>
            {browsing && (
              <FolderBrowser
                start={path.trim()}
                onPick={(p) => {
                  setPath(p);
                  setBrowsing(false);
                  invalidate();
                }}
              />
            )}
            <label className="flex items-center gap-2 text-xs text-text-secondary">
              <input type="checkbox" checked={removeMissing} onChange={(e) => setRemoveMissing(e.target.checked)} />
              Togli dal grafo i file spariti dal disco
            </label>
          </div>
        )}

        {!preset && (
          <Button variant="outline" size="sm" onClick={() => void runEstimate()} disabled={!ref || busy !== null}>
            {busy === "estimate" && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
            Stima il costo
          </Button>
        )}
        {preset && busy === "estimate" && (
          <p className="flex items-center gap-2 text-xs text-text-muted">
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />Calcolo il costo…
          </p>
        )}

        {estimate && (
          <div className="space-y-3 rounded-lg border border-border bg-surface-overlay p-3 text-xs" aria-live="polite">
            <p className="font-medium text-text-primary">{nothingToDo ? "Niente da pagare" : costSummary(estimate)}</p>
            <p className="text-text-secondary">
              {estimate.segments} segmenti, di cui {estimate.cached_segments} già in cache (gratis)
              {estimate.to_index !== undefined && ` · file da indicizzare: ${estimate.to_index}, invariati: ${estimate.unchanged ?? 0}`}
              {estimate.up_to_date && " · la fonte è già aggiornata"}
            </p>
            {estimate.running && <p className="text-status-warn">Un&apos;indicizzazione di questa fonte è già in corso.</p>}
            {!nothingToDo && (
              <>
                <div className="flex items-start gap-2 rounded-md bg-status-warn/10 p-2 text-status-warn">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" aria-hidden />
                  <span>Il testo della fonte viene inviato al modello cloud di OmniRoute e consuma richieste a pagamento.</span>
                </div>
                <Input
                  label="Tetto di richieste che approvi"
                  inputMode="numeric"
                  value={maxCalls}
                  onChange={(e) => setMaxCalls(e.target.value)}
                  error={cap === null ? `Almeno ${Math.max(1, estimate.calls_estimate)} (la stima)` : undefined}
                />
              </>
            )}
            <label className="flex items-start gap-2 text-text-primary">
              <input type="checkbox" className="mt-0.5" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
              <span>{nothingToDo ? "Confermo" : "Acconsento a questa spesa, entro il tetto indicato"}</span>
            </label>
          </div>
        )}

        {error && (
          <p role="alert" className="text-xs text-status-error">
            {error}
          </p>
        )}

        <div className={`${modalFooterClass} flex justify-end gap-2`} data-testid="modal-footer">
          <Button variant="ghost" size="sm" onClick={onClose} disabled={busy === "index"}>
            Annulla
          </Button>
          <Button size="sm" onClick={start} disabled={!canStart}>
            {busy === "index" && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
            Indicizza
          </Button>
        </div>
      </div>
    </Modal>
  );
}
