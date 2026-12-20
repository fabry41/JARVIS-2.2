"use client";

import { useEffect } from "react";
import { reconcileRun } from "@/lib/runStream";

/**
 * Montato una volta in AppShell: quando l'app torna in primo piano (iPhone), la rete torna o l'app si avvia, allinea la schermata
 * all'esecuzione dell'agente che nel frattempo ha continuato a lavorare sul server.
 */
export function useRunReattach(enabled: boolean, loadChats?: () => Promise<void>): void {
  useEffect(() => {
    if (!enabled || typeof document === "undefined") return;
    const check = () => {
      if (document.visibilityState === "visible") void reconcileRun(loadChats);
    };
    check();                                              // all'avvio (anche dopo un ricaricamento della pagina)
    document.addEventListener("visibilitychange", check);
    window.addEventListener("pageshow", check);           // iOS: pagina ripresa dalla cache
    window.addEventListener("online", check);
    return () => {
      document.removeEventListener("visibilitychange", check);
      window.removeEventListener("pageshow", check);
      window.removeEventListener("online", check);
    };
  }, [enabled, loadChats]);
}
