/** Notifiche push (Blocco 11.3): controlli di supporto e (dis)attivazione sul dispositivo. Nessun effetto all'import. */
import { apiPushPublicKey, apiPushSubscribe, apiPushUnsubscribe } from "@/lib/api";

export type PushSupport =
  | { ok: true }
  | { ok: false; reason: "insecure" | "unsupported" | "ios_not_installed" | "denied" };

type Env = {
  isSecureContext?: boolean;
  hasServiceWorker?: boolean;
  hasPushManager?: boolean;
  isIos?: boolean;
  standalone?: boolean;
  permission?: string;
};

function readEnv(): Env {
  if (typeof window === "undefined") return {};
  const ua = navigator.userAgent || "";
  const nav = navigator as Navigator & { standalone?: boolean };
  return {
    isSecureContext: window.isSecureContext,
    hasServiceWorker: "serviceWorker" in navigator,
    hasPushManager: "PushManager" in window,
    isIos: /iPad|iPhone|iPod/.test(ua) || (ua.includes("Mac") && navigator.maxTouchPoints > 1),
    standalone: nav.standalone === true || window.matchMedia?.("(display-mode: standalone)").matches === true,
    permission: typeof Notification !== "undefined" ? Notification.permission : "default",
  };
}

/** Perché le notifiche potrebbero non funzionare qui (parametro `env` solo per i test). */
export function pushSupport(env: Env = readEnv()): PushSupport {
  if (!env.isSecureContext) return { ok: false, reason: "insecure" };            // serve HTTPS (Tailscale)
  if (env.isIos && !env.standalone) return { ok: false, reason: "ios_not_installed" };  // iPhone: solo da app aggiunta alla Home
  if (!env.hasServiceWorker || !env.hasPushManager) return { ok: false, reason: "unsupported" };
  if (env.permission === "denied") return { ok: false, reason: "denied" };
  return { ok: true };
}

export const PUSH_REASON_TEXT: Record<Exclude<PushSupport, { ok: true }>["reason"], string> = {
  insecure: "Servono pagine HTTPS: apri JARVIS dall'indirizzo Tailscale https:// (vedi la guida).",
  ios_not_installed: "Su iPhone le notifiche funzionano solo dall'app installata: in Safari tocca Condividi → Aggiungi alla schermata Home, poi apri JARVIS da lì.",
  unsupported: "Questo browser non supporta le notifiche push.",
  denied: "Le notifiche sono bloccate per JARVIS: riattivale da Impostazioni del telefono → Notifiche → JARVIS.",
};

export function urlBase64ToUint8Array(value: string): Uint8Array {
  const padded = value + "=".repeat((4 - (value.length % 4)) % 4);
  const raw = atob(padded.replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

function bufferToBase64Url(buf: ArrayBuffer | null): string {
  if (!buf) return "";
  let s = "";
  new Uint8Array(buf).forEach((b) => (s += String.fromCharCode(b)));
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export async function registerServiceWorker(): Promise<ServiceWorkerRegistration | null> {
  if (typeof navigator === "undefined" || !("serviceWorker" in navigator) || !window.isSecureContext) return null;
  try {
    return await navigator.serviceWorker.register("/sw.js");
  } catch {
    return null;
  }
}

export async function currentSubscription(): Promise<PushSubscription | null> {
  const reg = await registerServiceWorker();
  if (!reg) return null;
  try {
    return await reg.pushManager.getSubscription();
  } catch {
    return null;
  }
}

/** Da chiamare SOLO da un tocco dell'utente (iOS lo richiede per chiedere il permesso). */
export async function enablePush(label: string): Promise<{ ok: true } | { ok: false; message: string }> {
  const support = pushSupport();
  if (!support.ok) return { ok: false, message: PUSH_REASON_TEXT[support.reason] };
  const permission = await Notification.requestPermission();
  if (permission !== "granted") return { ok: false, message: PUSH_REASON_TEXT.denied };
  const reg = await registerServiceWorker();
  if (!reg) return { ok: false, message: "Non riesco ad attivare il servizio delle notifiche su questo dispositivo." };
  try {
    await navigator.serviceWorker.ready;
    const key = await apiPushPublicKey();
    let sub = await reg.pushManager.getSubscription();
    if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlBase64ToUint8Array(key) as BufferSource });
    await apiPushSubscribe({ endpoint: sub.endpoint, p256dh: bufferToBase64Url(sub.getKey("p256dh")), auth: bufferToBase64Url(sub.getKey("auth")), label });
    return { ok: true };
  } catch (err) {
    return { ok: false, message: err instanceof Error ? err.message : "Attivazione non riuscita." };
  }
}

export async function disablePush(): Promise<void> {
  const sub = await currentSubscription();
  if (!sub) return;
  try { await apiPushUnsubscribe(sub.endpoint); } catch { /* il server la toglierà da sé al primo invio fallito */ }
  try { await sub.unsubscribe(); } catch { /* già disattivata */ }
}

export function deviceLabel(): string {
  if (typeof navigator === "undefined") return "";
  const ua = navigator.userAgent;
  if (/iPhone/.test(ua)) return "iPhone";
  if (/iPad/.test(ua)) return "iPad";
  if (/Android/.test(ua)) return "Android";
  return "Computer";
}
