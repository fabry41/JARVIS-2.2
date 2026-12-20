"use client";

import React, { useCallback, useState } from "react";
import { Loader2, Mic, Square, Volume2, VolumeX } from "lucide-react";
import { cn } from "@/lib/utils";
import { useAudioStatus, useMic, useSpeaking, speak, stopSpeaking } from "@/hooks/useVoice";
import { appendTranscript, autoReadEnabled, setAutoRead } from "@/lib/voice";

const BTN = "mb-0.5 flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-xl text-text-muted transition-[transform,background-color,color] duration-150 ease-out-strong hover:bg-white/5 hover:text-text-secondary active:scale-90 disabled:opacity-40";

/** Microfono e «leggi le risposte» del composer. Il testo trascritto finisce nella casella: l'invio resta all'utente. */
export function ComposerVoice({ value, setValue, disabled }: { value: string; setValue: (v: string) => void; disabled?: boolean }) {
  const { canListen, canSpeak } = useAudioStatus();
  const [error, setError] = useState<string | null>(null);
  const [auto, setAuto] = useState(autoReadEnabled);
  const onText = useCallback((t: string) => { setError(null); setValue(appendTranscript(value, t)); }, [value, setValue]);
  const mic = useMic(onText, setError);
  if (!canListen && !canSpeak) return null;
  return (
    <>
      {canListen && (
        <button type="button" data-testid="mic-button" disabled={disabled || mic.state === "working"} aria-pressed={mic.state === "recording"}
          aria-label={mic.state === "recording" ? "Ferma la registrazione" : "Parla"} title={mic.state === "recording" ? "Ferma e trascrivi" : "Parla invece di scrivere"}
          onClick={() => (mic.state === "recording" ? mic.stop() : void mic.start())}
          className={cn(BTN, mic.state === "recording" && "animate-pulse bg-status-error/15 text-status-error")}>
          {mic.state === "working" ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : mic.state === "recording" ? <Square className="h-3.5 w-3.5 fill-current" aria-hidden /> : <Mic className="h-4 w-4" aria-hidden />}
        </button>
      )}
      {canSpeak && (
        <button type="button" data-testid="autoread-toggle" aria-pressed={auto} aria-label="Leggi automaticamente le risposte"
          title={auto ? "Lettura automatica attiva" : "Lettura automatica spenta"}
          onClick={() => { const v = !auto; setAuto(v); setAutoRead(v); if (!v) stopSpeaking(); }}
          className={cn(BTN, auto && "bg-accent/15 text-accent")}>
          {auto ? <Volume2 className="h-4 w-4" aria-hidden /> : <VolumeX className="h-4 w-4" aria-hidden />}
        </button>
      )}
      {error && <p role="alert" data-testid="voice-error" className="basis-full px-1 text-xs text-status-warn">{error}</p>}
    </>
  );
}

/** «Ascolta» su una risposta: legge il testo pulito ad alta voce; ripremuto, si ferma. */
export function SpeakButton({ id, text, className }: { id: string; text: string; className: string }) {
  const { canSpeak } = useAudioStatus();
  const { playing, loading } = useSpeaking(id);
  const [error, setError] = useState<string | null>(null);
  if (!canSpeak || !text.trim()) return null;
  return (
    <>
      <button type="button" data-testid="speak-button" className={className} title={playing ? "Ferma la lettura" : "Ascolta"} aria-label={playing ? "Ferma la lettura" : "Ascolta la risposta"}
        onClick={async () => { if (playing || loading) { stopSpeaking(); return; } setError(await speak(id, text)); }}>
        {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : playing ? <Square className="h-3.5 w-3.5 fill-current" aria-hidden /> : <Volume2 className="h-3.5 w-3.5" aria-hidden />}
      </button>
      {error && <span role="alert" className="text-2xs text-status-warn">{error}</span>}
    </>
  );
}
