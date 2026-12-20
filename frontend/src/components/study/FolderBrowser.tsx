"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { ChevronLeft, File, Folder, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/primitives";
import { apiBrowse, formatSize, type BrowseListing } from "@/lib/browse";
import { knowledgeErrorMessage } from "@/lib/knowledge";

interface FolderBrowserProps {
  /** Scelta fatta: un file o una cartella. */
  onPick: (path: string, display?: string) => void;
  /** Da dove partire (percorso già scritto). Vuoto = elenco delle cartelle autorizzate. */
  start?: string;
}

/** Esplora le cartelle autorizzate: si entra con un clic, «Scegli questa cartella» o il clic su un file la selezionano. */
export default function FolderBrowser({ onPick, start = "" }: FolderBrowserProps) {
  const [listing, setListing] = useState<BrowseListing | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const initial = useRef(true);

  const go = useCallback(async (path: string) => {
    setLoading(true);
    setError("");
    try {
      setListing(await apiBrowse(path));
    } catch (err) {
      if (path && initial.current) {            // percorso di partenza non valido (scritto a mano o rimasto): si riparte dalle radici
        initial.current = false;
        try {
          setListing(await apiBrowse(""));
          return;
        } catch (err2) {
          setError(knowledgeErrorMessage(err2));
          return;
        }
      }
      setError(knowledgeErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void go(start).then(() => { initial.current = false; });
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="space-y-2 rounded-lg border border-border bg-surface-overlay p-2 text-xs" data-testid="folder-browser">
      <div className="flex items-center gap-2">
        {listing && !listing.is_root && (
          <Button variant="ghost" size="sm" onClick={() => void go(listing.parent ?? "")} aria-label="Cartella superiore">
            <ChevronLeft className="h-3.5 w-3.5" aria-hidden />
          </Button>
        )}
        <span className="min-w-0 flex-1 truncate text-text-secondary" title={listing?.display || listing?.path} data-testid="browser-path">
          {listing ? (listing.is_root ? "Cartelle autorizzate" : listing.display || listing.path) : "…"}
        </span>
        {loading && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
        {listing && !listing.is_root && (
          <Button size="sm" onClick={() => onPick(listing.path, listing.display || undefined)}>Scegli questa cartella</Button>
        )}
      </div>
      {error && <p role="alert" className="text-status-error">{error}</p>}
      {listing && listing.entries.length === 0 && !error && (
        <p className="px-1 py-3 text-center text-text-muted">
          {listing.is_root ? "Nessuna cartella autorizzata: aggiungila da Progetti → Cartelle autorizzate." : "Cartella vuota."}
        </p>
      )}
      <ul className="max-h-56 overflow-y-auto">
        {listing?.entries.map((e) => (
          <li key={e.path}>
            <button
              data-testid={`browse-${e.kind}`}
              className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-40"
              disabled={e.kind === "file" && !e.indexable}
              title={e.kind === "file" && !e.indexable ? "Tipo di file non supportato o troppo grande" : e.display || e.path}
              onClick={() => (e.kind === "dir" ? void go(e.path) : onPick(e.path, e.display || undefined))}
            >
              {e.kind === "dir" ? <Folder className="h-3.5 w-3.5 flex-shrink-0 text-accent-hover" aria-hidden /> : <File className="h-3.5 w-3.5 flex-shrink-0 text-text-muted" aria-hidden />}
              <span className="min-w-0 flex-1 truncate text-text-primary">{e.name}</span>
              {e.kind === "file" && <span className="text-2xs text-text-muted">{formatSize(e.size)}</span>}
            </button>
          </li>
        ))}
      </ul>
      {listing?.truncated && <p className="text-2xs text-text-muted">Elenco parziale: troppe voci, entra in una sottocartella.</p>}
    </div>
  );
}
