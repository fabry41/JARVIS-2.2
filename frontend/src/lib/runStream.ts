/**
 * Esecuzione dell'agente «in background» (Blocco 11.2): se la connessione cade (iPhone in tasca, rete che cambia) il backend
 * continua a lavorare. Qui si RIATTACCA lo stream, senza mostrare errori finti, e a fine esecuzione si rilegge la risposta dal database.
 *
 * Regole:
 * - gli eventi sono idempotenti (`seq` già visto = scartato dal reducer), quindi un doppio collegamento è innocuo;
 * - un solo riattacco alla volta per esecuzione;
 * - nessun errore rosso per una connessione caduta se l'esecuzione è ancora viva: si riattacca; se è finita, si rilegge la chat.
 */
import { apiAgentRuns, apiGetChat, apiStreamRunEvents, type AgentRunInfo } from "@/lib/api";
import { finalText } from "@/lib/agui";
import { agentOf } from "@/lib/activity";
import { useAgentStore } from "@/store/agent";
import { useJarvisStore } from "@/store";

/** Oltre questo silenzio (il backend manda un keepalive ogni ~15 s) lo stream originale si considera morto. */
export const STREAM_STALE_MS = 25_000;
const RETRY_DELAYS_MS = [1_000, 2_000, 3_000, 5_000];

let lastEventAt = 0;
let wasHidden = false;   // l'app è stata in background da quando è partito lo stream: la rete può metterci un po' a tornare
if (typeof document !== "undefined") {
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") wasHidden = true;
  });
}

/** Da chiamare all'avvio di un nuovo stream. */
export function beginRunStream(): void {
  wasHidden = false;
  lastEventAt = Date.now();
}
let attachedRunId: string | null = null;
let controller: AbortController | null = null;

/** Da chiamare a ogni evento ricevuto dallo stream principale (anche i keepalive, se li vedi). */
export function touchRunStream(): void {
  lastEventAt = Date.now();
}

export function msSinceLastEvent(): number {
  return lastEventAt === 0 ? Number.POSITIVE_INFINITY : Date.now() - lastEventAt;
}

export function isReattaching(): boolean {
  return attachedRunId !== null;
}

/** Solo per i test. */
export function resetRunStream(): void {
  controller?.abort();
  controller = null;
  attachedRunId = null;
  lastEventAt = 0;
}

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

/**
 * L'esecuzione è finita (o non esiste più) mentre eravamo via: rilegge la chat dal database. Se la risposta non risulta salvata
 * ma l'agente l'aveva già scritta, la mostra comunque. Idempotente.
 */
export async function finishFromServer(chatId: string, loadChats?: () => Promise<void>): Promise<void> {
  const agentState = useAgentStore.getState();
  const store = useJarvisStore.getState();
  if (!store.isStreaming && !agentState.run) return;       // già chiusa
  const run = agentState.run;
  const text = finalText(run);
  try {
    const detail = await apiGetChat(chatId);
    if (useJarvisStore.getState().activeChatId === chatId) {
      useJarvisStore.getState().setMessages(detail.messages);
      const last = detail.messages[detail.messages.length - 1];
      if (last?.role !== "assistant" && text) {
        useJarvisStore.getState().finalizeStream(text, undefined, undefined, null, run ? agentOf(run) : undefined);
      }
    }
  } catch (err) {
    console.error("Rilettura della chat dopo l'esecuzione non riuscita:", err);
    if (text) useJarvisStore.getState().finalizeStream(text, undefined, undefined, null, run ? agentOf(run) : undefined);
  }
  useJarvisStore.getState().clearStreamingMessage();
  useAgentStore.getState().reset();
  attachedRunId = null;
  if (loadChats) void loadChats();
}

/**
 * Riattacca lo stream di `runId` (eventi con seq > after). Ritenta con attese brevi se la rete non è ancora tornata.
 * Alla fine dello stream rilegge la chat dal database.
 */
export async function reattachToRun(opts: {
  runId: string;
  chatId: string;
  after: number;
  loadChats?: () => Promise<void>;
}): Promise<void> {
  const { runId, chatId, loadChats } = opts;
  const token = useJarvisStore.getState().token;
  if (!token || attachedRunId === runId) return;
  attachedRunId = runId;
  controller?.abort();
  const mine = new AbortController();
  controller = mine;

  // La UI deve mostrare l'esecuzione in corso (pannello dell'agente) anche dopo un ricaricamento della pagina.
  useJarvisStore.getState().setStreaming(true);
  if (!useAgentStore.getState().route) {
    useAgentStore.getState().dispatch({ event: "route_decided", route: "agent", stream: "agui" });
  }

  let after = opts.after;
  for (let attempt = 0; attempt <= RETRY_DELAYS_MS.length; attempt++) {
    if (mine.signal.aborted) return;
    const outcome = await new Promise<"done" | "error">((resolve) => {
      apiStreamRunEvents(
        runId,
        after,
        token,
        (ev) => {
          touchRunStream();
          if (ev.event === "reattached") return;
          if (typeof ev.seq === "number" && ev.seq > after) after = ev.seq;
          useAgentStore.getState().dispatch(ev as { event: string });
        },
        () => resolve("done"),
        () => resolve("error"),
        mine.signal
      );
    });
    if (mine.signal.aborted) return;
    if (outcome === "done") {
      await finishFromServer(chatId, loadChats);
      return;
    }
    if (attempt < RETRY_DELAYS_MS.length) await sleep(RETRY_DELAYS_MS[attempt]);
  }
  // Troppi tentativi: l'esecuzione prosegue sul server; si lascia la chat com'è e si riproverà al prossimo ritorno in primo piano.
  attachedRunId = null;
}

/** Cerca nel backend l'esecuzione viva di una chat. `null` = il backend non risponde (offline): non si sa. */
export async function findLiveRun(chatId: string): Promise<AgentRunInfo | null | undefined> {
  try {
    const runs = await apiAgentRuns();
    return runs.find((r) => r.chat_id === chatId);
  } catch {
    return null;
  }
}

/**
 * Lo stream principale è caduto con un errore di rete. Se l'esecuzione è viva sul server si riattacca (niente errore rosso);
 * se è già finita si rilegge la chat; se il server non risponde si ritenta qualche volta e poi si mostra l'errore.
 */
export async function recoverAfterDrop(chatId: string | null, err: Error, loadChats?: () => Promise<void>): Promise<void> {
  if (!chatId) {
    useJarvisStore.getState().clearStreamingMessage();
    useAgentStore.getState().failLocally("stream_error", err.message);
    return;
  }
  // Si ritenta solo se l'app è stata in background (rete lenta a tornare); altrimenti un errore è un errore, subito.
  const maxAttempt = wasHidden ? RETRY_DELAYS_MS.length : 0;
  for (let attempt = 0; attempt <= maxAttempt; attempt++) {
    const live = await findLiveRun(chatId);
    if (live) {
      const run = useAgentStore.getState().run;
      await reattachToRun({ runId: live.run_id, chatId, after: run && run.runId === live.run_id ? run.lastSeq : 0, loadChats });
      return;
    }
    if (live === undefined) {                       // il server risponde e non c'è nulla di vivo: è finita mentre eravamo via
      await finishFromServer(chatId, loadChats);
      return;
    }
    if (attempt < maxAttempt) await sleep(RETRY_DELAYS_MS[attempt]);
  }
  useJarvisStore.getState().clearStreamingMessage();
  useAgentStore.getState().failLocally("stream_error", err.message);
}

/**
 * Chiamata quando l'app torna in primo piano / la rete torna / l'app si avvia: allinea la schermata allo stato vero del server.
 * - esecuzione viva e stream locale sano → niente;
 * - esecuzione viva e stream morto o assente (pagina ricaricata) → riattacca;
 * - nessuna esecuzione ma lo schermo credeva che girasse → rilegge la chat.
 */
export async function reconcileRun(loadChats?: () => Promise<void>): Promise<void> {
  const store = useJarvisStore.getState();
  if (!store.token || !store.activeChatId) return;
  const chatId = store.activeChatId;
  const live = await findLiveRun(chatId);
  if (live === null) return;                        // server non raggiungibile: si riprova al prossimo evento
  const run = useAgentStore.getState().run;
  const streaming = useJarvisStore.getState().isStreaming;
  if (live) {
    const sameRun = !!run && run.runId === live.run_id;
    const healthy = streaming && sameRun && msSinceLastEvent() < STREAM_STALE_MS;
    if (healthy || isReattaching()) return;
    await reattachToRun({ runId: live.run_id, chatId, after: sameRun ? run.lastSeq : 0, loadChats });
    return;
  }
  if (streaming && (!run || run.status === "running")) {
    // Solo se era un'esecuzione dell'agente: la chat classica non ha esecuzioni da riattaccare.
    if (useAgentStore.getState().route?.stream === "agui") await finishFromServer(chatId, loadChats);
  }
}
