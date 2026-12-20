/** Ricerca nelle chat (lato interfaccia): stesse regole del backend — niente maiuscole/accenti, tutte le parole. */

export const MIN_QUERY_CHARS = 2;
export const MAX_TERMS = 8;

function foldChar(ch: string): string {
  const base = ch.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
  return base.length > 0 ? base[0] : ch.toLowerCase();
}

/** Minuscolo senza accenti, un carattere per carattere: le posizioni coincidono con il testo originale. */
export function fold(text: string): string {
  let out = "";
  for (const ch of text) out += foldChar(ch);
  return out;
}

export function searchTerms(query: string): string[] {
  const terms: string[] = [];
  for (const w of query.trim().split(/\s+/)) {
    const f = fold(w);
    if (f && !terms.includes(f)) terms.push(f);
  }
  const cut = terms.slice(0, MAX_TERMS);
  return cut.reduce((n, t) => n + t.length, 0) >= MIN_QUERY_CHARS ? cut : [];
}

export function isSearchActive(query: string): boolean {
  return searchTerms(query).length > 0;
}

export interface TextPart {
  text: string;
  match: boolean;
}

/** Divide `text` in parti evidenziate / normali per le parole cercate. */
export function highlightParts(text: string, query: string): TextPart[] {
  const terms = searchTerms(query);
  if (!text || terms.length === 0) return [{ text, match: false }];
  const f = fold(text);
  const mark = new Array<boolean>(text.length).fill(false);
  for (const t of terms) {
    let from = 0;
    for (;;) {
      const i = f.indexOf(t, from);
      if (i < 0) break;
      for (let k = i; k < i + t.length; k++) mark[k] = true;
      from = i + t.length;
    }
  }
  const parts: TextPart[] = [];
  let start = 0;
  for (let i = 1; i <= text.length; i++) {
    if (i === text.length || mark[i] !== mark[start]) {
      parts.push({ text: text.slice(start, i), match: mark[start] });
      start = i;
    }
  }
  return parts;
}
