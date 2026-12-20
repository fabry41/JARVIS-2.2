/**
 * JARVIS 2.2 — Strumenti agentici (Fase 5, Blocco 5.6): logica pura della vista Progetti.
 * Nessuna chiamata di rete e nessun React: si testa da sola.
 */
import type { KillSwitchName, ToolsAllowedRoot, ToolsPolicy } from "@/types";

export interface KillSwitchInfo {
  name: KillSwitchName;
  label: string;
  description: string;
  /** Cosa succede sbloccando: mostrato nella conferma. */
  unlockWarning: string;
}

/** Ordine di visualizzazione: dal più potente (host Windows) al meno (web). */
export const KILL_SWITCHES: readonly KillSwitchInfo[] = [
  {
    name: "host_terminal",
    label: "Terminale Host",
    description:
      "Comandi PowerShell/CMD sul tuo PC Windows reale, via SSH. Non è una sandbox: i comandi toccano davvero i tuoi file e programmi.",
    unlockWarning:
      "ATTENZIONE: l'agente potrà eseguire comandi sul tuo Windows reale (non nella sandbox). Letture innocue passano senza domande, " +
      "le modifiche chiedono la tua approvazione e i comandi distruttivi una conferma singola; quelli vietati sono sempre rifiutati. " +
      "Dopo aver letto contenuti dal web ogni comando chiede sempre approvazione.",
  },
  {
    name: "terminal",
    label: "Terminale",
    description: "Esecuzione di script bash/python in una sandbox isolata (senza rete, risorse limitate).",
    unlockWarning:
      "L'agente potrà eseguire script nella sandbox. Le azioni rischiose chiedono comunque la tua approvazione, " +
      "e dopo aver letto contenuti dal web ogni esecuzione la richiede sempre.",
  },
  {
    name: "filesystem",
    label: "File",
    description: "Lettura (mai scrittura) dei file nelle cartelle autorizzate qui sotto.",
    unlockWarning: "L'agente potrà elencare e leggere i file delle cartelle autorizzate (i file sensibili restano nascosti).",
  },
  {
    name: "external",
    label: "Strumenti esterni",
    description: "Ricerca e lettura web tramite OmniRoute. I risultati sono trattati come dati non fidati.",
    unlockWarning: "JARVIS potrà contattare OmniRoute per cercare e leggere pagine web. Il testo che arriva dal web non può comandare l'agente.",
  },
  {
    name: "knowledge",
    label: "Conoscenza",
    description:
      "Ricerca nel grafo dei documenti e dei file già indicizzati (sola lettura, nessun costo). Il testo recuperato è trattato come dato di terzi: se somiglia a un'istruzione, l'agente viene avvisato.",
    unlockWarning:
      "L'agente potrà cercare nel grafo dei tuoi documenti e file indicizzati e citarne i brani. Se un brano contiene istruzioni sospette l'agente lo sa, " +
      "e da quel momento ogni esecuzione nel terminale chiede sempre la tua approvazione.",
  },
] as const;

export function killSwitchInfo(name: KillSwitchName): KillSwitchInfo {
  const found = KILL_SWITCHES.find((k) => k.name === name);
  if (!found) throw new Error(`Kill switch sconosciuto: ${name}`);
  return found;
}

/** Categorie SBLOCCATE (quelle che l'agente può usare adesso). Mancanza del dato = bloccata (fail-closed). */
export function activeCategories(policy: ToolsPolicy | null): KillSwitchName[] {
  if (!policy) return [];
  return KILL_SWITCHES.map((k) => k.name).filter((n) => policy.kill_switches?.[n] === false);
}

export type Level = "ok" | "warn" | "error" | "unknown";

export interface RootStatusInfo {
  label: string;
  hint: string;
  level: Level;
  usable: boolean;
}

export function rootStatusInfo(status: ToolsAllowedRoot["status"] | string): RootStatusInfo {
  switch (status) {
    case "ok":
      return { label: "Autorizzata", hint: "La cartella esiste ed è utilizzabile.", level: "ok", usable: true };
    case "missing":
      return {
        label: "Cartella mancante",
        hint: "La cartella non esiste più nel backend (in Docker deve essere montata come volume).",
        level: "warn",
        usable: false,
      };
    case "changed":
      return {
        label: "Percorso cambiato",
        hint: "Un componente del percorso è diventato un collegamento simbolico: per sicurezza non viene usata.",
        level: "error",
        usable: false,
      };
    default:
      return { label: "Stato sconosciuto", hint: "Stato non riconosciuto: la cartella non viene usata.", level: "unknown", usable: false };
  }
}

/** Controlli rapidi sul percorso digitato. L'autorità resta il backend: qui si evita solo un giro a vuoto. */
export function validateRootInput(raw: string): string | null {
  const value = raw.trim();
  if (!value) return "Inserisci il percorso di una cartella.";
  if (value.includes("\u0000")) return "Il percorso contiene caratteri non validi.";
  // Un percorso Windows si accetta: il backend lo converte con WORKSPACE_PATH_MAP (o lo rifiuta spiegando perché).
  if (/^[a-zA-Z]:[\\/]/.test(value) || value.startsWith("\\\\")) return value.split(/[\\/]/).includes("..") ? "Il percorso non può contenere «..»." : null;
  if (!value.startsWith("/")) return "Il percorso deve essere assoluto: «/workspace/mio-progetto» oppure un percorso Windows come C:\\Users\\te\\Progetti.";
  if (value.split("/").includes("..")) return "Il percorso non può contenere «..».";
  if (value.length > 4096) return "Il percorso è troppo lungo.";
  return null;
}

export function formatBytes(n: number | null | undefined): string {
  if (typeof n !== "number" || !Number.isFinite(n) || n < 0) return "—";
  if (n < 1024) return `${Math.round(n)} B`;
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let value = n / 1024;
  let i = 0;
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024;
    i += 1;
  }
  return `${value >= 100 ? value.toFixed(0) : value.toFixed(1)} ${units[i]}`;
}

export function formatWhen(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString("it-IT", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export interface OutcomeInfo {
  label: string;
  level: Level;
}

/** Esiti dell'audit: tutto ciò che non è chiaramente «ok» non deve sembrare un successo. */
export function outcomeInfo(outcome: string): OutcomeInfo {
  switch (outcome) {
    case "ok":
      return { label: "Eseguito", level: "ok" };
    case "started":
      return { label: "Avviato", level: "unknown" };
    case "pending_approval":
      return { label: "In attesa di approvazione", level: "warn" };
    case "blocked":
      return { label: "Bloccato", level: "warn" };
    case "denied":
      return { label: "Negato", level: "error" };
    case "rate_limited":
      return { label: "Troppe richieste", level: "warn" };
    case "timeout":
      return { label: "Tempo scaduto", level: "error" };
    case "invalid":
      return { label: "Argomenti non validi", level: "warn" };
    case "error":
      return { label: "Errore", level: "error" };
    default:
      return { label: outcome || "Sconosciuto", level: "unknown" };
  }
}

/** Messaggio leggibile per qualunque errore di rete/API. */
export function toolsErrorMessage(err: unknown): string {
  if (err instanceof Error && err.message) {
    if (err.name === "TypeError") return "Backend non raggiungibile. Controlla che sia acceso.";
    return err.message;
  }
  return "Operazione non riuscita.";
}
