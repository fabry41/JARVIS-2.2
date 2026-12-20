/** Cronologia: attività dell'agente e rotta di ogni risposta, ricostruite dal backend o attaccate al messaggio appena concluso. */
import { runFromEvents, type AguiEvent, type RunState } from "@/lib/agui";
import { messageRouteFrom } from "@/lib/route";
import type { ChatMessage } from "@/types";

/** Messaggi del backend → messaggi dell'interfaccia (rotta + attività). Tollerante: un'attività illeggibile non rompe la chat. */
export function hydrateMessages(raw: ChatMessage[]): ChatMessage[] {
  return raw.map((m) => {
    const { activity: stored, ...rest } = m;
    if (m.role !== "assistant" || !stored) return rest;
    const route = stored.route ? messageRouteFrom(stored.route) : null;
    let run: RunState | null = null;
    try {
      run = Array.isArray(stored.events) && stored.events.length ? runFromEvents(stored.events as AguiEvent[]) : null;
    } catch {
      run = null;
    }
    return { ...rest, ...(route ? { route } : {}), ...(run ? { agent: { run } } : {}) };
  });
}

/** Conclusione di una risposta dell'agente: l'esecuzione passa dal pannello «live» al messaggio, così non sparisce più. */
export function agentOf(run: RunState | null): { run: RunState } | undefined {
  return run && run.steps.length + run.actions.length + run.artifacts.length + (run.files?.length ?? 0) > 0 ? { run } : undefined;
}

/**
 * Punto da cui ripartire per «modifica» o «rigenera»: quanti messaggi restano e che cosa ci si aspetta di sostituire.
 * `index` = posizione del messaggio dell'utente da riscrivere. Null se non esiste o non è dell'utente.
 */
export function restartPoint(messages: ChatMessage[], index: number): { keep: number; role: string; content: string } | null {
  const m = messages[index];
  if (!m || m.role !== "user") return null;
  return { keep: index, role: "user", content: m.content };
}
