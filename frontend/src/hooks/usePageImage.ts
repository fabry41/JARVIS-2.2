"use client";

import { useEffect, useState } from "react";
import { apiGetPageImage } from "@/lib/api";

export type PageImageState =
  | { status: "idle" | "loading" | "none" | "error"; url: null }
  | { status: "ready"; url: string };

/**
 * Carica l'immagine di una pagina (con il token) e ne dà un URL temporaneo da usare in <img>.
 * `none` = la pagina non ha un'immagine salvata (il chiamante non mostra nulla); `error` = errore di rete/server.
 * L'URL viene liberato quando cambia la pagina o il componente si smonta.
 */
export function usePageImage(docId: string, page: number): PageImageState {
  const [state, setState] = useState<PageImageState>({ status: page > 0 ? "loading" : "idle", url: null });

  useEffect(() => {
    if (!(page > 0)) {
      setState({ status: "idle", url: null });
      return;
    }
    const controller = new AbortController();
    let objectUrl: string | null = null;
    setState({ status: "loading", url: null });
    apiGetPageImage(docId, page, controller.signal)
      .then((blob) => {
        if (controller.signal.aborted) return;
        if (!blob) return setState({ status: "none", url: null });
        objectUrl = URL.createObjectURL(blob);
        setState({ status: "ready", url: objectUrl });
      })
      .catch(() => {
        if (!controller.signal.aborted) setState({ status: "error", url: null });
      });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [docId, page]);

  return state;
}
