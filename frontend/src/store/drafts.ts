/**
 * Bozze del composer: il testo scritto e non ancora inviato sopravvive al cambio di sezione (il composer si smonta)
 * e resta separato per chat. Solo in memoria: dopo un ricaricamento della pagina si riparte da vuoto.
 */
"use client";

import { create } from "zustand";

export const NEW_CHAT_DRAFT_KEY = "__new__";

export function draftKey(chatId: string | null | undefined): string {
  return chatId || NEW_CHAT_DRAFT_KEY;
}

interface DraftState {
  drafts: Record<string, string>;
  setDraft: (key: string, text: string) => void;
}

export const useDraftStore = create<DraftState>((set) => ({
  drafts: {},
  setDraft: (key, text) =>
    set((s) => {
      const drafts = { ...s.drafts };
      if (text) drafts[key] = text;
      else {
        // Svuotare = inviato: sparisce anche la bozza della «nuova chat», che con l'invio diventa una chat vera.
        delete drafts[key];
        delete drafts[NEW_CHAT_DRAFT_KEY];
      }
      return { drafts };
    }),
}));
