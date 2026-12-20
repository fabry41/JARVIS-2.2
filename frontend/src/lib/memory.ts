import type { CompactionInfo, SessionMemory } from "@/types";

/** Sezioni a elenco, nell'ordine in cui si mostrano. */
export const MEMORY_LIST_SECTIONS = [
  { key: "decisioni", label: "Decisioni prese", hint: "Scelte già fatte: il modello non le rimette in discussione." },
  { key: "vincoli", label: "Vincoli e parametri tecnici", hint: "Percorsi, porte, versioni, requisiti da rispettare." },
  { key: "fatti", label: "Fatti accertati", hint: "Cose verificate in questa conversazione." },
  { key: "da_fare", label: "Da fare", hint: "Passi ancora aperti." },
] as const;

export type MemoryListKey = (typeof MEMORY_LIST_SECTIONS)[number]["key"];

export const EMPTY_MEMORY: SessionMemory = { obiettivo: "", decisioni: [], vincoli: [], fatti: [], da_fare: [] };

/** Una voce per riga nell'editor. */
export function toLines(items: string[]): string {
  return items.join("\n");
}

/** Dall'editor alla lista: toglie spazi, righe vuote e doppioni (lo fa anche il server, qui l'anteprima è identica). */
export function fromLines(text: string): string[] {
  const out: string[] = [];
  for (const raw of text.split("\n")) {
    const item = raw.split(/\s+/).filter(Boolean).join(" ");
    if (item && !out.includes(item)) out.push(item);
  }
  return out;
}

export function memoryFromDraft(draft: { obiettivo: string } & Record<MemoryListKey, string>): SessionMemory {
  return {
    obiettivo: draft.obiettivo.split(/\s+/).filter(Boolean).join(" "),
    decisioni: fromLines(draft.decisioni),
    vincoli: fromLines(draft.vincoli),
    fatti: fromLines(draft.fatti),
    da_fare: fromLines(draft.da_fare),
  };
}

/** Dimensione come la misura il server: JSON compatto della memoria (stesso conto di `size_chars`). */
export function memorySize(memory: SessionMemory): number {
  const ordered = {
    obiettivo: memory.obiettivo, decisioni: memory.decisioni, vincoli: memory.vincoli,
    fatti: memory.fatti, da_fare: memory.da_fare,
  };
  return JSON.stringify(ordered).length;
}

const STATUS_LABEL: Record<string, string> = {
  updated: "Aggiornata",
  unchanged: "Nessuna novità da aggiungere",
  not_enough_messages: "Non ci sono ancora messaggi nuovi",
  failed: "Aggiornamento non riuscito",
  rejected: "Risposta del modello scartata perché non valida",
  discarded_manual_edit: "Scartato: la memoria era stata modificata nel frattempo",
  disabled: "Aggiornamento automatico disattivato",
  busy: "Un aggiornamento è già in corso",
  chat_missing: "Chat non trovata",
};

export function compactionStatusLabel(status: string | null | undefined): string {
  if (!status) return "Mai aggiornata dal compattatore";
  return STATUS_LABEL[status] ?? status;
}

/** Riga di stato del compattatore: quanti messaggi mancano e ogni quanti si aggiorna. */
export function compactionSummary(c: CompactionInfo | null): string {
  if (!c) return "";
  if (!c.enabled) return "L'aggiornamento automatico è disattivato: puoi comunque aggiornarla a mano.";
  const pending = c.pending_messages === 1 ? "1 messaggio non ancora assorbito" : `${c.pending_messages} messaggi non ancora assorbiti`;
  return `${pending} · si aggiorna da sola ogni ${c.every} messaggi.`;
}
