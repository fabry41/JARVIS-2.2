/** Voce in chat (Blocco 12.1): parti pure, senza browser, così si provano da sole. */

const KEY_CONSENT = "jarvis.voice.consent";
const KEY_AUTOREAD = "jarvis.voice.autoread";

function load(key: string): boolean {
  try { return localStorage.getItem(key) === "1"; } catch { return false; }
}
function save(key: string, v: boolean): void {
  try { localStorage.setItem(key, v ? "1" : "0"); } catch { /* storage bloccato: vale solo per questa sessione */ }
}
export const voiceConsent = () => load(KEY_CONSENT);
export const setVoiceConsent = (v: boolean) => save(KEY_CONSENT, v);
export const autoReadEnabled = () => load(KEY_AUTOREAD);
export const setAutoRead = (v: boolean) => save(KEY_AUTOREAD, v);

/**
 * Testo adatto alla lettura: via blocchi di codice, link (resta il testo), simboli markdown, citazioni [1] e tabelle.
 * Si taglia al limite del backend all'ultima frase intera, così la voce non si interrompe a metà parola.
 */
export function textForSpeech(markdown: string, maxChars: number): string {
  let t = markdown
    .replace(/```[\s\S]*?```/g, " ")           // blocchi di codice: leggerli è inutile
    .replace(/`([^`]*)`/g, "$1")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")     // immagini
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")   // link → solo il testo
    .replace(/\[\d+(?:\s*,\s*\d+)*\]/g, "")    // citazioni [1], [2, 3]
    .replace(/^\s*\|.*\|\s*$/gm, " ")          // righe di tabella
    .replace(/^\s{0,3}#{1,6}\s*/gm, "")
    .replace(/^\s*[-*+]\s+/gm, "")
    .replace(/^\s*\d+[.)]\s+/gm, "")
    .replace(/[*_~>]+/g, "")
    .replace(/https?:\/\/\S+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (t.length <= maxChars) return t;
  const cut = t.slice(0, maxChars);
  const end = Math.max(cut.lastIndexOf(". "), cut.lastIndexOf("? "), cut.lastIndexOf("! "));
  return (end > maxChars * 0.5 ? cut.slice(0, end + 1) : cut.slice(0, cut.lastIndexOf(" ") > 0 ? cut.lastIndexOf(" ") : maxChars)).trim();
}

/** Formato di registrazione che questo browser sa produrre (Safari/iPhone: mp4; Chrome: webm). */
export function pickRecorderMime(isSupported: (m: string) => boolean): { mime: string; ext: string } {
  for (const [mime, ext] of [["audio/webm;codecs=opus", "webm"], ["audio/webm", "webm"], ["audio/mp4", "m4a"], ["audio/ogg;codecs=opus", "ogg"]] as const) {
    if (isSupported(mime)) return { mime, ext };
  }
  return { mime: "", ext: "webm" };
}

/** Testo trascritto → nuovo valore della casella: si aggiunge in coda, con uno spazio se serve. */
export function appendTranscript(current: string, text: string): string {
  const add = text.trim();
  if (!add) return current;
  return current && !/\s$/.test(current) ? `${current} ${add}` : `${current}${add}`;
}
