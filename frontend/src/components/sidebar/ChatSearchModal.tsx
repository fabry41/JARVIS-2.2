"use client";

import React, { useEffect, useRef, useState } from "react";
import { Search, X } from "lucide-react";
import { Modal } from "@/components/ui/primitives";
import ChatSearchResults from "./ChatSearchResults";
import type { ChatSearchHit } from "@/types";

interface Props {
  open: boolean;
  onClose: () => void;
  activeChatId: string | null;
  onOpenHit: (hit: ChatSearchHit) => void;
}

/** Finestra di ricerca nelle chat: abbastanza grande da leggere le anteprime dei messaggi trovati. */
export default function ChatSearchModal({ open, onClose, activeChatId, onOpenHit }: Props) {
  const [query, setQuery] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) { setQuery(""); return; }
    const t = setTimeout(() => inputRef.current?.focus(), 30);
    return () => clearTimeout(t);
  }, [open]);

  return (
    <Modal open={open} onClose={onClose} title="Cerca nelle chat" wide>
      <div className="space-y-3" data-testid="chat-search-modal">
        <div className="relative">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-muted" aria-hidden />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Parole nel titolo o nei messaggi…"
            aria-label="Cerca nelle chat"
            data-testid="chat-search"
            className="w-full rounded-lg border border-border bg-surface-overlay py-2 pl-9 pr-8 text-sm text-text-primary placeholder:text-text-muted focus:border-accent focus:outline-none"
          />
          {query && (
            <button onClick={() => { setQuery(""); inputRef.current?.focus(); }} aria-label="Cancella la ricerca"
              className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-text-muted hover:text-text-primary">
              <X className="h-4 w-4" />
            </button>
          )}
        </div>
        <p className="text-2xs text-text-muted">Non conta maiuscole e accenti; con più parole devono essere tutte nello stesso messaggio.</p>
        <div className="max-h-[60vh] min-h-[8rem] overflow-y-auto">
          {query.trim() ? (
            <ChatSearchResults query={query} activeChatId={activeChatId} onOpen={(h) => { onOpenHit(h); onClose(); }} />
          ) : (
            <p className="px-3 py-8 text-center text-xs text-text-muted">Scrivi almeno due lettere per cercare.</p>
          )}
        </div>
      </div>
    </Modal>
  );
}
