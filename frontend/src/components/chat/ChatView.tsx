"use client";

import React, { useEffect, useRef, useCallback, useState } from "react";
import { cn } from "@/lib/utils";
import { useFocusStore } from "@/store/focus";
import { AudioWaveform, Bug, Code2, FileText } from "lucide-react";
import { MotionConfig, motion } from "framer-motion";
import { useJarvisStore } from "@/store";
import { useAgentStore } from "@/store/agent";
import { liveText } from "@/lib/agui";
import { useAutoRead } from "@/hooks/useAutoRead";
import AgentRunPanel from "./agent/AgentRunPanel";
import { useChat } from "@/hooks/useChat";
import MessageBubble from "./MessageBubble";
import ChatInput from "./ChatInput";
import DocsNotice from "./DocsNotice";
import { ThinkingIndicator, ThinkingOrb } from "./ThinkingOrb";
import type { ChatMessage } from "@/types";

// Entro questa distanza (px) dal fondo la chat "segue" i nuovi messaggi; più in alto l'utente sta leggendo.
const NEAR_BOTTOM_PX = 120;

const EASE_OUT: [number, number, number, number] = [0.23, 1, 0.32, 1];

const SUGGESTIONS: { text: string; icon: React.ElementType }[] = [
  { text: "Spiegami come funziona la FFT", icon: AudioWaveform },
  { text: "Scrivi un algoritmo di ordinamento in Python", icon: Code2 },
  { text: "Riassumi i concetti chiave di un documento", icon: FileText },
  { text: "Aiutami a debuggare questo codice", icon: Bug },
];

export default function ChatView() {
  const messages = useJarvisStore((s) => s.messages);
  const streamingMessage = useJarvisStore((s) => s.streamingMessage);
  const isStreaming = useJarvisStore((s) => s.isStreaming);
  const activeChatId = useJarvisStore((s) => s.activeChatId);
  const restoringChat = useJarvisStore((s) => s.restoringChat);
  const agentRun = useAgentStore((s) => s.run);
  const agentRoute = useAgentStore((s) => s.route);
  const { sendMessage, stopStreaming, restartFrom } = useChat();
  // L'esecuzione dell'agente si mostra solo nella sua chat (o mentre la chat nuova non ha ancora un id).
  const showAgent = !!agentRun && (!activeChatId || !agentRun.chatId || agentRun.chatId === activeChatId);
  const agentMode = isStreaming && agentRoute?.stream === "agui";
  const agentLive = showAgent ? liveText(agentRun) : "";
  useAutoRead(isStreaming, messages);
  const scrollerRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);

  // Scorre SOLO il contenitore dei messaggi. scrollIntoView() faceva scorrere anche i contenitori
  // overflow-hidden sopra (shell e header): la pagina saliva e restava visibile solo la casella di input.
  const scrollToBottom = useCallback(() => {
    requestAnimationFrame(() => {
      const el = scrollerRef.current;
      // Se nel frattempo l'utente è risalito a leggere, la sua scelta vince sullo scorrimento programmato.
      if (el && stickRef.current) el.scrollTop = el.scrollHeight;
    });
  }, []);

  const handleScroll = useCallback(() => {
    const el = scrollerRef.current;
    if (!el) return;
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
  }, []);

  // Cambio di chat: si riparte dal fondo.
  useEffect(() => {
    stickRef.current = true;
  }, [activeChatId]);

  // Apertura da una ricerca: si porta in vista il messaggio trovato e lo si evidenzia per qualche secondo.
  const focusMessageId = useFocusStore((s) => s.messageId);
  const [highlightId, setHighlightId] = useState<string | null>(null);
  const hlTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    if (!focusMessageId || restoringChat) return;
    const scroller = scrollerRef.current;
    if (!scroller || !messages.some((m) => m.id === focusMessageId)) return;
    const el = scroller.querySelector<HTMLElement>(`[data-message-id="${CSS.escape(focusMessageId)}"]`);
    if (!el) return;
    stickRef.current = false;
    const top = el.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
    scroller.scrollTop = Math.max(0, top - 24);
    setHighlightId(focusMessageId);
    useFocusStore.getState().clear();
    if (hlTimer.current) clearTimeout(hlTimer.current);
    hlTimer.current = setTimeout(() => setHighlightId(null), 2800);
  }, [focusMessageId, messages, restoringChat]);

  // Nuovi messaggi o testo in streaming: si segue il fondo solo se l'utente è già lì.
  useEffect(() => {
    if (stickRef.current) scrollToBottom();
  }, [messages.length, streamingMessage?.content, agentLive, agentRun?.actions.length, agentRun?.status, isStreaming, restoringChat, scrollToBottom]);

  // Quando l'utente invia un messaggio si torna sempre in fondo, anche se stava leggendo più su.
  const lastRole = messages[messages.length - 1]?.role;
  useEffect(() => {
    if (lastRole === "user") {
      stickRef.current = true;
      scrollToBottom();
    }
  }, [messages.length, lastRole, scrollToBottom]);

  // Rigenera/modifica: si riparte dal messaggio dell'utente (la cronologia viene tagliata lì), non si accoda un secondo invio.
  const handleRegenerate = useCallback(() => {
    const idx = messages.map((m) => m.role).lastIndexOf("user");
    if (idx >= 0) void restartFrom(idx);
  }, [messages, restartFrom]);

  const handleEdit = useCallback(
    (index: number, newContent: string) => {
      void restartFrom(index, newContent);
    },
    [restartFrom]
  );

  const isEmpty = messages.length === 0 && !streamingMessage && !isStreaming;

  return (
    // reducedMotion="user": chi ha "riduci movimento" attivo nel sistema non vede spostamenti animati.
    <MotionConfig reducedMotion="user">
      <div className="flex h-full min-h-0 flex-col">
        {/* Area messaggi con larghezza massima centrata */}
        <div ref={scrollerRef} onScroll={handleScroll} className="min-h-0 flex-1 overflow-y-auto">
          {isEmpty && restoringChat ? (
            <div className="flex h-full flex-col items-center justify-center gap-4 text-sm text-text-muted">
              <ThinkingOrb size="md" active />
              Carico la conversazione…
            </div>
          ) : isEmpty ? (
            <div className="flex h-full flex-col items-center justify-center gap-6 px-6 text-center">
              <motion.div
                initial={{ opacity: 0, scale: 0.9 }}
                animate={{ opacity: 1, scale: 1 }}
                transition={{ duration: 0.5, ease: EASE_OUT }}
              >
                <ThinkingOrb size="lg" active />
              </motion.div>
              <motion.div
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: 0.4, delay: 0.08, ease: EASE_OUT }}
              >
                <h2 className="bg-gradient-to-b from-white to-zinc-400 bg-clip-text text-2xl font-semibold tracking-tight text-transparent">
                  {activeChatId ? "Nessun messaggio" : "Nuova conversazione"}
                </h2>
                <p className="mx-auto mt-2 max-w-xs text-sm text-text-secondary">
                  Scrivi un messaggio per iniziare a parlare con JARVIS.
                </p>
              </motion.div>
              <div className="grid w-full max-w-md grid-cols-1 gap-2 sm:grid-cols-2">
                {SUGGESTIONS.map(({ text, icon: Icon }, i) => (
                  <motion.button
                    key={text}
                    onClick={() => sendMessage(text)}
                    initial={{ opacity: 0, y: 10 }}
                    animate={{ opacity: 1, y: 0 }}
                    transition={{ duration: 0.35, delay: 0.16 + i * 0.05, ease: EASE_OUT }}
                    whileTap={{ scale: 0.98 }}
                    className="group flex items-start gap-2.5 rounded-xl border border-border bg-surface-raised px-3.5 py-3 text-left text-xs leading-snug text-text-secondary transition-[background-color,border-color,color] duration-150 ease-out-strong hover:border-border-strong hover:bg-surface-overlay hover:text-text-primary"
                  >
                    <Icon className="mt-px h-4 w-4 flex-shrink-0 text-text-muted transition-colors duration-150 group-hover:text-accent-hover" />
                    <span>{text}</span>
                  </motion.button>
                ))}
              </div>
            </div>
          ) : (
            /* Contenitore messaggi con max-width per non essere troppo largo */
            <div className="mx-auto w-full max-w-3xl pb-6 pt-2">
              {messages.map((msg, idx) => (
                <React.Fragment key={msg.id}>
                <div
                  data-message-id={msg.id}
                  className={cn("rounded-xl transition-colors duration-700", highlightId === msg.id && "bg-accent/10 ring-1 ring-accent/40")}
                >
                <MessageBubble
                  message={msg}
                  isLast={idx === messages.length - 1 && !streamingMessage && !isStreaming}
                  onRegenerate={
                    idx === messages.length - 1 &&
                    msg.role === "assistant" &&
                    !isStreaming
                      ? handleRegenerate
                      : undefined
                  }
                  onEdit={
                    msg.role === "user" && !isStreaming
                      ? (newContent) => handleEdit(idx, newContent)
                      : undefined
                  }
                />
                {msg.agent && <AgentRunPanel run={msg.agent.run} replay />}
                </div>
                </React.Fragment>
              ))}

              {/* Thinking Orb: streaming attivo ma ancora nessun chunk */}
              {isStreaming && !streamingMessage && !agentMode && <ThinkingIndicator />}

              {/* Messaggio streaming in arrivo */}
              {streamingMessage && (
                <MessageBubble message={streamingMessage} isLast />
              )}

              {/* Agente: testo in arrivo (provvisorio) e pannello con stato, azioni, approvazioni ed errori */}
              {agentLive && <MessageBubble message={{ role: "assistant", content: agentLive, isStreaming: true }} isLast />}
              {showAgent && <AgentRunPanel run={agentRun} />}
            </div>
          )}
        </div>

        {/* Dissolvenza sul bordo inferiore: i messaggi scorrono "sotto" il composer senza taglio netto */}
        <div
          aria-hidden
          className="pointer-events-none relative z-10 -mt-6 h-6 flex-shrink-0 bg-gradient-to-t from-surface to-transparent"
        />

        {/* Input area con max-width allineata ai messaggi */}
        <div className="mx-auto w-full max-w-3xl flex-shrink-0">
          <DocsNotice />
          <ChatInput onSend={sendMessage} onStop={stopStreaming} />
        </div>
      </div>
    </MotionConfig>
  );
}
