/**
 * Separa il ragionamento dalla risposta in un testo che contiene tag <think>…</think>.
 *
 * Il backend già toglie il pensiero dalle nuove risposte; questa funzione serve per i messaggi salvati
 * in passato con il pensiero dentro il testo, e come rete di sicurezza se il backend non è aggiornato.
 * Funziona anche su testo parziale (streaming): un tag non ancora chiuso vale come "sta ancora pensando".
 */
const TAGS = ["think", "thinking", "reasoning", "thought"];
const OPEN_RE = new RegExp(`^\\s*<(${TAGS.join("|")})>`, "i");

export interface SplitResult {
  reasoning: string;
  answer: string;
  /** true se il tag di ragionamento è ancora aperto (il modello sta pensando). */
  thinking: boolean;
}

export function splitReasoning(raw: string): SplitResult {
  let rest = raw;
  let reasoning = "";

  for (;;) {
    const m = OPEN_RE.exec(rest);
    if (!m) break;
    const closing = `</${m[1].toLowerCase()}>`;
    const afterOpen = rest.slice(m[0].length);
    const idx = afterOpen.toLowerCase().indexOf(closing);
    if (idx === -1) {
      // Tag ancora aperto: tutto il resto è pensiero in corso.
      return { reasoning: (reasoning + afterOpen).trim(), answer: "", thinking: true };
    }
    reasoning += afterOpen.slice(0, idx);
    rest = afterOpen.slice(idx + closing.length);
  }

  // Un "<thi" a metà non deve lampeggiare nella risposta: si trattiene finché il tag non è completo.
  const low = rest.trimStart().toLowerCase();
  if (low.startsWith("<") && TAGS.some((t) => low.length < t.length + 2 && `<${t}>`.startsWith(low))) {
    return { reasoning: reasoning.trim(), answer: "", thinking: reasoning === "" };
  }

  return { reasoning: reasoning.trim(), answer: reasoning ? rest.trimStart() : rest, thinking: false };
}
