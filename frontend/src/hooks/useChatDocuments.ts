"use client";

import { useCallback } from "react";
import { useJarvisStore } from "@/store";
import { ApiError, apiSetChatDocuments } from "@/lib/api";

// Numera i salvataggi: se l'utente spunta più documenti in fretta, conta solo l'ultima risposta del server.
let saveSeq = 0;

/** Identificativi che il server dichiara inesistenti («Documenti non trovati: a, b.»): documenti eliminati o reindicizzati. */
export function unknownDocIds(message: string): string[] {
  const m = /Documenti non trovati:\s*([^\n]+?)\.?\s*$/.exec(message);
  return m ? m[1].split(",").map((s) => s.trim()).filter(Boolean) : [];
}

/**
 * Scelta dei documenti che la chat può consultare.
 *
 * - Chat già esistente: ogni modifica si salva subito (PUT /chats/{id}/documents), con aggiornamento ottimistico.
 * - Chat nuova (ancora senza id): la scelta resta locale e viaggia con la prima domanda (`doc_filters.doc_ids`),
 *   che il backend salva per la chat appena creata.
 * Lista vuota = la chat non cerca nei documenti (regola del backend).
 */
export function useChatDocuments() {
  const setSelection = useCallback(async (ids: string[]) => {
    const store = useJarvisStore.getState();
    const previous = store.selectedDocIds;
    const chatId = store.activeChatId;
    store.setSelectedDocIds(ids);
    if (!chatId) return;

    const mine = ++saveSeq;
    const stillCurrent = () => mine === saveSeq && useJarvisStore.getState().activeChatId === chatId;
    let wanted = ids;
    try {
      let saved;
      try {
        saved = await apiSetChatDocuments(chatId, wanted);
      } catch (err) {
        // Un documento scelto è stato eliminato (o reindicizzato, quindi con un nuovo id): lo si toglie dalla scelta e si riprova una volta,
        // invece di restare bloccati su un id che non esiste più.
        const gone = err instanceof Error ? unknownDocIds(err.message) : [];
        if (!gone.length) throw err;
        wanted = wanted.filter((i) => !gone.includes(i));
        saved = await apiSetChatDocuments(chatId, wanted);
      }
      if (stillCurrent()) useJarvisStore.getState().setSelectedDocIds(saved.doc_ids);
    } catch (err) {
      if (!stillCurrent()) return;
      const state = useJarvisStore.getState();
      state.setSelectedDocIds(previous);
      const detail = err instanceof ApiError || err instanceof Error ? err.message : "errore sconosciuto";
      state.setDocsNotice({ kind: "error", message: `Non sono riuscito a salvare la scelta dei documenti: ${detail}` });
    }
  }, []);

  const toggleDocument = useCallback(
    (docId: string) => {
      const current = useJarvisStore.getState().selectedDocIds;
      return setSelection(current.includes(docId) ? current.filter((i) => i !== docId) : [...current, docId]);
    },
    [setSelection]
  );

  const clearSelection = useCallback(() => setSelection([]), [setSelection]);

  const setSearchAll = useCallback((v: boolean) => useJarvisStore.getState().setSearchAll(v), []);

  return { setSelection, toggleDocument, clearSelection, setSearchAll };
}
