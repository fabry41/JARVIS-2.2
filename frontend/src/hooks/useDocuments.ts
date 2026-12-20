"use client";

import { useCallback } from "react";
import { useJarvisStore } from "@/store";
import {
  ApiError,
  apiDeleteDocument,
  apiListDocuments,
  apiListWorkspaceDocuments,
  apiReindexDocument,
  apiReindexStale,
  apiUploadDocument,
} from "@/lib/api";
import type { DocumentItem, IngestionEvent, UploadMeta, UploadOptions, UploadOutcome } from "@/types";
import { newId } from "@/lib/uuid";

const errorMessage = (err: unknown) => (err instanceof ApiError || err instanceof Error ? err.message : "Errore sconosciuto.");

/** Applica un evento di ingestione allo store (stesso trattamento per upload e reindicizzazione). */
function applyIngestionEvent(event: IngestionEvent, onCreated?: (doc: DocumentItem) => void) {
  const store = useJarvisStore.getState();
  switch (event.event) {
    case "document_created":
    case "reindex_started":
      store.upsertDocument(event.document);
      store.setDocProgress(event.document.id, { percent: 0, message: "In coda…", stage: "queued" });
      onCreated?.(event.document);
      break;
    case "progress":
      store.setDocProgress(event.document_id, { percent: event.percent, message: event.message, stage: event.stage });
      break;
    case "done":
      store.upsertDocument(event.document);
      store.setDocProgress(event.document_id, null);
      break;
    case "error":
      // Il backend manda il documento già nello stato finale (failed / ocr_error / corrupted…).
      if (event.document) store.upsertDocument(event.document);
      store.setDocProgress(event.document_id, null);
      break;
  }
}

/**
 * Operazioni sulla libreria documenti. Come useChat, le funzioni sono stabili (leggono lo store al momento
 * della chiamata) e lo stato vive nello store: un caricamento continua anche se si cambia vista.
 */
export function useDocuments() {
  const loadDocuments = useCallback(async () => {
    try {
      useJarvisStore.getState().setDocuments(await apiListDocuments());
    } catch (err) {
      console.error("Errore caricamento documenti:", err);
    }
    // I file del workspace (Studio) sono a parte: compaiono solo nel selettore della chat. Se la chiamata fallisce non è grave.
    try {
      useJarvisStore.getState().setWorkspaceDocuments(await apiListWorkspaceDocuments());
    } catch {
      /* nessun file del workspace */
    }
  }, []);

  /**
   * Carica i file uno alla volta (la CPU è una sola) con gli stessi metadati. Non solleva mai eccezioni e
   * restituisce l'esito di ciascun file nello stesso ordine (anche se due file hanno lo stesso nome).
   * Con `options.vision` i file sono letti dal modello di visione cloud (POST /upload/vision).
   */
  const uploadFiles = useCallback(async (
    files: File[], meta: UploadMeta, onDocumentCreated?: (doc: DocumentItem) => void, options: UploadOptions = {},
  ): Promise<UploadOutcome[]> => {
    const items = files.map((file) => ({
      id: newId(),
      filename: file.name,
      status: "queued" as const,
    }));
    items.forEach((item) => useJarvisStore.getState().addUpload(item));
    const outcomes: UploadOutcome[] = [];

    for (let i = 0; i < files.length; i++) {
      const item = items[i];
      useJarvisStore.getState().patchUpload(item.id, { status: "uploading" });
      let docId: string | undefined;
      try {
        await apiUploadDocument(files[i], meta, (event) =>
          applyIngestionEvent(event, (doc) => {
            // Il documento ora esiste: da qui in poi lo rappresenta la sua scheda, non la riga del caricamento.
            docId = doc.id;
            useJarvisStore.getState().removeUpload(item.id);
            onDocumentCreated?.(doc);
          }),
          undefined,
          options,
        );
      } catch (err) {
        const error = errorMessage(err);
        useJarvisStore.getState().patchUpload(item.id, { status: "error", error });
        outcomes.push({ file: files[i], uploadId: item.id, ok: false, error });
        continue;
      }
      if (docId === undefined) {
        // Stream chiuso prima di document_created: caso anomalo, lo si segnala invece di lasciare la riga appesa.
        const error = "Il server ha chiuso la connessione prima di confermare il caricamento.";
        useJarvisStore.getState().patchUpload(item.id, { status: "error", error });
        outcomes.push({ file: files[i], uploadId: item.id, ok: false, error });
        continue;
      }
      outcomes.push({ file: files[i], uploadId: item.id, ok: true, docId });
    }
    return outcomes;
  }, []);

  /** Elimina un documento. Solleva ApiError con il messaggio del backend (es. Qdrant non raggiungibile). */
  const deleteDocument = useCallback(async (docId: string) => {
    await apiDeleteDocument(docId);
    useJarvisStore.getState().removeDocument(docId);
  }, []);

  const reindexDocument = useCallback(async (docId: string) => {
    try {
      await apiReindexDocument(docId, (event) => applyIngestionEvent(event));
    } catch (err) {
      useJarvisStore.getState().setDocsNotice({ kind: "error", message: `Reindicizzazione non riuscita: ${errorMessage(err)}` });
      useJarvisStore.getState().setDocProgress(docId, null);
      await loadDocuments(); // rilegge lo stato reale (il backend potrebbe averlo già cambiato)
    }
  }, [loadDocuments]);

  /** Reindicizza in background tutti i documenti "da reindicizzare". Ritorna quanti ne ha messi in coda. */
  const reindexStale = useCallback(async () => {
    const { queued } = await apiReindexStale();
    await loadDocuments(); // ora risultano "in elaborazione": la vista li segue con la lista
    return queued;
  }, [loadDocuments]);

  const dismissUpload = useCallback((id: string) => useJarvisStore.getState().removeUpload(id), []);

  return {
    loadDocuments, uploadFiles, deleteDocument, reindexDocument, reindexStale, dismissUpload,
  };
}
