/**
 * Copia negli appunti. `navigator.clipboard` esiste SOLO nei contesti sicuri (https o localhost): aprendo JARVIS con
 * `http://IP-del-PC:3003` è `undefined` e il pulsante «Copia» non faceva nulla. In quel caso si ripiega sul vecchio
 * `document.execCommand("copy")` con un campo di testo temporaneo (funziona anche su http, da PC e da telefono).
 * Restituisce true solo se la copia è riuscita davvero, così la UI non mostra una spunta falsa.
 */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // permesso negato o contesto non sicuro: si prova il ripiego
  }
  return legacyCopy(text);
}

function legacyCopy(text: string): boolean {
  if (typeof document === "undefined" || !document.body) return false;
  const field = document.createElement("textarea");
  field.value = text;
  field.setAttribute("readonly", "");
  // Fuori dallo schermo ma selezionabile; font 16px per evitare lo zoom automatico di iOS.
  field.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;font-size:16px;";
  const active = document.activeElement as HTMLElement | null;
  document.body.appendChild(field);
  try {
    field.focus({ preventScroll: true });
    field.select();
    field.setSelectionRange(0, text.length); // iOS ignora select() senza un intervallo esplicito
    return typeof document.execCommand === "function" && document.execCommand("copy");
  } catch {
    return false;
  } finally {
    document.body.removeChild(field);
    active?.focus?.({ preventScroll: true });
  }
}
