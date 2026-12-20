"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, apiAudioStatus, apiSpeech, apiTranscribe, type AudioStatus } from "@/lib/api";
import { pickRecorderMime, setVoiceConsent, textForSpeech, voiceConsent } from "@/lib/voice";

let statusPromise: Promise<AudioStatus | null> | null = null;
/** Stato dell'audio, chiesto una volta sola per sessione (e di nuovo se la richiesta fallisce). */
function loadStatus(): Promise<AudioStatus | null> {
  if (!statusPromise) statusPromise = apiAudioStatus().catch(() => { statusPromise = null; return null; });
  return statusPromise;
}

export function useAudioStatus() {
  const [status, setStatus] = useState<AudioStatus | null>(null);
  useEffect(() => { let on = true; void loadStatus().then((s) => { if (on) setStatus(s); }); return () => { on = false; }; }, []);
  const ok = (side: AudioStatus["stt"] | undefined) => !!status?.enabled && !!side?.available && side.configured !== false;
  return { status, canListen: ok(status?.stt), canSpeak: ok(status?.tts) };
}

/** Con un provider in cloud l'audio o il testo escono dalla macchina: si chiede una volta e si ricorda. */
function ensureConsent(cloud: boolean | undefined, what: string): boolean {
  if (!cloud || voiceConsent()) return true;
  const yes = typeof window !== "undefined" && window.confirm(`${what} passa da un servizio in cloud e lascia questo computer. Vuoi consentirlo? (Si ricorda la scelta.)`);
  if (yes) setVoiceConsent(true);
  return yes;
}

export type MicState = "idle" | "recording" | "working";

/** Registra dal microfono e restituisce il testo trascritto. Nulla viene inviato in chat: lo decide l'utente. */
export function useMic(onText: (text: string) => void, onError: (message: string) => void) {
  const [state, setState] = useState<MicState>("idle");
  const rec = useRef<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);

  const stop = useCallback(() => { if (rec.current && rec.current.state !== "inactive") rec.current.stop(); }, []);

  const start = useCallback(async () => {
    if (state !== "idle") return;
    const status = await loadStatus();
    if (!ensureConsent(status?.stt.cloud, "L'audio della tua voce")) return;
    if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      onError("Il microfono non è disponibile qui: serve una pagina sicura (https o localhost) e un browser recente.");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const { mime, ext } = pickRecorderMime((m) => MediaRecorder.isTypeSupported(m));
      const r = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
      chunks.current = [];
      r.ondataavailable = (e) => { if (e.data.size) chunks.current.push(e.data); };
      r.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(chunks.current, { type: r.mimeType || mime || "audio/webm" });
        if (!blob.size) { setState("idle"); return; }
        setState("working");
        try {
          const out = await apiTranscribe(blob, `voce.${ext}`, voiceConsent() || !status?.stt.cloud);
          if (out.text.trim()) onText(out.text); else onError("Non ho sentito nulla: riprova parlando più vicino al microfono.");
        } catch (e) {
          onError(e instanceof ApiError || e instanceof Error ? e.message : "Trascrizione non riuscita.");
        } finally { setState("idle"); }
      };
      rec.current = r;
      r.start();
      setState("recording");
    } catch {
      onError("Non ho il permesso di usare il microfono. Consentilo dalle impostazioni del browser e riprova.");
      setState("idle");
    }
  }, [state, onText, onError]);

  useEffect(() => () => { if (rec.current && rec.current.state !== "inactive") rec.current.stop(); }, []);
  return { state, start, stop };
}

// ---------------------------------------------------------------------------------------------- lettura ad alta voce
type Listener = (playingKey: string | null, loadingKey: string | null) => void;
const listeners = new Set<Listener>();
let current: { key: string; audio: HTMLAudioElement | null; url: string | null; cancelled: boolean } | null = null;
let loadingKey: string | null = null;

function emit(): void { listeners.forEach((l) => l(current && current.audio ? current.key : null, loadingKey)); }

export function stopSpeaking(): void {
  if (current) {
    current.cancelled = true;
    current.audio?.pause();
    if (current.url) URL.revokeObjectURL(current.url);
  }
  current = null; loadingKey = null; emit();
}

/** Legge `markdown` ad alta voce. Un solo audio alla volta: una nuova lettura ferma la precedente. Restituisce un messaggio d'errore o null. */
export async function speak(key: string, markdown: string): Promise<string | null> {
  stopSpeaking();
  const status = await loadStatus();
  if (!status?.enabled || !status.tts.available) return "La lettura ad alta voce non è attiva.";
  const text = textForSpeech(markdown, status.limits.max_tts_chars);
  if (!text) return "Non c'è nulla da leggere in questo messaggio.";
  if (!ensureConsent(status.tts.cloud, "Il testo della risposta")) return "Lettura annullata: serve il consenso.";
  const mine = { key, audio: null as HTMLAudioElement | null, url: null as string | null, cancelled: false };
  current = mine; loadingKey = key; emit();
  try {
    const blob = await apiSpeech(text, voiceConsent() || !status.tts.cloud);
    if (mine.cancelled) return null;
    mine.url = URL.createObjectURL(blob);
    mine.audio = new Audio(mine.url);
    mine.audio.onended = () => { if (current === mine) stopSpeaking(); };
    loadingKey = null;
    await mine.audio.play();
    emit();
    return null;
  } catch (e) {
    if (current === mine) { current = null; loadingKey = null; emit(); }
    if (e instanceof DOMException && e.name === "NotAllowedError") return "Il browser ha bloccato la riproduzione automatica: premi «Ascolta» sulla risposta.";
    return e instanceof Error ? e.message : "Lettura non riuscita.";
  }
}

export function useSpeaking(key: string) {
  const [playing, setPlaying] = useState(false);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    const l: Listener = (p, ld) => { setPlaying(p === key); setLoading(ld === key); };
    listeners.add(l);
    return () => { listeners.delete(l); };
  }, [key]);
  return { playing, loading };
}
