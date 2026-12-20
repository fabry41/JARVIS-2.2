"use client";

import { useEffect, useRef } from "react";
import { speak } from "@/hooks/useVoice";
import { splitReasoning } from "@/lib/reasoning";
import { autoReadEnabled } from "@/lib/voice";
import type { ChatMessage } from "@/types";

/**
 * Lettura automatica: quando una risposta NUOVA è pronta (lo streaming è finito e l'ultimo messaggio è un'altra risposta
 * rispetto a quando si era partiti) e l'opzione è accesa, la si legge. Cambiare chat o caricare una cronologia non legge nulla.
 * Su iPhone il browser può rifiutare l'audio senza un tocco: resta il pulsante «Ascolta» sulla risposta.
 */
export function useAutoRead(isStreaming: boolean, messages: ChatMessage[]): void {
  const lastAtStart = useRef<string | null>(null);
  const waiting = useRef(false);
  const last = messages[messages.length - 1];
  useEffect(() => {
    if (isStreaming) {
      if (!waiting.current) { waiting.current = true; lastAtStart.current = last?.id ?? null; }
      return;
    }
    if (!waiting.current) return;
    if (last && last.role === "assistant" && last.id && last.id !== lastAtStart.current) {
      waiting.current = false;
      if (autoReadEnabled()) {
        const text = splitReasoning(last.content).answer;
        if (text.trim()) void speak(last.id, text);
      }
    }
  }, [isStreaming, last]);
}
