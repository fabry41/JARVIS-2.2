/**
 * «Apri la chat al messaggio»: chi apre una chat da un risultato di ricerca chiede qui di portare in vista un messaggio.
 * La chat lo consuma appena il messaggio è nella pagina (anche se la chat viene caricata dopo la richiesta).
 */
"use client";

import { create } from "zustand";

interface FocusState {
  messageId: string | null;
  request: (messageId: string | null) => void;
  clear: () => void;
}

export const useFocusStore = create<FocusState>((set) => ({
  messageId: null,
  request: (messageId) => set({ messageId }),
  clear: () => set({ messageId: null }),
}));
