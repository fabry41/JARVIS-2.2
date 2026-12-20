"use client";

import { popoverMaxHeight } from "@/lib/popover";
import React, { useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { BookOpen, Check, FileText, FolderOpen, Globe, Network, Search } from "lucide-react";
import { cn } from "@/lib/utils";
import { useJarvisStore } from "@/store";
import { useDocuments } from "@/hooks/useDocuments";
import { useChatDocuments } from "@/hooks/useChatDocuments";
import { docMetaLine, formatBytes, formatDate, isUsable, matchesQuery } from "@/lib/documents";
import { useLayers } from "@/hooks/useLayers";
import { layerStatus, LAYER_IDS, type LayerId, type LayerStatus } from "@/lib/layers";
import LayerBadges from "@/components/documents/LayerBadges";
import { useKnowledgeStore } from "@/store/knowledge";
import type { DocumentItem } from "@/types";

/**
 * Selettore dei documenti per la chat: sta nella riga sopra il composer, accanto al modello.
 * Senza documenti scelti la chat NON cerca nei documenti (nessun costo); "Cerca in tutti" li usa tutti
 * ma solo per le domande finché resta acceso (non viene salvato).
 */
export default function DocumentPicker() {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const rootRef = useRef<HTMLDivElement>(null);
  // Spazio libero sopra il pulsante: con un messaggio lungo nel composer il popover non deve uscire dallo schermo.
  const [maxHeight, setMaxHeight] = useState<number | null>(null);

  const documents = useJarvisStore((s) => s.documents);
  const workspaceDocs = useJarvisStore((s) => s.workspaceDocuments);
  const documentsLoaded = useJarvisStore((s) => s.documentsLoaded);
  const selectedDocIds = useJarvisStore((s) => s.selectedDocIds);
  const searchAll = useJarvisStore((s) => s.searchAll);
  const searchAllWorkspace = useJarvisStore((s) => s.searchAllWorkspace);
  const setSearchAllWorkspace = useJarvisStore((s) => s.setSearchAllWorkspace);
  const selectedSourceIds = useJarvisStore((s) => s.selectedSourceIds);
  const searchAllGraphs = useJarvisStore((s) => s.searchAllGraphs);
  const setSelectedSourceIds = useJarvisStore((s) => s.setSelectedSourceIds);
  const setSearchAllGraphs = useJarvisStore((s) => s.setSearchAllGraphs);
  const allSources = useKnowledgeStore((s) => s.sources);
  const loadSources = useKnowledgeStore((s) => s.loadSources);
  const fullDocumentAuto = useJarvisStore((s) => s.settings.fullDocumentAuto !== false);
  const updateSettings = useJarvisStore((s) => s.updateSettings);
  const setView = useJarvisStore((s) => s.setView);
  const { loadDocuments } = useDocuments();
  const { toggleDocument, clearSelection, setSearchAll } = useChatDocuments();
  const { layers, reload: reloadLayers } = useLayers();

  // La libreria si legge una volta all'avvio della chat e si rinfresca ogni volta che si apre il selettore.
  useEffect(() => {
    if (!documentsLoaded) loadDocuments();
  }, [documentsLoaded, loadDocuments]);
  useEffect(() => {
    if (open) {
      loadDocuments();
      void reloadLayers();
      void loadSources();
    }
  }, [open, loadDocuments, reloadLayers, loadSources]);

  useEffect(() => {
    if (!open) return;
    const measure = () => {
      const root = rootRef.current;
      if (!root) return;
      // L'area che ritaglia il popover è <main> (sotto l'intestazione), non la finestra.
      const boundary = root.closest("main")?.getBoundingClientRect().top ?? 0;
      setMaxHeight(popoverMaxHeight(root.getBoundingClientRect().top, undefined, boundary));
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  // Conta solo i documenti che esistono ancora (un id vecchio non deve gonfiare il contatore).
  const knownIds = useMemo(() => new Set([...documents, ...workspaceDocs].map((d) => d.id)), [documents, workspaceDocs]);
  const count = documentsLoaded ? selectedDocIds.filter((id) => knownIds.has(id)).length : selectedDocIds.length;
  // Fonti del grafo scelte: file e cartelle di progetto già nel grafo (i documenti caricati si scelgono sopra).
  const graphSources = useMemo(() => allSources.filter((x) => x.kind === "workspace" && x.status === "ready"), [allSources]);
  const sourceCount = selectedSourceIds.filter((id) => graphSources.some((x) => x.id === id)).length;
  const active = searchAll || searchAllWorkspace || count > 0 || searchAllGraphs || sourceCount > 0;
  const visible = useMemo(() => documents.filter((d) => matchesQuery(d, query)), [documents, query]);
  const visibleWs = useMemo(() => workspaceDocs.filter((d) => matchesQuery(d, query)), [workspaceDocs, query]);

  const docLabel = [searchAll ? "Tutti i documenti" : count > 0 ? `${count} document${count === 1 ? "o" : "i"}` : "", searchAllWorkspace ? "Tutto il workspace" : ""].filter(Boolean).join(" · ");
  const graphLabel = searchAllGraphs ? "Tutti i grafi" : sourceCount > 0 ? `${sourceCount} font${sourceCount === 1 ? "e" : "i"}` : "";
  const label = [docLabel, graphLabel].filter(Boolean).join(" · ") || "Documenti";

  const renderRow = (d: DocumentItem) => {
    const checked = selectedDocIds.includes(d.id);
    const usable = isUsable(d);
    const meta = docMetaLine(d);
    const statuses = {} as Record<LayerId, LayerStatus>;
    for (const l of LAYER_IDS) statuses[l] = layerStatus(layers, d.id, l, d.status === "indexed");
    return (
      <button
        key={d.id}
        role="checkbox"
        aria-checked={checked}
        disabled={!usable}
        onClick={() => toggleDocument(d.id)}
        className={cn(
          "flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left transition-colors duration-150",
          usable ? "hover:bg-white/5" : "cursor-not-allowed opacity-50"
        )}
      >
        <span
          aria-hidden
          className={cn(
            "flex h-4 w-4 flex-shrink-0 items-center justify-center rounded border transition-colors duration-150",
            checked ? "border-accent bg-accent text-white" : "border-white/20"
          )}
        >
          {checked && <Check className="h-3 w-3" />}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-xs text-text-primary">{d.filename}</span>
          {usable && <span className="mt-0.5 block" data-testid="picker-layers"><LayerBadges statuses={statuses} /></span>}
          <span className="block truncate text-2xs text-text-muted">
            {usable ? [meta || `${d.page_count} pagine`, formatBytes(d.file_size), formatDate(d.created_at)].filter(Boolean).join(" · ") : "Non ancora utilizzabile"}
          </span>
        </span>
      </button>
    );
  };

  return (
    <div className="relative" ref={rootRef}>
      <button
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label="Documenti della chat"
        className={cn(
          "flex items-center gap-1.5 rounded-lg px-2 py-1 text-xs transition-[background-color,color,transform] duration-150 ease-out-strong active:scale-[0.97]",
          active ? "bg-accent-muted text-accent-hover hover:bg-accent/20" : "text-text-muted hover:bg-white/5 hover:text-text-secondary"
        )}
      >
        {searchAll ? <Globe className="h-3.5 w-3.5" /> : <FileText className="h-3.5 w-3.5" />}
        <span>{label}</span>
      </button>

      <AnimatePresence>
        {open && (
          <motion.div
            key="doc-popover"
            role="dialog"
            aria-label="Scegli i documenti"
            className="absolute bottom-full left-0 z-20 mb-1.5 flex max-h-[min(44rem,75vh)] w-[min(26rem,calc(100vw-2rem))] flex-col overflow-hidden rounded-xl border border-border bg-surface-overlay shadow-popover"
            style={{ transformOrigin: "bottom left", ...(maxHeight !== null ? { maxHeight } : {}) }}
            initial={{ opacity: 0, scale: 0.95, y: 4 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.97, y: 2 }}
            transition={{ duration: 0.15, ease: [0.23, 1, 0.32, 1] }}
          >
            {/* Ricerca globale */}
            <button
              role="switch"
              aria-checked={searchAll}
              onClick={() => setSearchAll(!searchAll)}
              className="flex items-center gap-3 border-b border-white/5 px-3 py-2.5 text-left transition-colors duration-150 hover:bg-white/5"
            >
              <Globe className={cn("h-4 w-4 flex-shrink-0", searchAll ? "text-accent-hover" : "text-text-muted")} />
              <span className="flex-1">
                <span className="block text-xs font-medium text-text-primary">Cerca in tutti i documenti</span>
                <span className="block text-2xs text-text-muted">Solo i documenti caricati; ignora la scelta qui sotto finché è acceso</span>
              </span>
              <span
                aria-hidden
                className={cn(
                  "relative h-5 w-9 flex-shrink-0 rounded-full transition-colors duration-200 ease-out-strong",
                  searchAll ? "bg-accent" : "bg-white/10"
                )}
              >
                <span
                  className={cn(
                    "absolute top-0.5 h-4 w-4 rounded-full bg-white transition-[left] duration-200 ease-out-strong",
                    searchAll ? "left-[1.1rem]" : "left-0.5"
                  )}
                />
              </span>
            </button>

            {/* Documento intero automatico */}
            <button
              role="switch"
              aria-checked={fullDocumentAuto}
              aria-label="Leggi il documento intero per le domande globali"
              onClick={() => updateSettings({ fullDocumentAuto: !fullDocumentAuto })}
              className="flex items-center gap-3 border-b border-white/5 px-3 py-2.5 text-left transition-colors duration-150 hover:bg-white/5"
            >
              <BookOpen className={cn("h-4 w-4 flex-shrink-0", fullDocumentAuto ? "text-accent-hover" : "text-text-muted")} />
              <span className="flex-1">
                <span className="block text-xs font-medium text-text-primary">Documento intero</span>
                <span className="block text-2xs text-text-muted">
                  Se il file entra nel contesto lo legge tutto: riassunti, domande globali e «mandami il testo»
                </span>
              </span>
              <span
                aria-hidden
                className={cn(
                  "relative h-5 w-9 flex-shrink-0 rounded-full transition-colors duration-200 ease-out-strong",
                  fullDocumentAuto ? "bg-accent" : "bg-white/10"
                )}
              >
                <span
                  className={cn(
                    "absolute top-0.5 h-4 w-4 rounded-full bg-white transition-[left] duration-200 ease-out-strong",
                    fullDocumentAuto ? "left-[1.1rem]" : "left-0.5"
                  )}
                />
              </span>
            </button>

            {/* Filtro per nome */}
            {documents.length + workspaceDocs.length > 4 && (
              <div className="relative border-b border-white/5 p-2">
                <Search className="pointer-events-none absolute left-4 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-text-muted" />
                <input
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Cerca un documento…"
                  aria-label="Cerca un documento"
                  className="h-8 w-full rounded-lg border border-border bg-surface px-3 pl-8 text-xs text-text-primary placeholder:text-text-muted focus:border-accent/70 focus:outline-none focus:ring-2 focus:ring-accent/20"
                />
              </div>
            )}

            {/* Elenco */}
            <div className={cn("min-h-[12rem] flex-1 overflow-y-auto p-1", searchAll && "opacity-50")} data-testid="doc-list">
              {documents.length === 0 ? (
                <p className="px-3 py-6 text-center text-xs leading-relaxed text-text-muted">
                  {documentsLoaded ? "Non hai ancora documenti. Caricali dalla vista Documenti." : "Carico i documenti…"}
                </p>
              ) : visible.length === 0 ? (
                <p className="px-3 py-6 text-center text-xs text-text-muted">Nessun documento corrisponde.</p>
              ) : (
                visible.map(renderRow)
              )}
            </div>

            {/* File del workspace (Studio): interruttore e scelta a parte, come per i grafi */}
            {(workspaceDocs.length > 0 || searchAllWorkspace) && (
              <div className="border-t border-white/5" data-testid="workspace-docs">
                <button
                  role="switch"
                  aria-checked={searchAllWorkspace}
                  aria-label="Cerca in tutti i file del workspace"
                  onClick={() => setSearchAllWorkspace(!searchAllWorkspace)}
                  className="flex w-full items-center gap-3 px-3 py-2 text-left transition-colors duration-150 hover:bg-white/5"
                >
                  <FolderOpen className={cn("h-4 w-4 flex-shrink-0", searchAllWorkspace ? "text-accent-hover" : "text-text-muted")} />
                  <span className="flex-1">
                    <span className="block text-xs font-medium text-text-primary">Cerca in tutti i file del workspace</span>
                    <span className="block text-2xs text-text-muted">Ignora la scelta qui sotto finché è acceso</span>
                  </span>
                  <span
                    aria-hidden
                    className={cn("relative h-5 w-9 flex-shrink-0 rounded-full transition-colors duration-150", searchAllWorkspace ? "bg-accent" : "bg-white/15")}
                  >
                    <span className={cn("absolute top-0.5 h-4 w-4 rounded-full bg-white transition-transform duration-150", searchAllWorkspace ? "translate-x-[18px]" : "translate-x-0.5")} />
                  </span>
                </button>
                <p className="px-3 pb-1 pt-2 text-2xs font-medium uppercase tracking-wide text-text-muted">File del workspace</p>
                <div className={cn("max-h-48 overflow-y-auto p-1", searchAllWorkspace && "opacity-50")} data-testid="workspace-list">
                  {visibleWs.length === 0 ? (
                    <p className="px-3 py-3 text-center text-xs text-text-muted">{query ? "Nessun file corrisponde." : "Nessun file indicizzato."}</p>
                  ) : (
                    visibleWs.map(renderRow)
                  )}
                </div>
              </div>
            )}

            {/* Fonti del grafo (file e cartelle di progetto) */}
            {(graphSources.length > 0 || searchAllGraphs) && (
              <div className="border-t border-white/5" data-testid="graph-sources">
                <button
                  role="switch"
                  aria-checked={searchAllGraphs}
                  aria-label="Cerca in tutti i grafi dei progetti"
                  onClick={() => setSearchAllGraphs(!searchAllGraphs)}
                  className="flex w-full items-center gap-3 px-3 py-2 text-left transition-colors duration-150 hover:bg-white/5"
                >
                  <Network className={cn("h-4 w-4 flex-shrink-0", searchAllGraphs ? "text-accent-hover" : "text-text-muted")} />
                  <span className="flex-1">
                    <span className="block text-xs font-medium text-text-primary">Cerca in tutti i grafi dei progetti</span>
                    <span className="block text-2xs text-text-muted">Ignora le fonti scelte qui sotto; i documenti si scelgono sopra</span>
                  </span>
                  <span aria-hidden className={cn("relative h-5 w-9 flex-shrink-0 rounded-full transition-colors duration-200", searchAllGraphs ? "bg-accent" : "bg-white/10")}>
                    <span className={cn("absolute top-0.5 h-4 w-4 rounded-full bg-white transition-[left] duration-200", searchAllGraphs ? "left-[1.1rem]" : "left-0.5")} />
                  </span>
                </button>
                <div className={cn("max-h-64 min-h-[6rem] overflow-y-auto p-1", searchAllGraphs && "opacity-50")} data-testid="graph-list">
                  <p className="px-2.5 pb-1 pt-0.5 text-2xs uppercase tracking-wide text-text-muted">Fonti del grafo</p>
                  {graphSources.map((src) => {
                    const checked = selectedSourceIds.includes(src.id);
                    return (
                      <button
                        key={src.id}
                        role="checkbox"
                        aria-checked={checked}
                        data-testid="graph-source"
                        onClick={() => {
                          const current = useJarvisStore.getState().selectedSourceIds;   // letto al momento del clic: due clic ravvicinati non si perdono
                          setSelectedSourceIds(current.includes(src.id) ? current.filter((i) => i !== src.id) : [...current, src.id]);
                        }}
                        className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left transition-colors duration-150 hover:bg-white/5"
                      >
                        <span aria-hidden className={cn("flex h-4 w-4 flex-shrink-0 items-center justify-center rounded border", checked ? "border-accent bg-accent text-white" : "border-white/20")}>
                          {checked && <Check className="h-3 w-3" />}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-xs text-text-primary" title={src.ref}>{src.title}</span>
                          <span className="block text-2xs text-text-muted">{src.entity_count ?? 0} entità · nel grafo</span>
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Piede */}
            <div className="flex items-center justify-between border-t border-white/5 px-3 py-2">
              <button
                onClick={() => {
                  setOpen(false);
                  setView("documents");
                }}
                className="text-2xs text-text-muted transition-colors duration-150 hover:text-text-primary"
              >
                Gestisci documenti
              </button>
              {(count > 0 || sourceCount > 0) && (
                <button
                  onClick={() => {
                    clearSelection();
                    setSelectedSourceIds([]);
                  }}
                  className="text-2xs text-text-muted transition-colors duration-150 hover:text-text-primary"
                >
                  Deseleziona tutti
                </button>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
