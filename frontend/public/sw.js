/* JARVIS — service worker delle notifiche (Blocco 11.3).
 * Fa solo due cose: mostra la notifica quando arriva un push e, al tocco, porta l'app sulla chat giusta.
 * Non mette nulla in cache e non intercetta le richieste: l'app funziona esattamente come prima. */
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (_) { data = { body: event.data ? event.data.text() : "" }; }
  const title = typeof data.title === "string" && data.title ? data.title : "JARVIS";
  const options = {
    body: typeof data.body === "string" ? data.body : "",
    tag: typeof data.tag === "string" && data.tag ? data.tag : undefined,   // stesso tag = sostituisce l'avviso precedente
    renotify: !!data.tag,
    data: { chat_id: typeof data.chat_id === "string" ? data.chat_id : null, kind: data.kind || null },
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const chatId = event.notification.data && event.notification.data.chat_id;
  const target = chatId ? "/?chat=" + encodeURIComponent(chatId) : "/";
  event.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of all) {
      if ("focus" in client) {
        await client.focus();
        client.postMessage({ type: "open-chat", chatId: chatId || null });
        return;
      }
    }
    if (self.clients.openWindow) await self.clients.openWindow(target);
  })());
});
