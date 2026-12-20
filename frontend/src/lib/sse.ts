/**
 * Parser SSE incrementale (puro). Riceve pezzi di testo qualunque (anche spezzati a metà riga o a metà UTF-8 già
 * decodificato) e chiama `onData` con il payload di ogni riga `data:`. Ignora i commenti (`: keepalive`), le righe
 * di altri campi e tollera sia `\n` sia `\r\n`.
 */
export function createSseParser(onData: (data: string) => void) {
  let buffer = "";
  return {
    push(chunk: string) {
      buffer += chunk;
      const lines = buffer.split(/\r?\n/);
      buffer = lines.pop() ?? "";
      for (const line of lines) {
        if (!line.startsWith("data:")) continue;
        onData(line.slice(5).replace(/^ /, "").trim());
      }
    },
    /** A fine flusso: una riga `data:` senza newline finale non va persa. */
    flush() {
      const rest = buffer;
      buffer = "";
      if (rest.startsWith("data:")) onData(rest.slice(5).replace(/^ /, "").trim());
    },
  };
}
