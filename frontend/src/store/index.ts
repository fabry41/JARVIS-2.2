/**
 * JARVIS 2.2 — Store Zustand globale
 *
 * Tre slice distinte (auth, chat, ui) unite in un unico store con persist
 * selettivo su localStorage. Si persistono: token JWT (niente re-login ad ogni refresh),
 * impostazioni, chat attiva, vista attiva e sidebar aperta/chiusa (dopo un refresh si
 * torna esattamente dov'era l'utente). I messaggi NON si persistono: si rileggono dal backend.
 */
"use client";

import type { RunState } from "@/lib/agui";
import { create } from "zustand";
import { persist, createJSONStorage } from "zustand/middleware";
import { setTokenProvider } from "@/lib/api";
import { isRouteChoice, type MessageRoute, type RouteChoice } from "@/lib/route";
import type {
  ChatSession,
  ChatMessage,
  DocsNotice,
  SourceRef,
  DocumentItem,
  JarvisSettings,
  NavView,
  StreamingMessage,
  UploadItem,
} from "@/types";
import { DEFAULT_SETTINGS } from "@/types";
import { newId } from "@/lib/uuid";

// ---------------------------------------------------------------------------
// Auth slice
// ---------------------------------------------------------------------------
interface AuthSlice {
  token: string | null;
  username: string | null;
  setAuth: (token: string, username: string) => void;
  clearAuth: () => void;
}

// ---------------------------------------------------------------------------
// Chat slice
// ---------------------------------------------------------------------------
interface ChatSlice {
  chats: ChatSession[];
  activeChatId: string | null;
  messages: ChatMessage[];
  streamingMessage: StreamingMessage | null;
  isStreaming: boolean;
  restoringChat: boolean; // true mentre si rilegge la chat attiva dopo un refresh (solo UI, non persistito)
  setRestoringChat: (v: boolean) => void;
  setChats: (chats: ChatSession[]) => void;
  upsertChat: (chat: ChatSession) => void;
  removeChat: (chatId: string) => void;
  setActiveChat: (chatId: string | null) => void;
  setActiveChatId: (chatId: string) => void; // Solo aggiorna l'ID, non resetta i messaggi
  setMessages: (messages: ChatMessage[]) => void;
  appendStreamChunk: (chunk: string) => void;
  appendStreamReasoning: (chunk: string) => void;
  finalizeStream: (fullContent: string, reasoning?: string, sources?: SourceRef[], route?: MessageRoute | null, agent?: { run: RunState }) => void;
  /** Rotta scelta a mano nel composer (non persistente: a ogni avvio si riparte da «Auto»). */
  routeChoice: RouteChoice;
  setRouteChoice: (choice: RouteChoice) => void;
  setStreamSources: (sources: SourceRef[]) => void;
  setStreaming: (v: boolean) => void;
  clearStreamingMessage: () => void;
}

// ---------------------------------------------------------------------------
// Documents slice (Fase 2) — solo stato di lavoro, niente persistenza: si rilegge dal backend
// ---------------------------------------------------------------------------
interface DocumentsSlice {
  documents: DocumentItem[]; // l'intera libreria (non filtrata)
  documentsLoaded: boolean;
  workspaceDocuments: DocumentItem[]; // file del workspace indicizzati (Studio): solo per il selettore della chat
  uploads: UploadItem[]; // caricamenti in coda/in corso/falliti prima che il documento esista
  docProgress: Record<string, { percent: number; message: string; stage?: string }>; // avanzamento per id documento
  selectedDocIds: string[]; // documenti scelti per la chat attiva (o per la prossima domanda, se la chat è nuova)
  searchAll: boolean; // ricerca globale per le prossime domande (mai salvata dal backend)
  selectedSourceIds: string[]; // fonti del grafo (file/cartelle di progetto) scelte per le prossime domande (solo in sessione)
  searchAllGraphs: boolean; // «cerca in tutti i grafi» per le prossime domande
  searchAllWorkspace: boolean; // «cerca in tutti i file del workspace» per le prossime domande (come searchAll, ma per lo Studio)
  docsNotice: DocsNotice | null;
  searchQueries: string[]; // parole chiave cercate dall'IA per l'ultima risposta (solo UI)
  setSearchQueries: (q: string[]) => void;
  setDocuments: (docs: DocumentItem[]) => void;
  setWorkspaceDocuments: (docs: DocumentItem[]) => void;
  upsertDocument: (doc: DocumentItem) => void;
  removeDocument: (docId: string) => void;
  addUpload: (item: UploadItem) => void;
  patchUpload: (id: string, patch: Partial<UploadItem>) => void;
  removeUpload: (id: string) => void;
  setDocProgress: (docId: string, progress: { percent: number; message: string; stage?: string } | null) => void;
  setSelectedDocIds: (ids: string[]) => void;
  setSearchAll: (v: boolean) => void;
  setSelectedSourceIds: (ids: string[]) => void;
  setSearchAllGraphs: (v: boolean) => void;
  setSearchAllWorkspace: (v: boolean) => void;
  setDocsNotice: (n: DocsNotice | null) => void;
}

// ---------------------------------------------------------------------------
// UI / Settings slice
// ---------------------------------------------------------------------------
interface UISlice {
  activeView: NavView;
  sidebarOpen: boolean;
  settings: JarvisSettings;
  setView: (view: NavView) => void;
  toggleSidebar: () => void;
  setSidebarOpen: (v: boolean) => void;
  updateSettings: (patch: Partial<JarvisSettings>) => void;
}

// ---------------------------------------------------------------------------
// Combined store
// ---------------------------------------------------------------------------
type JarvisStore = AuthSlice & ChatSlice & DocumentsSlice & UISlice;

export const NAV_VIEWS: NavView[] = ["chat", "documents", "projects", "study", "memory", "diagnostics"];

export const useJarvisStore = create<JarvisStore>()(
  persist(
    (set, get) => ({
      // --- Auth ---
      token: null,
      username: null,
      setAuth: (token, username) => {
        set({ token, username });
        setTokenProvider(() => token);
      },
      clearAuth: () =>
        set({
          token: null,
          username: null,
          activeChatId: null,
          messages: [],
          streamingMessage: null,
          documents: [],
          documentsLoaded: false,
          workspaceDocuments: [],
          uploads: [],
          docProgress: {},
          selectedDocIds: [],
          searchAll: false,
          selectedSourceIds: [],
          searchAllGraphs: false,
          searchAllWorkspace: false,
          docsNotice: null,
        }),

      // --- Chat ---
      chats: [],
      activeChatId: null,
      messages: [],
      streamingMessage: null,
      isStreaming: false,
      restoringChat: false,
      setRestoringChat: (v) => set({ restoringChat: v }),

      setChats: (chats) => set({ chats }),

      upsertChat: (chat) =>
        set((s) => {
          const idx = s.chats.findIndex((c) => c.id === chat.id);
          if (idx === -1) return { chats: [chat, ...s.chats] };
          const next = [...s.chats];
          next[idx] = chat;
          return { chats: next };
        }),

      removeChat: (chatId) =>
        set((s) => ({
          chats: s.chats.filter((c) => c.id !== chatId),
          activeChatId: s.activeChatId === chatId ? null : s.activeChatId,
          messages: s.activeChatId === chatId ? [] : s.messages,
          ...(s.activeChatId === chatId ? { selectedDocIds: [], searchAll: false, selectedSourceIds: [], searchAllGraphs: false, searchAllWorkspace: false, docsNotice: null, searchQueries: [] } : {}),
        })),

      // Cambiare chat azzera la scelta dei documenti: chi apre la chat la rilegge dal backend (doc_ids).
      // Anche la ricerca globale si spegne: non deve "restare accesa" per sbaglio nella chat successiva.
      setActiveChat: (chatId) =>
        set({
          activeChatId: chatId,
          messages: [],
          streamingMessage: null,
          selectedDocIds: [],
          searchAll: false,
          selectedSourceIds: [],
          searchAllGraphs: false,
          searchAllWorkspace: false,
          docsNotice: null,
        }),
      setActiveChatId: (chatId) => set({ activeChatId: chatId }), // Non resetta i messaggi

      setMessages: (messages) => set({ messages }),

      appendStreamChunk: (chunk) =>
        set((s) => ({
          streamingMessage: {
            role: "assistant",
            content: (s.streamingMessage?.content ?? "") + chunk,
            isStreaming: true,
            // Il ragionamento già ricevuto resta attaccato al messaggio in streaming.
            ...(s.streamingMessage?.reasoning ? { reasoning: s.streamingMessage.reasoning } : {}),
            ...(s.streamingMessage?.sources ? { sources: s.streamingMessage.sources } : {}),
          },
        })),

      appendStreamReasoning: (chunk) =>
        set((s) => ({
          streamingMessage: {
            role: "assistant",
            content: s.streamingMessage?.content ?? "",
            isStreaming: true,
            reasoning: (s.streamingMessage?.reasoning ?? "") + chunk,
            ...(s.streamingMessage?.sources ? { sources: s.streamingMessage.sources } : {}),
          },
        })),

      setStreamSources: (sources) =>
        set((s) => ({
          streamingMessage: {
            role: "assistant",
            content: s.streamingMessage?.content ?? "",
            isStreaming: true,
            ...(s.streamingMessage?.reasoning ? { reasoning: s.streamingMessage.reasoning } : {}),
            sources,
          },
        })),

      routeChoice: "auto",
      setRouteChoice: (choice) => set({ routeChoice: isRouteChoice(choice) ? choice : "auto" }),

      finalizeStream: (fullContent, reasoning, sources, route, agent) =>
        set((s) => {
          const finalMsg: ChatMessage = {
            id: newId(),
            role: "assistant",
            content: fullContent,
            created_at: new Date().toISOString(),
            ...(reasoning ? { reasoning } : {}),
            ...(sources && sources.length > 0 ? { sources } : {}),
            ...(route ? { route } : {}),
            ...(agent ? { agent } : {}),
          };
          return {
            messages: [...s.messages, finalMsg],
            streamingMessage: null,
            isStreaming: false,
          };
        }),

      setStreaming: (v) => set({ isStreaming: v }),
      clearStreamingMessage: () => set({ streamingMessage: null, isStreaming: false }),

      // --- Documenti ---
      documents: [],
      documentsLoaded: false,
      workspaceDocuments: [],
      uploads: [],
      docProgress: {},
      selectedDocIds: [],
      searchAll: false,
      selectedSourceIds: [],
      searchAllGraphs: false,
      searchAllWorkspace: false,
      docsNotice: null,
      searchQueries: [],
      setSearchQueries: (q) => set({ searchQueries: q }),

      setDocuments: (docs) => set({ documents: docs, documentsLoaded: true }),
      setWorkspaceDocuments: (docs) => set({ workspaceDocuments: docs }),
      upsertDocument: (doc) =>
        set((s) => {
          const idx = s.documents.findIndex((d) => d.id === doc.id);
          if (idx === -1) return { documents: [doc, ...s.documents] };
          const next = [...s.documents];
          next[idx] = doc;
          return { documents: next };
        }),
      // Un documento eliminato esce anche dalla scelta della chat (il backend la pota da solo alla prossima lettura).
      removeDocument: (docId) =>
        set((s) => {
          const { [docId]: _gone, ...progress } = s.docProgress;
          return {
            documents: s.documents.filter((d) => d.id !== docId),
            selectedDocIds: s.selectedDocIds.filter((i) => i !== docId),
            docProgress: progress,
          };
        }),
      addUpload: (item) => set((s) => ({ uploads: [...s.uploads, item] })),
      patchUpload: (id, patch) =>
        set((s) => ({ uploads: s.uploads.map((u) => (u.id === id ? { ...u, ...patch } : u)) })),
      removeUpload: (id) => set((s) => ({ uploads: s.uploads.filter((u) => u.id !== id) })),
      setDocProgress: (docId, progress) =>
        set((s) => {
          if (progress) return { docProgress: { ...s.docProgress, [docId]: progress } };
          const { [docId]: _gone, ...rest } = s.docProgress;
          return { docProgress: rest };
        }),
      setSelectedDocIds: (ids) => set({ selectedDocIds: ids }),
      setSearchAll: (v) => set({ searchAll: v }),
      setSelectedSourceIds: (ids) => set({ selectedSourceIds: ids }),
      setSearchAllGraphs: (v) => set({ searchAllGraphs: v }),
      setSearchAllWorkspace: (v) => set({ searchAllWorkspace: v }),
      setDocsNotice: (n) => set({ docsNotice: n }),

      // --- UI ---
      activeView: "chat",
      sidebarOpen: false,
      settings: DEFAULT_SETTINGS,

      setView: (view) => set({ activeView: view }),
      toggleSidebar: () => set((s) => ({ sidebarOpen: !s.sidebarOpen })),
      setSidebarOpen: (v) => set({ sidebarOpen: v }),
      updateSettings: (patch) =>
        set((s) => ({ settings: { ...s.settings, ...patch } })),
    }),
    {
      name: "jarvis-store",
      storage: createJSONStorage(() => localStorage),
      // Persistenti: auth, impostazioni e "dove ero rimasto" (chat, vista, sidebar).
      partialize: (s) => ({
        token: s.token,
        username: s.username,
        settings: s.settings,
        activeChatId: s.activeChatId,
        activeView: s.activeView,
        sidebarOpen: s.sidebarOpen,
      }),
      // Un localStorage vecchio (senza i campi nuovi) o rovinato non deve mai rompere l'avvio.
      merge: (persisted, current) => {
        const p = (persisted ?? {}) as Partial<JarvisStore>;
        return {
          ...current,
          ...p,
          settings: { ...current.settings, ...(p.settings ?? {}) }, // le chiavi nuove di default restano
          activeChatId: typeof p.activeChatId === "string" && p.activeChatId ? p.activeChatId : null,
          activeView: NAV_VIEWS.includes(p.activeView as NavView) ? (p.activeView as NavView) : current.activeView,
          // Su schermi stretti (< 1024px, breakpoint "lg") la sidebar è un overlay che copre la chat:
          // all'avvio resta chiusa. Su desktop si ripristina com'era.
          sidebarOpen:
            typeof p.sidebarOpen === "boolean" && (typeof window === "undefined" || window.innerWidth >= 1024)
              ? p.sidebarOpen
              : current.sidebarOpen,
        };
      },
    }
  )
);

// Inizializza il token provider al mount (dopo la reidratazione di zustand)
if (typeof window !== "undefined") {
  const token = useJarvisStore.getState().token;
  if (token) setTokenProvider(() => useJarvisStore.getState().token);
}
