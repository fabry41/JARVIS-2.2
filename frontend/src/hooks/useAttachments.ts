"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { newId } from "@/lib/uuid";

export interface PendingImage {
  id: string;
  file: File;
  /** URL temporaneo per l'anteprima ("" se il browser non riesce a crearlo: si mostra solo il nome). */
  url: string;
}

function makeUrl(file: File): string {
  try {
    return typeof URL.createObjectURL === "function" ? URL.createObjectURL(file) : "";
  } catch {
    return "";
  }
}

function revoke(url: string) {
  if (!url) return;
  try {
    URL.revokeObjectURL(url);
  } catch {
    /* niente da liberare */
  }
}

/**
 * Immagini scelte ma non ancora inviate (anteprima con "X" nel composer). Gli URL temporanei delle anteprime
 * vengono liberati quando l'immagine è rimossa o inviata e quando il componente si smonta.
 */
export function useAttachments() {
  const [items, setItems] = useState<PendingImage[]>([]);
  const itemsRef = useRef<PendingImage[]>([]);
  itemsRef.current = items;

  /** Aggiunge le immagini (al massimo `room`); ritorna quante ne ha scartate per mancanza di posto. */
  const add = useCallback((files: File[], max: number): number => {
    const room = Math.max(0, max - itemsRef.current.length);
    const taken = files.slice(0, room);
    if (taken.length > 0) {
      setItems((prev) => [...prev, ...taken.map((file) => ({ id: newId(), file, url: makeUrl(file) }))]);
    }
    return files.length - taken.length;
  }, []);

  const remove = useCallback((id: string) => {
    setItems((prev) => {
      const gone = prev.find((i) => i.id === id);
      if (gone) revoke(gone.url);
      return prev.filter((i) => i.id !== id);
    });
  }, []);

  /** Toglie dalla lista le immagini indicate (es. quelle già inviate), liberandone l'anteprima. */
  const removeMany = useCallback((ids: string[]) => {
    const set = new Set(ids);
    setItems((prev) => {
      prev.filter((i) => set.has(i.id)).forEach((i) => revoke(i.url));
      return prev.filter((i) => !set.has(i.id));
    });
  }, []);

  useEffect(() => () => itemsRef.current.forEach((i) => revoke(i.url)), []);

  return { items, add, remove, removeMany };
}
