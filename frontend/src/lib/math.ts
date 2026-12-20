/**
 * Formule nelle risposte dei modelli.
 *
 * `remark-math` riconosce solo `$…$` e `$$…$$`, ma molti modelli scrivono `\( … \)` e `\[ … \]` (oppure,
 * dopo che il gateway ha tolto i backslash, una riga come `[ P(A) = \frac{a}{b} ]`). Markdown legge `\[` come
 * una semplice parentesi: la formula restava testo grezzo. Qui i delimitatori diventano quelli di remark-math.
 *
 * Regole:
 *  - il codice (blocchi con ``` o ~~~ e codice in linea) non si tocca mai;
 *  - `\\[` (a capo di LaTeX, es. `\\[2pt]`) non è un delimitatore;
 *  - la riga `[ … ]` è una formula solo se sta da sola sulla riga e contiene un comando LaTeX (`\frac`, `\cdot`…):
 *    così `[1]`, i link e il testo tra parentesi quadre restano com'erano;
 *  - un delimitatore senza chiusura (streaming a metà) resta testo finché non arriva la chiusura.
 */

const CODE = /(```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|`[^`\n]*`)/g;
const BARE_BRACKET_LINE = /^([ \t]*)\[[ \t]+([^\n]*\\[A-Za-z]+[^\n]*?)[ \t]+\][ \t]*$/gm;

/** Cerca la chiusura `close` a partire da `from`, ignorando quelle precedute da un altro backslash. */
function findClose(src: string, close: string, from: number): number {
  let i = from;
  while (i < src.length) {
    const j = src.indexOf(close, i);
    if (j < 0) return -1;
    let slashes = 0;
    for (let k = j - 1; k >= from && src.charAt(k) === "\\"; k--) slashes++;
    if (slashes % 2 === 0) return j;
    i = j + 1;
  }
  return -1;
}

function convertDelimiters(text: string): string {
  let out = "";
  let i = 0;
  while (i < text.length) {
    const c = text.charAt(i);
    if (c === "\\") {
      const next = text.charAt(i + 1);
      if (next === "\\") { out += "\\\\"; i += 2; continue; } // `\\` è un a capo: non apre nulla
      if (next === "[" || next === "(") {
        const close = next === "[" ? "\\]" : "\\)";
        const end = findClose(text, close, i + 2);
        const body = end < 0 ? "" : text.slice(i + 2, end).trim();
        if (end >= 0 && body.length > 0) {
          out += next === "[" ? `\n\n$$\n${body}\n$$\n\n` : `$${body}$`;
          i = end + 2;
          continue;
        }
      }
    }
    out += c;
    i++;
  }
  return out;
}

function convertBareLines(text: string): string {
  return text.replace(BARE_BRACKET_LINE, (_m, indent: string, body: string) => `${indent}\n$$\n${body.trim()}\n$$\n`);
}

/** Rende riconoscibili da remark-math le formule scritte con `\( \)`, `\[ \]` o con la riga `[ … ]`. */
export function normalizeMath(content: string): string {
  if (!content || (content.indexOf("\\") < 0 && content.indexOf("[") < 0)) return content;
  const parts = content.split(CODE);
  for (let i = 0; i < parts.length; i += 2) parts[i] = convertBareLines(convertDelimiters(parts[i]));
  return parts.join("");
}
