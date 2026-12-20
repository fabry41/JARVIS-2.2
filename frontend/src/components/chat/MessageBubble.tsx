"use client";

import React, { useState, useCallback, useMemo } from "react";
import { Copy, Check, RotateCcw, Pencil } from "lucide-react";
import { cn } from "@/lib/utils";
import { SpeakButton } from "./VoiceControls";
import MarkdownRenderer from "./MarkdownRenderer";
import { ThinkingOrb } from "./ThinkingOrb";
import ReasoningBlock from "./ReasoningBlock";
import { SourcesFooter, consultedNumbers } from "./SourceBadge";
import Lightbox from "@/components/ui/Lightbox";
import { splitReasoning } from "@/lib/reasoning";
import { citedNumbers } from "@/lib/sources";
import { engineBadge, routeLabel, transparencyLabels } from "@/lib/route";
import { copyText } from "@/lib/clipboard";
import type { ChatMessage, StreamingMessage } from "@/types";

interface MessageBubbleProps {
  message: ChatMessage | StreamingMessage;
  onRegenerate?: () => void;
  onEdit?: (newContent: string) => void;
  isLast?: boolean;
}

const ACTION_BTN =
  "flex items-center gap-1 rounded-md p-1.5 text-2xs text-text-muted " +
  "transition-[transform,background-color,color] duration-150 ease-out-strong " +
  "hover:bg-white/5 hover:text-text-primary active:scale-90";

export default function MessageBubble({
  message,
  onRegenerate,
  onEdit,
  isLast = false,
}: MessageBubbleProps) {
  const [copied, setCopied] = useState(false);
  const [editing, setEditing] = useState(false);
  const [editValue, setEditValue] = useState(message.content);
  const [zoomed, setZoomed] = useState<number | null>(null); // indice dell'immagine aperta nella lightbox

  const isUser = message.role === "user";
  const isStreaming = "isStreaming" in message && message.isStreaming;

  // Ragionamento e risposta: quello arrivato come evento a parte (message.reasoning) più eventuali tag <think>
  // rimasti nel testo (messaggi salvati in passato). Alla risposta si copia/mostra solo la parte pulita.
  const split = useMemo(() => (isUser ? null : splitReasoning(message.content)), [isUser, message.content]);
  const answerText = split ? split.answer : message.content;
  const reasoningText = [("reasoning" in message && message.reasoning) || "", split?.reasoning ?? ""]
    .filter(Boolean)
    .join("\n\n");
  const sources = ("sources" in message && message.sources) || null;
  const cited = useMemo(
    () => (isUser || isStreaming ? [] : citedNumbers(answerText, sources)),
    [isUser, isStreaming, answerText, sources]
  );
  const thinkingNow = !!isStreaming && !answerText.trim();
  const images = (isUser && "images" in message && message.images) || [];
  const route = (!isUser && "route" in message && message.route) || null;

  const handleCopy = useCallback(async () => {
    if (!(await copyText(answerText))) return;
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  }, [answerText]);

  const handleEditConfirm = useCallback(() => {
    if (editValue.trim() && onEdit) {
      onEdit(editValue.trim());
    }
    setEditing(false);
  }, [editValue, onEdit]);

  const handleEditKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        handleEditConfirm();
      }
      if (e.key === "Escape") {
        setEditing(false);
        setEditValue(message.content);
      }
    },
    [handleEditConfirm, message.content]
  );

  return (
    <div
      className={cn(
        "group flex w-full gap-3 px-4 py-4",
        // Solo i messaggi dell'utente entrano con dissolvenza. Quelli dell'IA nascono dal messaggio in streaming:
        // quando questo diventa definitivo non deve lampeggiare.
        isUser ? "animate-fade-in justify-end" : "justify-start"
      )}
    >
      {/* Avatar: l'IA è la sfera (attiva mentre scrive). L'utente non ha avatar: la bolla a destra basta. */}
      {!isUser && (
        <div className="mt-0.5 flex-shrink-0">
          <ThinkingOrb size="sm" active={isStreaming} />
        </div>
      )}

      {/* Contenuto */}
      <div
        className={cn(
          "flex min-w-0 flex-col gap-1.5",
          isUser ? (editing ? "w-full max-w-full items-stretch" : "max-w-[85%] items-end") : "w-full items-start"
        )}
      >
        {editing && isUser ? (
          // Modalità modifica
          <div className="flex w-full flex-col gap-2">
            <textarea
              value={editValue}
              onChange={(e) => setEditValue(e.target.value)}
              onKeyDown={handleEditKeyDown}
              autoFocus
              rows={Math.min(14, Math.max(3, editValue.split("\n").length + Math.floor(editValue.length / 90)))}
              data-testid="edit-textarea"
              className="w-full min-w-[240px] resize-y rounded-xl border border-accent/50 bg-surface-overlay px-3.5 py-2.5 text-[0.9375rem] text-text-primary focus:outline-none focus:ring-2 focus:ring-accent/20"
            />
            <div className="flex justify-end gap-2">
              <button
                onClick={() => { setEditing(false); setEditValue(message.content); }}
                className="rounded-lg px-2.5 py-1 text-xs text-text-muted transition-colors duration-150 hover:bg-white/5 hover:text-text-secondary"
              >
                Annulla
              </button>
              <button
                onClick={handleEditConfirm}
                className="rounded-lg bg-accent px-3 py-1 text-xs font-medium text-white shadow-inset-hi transition-[transform,background-color] duration-150 ease-out-strong hover:bg-accent-hover active:scale-[0.97]"
              >
                Invia
              </button>
            </div>
          </div>
        ) : isUser ? (
          <div className="rounded-2xl rounded-br-md border border-accent/25 bg-accent/15 px-4 py-2.5 text-[0.9375rem] leading-relaxed text-text-primary">
            {images.length > 0 && (
              <ul className="mb-2 flex flex-wrap justify-end gap-1.5" aria-label="Immagini inviate">
                {images.map((src, i) => (
                  <li key={i} className="list-none">
                    <button
                      type="button"
                      onClick={() => setZoomed(i)}
                      aria-label={`Ingrandisci l'immagine ${i + 1} di ${images.length}`}
                      className="block overflow-hidden rounded-xl border border-white/10 transition-transform duration-150 ease-out-strong hover:scale-[1.03] active:scale-95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-hover/60"
                    >
                      {/* eslint-disable-next-line @next/next/no-img-element -- data-URI */}
                      <img src={src} alt={`Immagine ${i + 1}`} className="h-24 w-24 object-cover sm:h-28 sm:w-28" draggable={false} />
                    </button>
                  </li>
                ))}
              </ul>
            )}
            <p className="whitespace-pre-wrap break-words">{message.content}</p>
          </div>
        ) : (
          // Risposta dell'IA: niente riquadro, solo testo ben impaginato (come i migliori chat UI).
          <>
            {reasoningText && <ReasoningBlock text={reasoningText} thinking={thinkingNow} />}
            {(answerText || !reasoningText) && (
              <MarkdownRenderer
                content={answerText}
                isStreaming={isStreaming}
                className="w-full min-w-0"
                sources={sources}
              />
            )}
            {sources && cited.length > 0 && <SourcesFooter sources={sources} cited={cited} />}
            {/* Il modello non ha scritto [N]: si elencano comunque le pagine consultate, così si vede da dove viene. */}
            {sources && sources.length > 0 && cited.length === 0 && !isStreaming && (
              <SourcesFooter sources={sources} cited={consultedNumbers(sources)} title="Pagine consultate" />
            )}
          </>
        )}

        {zoomed !== null && images[zoomed] && (
          <Lightbox
            src={images[zoomed]}
            alt={`Immagine ${zoomed + 1}`}
            caption={images.length > 1 ? `Immagine ${zoomed + 1} di ${images.length}` : undefined}
            onClose={() => setZoomed(null)}
          />
        )}

        {/* Action bar — visibile su hover, sull'ultimo messaggio e sempre sui dispositivi touch */}
        {!editing && !isStreaming && (
          <div
            className={cn(
              "flex items-center gap-0.5 transition-opacity duration-200 ease-out-strong",
              isLast
                ? "opacity-100"
                : "opacity-0 group-hover:opacity-100 focus-within:opacity-100 [@media(hover:none)]:opacity-100"
            )}
          >
            {/* Copia */}
            <button
              onClick={handleCopy}
              className={ACTION_BTN}
              title="Copia"
              aria-label="Copia"
            >
              {copied ? (
                <Check className="h-3.5 w-3.5 animate-pop-in text-status-ok" />
              ) : (
                <Copy className="h-3.5 w-3.5" />
              )}
            </button>

            {/* Ascolta (solo risposte con un id: quelle in arrivo non si leggono) */}
            {!isUser && "id" in message && message.id && <SpeakButton id={message.id} text={answerText} className={ACTION_BTN} />}

            {/* Modifica (solo messaggi utente) */}
            {isUser && onEdit && (
              <button
                onClick={() => setEditing(true)}
                className={ACTION_BTN}
                title="Modifica"
                aria-label="Modifica"
              >
                <Pencil className="h-3.5 w-3.5" />
              </button>
            )}

            {/* Rigenera (solo ultimo messaggio assistente) */}
            {!isUser && isLast && onRegenerate && (
              <button
                onClick={onRegenerate}
                className={ACTION_BTN}
                title="Rigenera risposta"
                aria-label="Rigenera risposta"
              >
                <RotateCcw className="h-3.5 w-3.5" />
              </button>
            )}

            {/* Rotta scelta per questa risposta: «Rotta: Grafo+Agente · auto» */}
            {route && (
              <span
                className="ml-1.5 select-none truncate text-2xs text-text-muted"
                title="Come ha risposto JARVIS: scelta automatica del router o rotta manuale dal composer"
              >
                {routeLabel(route)}
              </span>
            )}
            {route &&
              (() => {
                const badge = engineBadge(route);
                return badge ? (
                  <span
                    data-testid="engine-badge"
                    data-fallback={badge.fallback ? "true" : "false"}
                    title={badge.title}
                    className={cn(
                      "ml-1.5 select-none truncate rounded-full border px-1.5 py-0.5 text-2xs",
                      badge.fallback ? "border-status-warn/30 text-status-warn" : "border-white/10 text-text-muted"
                    )}
                  >
                    {badge.text}
                  </span>
                ) : null;
              })()}
            {route &&
              transparencyLabels(route).map((t) => (
                <span
                  key={t}
                  data-testid="transparency"
                  className="ml-1.5 select-none truncate rounded-full border border-white/10 px-1.5 py-0.5 text-2xs text-text-muted"
                >
                  {t}
                </span>
              ))}
          </div>
        )}
      </div>
    </div>
  );
}
