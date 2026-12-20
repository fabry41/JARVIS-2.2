/**
 * Altezza massima di un popover che si apre SOPRA il suo pulsante: non deve superare lo spazio libero sopra il pulsante,
 * altrimenti (con un messaggio lungo nel composer, che occupa spazio) la sua parte alta finisce fuori dallo schermo.
 */
export const POPOVER_MARGIN = 16;      // aria tra il bordo alto dell'area visibile e il popover (più i 6px di scarto dal pulsante)
export const POPOVER_GAP = 6;
export const POPOVER_MIN_HEIGHT = 160; // sotto questa soglia il popover non è più utilizzabile
export const POPOVER_MAX_HEIGHT = 704; // 44rem

/**
 * `boundaryTop`: bordo alto dell'area che ritaglia il popover (il contenuto sotto l'intestazione dell'app, non lo schermo):
 * oltre quel bordo il popover verrebbe tagliato anche se è dentro lo schermo.
 */
export function popoverMaxHeight(anchorTop: number, ceiling: number = POPOVER_MAX_HEIGHT, boundaryTop = 0): number {
  if (!Number.isFinite(anchorTop)) return ceiling;
  const free = Math.floor(anchorTop - (Number.isFinite(boundaryTop) ? boundaryTop : 0) - POPOVER_MARGIN - POPOVER_GAP);
  return Math.max(POPOVER_MIN_HEIGHT, Math.min(ceiling, free));
}
