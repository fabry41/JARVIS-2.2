"use client";

import { useEffect } from "react";

/** Id chat da un indirizzo `?chat=<id>` (apertura da notifica). Solo caratteri sicuri; altrimenti null. */
export function chatIdFromSearch(search: string): string | null {
  const id = new URLSearchParams(search).get("chat");
  return id && /^[A-Za-z0-9_-]{1,80}$/.test(id) ? id : null;
}

/**
 * Toccando una notifica l'app si apre (o torna in primo piano) sulla chat dell'avviso: dall'indirizzo `?chat=` all'avvio
 * oppure da un messaggio del service worker quando l'app era già aperta.
 */
export function useOpenChatFromNotification(enabled: boolean, open: (chatId: string) => void): void {
  useEffect(() => {
    if (!enabled || typeof window === "undefined") return;
    const fromUrl = chatIdFromSearch(window.location.search);
    if (fromUrl) {
      open(fromUrl);
      try { window.history.replaceState(null, "", window.location.pathname); } catch { /* non fatale */ }
    }
    const onMessage = (ev: MessageEvent) => {
      const data = ev.data as { type?: string; chatId?: string | null } | null;
      if (data?.type === "open-chat" && typeof data.chatId === "string" && chatIdFromSearch(`?chat=${data.chatId}`)) open(data.chatId);
    };
    navigator.serviceWorker?.addEventListener("message", onMessage);
    return () => navigator.serviceWorker?.removeEventListener("message", onMessage);
  }, [enabled, open]);
}
