/**
 * Piccole utilità per mostrare i documenti: etichette dei tipi e degli stati, dimensioni, date.
 */
import type { DocStatus, DocType, DocumentItem } from "@/types";

export const DOC_TYPE_LABEL: Record<DocType, string> = {
  appunti: "Appunti",
  libro: "Libro",
  slide: "Slide",
  esercizi: "Esercizi",
  altro: "Altro",
};

export type StatusLevel = "ok" | "warn" | "error" | "busy";

export const DOC_STATUS_META: Record<DocStatus, { label: string; level: StatusLevel }> = {
  indexed: { label: "Indicizzato", level: "ok" },
  processing: { label: "In elaborazione", level: "busy" },
  ocr_error: { label: "Errore OCR", level: "warn" },
  corrupted: { label: "File corrotto", level: "error" },
  failed: { label: "Errore", level: "error" },
  stale: { label: "Da reindicizzare", level: "warn" },
};

/** Solo un documento indicizzato può essere consultato dalla chat. */
export const isUsable = (d: Pick<DocumentItem, "status">) => d.status === "indexed";

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb.toFixed(0)} KB`;
  return `${(kb / 1024).toFixed(1).replace(".", ",")} MB`;
}

export function formatDate(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString("it-IT", { day: "numeric", month: "short", year: "numeric" });
}

/** "Analisi 1 · Rossi · 2024 · Derivate", saltando i campi vuoti. */
export function docMetaLine(d: Pick<DocumentItem, "corso" | "professore" | "anno" | "argomento">): string {
  return [d.corso, d.professore, d.anno, d.argomento].filter(Boolean).join(" · ");
}

/**
 * Spiegazione per il tooltip del badge di stato: cosa significa e cosa fare.
 * `null` per gli stati che non hanno bisogno di spiegazioni (indicizzato, in elaborazione).
 */
export function statusHelp(status: DocStatus, ingestMode?: DocumentItem["ingest_mode"]): string | null {
  switch (status) {
    case "ocr_error":
      if (ingestMode === "vision") {
        return (
          "Il modello di visione non ha trovato testo leggibile (o OmniRoute non ha risposto). " +
          "Se è una foto o un disegno senza scritte, allegala in chat con «Mostra l'immagine al modello»; " +
          "altrimenti controlla che OmniRoute sia avviato e che l'immagine sia nitida."
        );
      }
      return (
        "Non sono riuscito a leggere il testo con l'OCR: potrebbe essere una foto senza scritte, una scansione " +
        "sfocata, troppo scura o scritta a mano. Per far guardare una foto al modello allegala in chat con " +
        "«Mostra l'immagine al modello»; per i manoscritti riprova con la visione cloud."
      );
    case "corrupted":
      return (
        "Il file non si apre correttamente: è danneggiato, incompleto o protetto da password. " +
        "Salvalo di nuovo (o rimuovi la password) e ricaricalo."
      );
    case "failed":
      return "L'elaborazione si è interrotta per un errore imprevisto. Riprova con «Reindicizza».";
    case "stale":
      return "Il modello di ricerca è cambiato dopo l'indicizzazione: reindicizza il documento per poterlo usare in chat.";
    default:
      return null;
  }
}

/** Fasi mostrate durante l'elaborazione, nell'ordine in cui avvengono; `stages` sono gli stage SSE del backend. */
export const INGEST_STEPS = [
  { label: "Analisi", stages: ["queued", "analyzing"] },
  { label: "Estrazione", stages: ["extracting", "ocr", "images", "vision"] },
  { label: "Embedding", stages: ["embedding"] },
  { label: "Qdrant", stages: ["indexing"] },
] as const;

/** Indice della fase che corrisponde allo stage SSE (-1 se sconosciuto o assente). */
export const ingestStepIndex = (stage?: string): number =>
  stage ? INGEST_STEPS.findIndex((s) => (s.stages as readonly string[]).includes(stage)) : -1;

/** Il documento corrisponde alla ricerca (nome, materia, professore, argomento), senza badare alle maiuscole. */
export function matchesQuery(d: DocumentItem, q: string): boolean {
  const needle = q.trim().toLowerCase();
  if (!needle) return true;
  return [d.filename, d.corso, d.professore, d.argomento, d.anno]
    .filter(Boolean)
    .some((v) => (v as string).toLowerCase().includes(needle));
}

/** "circa 12 mila token" / "circa 800 token", per non mostrare numeri falsamente precisi. */
export function formatTokens(tokens: number): string {
  if (!Number.isFinite(tokens) || tokens <= 0) return "pochi token";
  if (tokens < 1000) return `circa ${Math.max(100, Math.round(tokens / 100) * 100)} token`;
  return `circa ${Math.round(tokens / 1000)} mila token`;
}

/** Formati che il backend sa leggere (devono coincidere con quelli di POST /upload). */
export const IMAGE_EXTENSIONS = [".png", ".jpg", ".jpeg", ".webp"] as const;
export const SUPPORTED_EXTENSIONS = [".pdf", ".docx", ".txt", ".md", ...IMAGE_EXTENSIONS] as const;
export const UPLOAD_ACCEPT = SUPPORTED_EXTENSIONS.join(",");
export const SUPPORTED_FORMATS_LABEL = "PDF, Word (.docx), testo (.txt), Markdown (.md) e immagini (.png, .jpg, .webp)";
/** Versione breve per i suggerimenti sotto i pulsanti di caricamento. */
export const SUPPORTED_FORMATS_SHORT = "PDF, Word, TXT, Markdown, immagini";

/** Immagine (foto o scansione): il testo viene letto con l'OCR. */
export const isImageDoc = (d: Pick<DocumentItem, "filename" | "mime_type">) =>
  (d.mime_type ?? "").startsWith("image/") ||
  IMAGE_EXTENSIONS.some((ext) => (d.filename ?? "").toLowerCase().endsWith(ext));

/** File immagine supportato (png, jpg, webp): in chat diventa un allegato con anteprima. */
export const isImageFile = (f: Pick<File, "name">) =>
  IMAGE_EXTENSIONS.some((ext) => f.name.toLowerCase().endsWith(ext));

export const isSupportedFile = (f: Pick<File, "name">) => {
  const name = f.name.toLowerCase();
  return SUPPORTED_EXTENSIONS.some((ext) => name.endsWith(ext));
};

/** Massimo di immagini allegate prima di inviare il messaggio (ogni pagina letta con la visione ha un costo). */
export const MAX_PENDING_IMAGES = 6;

/** Come usare le immagini allegate in chat: OCR locale (documento), visione cloud (documento) o mostrarle al modello. */
export type AttachMode = "ocr" | "vision" | "direct";

export const ATTACH_MODES: { value: AttachMode; label: string; hint: string; cloud: boolean }[] = [
  {
    value: "ocr",
    label: "Leggi il testo in locale (OCR)",
    hint: "Estrae il testo e lo aggiunge ai documenti della chat. Nulla esce dal tuo computer.",
    cloud: false,
  },
  {
    value: "vision",
    label: "Leggi il testo con la visione cloud",
    hint:
      "Per manoscritti, formule e lavagne: le immagini vengono inviate a OmniRoute (cloud) per trascriverle, " +
      "poi il testo diventa un documento.",
    cloud: true,
  },
  {
    value: "direct",
    label: "Mostra l'immagine al modello",
    hint:
      "Viene inviata con il messaggio a un modello con visione (cloud), che la guarda e risponde: va bene anche " +
      "per foto e disegni. Non diventa un documento.",
    cloud: true,
  },
];

/** Modello di OmniRoute con visione (VISION_MODEL nel .env del backend). */
export const VISION_ROUTER_MODEL = "jarvis-vision-router";
export const DIRECT_FOLLOWUP_HINT = "Le domande successive vedranno l'immagine solo con lo stesso modello.";
/** Testo del messaggio quando si invia solo un'immagine (lo stesso che usa il backend). */
export const IMAGE_ONLY_PROMPT = "Descrivi l'immagine.";

/** Separa i file caricabili da quelli ignorati e dice, in italiano, cosa è stato scartato. */
export function splitSupported(files: File[]): { accepted: File[]; message: string } {
  const accepted = files.filter(isSupportedFile);
  const skipped = files.length - accepted.length;
  const message = skipped > 0
    ? `${skipped} file ignorat${skipped === 1 ? "o" : "i"}: formati supportati ${SUPPORTED_FORMATS_LABEL}.`
    : "";
  return { accepted, message };
}
