"use client";

import React, { useRef, useEffect, useCallback, useState } from "react";
import { ComposerVoice } from "./VoiceControls";
import { ArrowUp, Square, Paperclip, ChevronDown, Check, Loader2 } from "lucide-react";
import { AnimatePresence, motion } from "framer-motion";
import { cn } from "@/lib/utils";
import { useJarvisStore } from "@/store";
import { draftKey, useDraftStore } from "@/store/drafts";
import { apiGetModels } from "@/lib/api";
import { Tooltip } from "@/components/ui/primitives";
import {
  MAX_PENDING_IMAGES,
  UPLOAD_ACCEPT,
  VISION_ROUTER_MODEL,
  isImageFile,
  splitSupported,
  type AttachMode,
} from "@/lib/documents";
import { prepareChatImage } from "@/lib/images";
import { useDocuments } from "@/hooks/useDocuments";
import { useChatDocuments } from "@/hooks/useChatDocuments";
import { useAttachments } from "@/hooks/useAttachments";
import type { SendOptions, UploadOptions, UploadOutcome } from "@/types";
import DocumentPicker from "./DocumentPicker";
import AttachmentPreview from "./AttachmentPreview";
import RouteSelector from "./RouteSelector";

interface Model {
  id: string;
  object: string;
}

interface ChatInputProps {
  onSend: (content: string, options?: SendOptions) => void;
  onStop: () => void;
}

export default function ChatInput({ onSend, onStop }: ChatInputProps) {
  // La bozza vive nello store (per chat): cambiando sezione il composer si smonta ma il testo resta.
  const activeChatId = useJarvisStore((s) => s.activeChatId);
  const key = draftKey(activeChatId);
  const value = useDraftStore((s) => s.drafts[key] ?? "");
  const setDraft = useDraftStore((s) => s.setDraft);
  const setValue = useCallback((text: string) => setDraft(key, text), [setDraft, key]);
  const [modelOpen, setModelOpen] = useState(false);
  const [models, setModels] = useState<Model[]>([]);
  const [modelsLoading, setModelsLoading] = useState(true);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const modelDropRef = useRef<HTMLDivElement>(null);

  // Selettori singoli: il composer non si ridisegna a ogni chunk dello streaming.
  const isStreaming = useJarvisStore((s) => s.isStreaming);
  const settings = useJarvisStore((s) => s.settings);
  const updateSettings = useJarvisStore((s) => s.updateSettings);
  const { uploadFiles } = useDocuments();
  const { setSelection } = useChatDocuments();
  // Immagini scelte ma non ancora inviate: anteprima con "X" e scelta della lettura con visione cloud.
  const { items: pending, add: addPending, remove: removePending, removeMany: removePendingMany } = useAttachments();
  const [attachMode, setAttachMode] = useState<AttachMode>("ocr");
  const [directTarget, setDirectTarget] = useState<"chat" | "router">("chat");
  const [sending, setSending] = useState(false);

  // Carica modelli da OmniRoute al mount
  useEffect(() => {
    let cancelled = false;
    async function fetchModels() {
      setModelsLoading(true);
      try {
        const list = await apiGetModels();
        if (!cancelled && list.length > 0) {
          setModels(list);
          // Se il modello selezionato non è nella lista, seleziona il primo
          const ids = list.map((m) => m.id);
          if (!ids.includes(settings.selectedModel)) {
            updateSettings({ selectedModel: list[0].id });
          }
        }
      } catch {
        setModels([
          { id: "auto", object: "model" },
          { id: "jarvis-worker", object: "model" },
        ]);
      } finally {
        if (!cancelled) setModelsLoading(false);
      }
    }
    fetchModels();
    return () => { cancelled = true; };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Auto-resize textarea
  useEffect(() => {
    const ta = textareaRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = `${Math.min(ta.scrollHeight, 200)}px`;
  }, [value]);

  // Chiude dropdown se click fuori
  useEffect(() => {
    if (!modelOpen) return;
    const handler = (e: MouseEvent) => {
      if (modelDropRef.current && !modelDropRef.current.contains(e.target as Node)) {
        setModelOpen(false);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [modelOpen]);

  /**
   * Carica e indicizza i file come documenti (stessa pipeline della sezione Documenti) e, appena esistono, li aggiunge
   * ai documenti scelti per questa chat. Racconta l'esito nell'avviso sopra il composer. `ok` è false se un file non è
   * stato caricato o, una volta caricato, non è risultato leggibile (il motivo è nell'avviso).
   */
  const ingestFiles = useCallback(
    async (files: File[], options: UploadOptions = {}, prefix = ""): Promise<{ outcomes: UploadOutcome[]; ok: boolean }> => {
      const store = useJarvisStore.getState();
      const label = files.length === 1 ? `«${files[0].name}»` : `${files.length} file`;
      store.setDocsNotice({
        kind: "info",
        message: options.vision
          ? `${prefix}Leggo ${label} con la visione cloud e lo indicizzo: ci vuole un po', poi la chat potrà consultarlo.`
          : `${prefix}Carico e indicizzo ${label}: li aggiungo ai documenti della chat, ma potrai interrogarli quando saranno pronti.`,
      });
      const outcomes = await uploadFiles(files, { doc_type: "altro" }, (doc) => {
        const current = useJarvisStore.getState().selectedDocIds;
        if (!current.includes(doc.id)) void setSelection([...current, doc.id]);
      }, options);

      // Gli errori di caricamento (duplicato, file illeggibile…) altrimenti si vedrebbero solo nella sezione Documenti.
      const state = useJarvisStore.getState();
      const problems: string[] = [];
      for (const o of outcomes) {
        if (!o.ok) {
          state.removeUpload(o.uploadId);
          problems.push(`«${o.file.name}»: ${o.error ?? "caricamento non riuscito"}`);
          continue;
        }
        // Caricato ma non leggibile (es. nessun testo riconosciuto): il documento resta nella libreria con il suo badge.
        const doc = state.documents.find((d) => d.id === o.docId);
        if (doc && doc.status !== "indexed") {
          problems.push(`«${doc.filename}»: ${doc.status_detail ?? "non sono riuscito a leggerlo"}`);
        }
      }
      if (problems.length > 0) {
        state.setDocsNotice({ kind: "error", message: problems.join(" · ") });
      } else {
        state.setDocsNotice({
          kind: "info",
          message: files.length === 1 ? `«${files[0].name}» è pronto: la chat lo consulta.` : `${files.length} file pronti: la chat li consulta.`,
        });
      }
      return { outcomes, ok: problems.length === 0 };
    },
    [uploadFiles, setSelection]
  );

  const handleSend = useCallback(async () => {
    const trimmed = value.trim();
    if ((!trimmed && pending.length === 0) || isStreaming || sending) return;

    if (pending.length > 0 && attachMode === "direct") {
      // «Mostra al modello»: le immagini non diventano documenti, partono con il messaggio (una sola volta).
      const batch = pending;
      setSending(true);
      let images: string[];
      try {
        images = await Promise.all(batch.map((p) => prepareChatImage(p.file)));
      } catch (err) {
        useJarvisStore.getState().setDocsNotice({
          kind: "error",
          message: err instanceof Error && err.message ? err.message : "Non sono riuscito a preparare le immagini.",
        });
        return; // gli allegati e il testo restano: si può riprovare o toglierle
      } finally {
        setSending(false);
      }
      useJarvisStore.getState().setDocsNotice(null);
      onSend(trimmed, {
        images,
        ...(directTarget === "router" ? { model: VISION_ROUTER_MODEL } : {}),
      });
      removePendingMany(batch.map((p) => p.id));
      setValue("");
      if (textareaRef.current) textareaRef.current.style.height = "auto";
      return;
    }

    if (pending.length > 0) {
      // Prima le immagini diventano documenti (con l'OCR locale o, se l'utente ha acconsentito, con la visione cloud),
      // poi parte la domanda: così la chat le ha già a disposizione.
      const batch = pending;
      setSending(true);
      let ok = false;
      try {
        const result = await ingestFiles(batch.map((p) => p.file), { vision: attachMode === "vision" });
        ok = result.ok;
        // Quelle il cui documento esiste escono dall'anteprima; le non caricate restano per riprovare o toglierle.
        removePendingMany(batch.filter((_, i) => result.outcomes[i]?.ok).map((p) => p.id));
      } finally {
        setSending(false);
      }
      if (!ok) return; // il testo resta nel campo: l'avviso spiega cosa è andato storto
    }

    if (trimmed) {
      onSend(trimmed);
      setValue("");
      if (textareaRef.current) textareaRef.current.style.height = "auto";
    }
  }, [value, setValue, pending, isStreaming, sending, attachMode, directTarget, ingestFiles, removePendingMany, onSend]);

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        void handleSend();
      }
    },
    [handleSend]
  );

  /** Aggiunge alle anteprime le immagini scelte; ritorna l'avviso sui file scartati (vuoto se nessuno). */
  const queueImages = useCallback(
    (images: File[]): string => {
      const dropped = addPending(images, MAX_PENDING_IMAGES);
      return dropped > 0
        ? `Al massimo ${MAX_PENDING_IMAGES} immagini per messaggio: ne ho scartat${dropped === 1 ? "a 1" : `e ${dropped}`}. `
        : "";
    },
    [addPending]
  );

  /**
   * Graffetta: le immagini restano in anteprima (con "X") finché non si invia il messaggio, così si sceglie come
   * leggerle; gli altri file vengono caricati subito. Si possono sceglierne più d'uno.
   */
  const handleFileChange = useCallback(
    async (e: React.ChangeEvent<HTMLInputElement>) => {
      const picked = Array.from(e.target.files ?? []);
      e.target.value = "";
      if (picked.length === 0) return;
      const { accepted, message } = splitSupported(picked);
      const store = useJarvisStore.getState();
      if (accepted.length === 0) {
        store.setDocsNotice({ kind: "error", message });
        return;
      }
      const images = accepted.filter(isImageFile);
      const others = accepted.filter((f) => !isImageFile(f));
      let prefix = message ? message + " " : "";
      if (images.length > 0) prefix += queueImages(images);
      if (others.length === 0) {
        if (prefix) store.setDocsNotice({ kind: "info", message: prefix.trim() });
        return;
      }
      await ingestFiles(others, {}, prefix);
    },
    [ingestFiles, queueImages]
  );

  /** Incolla (Ctrl+V) uno screenshot o una foto: diventa un allegato come se fosse scelto con la graffetta. */
  const handlePaste = useCallback(
    (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
      const images = Array.from(e.clipboardData?.files ?? []).filter(isImageFile);
      if (images.length === 0) return;
      e.preventDefault();
      const warning = queueImages(images);
      if (warning) useJarvisStore.getState().setDocsNotice({ kind: "info", message: warning.trim() });
    },
    [queueImages]
  );

  const selectedModelLabel = settings.selectedModel || "Seleziona modello";
  const canSend = (!!value.trim() || pending.length > 0) && !sending;

  return (
    <div className="px-3 pb-3 pt-1 sm:px-4 sm:pb-4">
      {/* Riga sopra al composer: selettore modello e documenti */}
      <div className="mb-2 flex items-center justify-between px-1">
        <div className="flex items-center gap-1">
        <div className="relative" ref={modelDropRef}>
          <button
            onClick={() => setModelOpen((v) => !v)}
            disabled={modelsLoading}
            aria-haspopup="listbox"
            aria-expanded={modelOpen}
            className="flex items-center gap-1.5 rounded-lg px-2 py-1 text-xs text-text-muted transition-[background-color,color,transform] duration-150 ease-out-strong hover:bg-white/5 hover:text-text-secondary active:scale-[0.97] disabled:opacity-50"
          >
            {modelsLoading ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              <>
                <span className="max-w-[200px] truncate font-mono text-[0.7rem]">{selectedModelLabel}</span>
                <ChevronDown
                  className={cn(
                    "h-3 w-3 flex-shrink-0 transition-transform duration-200 ease-out-strong",
                    modelOpen && "rotate-180"
                  )}
                />
              </>
            )}
          </button>

          {/* Popover: nasce dall'angolo in basso a sinistra, cioè dal bottone che lo apre */}
          <AnimatePresence>
            {modelOpen && !modelsLoading && (
              <motion.div
                key="model-popover"
                role="listbox"
                className="absolute bottom-full left-0 z-20 mb-1.5 max-h-64 min-w-[220px] overflow-y-auto rounded-xl border border-border bg-surface-overlay p-1 shadow-popover"
                style={{ transformOrigin: "bottom left" }}
                initial={{ opacity: 0, scale: 0.95, y: 4 }}
                animate={{ opacity: 1, scale: 1, y: 0 }}
                exit={{ opacity: 0, scale: 0.97, y: 2 }}
                transition={{ duration: 0.15, ease: [0.23, 1, 0.32, 1] }}
              >
                {models.map((m) => {
                  const selected = settings.selectedModel === m.id;
                  return (
                    <button
                      key={m.id}
                      role="option"
                      aria-selected={selected}
                      onClick={() => {
                        updateSettings({ selectedModel: m.id });
                        setModelOpen(false);
                      }}
                      className={cn(
                        "flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-xs transition-colors duration-150",
                        selected
                          ? "bg-accent-muted text-text-primary"
                          : "text-text-secondary hover:bg-white/5 hover:text-text-primary"
                      )}
                    >
                      <span className="flex-1 truncate font-mono text-[0.7rem]">{m.id}</span>
                      {selected && <Check className="h-3.5 w-3.5 flex-shrink-0 text-accent-hover" />}
                    </button>
                  );
                })}
              </motion.div>
            )}
          </AnimatePresence>
        </div>
        <RouteSelector />
        <DocumentPicker />
        </div>
        <span className="hidden text-2xs text-text-muted sm:inline">Shift+Enter per andare a capo</span>
      </div>

      {/* Immagini allegate: anteprima con "X" e scelta della lettura con visione cloud */}
      <AttachmentPreview
        items={pending}
        onRemove={removePending}
        mode={attachMode}
        onModeChange={setAttachMode}
        directTarget={directTarget}
        onDirectTargetChange={setDirectTarget}
        chatModel={settings.selectedModel}
        disabled={sending}
      />

      {/* Composer */}
      <div
        className={cn(
          "flex items-end gap-2 rounded-2xl border border-border bg-surface-raised px-3 py-2.5 shadow-panel",
          "transition-[border-color,box-shadow] duration-200 ease-out-strong",
          "focus-within:border-accent/50 focus-within:shadow-[0_0_0_3px_rgba(99,102,241,0.12),0_24px_48px_-12px_rgba(0,0,0,0.6)]"
        )}
      >
        <Tooltip label="Allega file (PDF, Word, TXT, Markdown, immagini)">
          <button
            onClick={() => fileInputRef.current?.click()}
            disabled={sending}
            aria-label="Allega file"
            className="mb-0.5 flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-xl text-text-muted transition-[transform,background-color,color] duration-150 ease-out-strong hover:bg-white/5 hover:text-text-secondary active:scale-90 disabled:opacity-40"
          >
            <Paperclip className="h-4 w-4" />
          </button>
        </Tooltip>
        <input
          ref={fileInputRef}
          type="file"
          className="hidden"
          multiple
          onChange={handleFileChange}
          aria-label="Scegli i file da allegare"
          accept={UPLOAD_ACCEPT}
        />

        <ComposerVoice value={value} setValue={setValue} disabled={isStreaming || sending} />

        <textarea
          ref={textareaRef}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={handleKeyDown}
          onPaste={handlePaste}
          placeholder={
            isStreaming
              ? "JARVIS sta scrivendo…"
              : sending
                ? "Carico e leggo le immagini…"
                : pending.length > 0
                  ? "Aggiungi una domanda sulle immagini (facoltativo)…"
                  : "Scrivi un messaggio…"
          }
          disabled={isStreaming || sending}
          rows={1}
          className="flex-1 resize-none bg-transparent py-1.5 text-[0.9375rem] leading-relaxed text-text-primary placeholder:text-text-muted focus:outline-none disabled:opacity-50"
          style={{ maxHeight: "200px" }}
        />

        {isStreaming ? (
          <Tooltip label="Ferma generazione">
            <button
              onClick={onStop}
              aria-label="Ferma generazione"
              className="mb-0.5 flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-xl bg-status-error/15 text-status-error transition-[transform,background-color] duration-150 ease-out-strong hover:bg-status-error/25 active:scale-90"
            >
              <Square className="h-3.5 w-3.5 fill-current" />
            </button>
          </Tooltip>
        ) : (
          <Tooltip label="Invia (Enter)">
            <button
              onClick={() => void handleSend()}
              disabled={!canSend}
              aria-label="Invia"
              className={cn(
                "mb-0.5 flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-xl",
                "transition-[transform,background-color,color,box-shadow] duration-200 ease-out-strong active:scale-90",
                canSend
                  ? "bg-accent text-white shadow-glow hover:bg-accent-hover"
                  : "cursor-not-allowed bg-white/5 text-text-muted"
              )}
            >
              {sending ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <ArrowUp className="h-4 w-4" />}
            </button>
          </Tooltip>
        )}
      </div>
    </div>
  );
}
