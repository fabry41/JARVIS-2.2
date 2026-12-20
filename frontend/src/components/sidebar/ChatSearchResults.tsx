"use client";

import React, { useEffect, useRef, useState } from "react";
import { Pin } from "lucide-react";
import { apiSearchChats } from "@/lib/api";
import { highlightParts, isSearchActive } from "@/lib/chatSearch";
import { cn, truncate } from "@/lib/utils";
import type { ChatSearchHit } from "@/types";

export const SEARCH_DEBOUNCE_MS = 250;

function Highlighted({ text, query }: { text: string; query: string }) {
  return (
    <>
      {highlightParts(text, query).map((p, i) =>
        p.match ? (
          <mark key={i} className="rounded-sm bg-accent/25 px-0.5 text-text-primary">{p.text}</mark>
        ) : (
          <React.Fragment key={i}>{p.text}</React.Fragment>
        )
      )}
    </>
  );
}

interface Props {
  query: string;
  activeChatId: string | null;
  onOpen: (hit: ChatSearchHit) => void;
}

/** Risultati della ricerca nelle chat (titoli e messaggi): sostituiscono l'elenco finché c'è una ricerca valida. */
export default function ChatSearchResults({ query, activeChatId, onOpen }: Props) {
  const [hits, setHits] = useState<ChatSearchHit[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const seq = useRef(0);

  useEffect(() => {
    if (!isSearchActive(query)) {
      setHits(null);
      setError(null);
      return;
    }
    const mine = ++seq.current;
    const ctrl = new AbortController();
    const timer = setTimeout(() => {
      apiSearchChats(query.trim(), ctrl.signal)
        .then((r) => {
          if (seq.current !== mine) return;
          setHits(r);
          setError(null);
        })
        .catch((e: unknown) => {
          if (seq.current !== mine || (e instanceof DOMException && e.name === "AbortError")) return;
          setError("Ricerca non riuscita. Riprova.");
        });
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [query]);

  if (error) return <p role="alert" className="px-3 py-6 text-center text-xs text-status-error">{error}</p>;
  if (hits === null) return <p className="px-3 py-6 text-center text-xs text-text-muted">Cerco…</p>;
  if (hits.length === 0) return <p className="px-3 py-6 text-center text-xs text-text-muted" data-testid="search-empty">Nessuna chat contiene «{query.trim()}».</p>;
  return (
    <div data-testid="search-results">
      <p className="mb-1 px-3 text-2xs font-medium uppercase tracking-wider text-text-muted">
        {hits.length} chat trovat{hits.length === 1 ? "a" : "e"}
      </p>
      {hits.map((h) => (
        <button
          key={h.id}
          onClick={() => onOpen(h)}
          data-testid="search-hit"
          className={cn(
            "flex w-full flex-col gap-0.5 rounded-lg px-3 py-2 text-left transition-colors duration-150 hover:bg-white/5",
            activeChatId === h.id ? "bg-white/[0.06] text-text-primary" : "text-text-secondary"
          )}
        >
          <span className="flex items-center text-sm leading-snug">
            {h.is_pinned && <Pin className="mr-1.5 h-2.5 w-2.5 flex-shrink-0 text-accent-hover" />}
            <span className="truncate"><Highlighted text={truncate(h.title, 40)} query={query} /></span>
            {h.match_count > 1 && <span className="ml-auto pl-2 text-2xs text-text-muted">{h.match_count} messaggi</span>}
          </span>
          {h.snippet && (
            <span className="line-clamp-3 text-xs text-text-muted">
              <span className="text-text-secondary">{h.snippet_role === "user" ? "Tu: " : "JARVIS: "}</span>
              <Highlighted text={h.snippet} query={query} />
            </span>
          )}
        </button>
      ))}
    </div>
  );
}
