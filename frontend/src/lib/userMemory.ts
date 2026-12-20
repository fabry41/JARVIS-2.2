/**
 * JARVIS 2.2 — Memoria operativa dell'utente (Fase 6): etichette, errori e formati della vista «Memoria JARVIS».
 * Funzioni pure, senza React: si provano da sole.
 */
import { ApiError } from "@/lib/api";
import type { UserMemoryCategory, UserMemoryItem, UserMemoryOutcome } from "@/types";

export const CATEGORY_META: Record<
  UserMemoryCategory,
  { label: string; hint: string; placeholder: string; topicPlaceholder: string; empty: string }
> = {
  profilo: {
    label: "Profilo",
    hint: "Chi sei, come preferisci lavorare e cosa vuoi ottenere.",
    placeholder: "Es. Mi chiamo Giovanni e preferisco risposte brevi e dirette.",
    topicPlaceholder: "Es. Stile di risposta",
    empty: "JARVIS non sa ancora nulla di te. Aggiungi una preferenza o aspetta che la deduca dalle conversazioni.",
  },
  progetti: {
    label: "Progetti",
    hint: "Decisioni, stack, configurazioni ed errori noti dei tuoi progetti.",
    placeholder: "Es. Il backend usa Python 3.13 con FastAPI.",
    topicPlaceholder: "Es. JARVIS",
    empty: "Nessuna informazione sui tuoi progetti. Scrivi cosa usi e cosa hai deciso: JARVIS non te lo richiederà.",
  },
  studio: {
    label: "Studio",
    hint: "Esami, argomenti, formule e il tuo metodo di studio.",
    placeholder: "Es. Preparo Analisi 1 per l'appello di gennaio.",
    topicPlaceholder: "Es. Analisi 1",
    empty: "Nessuna informazione sul tuo studio. Aggiungi gli esami che stai preparando e come preferisci studiare.",
  },
};

/** Errore di una richiesta alla memoria, già pronto per la UI. */
export interface MemoryFailure {
  /** Codice stabile del backend (`conflict`, `duplicate`, `secret`, `limit_reached`, `invalid`, `not_found`…) o `network` / `http_NNN`. */
  code: string;
  message: string;
  /** Solo per `conflict`: la voce già presente che la nuova sembra contraddire. */
  conflictsWith: UserMemoryItem | null;
}

function isItem(value: unknown): value is UserMemoryItem {
  return !!value && typeof value === "object" && typeof (value as UserMemoryItem).id === "string" && typeof (value as UserMemoryItem).content === "string";
}

export function failureOf(err: unknown): MemoryFailure {
  if (err instanceof ApiError) {
    const body = err.body && typeof err.body === "object" ? (err.body as { code?: unknown; conflicts_with?: unknown }) : {};
    return {
      code: typeof body.code === "string" && body.code ? body.code : `http_${err.status}`,
      message: err.message,
      conflictsWith: isItem(body.conflicts_with) ? body.conflicts_with : null,
    };
  }
  return { code: "network", message: err instanceof Error && err.message ? err.message : "Errore sconosciuto.", conflictsWith: null };
}

/** Frase di conferma quando il salvataggio ha fatto qualcosa di diverso da «aggiunta nuova»; null per la creazione semplice. */
export function outcomeNotice(outcome: UserMemoryOutcome | undefined): string | null {
  switch (outcome) {
    case "updated":
      return "Ho affinato una voce simile che c'era già: ora è più precisa.";
    case "replaced":
      return "Ho sostituito la voce che la contraddiceva.";
    case "restored":
      return "Era una voce che avevi ignorato: l'ho ripristinata.";
    default:
      return null;
  }
}

/** Quanto è sicuro il modello di una voce dedotta. */
export function confidenceLabel(confidence: number | null): { label: string; level: "high" | "medium" | "low" } | null {
  if (confidence === null || !Number.isFinite(confidence)) return null;
  const pct = Math.round(Math.max(0, Math.min(1, confidence)) * 100);
  if (confidence >= 0.8) return { label: `Molto sicura · ${pct}%`, level: "high" };
  if (confidence >= 0.6) return { label: `Abbastanza sicura · ${pct}%`, level: "medium" };
  return { label: `Incerta · ${pct}%`, level: "low" };
}

const MONTHS = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"];

/** «oggi», «ieri», «3 giorni fa», poi la data («12 ott», con l'anno se non è quello corrente). */
export function relativeDate(iso: string, now: Date = new Date()): string {
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return "";
  const startOf = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((startOf(now) - startOf(then)) / 86_400_000);
  if (days <= 0) return "oggi";
  if (days === 1) return "ieri";
  if (days < 7) return `${days} giorni fa`;
  const base = `${then.getDate()} ${MONTHS[then.getMonth()]}`;
  return then.getFullYear() === now.getFullYear() ? base : `${base} ${then.getFullYear()}`;
}

/** Messaggio se il testo non si può salvare, altrimenti null. Il controllo vero (segreti, doppioni…) è del backend. */
export function draftProblem(content: string, maxChars: number): string | null {
  const text = content.split(/\s+/).filter(Boolean).join(" ");
  if (!text) return "Scrivi cosa deve ricordare JARVIS.";
  if (text.length > maxChars) return `Il testo è troppo lungo: ${text.length} caratteri su ${maxChars}.`;
  return null;
}

/** Testo ripulito come lo vede il backend (spazi e a capo compattati): serve al contatore dei caratteri. */
export function cleanLength(content: string): number {
  return content.split(/\s+/).filter(Boolean).join(" ").length;
}

/** Filtro di ricerca sul testo e sull'argomento, senza maiuscole. */
export function matchesMemoryQuery(item: UserMemoryItem, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  return item.content.toLowerCase().includes(needle) || (item.topic ?? "").toLowerCase().includes(needle);
}
