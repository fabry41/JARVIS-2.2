"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { Cloud, FileText, UploadCloud, X } from "lucide-react";
import { Button, Input, Modal, Select, modalFooterClass } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import { formatBytes, DOC_TYPE_LABEL, UPLOAD_ACCEPT, splitSupported } from "@/lib/documents";
import { DOC_TYPES } from "@/types";
import type { DocType, UploadMeta, UploadOptions } from "@/types";

interface UploadModalProps {
  open: boolean;
  onClose: () => void;
  /** Riceve i file scelti, i metadati (uguali per tutti i file del gruppo) e, se scelta, la lettura con visione cloud. */
  onSubmit: (files: File[], meta: UploadMeta, options?: UploadOptions) => void;
  /**
   * Riletura di un documento finito in «Errore OCR»: la visione parte già selezionata e un avviso chiede di
   * riselezionare lo stesso file dal computer (il nuovo caricamento sostituisce il tentativo fallito).
   */
  retry?: { filename: string } | null;
}

export default function UploadModal({ open, onClose, onSubmit, retry = null }: UploadModalProps) {
  const [files, setFiles] = useState<File[]>([]);
  const [docType, setDocType] = useState<DocType>("altro");
  const [corso, setCorso] = useState("");
  const [professore, setProfessore] = useState("");
  const [anno, setAnno] = useState("");
  const [argomento, setArgomento] = useState("");
  const [dragging, setDragging] = useState(false);
  const [rejected, setRejected] = useState("");
  const [vision, setVision] = useState(false);
  const [scope, setScope] = useState<"auto" | "all">("auto");
  const inputRef = useRef<HTMLInputElement>(null);
  const isRetry = !!retry; // booleano stabile: l'oggetto `retry` cambia a ogni render e azzererebbe la scelta

  // Ogni volta che si riapre la finestra si riparte da zero.
  useEffect(() => {
    if (!open) return;
    setFiles([]);
    setDocType("altro");
    setCorso("");
    setProfessore("");
    setAnno("");
    setArgomento("");
    setRejected("");
    setDragging(false);
    setVision(isRetry);
    setScope("auto");
  }, [open, isRetry]);

  const addFiles = useCallback((incoming: FileList | File[]) => {
    const list = Array.from(incoming);
    const { accepted: pdfs, message } = splitSupported(list);
    setRejected(message);
    setFiles((prev) => {
      // Niente doppioni (stesso nome e dimensione) nella stessa selezione.
      const seen = new Set(prev.map((f) => `${f.name}:${f.size}`));
      return [...prev, ...pdfs.filter((f) => !seen.has(`${f.name}:${f.size}`))];
    });
  }, []);

  const handleSubmit = () => {
    if (files.length === 0) return;
    const meta = { doc_type: docType, corso, professore, anno, argomento };
    if (vision) onSubmit(files, meta, { vision: true, scope });
    else onSubmit(files, meta);
    onClose();
  };

  return (
    <Modal open={open} onClose={onClose} title={retry ? "Rileggi con la visione cloud" : "Carica documenti"}>
      <div className="flex flex-col gap-4">
        {retry && (
          <p role="note" className="rounded-lg border border-accent/20 bg-accent-muted px-3 py-2 text-xs leading-relaxed text-text-secondary">
            Per rileggere «{retry.filename}» con la visione, riseleziona lo stesso file dal tuo computer: il nuovo
            caricamento sostituisce il tentativo fallito.
          </p>
        )}
        {/* Zona di rilascio */}
        <div
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            addFiles(e.dataTransfer.files);
          }}
          className={cn(
            "flex flex-col items-center gap-2 rounded-xl border border-dashed px-4 py-6 text-center",
            "transition-[border-color,background-color] duration-150 ease-out-strong",
            dragging ? "border-accent bg-accent-soft" : "border-white/15 bg-surface hover:border-white/25"
          )}
        >
          <UploadCloud className={cn("h-6 w-6", dragging ? "text-accent-hover" : "text-text-muted")} />
          <p className="text-xs text-text-secondary">Trascina qui i file (PDF, Word, TXT, Markdown, immagini) oppure</p>
          <Button variant="outline" size="sm" onClick={() => inputRef.current?.click()}>
            Scegli file
          </Button>
          <input
            ref={inputRef}
            type="file"
            multiple
            accept={UPLOAD_ACCEPT}
            className="hidden"
            aria-label="Scegli i file da caricare"
            onChange={(e) => {
              if (e.target.files) addFiles(e.target.files);
              e.target.value = "";
            }}
          />
        </div>

        {rejected && (
          <p role="alert" className="text-xs text-status-warn">
            {rejected}
          </p>
        )}

        {files.length > 0 && (
          <ul className="flex max-h-32 flex-col gap-1 overflow-y-auto" aria-label="File scelti">
            {files.map((f) => (
              <li
                key={`${f.name}:${f.size}`}
                className="flex items-center gap-2 rounded-lg bg-white/5 px-2.5 py-1.5 text-xs text-text-secondary"
              >
                <FileText className="h-3.5 w-3.5 flex-shrink-0 text-text-muted" />
                <span className="min-w-0 flex-1 truncate">{f.name}</span>
                <span className="flex-shrink-0 text-2xs text-text-muted">{formatBytes(f.size)}</span>
                <button
                  onClick={() => setFiles((prev) => prev.filter((x) => x !== f))}
                  aria-label={`Rimuovi ${f.name}`}
                  className="flex-shrink-0 rounded p-0.5 text-text-muted transition-colors duration-150 hover:text-text-primary"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </li>
            ))}
          </ul>
        )}

        {/* Lettura con visione cloud: le pagine escono dal computer, quindi serve una scelta esplicita */}
        <fieldset className="rounded-xl border border-white/10 bg-surface px-3 py-2.5">
          <legend className="sr-only">Lettura con visione cloud</legend>
          <label className="flex cursor-pointer items-start gap-2.5 text-xs">
            <input
              type="checkbox"
              checked={vision}
              onChange={(e) => setVision(e.target.checked)}
              className="mt-0.5 h-4 w-4 flex-shrink-0 cursor-pointer accent-indigo-500"
            />
            <span className="min-w-0">
              <span className="flex items-center gap-1.5 font-medium text-text-primary">
                <Cloud className="h-3.5 w-3.5 text-accent-hover" aria-hidden />
                Usa Visione Cloud
              </span>
              <span
                className={cn("mt-0.5 block text-2xs leading-snug", vision ? "text-status-warn" : "text-text-muted")}
                role={vision ? "note" : undefined}
              >
                {vision
                  ? "Le pagine e le immagini vengono inviate a OmniRoute (cloud) per trascriverle in testo e formule: acconsenti all'invio."
                  : "Per scansioni, manoscritti e formule. Spento: lettura solo in locale con l'OCR, senza uscire dal tuo computer."}
              </span>
            </span>
          </label>
          {vision && (
            <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 pl-6 text-2xs text-text-secondary" role="radiogroup" aria-label="Pagine da leggere">
              <label className="flex cursor-pointer items-center gap-1.5">
                <input type="radio" name="vision-scope" checked={scope === "auto"} onChange={() => setScope("auto")} className="h-3.5 w-3.5 accent-indigo-500" />
                Solo le pagine povere di testo (consigliato)
              </label>
              <label className="flex cursor-pointer items-center gap-1.5">
                <input type="radio" name="vision-scope" checked={scope === "all"} onChange={() => setScope("all")} className="h-3.5 w-3.5 accent-indigo-500" />
                Tutte le pagine
              </label>
            </div>
          )}
        </fieldset>

        {/* Metadati: servono a ritrovare e filtrare i documenti; tutti facoltativi tranne il tipo */}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Select label="Tipo documento" value={docType} onChange={(e) => setDocType(e.target.value as DocType)}>
            {DOC_TYPES.map((t) => (
              <option key={t} value={t}>
                {DOC_TYPE_LABEL[t]}
              </option>
            ))}
          </Select>
          <Input label="Anno" placeholder="2024/25" value={anno} onChange={(e) => setAnno(e.target.value)} maxLength={32} />
          <Input label="Categoria o progetto" placeholder="Es. Analisi 1, Casa, Lavoro" value={corso} onChange={(e) => setCorso(e.target.value)} maxLength={255} />
          <Input
            label="Autore o fonte"
            placeholder="Es. Rossi, Manuale ACME"
            value={professore}
            onChange={(e) => setProfessore(e.target.value)}
            maxLength={255}
          />
        </div>
        <Input
          label="Argomento"
          placeholder="Derivate e integrali"
          value={argomento}
          onChange={(e) => setArgomento(e.target.value)}
          maxLength={255}
        />

        <div className={`${modalFooterClass} flex justify-end gap-2`} data-testid="modal-footer">
          <Button variant="ghost" onClick={onClose}>
            Annulla
          </Button>
          <Button onClick={handleSubmit} disabled={files.length === 0}>
            {files.length > 1 ? `Carica ${files.length} file` : "Carica"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
