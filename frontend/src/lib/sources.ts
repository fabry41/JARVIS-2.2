import type { SourceRef } from "@/types";

/** Prefisso dei link interni con cui i `[N]` del testo diventano badge cliccabili. */
export const SOURCE_HREF_PREFIX = "#fonte-";

const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

/** Legge l'evento `sources` (o il campo `sources` di un messaggio salvato); scarta le voci malformate. */
export function parseSources(raw: unknown): SourceRef[] {
  if (!Array.isArray(raw)) return [];
  const out: SourceRef[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const r = item as Record<string, unknown>;
    if (!isNum(r.n) || typeof r.filename !== "string" || typeof r.text !== "string") continue;
    out.push({
      n: r.n,
      doc_id: typeof r.doc_id === "string" ? r.doc_id : "",
      filename: r.filename,
      pagina: isNum(r.pagina) ? r.pagina : 0,
      chunk_index: isNum(r.chunk_index) ? r.chunk_index : 0,
      text: r.text,
      similarity: isNum(r.similarity) ? r.similarity : 0,
      relevance: isNum(r.relevance) ? r.relevance : null,
      by_position: r.by_position === true,
    });
  }
  return out;
}

const CITATION = /\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\](?!\()/g;
const ADJACENT_BADGES = new RegExp(`(\\]\\(${SOURCE_HREF_PREFIX}\\d+\\))(?=\\[\\d+\\]\\(${SOURCE_HREF_PREFIX})`, "g");
const CODE = /(```[\s\S]*?(?:```|$)|`[^`\n]*`)/g;

/**
 * Trasforma i riferimenti `[3]` e `[1, 2]` in link Markdown interni (`[3](#fonte-3)`), così il renderer li
 * mostra come badge. Cambia solo i numeri che esistono davvero tra le fonti e non tocca il codice.
 */
export function linkifyCitations(content: string, sources: SourceRef[] | null | undefined): string {
  if (!sources || sources.length === 0 || !content.includes("[")) return content;
  const known = new Set(sources.map((s) => s.n));
  return content
    .split(CODE)
    .map((part, i) => {
      if (i % 2 === 1) return part; // blocco o riga di codice
      const linked = part.replace(CITATION, (whole, list: string) => {
        const nums = list.split(",").map((x) => parseInt(x.trim(), 10));
        if (!nums.every((n) => known.has(n))) return whole;
        // uno spazio sottile tra badge consecutivi: senza, «[2][3][5]» si legge come «235»
        return nums.map((n) => `[${n}](${SOURCE_HREF_PREFIX}${n})`).join("\u2009");
      });
      // anche badge scritti attaccati («[2][3][5]»: tre citazioni distinte) → uno spazio sottile tra l'uno e l'altro
      return linked.replace(ADJACENT_BADGES, "$1\u2009");
    })
    .join("");
}

/** Numeri delle fonti citate nel testo, in ordine di comparsa e senza doppioni. */
export function citedNumbers(content: string, sources: SourceRef[] | null | undefined): number[] {
  if (!sources || sources.length === 0) return [];
  const known = new Set(sources.map((s) => s.n));
  const seen: number[] = [];
  for (const part of content.split(CODE).filter((_, i) => i % 2 === 0)) {
    for (const m of Array.from(part.matchAll(CITATION))) {
      for (const x of m[1].split(",")) {
        const n = parseInt(x.trim(), 10);
        if (known.has(n) && !seen.includes(n)) seen.push(n);
      }
    }
  }
  return seen;
}

export interface Confidence {
  /** "position" = nessun punteggio: il passaggio è stato scelto per dove si trova nel file. */
  kind: "relevance" | "similarity" | "position";
  label: string;
  /** 0–100, solo per relevance/similarity. */
  percent?: number;
  level?: "high" | "medium" | "low";
}

/** Quanto è affidabile il collegamento tra domanda e passaggio, nel modo più onesto disponibile. */
export function confidenceOf(source: SourceRef): Confidence {
  if (source.by_position) return { kind: "position", label: "Letto per posizione" };
  const useRelevance = typeof source.relevance === "number";
  const value = useRelevance ? (source.relevance as number) : source.similarity;
  const percent = Math.round(Math.max(0, Math.min(1, value)) * 100);
  const level = percent >= 70 ? "high" : percent >= 40 ? "medium" : "low";
  return { kind: useRelevance ? "relevance" : "similarity", label: useRelevance ? "Pertinenza" : "Somiglianza", percent, level };
}

export function pageLabel(source: SourceRef): string {
  return source.pagina > 0 ? `pagina ${source.pagina}` : "pagina non indicata";
}
