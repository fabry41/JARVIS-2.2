"use client";

import { useCallback, useRef } from "react";
import { useJarvisStore } from "@/store";
import {
  ApiError,
  apiGetChat,
  apiTruncateChat,
  apiRouteCorrection,
  apiListChats,
  apiStreamCompletion,
  apiStopChat,
  apiStreamAuto,
  apiAgentStop,
} from "@/lib/api";
import { useAgentStore } from "@/store/agent";
import { finalText } from "@/lib/agui";
import { parseSources } from "@/lib/sources";
import { IMAGE_ONLY_PROMPT } from "@/lib/documents";
import { agentOf, restartPoint } from "@/lib/activity";
import { correctionFor, forceRouteFor, graphUsageFrom, messageRouteFrom, type MessageRoute } from "@/lib/route";
import type { CompletionMessage, SendOptions, SourceRef } from "@/types";
import { newId } from "@/lib/uuid";
import { beginRunStream, findLiveRun, reattachToRun, recoverAfterDrop, touchRunStream } from "@/lib/runStream";

/**
 * Hook della chat.
 *
 * Le funzioni leggono lo stato con `useJarvisStore.getState()` al momento della chiamata invece
 * di catturare l'intero store: così sono stabili (identità invariata tra i render, quindi gli
 * useEffect che le usano come dipendenza non si rilanciano a ogni cambio di stato) e non
 * lavorano mai su uno stato vecchio.
 */
/**
 * Quali documenti consultare in questa domanda. Con la ricerca globale NON si manda l'elenco: nel backend
 * gli id della richiesta hanno la precedenza su `search_all`. Senza scelta non si manda nulla (valgono i
 * documenti già salvati per la chat, se ci sono).
 */
export function documentScope(
  searchAll: boolean,
  selectedDocIds: string[],
  /** «Cerca in tutti i file del workspace»: i file dello Studio sono a parte e hanno il loro interruttore. */
  workspace?: { all: boolean; workspaceIds: string[]; uploadedIds: string[] }
) {
  if (workspace?.all && workspace.workspaceIds.length > 0) {
    // Gli id della richiesta battono `search_all`: per «tutti i documenti» + «tutti i file del workspace» si elencano entrambi.
    const wsSet = new Set(workspace.workspaceIds);
    const uploaded = searchAll ? workspace.uploadedIds : selectedDocIds.filter((id) => !wsSet.has(id));
    return { doc_filters: { doc_ids: Array.from(new Set([...uploaded, ...workspace.workspaceIds])) } };
  }
  if (searchAll) return { search_all: true };
  if (selectedDocIds.length > 0) return { doc_filters: { doc_ids: selectedDocIds } };
  return {};
}

/** Ambito «tutti i file del workspace» letto dallo store (solo i file indicizzati). */
export function workspaceScopeOf(state: Pick<ReturnType<typeof useJarvisStore.getState>, "searchAllWorkspace" | "workspaceDocuments" | "documents">) {
  return {
    all: state.searchAllWorkspace,
    workspaceIds: state.workspaceDocuments.filter((d) => d.status === "indexed").map((d) => d.id),
    uploadedIds: state.documents.filter((d) => d.status === "indexed").map((d) => d.id),
  };
}

/**
 * Quali fonti del grafo (file/cartelle di progetto) consultare. «Cerca in tutti i grafi» batte la scelta; senza nulla non si manda niente.
 * Vale solo per la chat automatica (l'agente): è lui che ha `knowledge_search`.
 */
export function graphScope(searchAllGraphs: boolean, selectedSourceIds: string[]) {
  if (searchAllGraphs) return { search_all_graphs: true };
  if (selectedSourceIds.length > 0) return { graph_sources: selectedSourceIds };
  return {};
}

/** Eventi della ricerca nei documenti → avviso sopra il composer. Le fonti (`sources`) le gestisce `sendMessage`. */
function handleDocumentEvent(event: Record<string, unknown> & { event: string }) {
  const store = useJarvisStore.getState();
  if (event.event === "documents_skipped") {
    // Succede a ogni domanda senza documenti scelti: si avvisa solo se in libreria ce ne sono di utilizzabili.
    if (!store.searchAll && store.documents.some((d) => d.status === "indexed")) {
      store.setDocsNotice({
        kind: "skipped",
        message: "Questa risposta non usa i tuoi documenti: nessun documento è selezionato per la chat.",
      });
    }
  } else if (event.event === "no_relevant_documents") {
    // Con il catalogo nel prompt il modello conosce comunque l'elenco dei file (nomi, tipo, pagine…):
    // l'avviso dice solo che dal TESTO non è emerso nulla, senza negare che i documenti siano stati considerati.
    const withCatalog = typeof event.catalog_count === "number" && event.catalog_count > 0;
    store.setDocsNotice({
      kind: "no_relevant",
      message: withCatalog
        ? "Nel testo dei documenti non ho trovato passaggi pertinenti: ho usato solo l'elenco dei tuoi file (nomi, tipo, pagine). Per i contenuti la risposta non si basa su di essi."
        : "Nei documenti scelti non ho trovato passaggi abbastanza pertinenti: la risposta non si basa su di essi.",
    });
  } else if (event.event === "search_queries") {
    // Parole chiave scelte dall'IA per cercare nei documenti (oltre alla domanda scritta dall'utente).
    const queries = Array.isArray(event.queries) ? event.queries.filter((q): q is string => typeof q === "string" && !!q.trim()) : [];
    store.setSearchQueries(queries);
  } else if (event.event === "full_document") {
    const pages = Number(event.pages) || 0;
    const total = Number(event.total_pages) || pages;
    const whole = event.mode === "whole";
    const cut = event.truncated === true;
    store.setDocsNotice({
      kind: "full_document",
      message: whole
        ? `Documento intero: per questa domanda il modello ha letto tutto il testo (${total} pagin${total === 1 ? "a" : "e"}), non solo estratti.`
        : cut
          ? `Testo del file: inviate le pagine fino alla ${event.last_page} su ${total}. Per proseguire scrivi «continua dalla pagina ${event.next_page}».`
          : `Testo del file: inviate tutte le ${pages} pagine al modello.`,
    });
  } else if (event.event === "documents_unavailable") {
    const detail = typeof event.detail === "string" && event.detail ? ` (${event.detail})` : "";
    store.setDocsNotice({
      kind: "unavailable",
      message: `La ricerca nei documenti non è disponibile in questo momento${detail}: ho risposto senza consultarli.`,
    });
  }
}

interface AutoArgs {
  body: Parameters<typeof apiStreamAuto>[0];
  token: string;
  signal: AbortSignal;
  isNewChat: boolean;
  loadChats: () => Promise<void>;
}

/** Corpo di `/chat/auto`. `force_route` c'è solo se la rotta è stata scelta a mano nel composer («Auto» non forza nulla). */
export function buildAutoBody(
  state: ReturnType<typeof useJarvisStore.getState>,
  input: { content: string; chatId: string | null; model?: string; images: string[] }
): Parameters<typeof apiStreamAuto>[0] {
  const force = forceRouteFor(state.routeChoice);
  return {
    message: input.content,
    chat_id: input.chatId ?? undefined,
    model: input.model || state.settings.selectedModel,
    system_prompt: state.settings.systemPrompt,
    ...(input.images.length > 0 ? { images: input.images } : {}),
    ...documentScope(state.searchAll, state.selectedDocIds, workspaceScopeOf(state)),
    ...graphScope(state.searchAllGraphs, state.selectedSourceIds),
    full_document_auto: state.settings.fullDocumentAuto !== false,
    ...(force ? { force_route: force } : {}),
  };
}

/**
 * Invia la domanda a `/chat/auto` e smista gli eventi:
 * - `route_decided.stream === "completions"` → stesso trattamento della chat classica (token, ragionamento, fonti, documenti);
 * - `route_decided.stream === "agui"` → tutti gli eventi vanno al motore AG-UI (store dell'agente); la risposta
 *   finale è il `message` canonico dell'ultimo passo.
 */
export function runAuto({ body, token, signal, isNewChat, loadChats }: AutoArgs): void {
  const agent = useAgentStore.getState();
  agent.begin();
  let mode: "completions" | "agui" = "completions";
  let accumulated = "";
  let reasoningAcc = "";
  let sourcesAcc: SourceRef[] = [];
  let routeInfo: MessageRoute | null = null;
  let chatIdSeen: string | null = body.chat_id ?? null;
  beginRunStream();

  apiStreamAuto(
    body,
    token,
    (ev) => {
      touchRunStream();
      const name = typeof ev.event === "string" ? ev.event : "";
      const store = useJarvisStore.getState();
      if (name === "route_decided") {
        mode = ev.stream === "agui" ? "agui" : "completions";
        routeInfo = messageRouteFrom(ev);
        useAgentStore.getState().dispatch(ev as { event: string });
        return;
      }
      if (name === "session_ready") {
        const chatId = typeof ev.chat_id === "string" ? ev.chat_id : "";
        if (chatId) chatIdSeen = chatId;
        if (chatId && isNewChat) {
          store.setActiveChatId(chatId);
          void loadChats();
        }
        if (mode === "agui") useAgentStore.getState().dispatch(ev as { event: string });
        return;
      }
      if (name === "stopped") return;
      if (mode === "agui") {
        useAgentStore.getState().dispatch(ev as { event: string });
        return;
      }
      // Percorso classico (direct / rag)
      if (name === "reasoning" && typeof ev.content === "string") {
        if (ev.content) {
          reasoningAcc += ev.content;
          store.appendStreamReasoning(ev.content);
        }
        return;
      }
      if (name === "sources") {
        sourcesAcc = parseSources(ev.sources);
        if (sourcesAcc.length > 0) store.setStreamSources(sourcesAcc);
        return;
      }
      if (name === "graph_context") {
        const graph = graphUsageFrom(ev);
        if (graph && routeInfo) routeInfo = { ...routeInfo, graph };
        return;
      }
      if (name) {
        handleDocumentEvent(ev as Record<string, unknown> & { event: string });
        return;
      }
      const choices = ev.choices as { delta?: { content?: string } }[] | undefined;
      const content = choices?.[0]?.delta?.content ?? "";
      if (content) {
        accumulated += content;
        store.appendStreamChunk(content);
      }
    },
    () => {
      const finish = () => {
        const store = useJarvisStore.getState();
        if (mode === "agui") {
          const ag = useAgentStore.getState();
          ag.markStopped(); // flusso chiuso senza run_finished (stop): niente spinner eterno
          const text = finalText(useAgentStore.getState().run);
          if (text) {
            // L'esecuzione passa dal pannello «live» al messaggio: resta visibile (e salvata dal backend) anche dopo altri messaggi.
            store.finalizeStream(text, undefined, undefined, routeInfo, agentOf(useAgentStore.getState().run));
            useAgentStore.getState().reset();
          } else store.clearStreamingMessage();
        } else {
          store.finalizeStream(accumulated, reasoningAcc || undefined, sourcesAcc, routeInfo);
        }
        void loadChats();
      };
      // Flusso chiuso senza run_finished e non per uno stop nostro: se l'esecuzione è ancora viva sul server (connessione caduta,
      // iPhone in background) si riattacca invece di darla per finita.
      const run = useAgentStore.getState().run;
      if (mode === "agui" && !signal.aborted && chatIdSeen && run && run.status === "running") {
        const chatId = chatIdSeen;
        void findLiveRun(chatId).then((live) => {
          if (live) void reattachToRun({ runId: live.run_id, chatId, after: run.runId === live.run_id ? run.lastSeq : 0, loadChats });
          else finish();
        });
        return;
      }
      finish();
    },
    (err) => {
      console.error("Errore streaming:", err);
      if (mode === "agui" && !signal.aborted && chatIdSeen) {
        void recoverAfterDrop(chatIdSeen, err, loadChats);
        return;
      }
      useJarvisStore.getState().clearStreamingMessage();
      useAgentStore.getState().failLocally("stream_error", err.message);
    },
    signal
  );
}

export function useChat() {
  const abortRef = useRef<AbortController | null>(null);

  const loadChats = useCallback(async () => {
    try {
      const chats = await apiListChats();
      useJarvisStore.getState().setChats(chats);
    } catch (err) {
      console.error("Errore caricamento chat:", err);
    }
  }, []);

  const loadChatHistory = useCallback(async (chatId: string) => {
    try {
      const detail = await apiGetChat(chatId);
      const store = useJarvisStore.getState();
      store.setActiveChat(chatId);
      store.setMessages(detail.messages);
      store.setSelectedDocIds(detail.doc_ids ?? []); // documenti scelti per questa chat
      return detail;
    } catch (err) {
      console.error("Errore caricamento cronologia:", err);
      return null;
    }
  }, []);

  /**
   * Dopo un refresh della pagina lo store ricorda l'id della chat attiva ma non i messaggi:
   * li rilegge dal backend. Se la chat non esiste più (404) si torna a "Nuova conversazione";
   * se il backend è solo irraggiungibile si tiene l'id e si riprova al prossimo avvio.
   */
  const restoreActiveChat = useCallback(async () => {
    const chatId = useJarvisStore.getState().activeChatId;
    if (!chatId) return;
    useJarvisStore.getState().setRestoringChat(true);
    try {
      const detail = await apiGetChat(chatId);
      // Nel frattempo l'utente può aver aperto un'altra chat o averne iniziata una nuova.
      if (useJarvisStore.getState().activeChatId !== chatId) return;
      useJarvisStore.getState().setMessages(detail.messages);
      useJarvisStore.getState().setSelectedDocIds(detail.doc_ids ?? []);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        if (useJarvisStore.getState().activeChatId === chatId) {
          useJarvisStore.getState().setActiveChat(null);
        }
      } else {
        console.error("Errore ripristino chat:", err);
      }
    } finally {
      useJarvisStore.getState().setRestoringChat(false);
    }
  }, []);

  const sendMessage = useCallback(
    async (rawContent: string, options: SendOptions = {}) => {
      const initial = useJarvisStore.getState();
      const images = (options.images ?? []).filter(Boolean);
      // Con le immagini il testo è facoltativo: come nel backend, si chiede di descriverle.
      const content = rawContent.trim() || (images.length > 0 ? IMAGE_ONLY_PROMPT : "");
      if (initial.isStreaming || !content) return;

      const token = initial.token;
      if (!token) return;

      // Aggiungi subito il messaggio utente alla lista locale
      const userMsg = {
        id: newId(),
        role: "user" as const,
        content,
        created_at: new Date().toISOString(),
        ...(images.length > 0 ? { images } : {}),
      };
      const previous = initial.messages;
      initial.setMessages([...previous, userMsg]);
      initial.setStreaming(true);
      initial.setDocsNotice(null); // l'avviso riguardava la risposta precedente
      initial.setSearchQueries([]);

      // Cattura chat_id corrente prima dello stream (potrebbe essere null per nuova chat)
      const chatIdAtStart = initial.activeChatId;
      // Se la chat esiste già il backend ricostruisce la cronologia dal database: mandare anche i messaggi
      // precedenti la duplicherebbe nel prompt. Solo per una chat nuova (ancora senza id) si manda tutto.
      const messages: CompletionMessage[] = chatIdAtStart
        ? []
        : previous
            .filter((m) => m.role === "user" || m.role === "assistant")
            .map((m) => ({ role: m.role as "user" | "assistant", content: m.content }));
      messages.push({ role: "user", content });

      const abortController = new AbortController();
      abortRef.current = abortController;

      // Router automatico + agente: la risposta può arrivare come chat classica o come esecuzione dell'agente.
      if (initial.settings.agentMode !== false) {
        runAuto({
          body: buildAutoBody(initial, { content, chatId: chatIdAtStart, model: options.model, images }),
          token,
          signal: abortController.signal,
          isNewChat: !chatIdAtStart,
          loadChats,
        });
        return;
      }

      let accumulated = "";
      let reasoningAcc = "";
      let sourcesAcc: SourceRef[] = [];

      apiStreamCompletion(
        {
          chat_id: chatIdAtStart ?? undefined,
          model: options.model || initial.settings.selectedModel,
          messages,
          ...(images.length > 0 ? { images } : {}),
          stream: true,
          system_prompt: initial.settings.systemPrompt,
          ...documentScope(initial.searchAll, initial.selectedDocIds, workspaceScopeOf(initial)),
          full_document_auto: initial.settings.fullDocumentAuto !== false,
        },
        token,
        (chunk) => {
          accumulated += chunk;
          useJarvisStore.getState().appendStreamChunk(chunk);
        },
        (newChatId) => {
          // Nuova sessione creata: aggiorna solo l'ID senza resettare i messaggi
          if (!chatIdAtStart) {
            useJarvisStore.getState().setActiveChatId(newChatId);
            loadChats(); // Mostra subito la chat nella sidebar
          }
        },
        () => {
          useJarvisStore.getState().finalizeStream(accumulated, reasoningAcc || undefined, sourcesAcc);
          // Ricarica una sola volta per aggiornare titolo (auto-naming) e message_count
          // Il backend esegue l'auto-naming in modo sincrono prima di chiudere lo stream,
          // quindi una singola chiamata dopo [DONE] è sufficiente.
          loadChats();
        },
        (err) => {
          console.error("Errore streaming:", err);
          useJarvisStore.getState().clearStreamingMessage();
        },
        abortController.signal,
        (reasoningChunk) => {
          reasoningAcc += reasoningChunk;
          useJarvisStore.getState().appendStreamReasoning(reasoningChunk);
        },
        (event) => {
          if (event.event === "sources") {
            sourcesAcc = parseSources(event.sources);
            if (sourcesAcc.length > 0) useJarvisStore.getState().setStreamSources(sourcesAcc);
            return;
          }
          handleDocumentEvent(event);
        }
      );
    },
    [loadChats]
  );

  const stopStreaming = useCallback(async () => {
    abortRef.current?.abort();
    const chatId = useJarvisStore.getState().activeChatId;
    if (chatId) {
      // L'esecuzione dell'agente si ferma con il suo endpoint; la chat classica con quello di sempre.
      // Se non si sa ancora (route non decisa) si fermano entrambi: l'altro è un no-op per il backend.
      const ag = useAgentStore.getState();
      const isAgent = ag.run?.status === "running" || ag.route?.stream === "agui";
      const isClassic = ag.route?.stream === "completions";
      if (isAgent || !isClassic) await apiAgentStop(chatId).catch(() => {});
      if (!isAgent) await apiStopChat(chatId).catch(() => {});
    }
    useAgentStore.getState().markStopped();
    useJarvisStore.getState().clearStreamingMessage();
  }, []);

  /**
   * «Modifica» e «Rigenera»: si riparte dal messaggio dell'utente in posizione `index`. La cronologia (database e schermo) viene
   * tagliata lì e il messaggio — modificato o uguale — ripartirà da quel punto, invece di accodarsi come un secondo invio.
   * Se il backend dice che la cronologia non coincide (409) la si ricarica e non si reinvia nulla.
   */
  const restartFrom = useCallback(
    async (index: number, newContent?: string): Promise<boolean> => {
      const st = useJarvisStore.getState();
      if (st.isStreaming) return false;
      const point = restartPoint(st.messages, index);
      if (!point) return false;
      const original = st.messages[index];
      const chatId = st.activeChatId;
      if (chatId) {
        try {
          await apiTruncateChat(chatId, { keep: point.keep, expect_role: point.role, expect_content: point.content });
        } catch (err) {
          if (err instanceof ApiError && err.status === 409) await loadChatHistory(chatId);
          else console.error("Errore nel tagliare la cronologia:", err);
          useAgentStore.getState().failLocally("history_out_of_sync", "Non sono riuscito ad aggiornare la cronologia: riprova.");
          return false;
        }
      }
      // Rigenerare con una rotta scelta a mano DIVERSA da quella decisa in automatico = correzione: il segnale di verità
      // più prezioso per valutare Decision 1. Fire-and-forget: non deve mai rallentare né far fallire la rigenerazione.
      const answer = st.messages[index + 1];
      const correction = correctionFor(answer?.role === "assistant" ? answer.route : undefined, st.routeChoice);
      if (correction) {
        void apiRouteCorrection({ ...correction, message: point.content, ...(chatId ? { chat_id: chatId } : {}) }).catch(() => undefined);
      }
      useJarvisStore.getState().setMessages(st.messages.slice(0, index));
      await sendMessage(newContent ?? point.content, { images: original.images ?? undefined });
      return true;
    },
    [loadChatHistory, sendMessage]
  );

  return { loadChats, loadChatHistory, restoreActiveChat, sendMessage, stopStreaming, restartFrom };
}
