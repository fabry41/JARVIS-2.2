/**
 * Identificatore univoco lato client. `crypto.randomUUID()` esiste SOLO nei contesti sicuri (https o localhost):
 * aprendo JARVIS da telefono con `http://192.168.x.x:3000` è `undefined` e chiamarla lancia un errore, così il
 * messaggio «non parte» senza alcun avviso. Qui si ripiega su getRandomValues e, in ultima istanza, su Math.random
 * (basta: sono id locali di lista, non segreti).
 */
export function newId(): string {
  const c = (globalThis as { crypto?: Crypto }).crypto;
  if (c && typeof c.randomUUID === "function") {
    try {
      return c.randomUUID();
    } catch {
      // contesto non sicuro: si ripiega sotto
    }
  }
  const bytes = new Uint8Array(16);
  if (c && typeof c.getRandomValues === "function") c.getRandomValues(bytes);
  else for (let i = 0; i < 16; i++) bytes[i] = Math.floor(Math.random() * 256);
  bytes[6] = (bytes[6] & 0x0f) | 0x40; // versione 4
  bytes[8] = (bytes[8] & 0x3f) | 0x80; // variante RFC 4122
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
