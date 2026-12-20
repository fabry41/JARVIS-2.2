"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, MotionConfig, motion } from "framer-motion";
import { AlertTriangle, FileText, Loader2, RefreshCw, Search, Upload, X, XCircle } from "lucide-react";
import { Button, Card, Modal } from "@/components/ui/primitives";
import { ThinkingOrb } from "@/components/chat/ThinkingOrb";
import DocumentCard from "./DocumentCard";
import UploadModal from "./UploadModal";
import MapModal from "./MapModal";
import DigestModal from "@/components/study/DigestModal";
import { apiDigestDocuments } from "@/lib/digest";
import EnrichModal from "./EnrichModal";
import { useLayers } from "@/hooks/useLayers";
import { apiCancelMap, apiDeleteMap, apiGetMap, layerStatus, LAYER_IDS, type LayerId, type LayerStatus } from "@/lib/layers";
import { useJarvisStore } from "@/store";
import { useDocuments } from "@/hooks/useDocuments";
import { useChatDocuments } from "@/hooks/useChatDocuments";
import { DOC_TYPE_LABEL, matchesQuery } from "@/lib/documents";
import { cn } from "@/lib/utils";
import { DOC_TYPES } from "@/types";
import type { DocType, DocumentItem } from "@/types";

const EASE_OUT: [number, number, number, number] = [0.23, 1, 0.32, 1];

/** Ogni quanto si rilegge la lista finché qualche documento è ancora in elaborazione. */
export const POLL_MS = 2500;

type TypeFilter = "all" | DocType;

export default function DocumentsView() {
  const documents = useJarvisStore((s) => s.documents);
  const documentsLoaded = useJarvisStore((s) => s.documentsLoaded);
  const uploads = useJarvisStore((s) => s.uploads);
  const docProgress = useJarvisStore((s) => s.docProgress);
  const chatModel = useJarvisStore((s) => s.settings.selectedModel);
  const selectedDocIds = useJarvisStore((s) => s.selectedDocIds);
  const { loadDocuments, uploadFiles, deleteDocument, reindexDocument, reindexStale, dismissUpload } = useDocuments();
  const { toggleDocument } = useChatDocuments();

  const { layers, reload: reloadLayers } = useLayers();
  const [enrichDoc, setEnrichDoc] = useState<DocumentItem | null>(null);
  // Digest dei documenti (L1 alternativo alla Mappa): pronti e in corso; si rilegge finché qualcuno è in corso.
  const [digests, setDigests] = useState<{ done: string[]; running: string[] }>({ done: [], running: [] });
  const [readingDigest, setReadingDigest] = useState<DocumentItem | null>(null);
  const reloadDigests = useCallback(() => apiDigestDocuments().then(setDigests).catch(() => undefined), []);
  useEffect(() => {
    void reloadDigests();
  }, [reloadDigests]);
  const digestsRunning = digests.running.length > 0;
  useEffect(() => {
    if (!digestsRunning) return;
    const t = setInterval(() => void reloadDigests(), 3000);
    return () => clearInterval(t);
  }, [digestsRunning, reloadDigests]);
  const statusesFor = useCallback(
    (d: DocumentItem): Record<LayerId, LayerStatus> => {
      const out = {} as Record<LayerId, LayerStatus>;
      for (const l of LAYER_IDS) out[l] = layerStatus(layers, d.id, l, d.status === "indexed");
      // L1: la lista documenti è la fonte più fresca per l'analisi già salvata
      if (out.L1 === "none" && d.has_analysis) out.L1 = "ready";
      // …e il Digest, l'altra strada di L1.
      if (out.L1 === "none" && digests.running.includes(d.id)) out.L1 = "running";
      if (out.L1 === "none" && digests.done.includes(d.id)) out.L1 = "ready";
      return out;
    },
    [layers, digests]
  );
  // Quando un livello finisce (nessuno più «in corso») si rilegge la lista: `has_analysis` cambia con la Mappa.
  const anyLayerRunning = Object.values(layers).some((per) => Object.values(per).includes("running"));
  const wasRunning = useRef(false);
  useEffect(() => {
    if (wasRunning.current && !anyLayerRunning) void loadDocuments();
    wasRunning.current = anyLayerRunning;
  }, [anyLayerRunning, loadDocuments]);

  const [query, setQuery] = useState("");
  const [typeFilter, setTypeFilter] = useState<TypeFilter>("all");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [retryDoc, setRetryDoc] = useState<DocumentItem | null>(null);
  const [toDelete, setToDelete] = useState<DocumentItem | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const [reindexing, setReindexing] = useState(false);
  const [banner, setBanner] = useState("");
  // Durante l'animazione di chiusura toDelete è già null: si ricorda l'ultimo per non svuotare il testo.
  const lastDelete = useRef<DocumentItem | null>(null);
  if (toDelete) lastDelete.current = toDelete;

  // Lettura della Mappa salvata
  const [readingMap, setReadingMap] = useState<DocumentItem | null>(null);

  // Lista aggiornata all'apertura della vista.
  useEffect(() => {
    loadDocuments();
  }, [loadDocuments]);

  // Un documento "in elaborazione" può essere stato avviato in un'altra sessione o con la reindicizzazione di gruppo:
  // finché ce n'è uno si rilegge la lista (senza questo resterebbe bloccato su "in elaborazione" fino a un refresh).
  const anyProcessing = documents.some((d) => d.status === "processing");
  useEffect(() => {
    if (!anyProcessing) return;
    const timer = setInterval(loadDocuments, POLL_MS);
    return () => clearInterval(timer);
  }, [anyProcessing, loadDocuments]);

  const staleCount = documents.filter((d) => d.status === "stale").length;
  const visible = useMemo(
    () => documents.filter((d) => (typeFilter === "all" || d.doc_type === typeFilter) && matchesQuery(d, query)),
    [documents, typeFilter, query]
  );
  const filtering = query.trim() !== "" || typeFilter !== "all";

  const confirmDelete = useCallback(async () => {
    if (!toDelete) return;
    setDeleting(true);
    setDeleteError("");
    try {
      await deleteDocument(toDelete.id);
      setToDelete(null);
    } catch (err) {
      setDeleteError(err instanceof Error ? err.message : "Eliminazione non riuscita.");
    } finally {
      setDeleting(false);
    }
  }, [toDelete, deleteDocument]);

  const handleReindexStale = useCallback(async () => {
    setReindexing(true);
    setBanner("");
    try {
      const queued = await reindexStale();
      setBanner(queued > 0 ? `Reindicizzazione avviata per ${queued} document${queued === 1 ? "o" : "i"}.` : "Nessun documento da reindicizzare.");
    } catch (err) {
      setBanner(`Reindicizzazione non riuscita: ${err instanceof Error ? err.message : "errore sconosciuto"}`);
    } finally {
      setReindexing(false);
    }
  }, [reindexStale]);

  const cancelMap = useCallback(
    async (doc: DocumentItem) => {
      setBanner("");
      try {
        await apiCancelMap(doc.id);
      } catch (err) {
        setBanner(err instanceof Error ? err.message : "Annullamento non riuscito.");
      }
      void reloadLayers();
    },
    [reloadLayers]
  );

  return (
    <MotionConfig reducedMotion="user">
      <div className="h-full overflow-y-auto">
        <div className="mx-auto flex w-full max-w-4xl flex-col gap-5 px-4 py-6 sm:px-6">
          {/* Intestazione */}
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h1 className="text-lg font-semibold tracking-tight text-text-primary">Documenti</h1>
              <p className="mt-1 max-w-md text-xs leading-relaxed text-text-muted">
                I file che carichi (PDF, Word, TXT, Markdown, immagini) vengono indicizzati; scansioni e foto sono lette con l&apos;OCR. La chat li consulta solo se li scegli (pulsante Documenti sopra
                la casella di testo, oppure &quot;Usa in chat&quot; qui sotto).
              </p>
            </div>
            <Button onClick={() => setUploadOpen(true)}>
              <Upload className="h-4 w-4" />
              Carica file
            </Button>
          </div>

          {/* Ricerca e filtro per tipo */}
          <div className="flex flex-col gap-3">
            <div className="relative">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-muted" />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Cerca per nome, categoria, autore, argomento…"
                aria-label="Cerca documenti"
                className="h-9 w-full rounded-lg border border-border bg-surface-overlay px-3 pl-9 text-sm text-text-primary placeholder:text-text-muted transition-[border-color,box-shadow] duration-150 ease-out-strong hover:border-border-strong focus:border-accent/70 focus:outline-none focus:ring-2 focus:ring-accent/20"
              />
            </div>
            <div role="group" aria-label="Filtra per tipo" className="flex flex-wrap gap-1.5">
              {(["all", ...DOC_TYPES] as TypeFilter[]).map((t) => (
                <button
                  key={t}
                  onClick={() => setTypeFilter(t)}
                  aria-pressed={typeFilter === t}
                  className={cn(
                    "rounded-full border px-3 py-1 text-xs transition-[background-color,border-color,color,transform] duration-150 ease-out-strong active:scale-95",
                    typeFilter === t
                      ? "border-accent/40 bg-accent-muted text-accent-hover"
                      : "border-white/10 text-text-muted hover:border-white/20 hover:text-text-secondary"
                  )}
                >
                  {t === "all" ? "Tutti" : DOC_TYPE_LABEL[t]}
                </button>
              ))}
            </div>
          </div>

          {/* Documenti da reindicizzare (cambiato il modello di embedding) */}
          {staleCount > 0 && (
            <Card className="flex flex-wrap items-center gap-3 border-status-warn/20 bg-status-warn/5 p-4">
              <AlertTriangle className="h-4 w-4 flex-shrink-0 text-status-warn" />
              <p className="min-w-0 flex-1 text-xs leading-relaxed text-text-secondary">
                {staleCount} document{staleCount === 1 ? "o è stato indicizzato" : "i sono stati indicizzati"} con un altro
                modello di ricerca: finché non li reindicizzi la chat non può consultarli.
              </p>
              <Button variant="outline" size="sm" onClick={handleReindexStale} disabled={reindexing}>
                {reindexing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
                Reindicizza
              </Button>
            </Card>
          )}

          {banner && (
            <p role="status" className="text-xs text-text-secondary">
              {banner}
            </p>
          )}

          {/* Caricamenti non ancora arrivati al database (in coda, in invio) o falliti */}
          <AnimatePresence initial={false}>
            {uploads.map((u) => (
              <motion.div
                key={u.id}
                role={u.status === "error" ? "alert" : "status"}
                initial={{ opacity: 0, height: 0 }}
                animate={{ opacity: 1, height: "auto" }}
                exit={{ opacity: 0, height: 0 }}
                transition={{ duration: 0.2, ease: EASE_OUT }}
                className="overflow-hidden"
              >
                <Card
                  className={cn(
                    "flex items-start gap-3 p-3",
                    u.status === "error" && "border-status-error/20 bg-status-error/5"
                  )}
                >
                  {u.status === "error" ? (
                    <XCircle className="mt-0.5 h-4 w-4 flex-shrink-0 text-status-error" />
                  ) : (
                    <Loader2 className="mt-0.5 h-4 w-4 flex-shrink-0 animate-spin text-accent-hover" />
                  )}
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-xs font-medium text-text-primary">{u.filename}</p>
                    <p className={cn("text-2xs", u.status === "error" ? "text-status-error" : "text-text-muted")}>
                      {u.status === "queued" && "In attesa…"}
                      {u.status === "uploading" && "Invio in corso…"}
                      {u.status === "error" && (u.error ?? "Caricamento non riuscito.")}
                    </p>
                  </div>
                  {u.status === "error" && (
                    <button
                      onClick={() => dismissUpload(u.id)}
                      aria-label={`Chiudi l'errore di ${u.filename}`}
                      className="rounded p-0.5 text-text-muted transition-colors duration-150 hover:text-text-primary"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  )}
                </Card>
              </motion.div>
            ))}
          </AnimatePresence>

          {/* Elenco */}
          {!documentsLoaded ? (
            <div className="flex flex-col items-center gap-3 py-16 text-sm text-text-muted">
              <ThinkingOrb size="md" active />
              Carico i documenti…
            </div>
          ) : documents.length === 0 ? (
            <div className="flex flex-col items-center gap-4 py-16 text-center">
              <div className="flex h-16 w-16 items-center justify-center rounded-2xl border border-white/10 bg-gradient-to-b from-surface-overlay to-surface-raised shadow-panel">
                <FileText className="h-7 w-7 text-accent-hover" />
              </div>
              <div>
                <h2 className="text-base font-semibold text-text-primary">Nessun documento</h2>
                <p className="mx-auto mt-1 max-w-xs text-sm leading-relaxed text-text-secondary">
                  Carica i tuoi file (appunti, manuali, slide, libri, contratti…) e chiedi a JARVIS di consultarli.
                </p>
              </div>
              <Button onClick={() => setUploadOpen(true)}>
                <Upload className="h-4 w-4" />
                Carica il primo file
              </Button>
            </div>
          ) : visible.length === 0 ? (
            <div className="flex flex-col items-center gap-2 py-12 text-center">
              <p className="text-sm text-text-secondary">Nessun documento corrisponde.</p>
              {filtering && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    setQuery("");
                    setTypeFilter("all");
                  }}
                >
                  Azzera ricerca e filtri
                </Button>
              )}
            </div>
          ) : (
            <ul className="flex flex-col gap-3" aria-label="Documenti">
              <AnimatePresence initial={false}>
                {visible.map((d) => (
                  <DocumentCard
                    key={d.id}
                    doc={d}
                    progress={docProgress[d.id]}
                    inUse={selectedDocIds.includes(d.id)}
                    onToggleUse={() => toggleDocument(d.id)}
                    onReindex={() => reindexDocument(d.id)}
                    onRetryVision={() => {
                      setRetryDoc(d);
                      setUploadOpen(true);
                    }}
                    layerStatuses={statusesFor(d)}
                    onEnrich={() => setEnrichDoc(d)}
                    hasDigest={digests.done.includes(d.id)}
                    digestRunning={digests.running.includes(d.id)}
                    onOpenDigest={() => setReadingDigest(d)}
                    onOpenMap={() => setReadingMap(d)}
                    onCancelMap={() => void cancelMap(d)}
                    onDelete={() => {
                      setDeleteError("");
                      setToDelete(d);
                    }}
                  />
                ))}
              </AnimatePresence>
            </ul>
          )}
        </div>
      </div>

      <UploadModal
        open={uploadOpen}
        onClose={() => {
          setUploadOpen(false);
          setRetryDoc(null);
        }}
        onSubmit={(files, meta, options) => void uploadFiles(files, meta, undefined, options)}
        retry={retryDoc ? { filename: retryDoc.filename } : null}
      />

      {/* Approfondisci: L1 Mappa o L1 Digest, più il Grafo (L2), con stima, consenso e tetto */}
      <EnrichModal
        open={enrichDoc !== null}
        doc={enrichDoc}
        chatModel={chatModel}
        onClose={() => setEnrichDoc(null)}
        onStarted={() => {
          void reloadLayers();
          void loadDocuments();
          void reloadDigests();
        }}
      />

      {/* Lettura del Digest salvato */}
      <DigestModal
        open={readingDigest !== null}
        onClose={() => { setReadingDigest(null); void reloadDigests(); }}
        presetPath={readingDigest ? `doc:${readingDigest.id}` : null}
        presetLabel={readingDigest?.filename}
        title="Digest del documento"
        readOnly
      />

      {/* Lettura della Mappa salvata */}
      <MapModal
        doc={readingMap}
        onClose={() => setReadingMap(null)}
        loadMap={apiGetMap}
        onRegenerate={(d) => setEnrichDoc(d)}
        onDelete={async (d) => {
          await apiDeleteMap(d.id);
          void reloadLayers();
          void loadDocuments();
        }}
      />

      {/* Conferma eliminazione */}
      <Modal
        open={toDelete !== null}
        onClose={() => !deleting && setToDelete(null)}
        title="Eliminare il documento?"
      >
        <p className="text-sm leading-relaxed text-text-secondary">
          <span className="font-medium text-text-primary">{(toDelete ?? lastDelete.current)?.filename}</span> verrà rimosso insieme ai passaggi
          indicizzati e non sarà più disponibile nelle chat. L&apos;azione non si può annullare.
        </p>
        {deleteError && (
          <p role="alert" className="mt-3 flex items-start gap-1.5 text-xs text-status-error">
            <XCircle className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" />
            {deleteError}
          </p>
        )}
        <div className="mt-5 flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setToDelete(null)} disabled={deleting}>
            Annulla
          </Button>
          <Button
            onClick={confirmDelete}
            disabled={deleting}
            className="bg-status-error text-white hover:bg-red-400"
          >
            {deleting ? <Loader2 className="h-4 w-4 animate-spin" aria-label="Eliminazione in corso" /> : "Elimina"}
          </Button>
        </div>
      </Modal>
    </MotionConfig>
  );
}
