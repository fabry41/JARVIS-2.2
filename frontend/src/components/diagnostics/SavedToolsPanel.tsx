"use client";

import React, { useCallback, useEffect, useState } from "react";
import { ChevronDown, ChevronRight, Loader2, Power, Trash2 } from "lucide-react";
import { Button, Card, SectionLabel } from "@/components/ui/primitives";
import { apiSavedToolDelete, apiSavedToolEnable, apiSavedTools, apiSavedToolsDisableAll, type SavedToolInfo } from "@/lib/api";
import { cn } from "@/lib/utils";

export const KIND_LABEL: Record<SavedToolInfo["kind"], string> = {
  sandbox: "Script sandbox",
  host: "Comando Windows",
  recipe: "Ricetta",
};

/** Impostazioni → Strumenti salvati: quelli che l'agente ha proposto e tu hai approvato. Qui si leggono, spengono o eliminano. */
export default function SavedToolsPanel() {
  const [tools, setTools] = useState<SavedToolInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      setTools((await apiSavedTools()).tools);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Non riesco a leggere gli strumenti salvati.");
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const run = async (key: string, fn: () => Promise<unknown>) => {
    setBusy(key);
    try { await fn(); } catch (err) { setError(err instanceof Error ? err.message : "Operazione non riuscita."); }
    await refresh();
    setBusy(null);
  };

  const remove = (t: SavedToolInfo) => {
    if (typeof window !== "undefined" && !window.confirm(`Eliminare lo strumento «${t.name}»?`)) return;
    void run(t.id, () => apiSavedToolDelete(t.id));
  };

  const anyEnabled = !!tools?.some((t) => t.enabled);
  return (
    <Card className="flex flex-col gap-3 p-5" data-testid="saved-tools-panel">
      <div className="flex items-center justify-between gap-2">
        <SectionLabel>Strumenti salvati</SectionLabel>
        {anyEnabled && (
          <Button variant="ghost" size="sm" onClick={() => void run("all", apiSavedToolsDisableAll)} disabled={busy !== null} data-testid="saved-disable-all">
            Disattiva tutti
          </Button>
        )}
      </div>
      <p className="text-sm text-text-secondary">
        L&apos;agente può proporti di salvare uno script o un comando che ha funzionato, oppure una ricetta di prompt: lo salva solo se approvi.
        Quando lo riusa passa dagli stessi controlli e dalle stesse conferme di un comando nuovo.
      </p>
      {error && <p className="text-sm text-status-error" role="alert">{error}</p>}
      {tools === null && !error && <Loader2 className="h-4 w-4 animate-spin text-text-muted" aria-label="Carico" />}
      {tools?.length === 0 && <p className="text-sm text-text-muted" data-testid="saved-empty">Nessuno strumento salvato per ora.</p>}
      <ul className="flex flex-col gap-2">
        {tools?.map((t) => (
          <li key={t.id} className={cn("rounded-lg border border-white/10 p-3", !t.enabled && "opacity-60")} data-testid="saved-tool">
            <div className="flex items-start gap-2">
              <button type="button" className="mt-0.5 text-text-muted" aria-label={open === t.id ? "Nascondi contenuto" : "Mostra contenuto"} onClick={() => setOpen(open === t.id ? null : t.id)}>
                {open === t.id ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
              </button>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-sm text-text-primary">{t.name}</span>
                  <span className="rounded bg-white/10 px-1.5 py-px text-2xs uppercase text-text-secondary">{KIND_LABEL[t.kind]}{t.language ? ` · ${t.language}` : ""}</span>
                  {!t.enabled && <span className="text-2xs text-status-warn">Disattivato</span>}
                </div>
                <p className="mt-0.5 text-sm text-text-secondary">{t.description}</p>
                <p className="mt-0.5 text-2xs text-text-muted">Usato {t.use_count} {t.use_count === 1 ? "volta" : "volte"}</p>
              </div>
              <div className="flex flex-shrink-0 gap-1">
                <Button variant="ghost" size="sm" aria-label={t.enabled ? `Disattiva ${t.name}` : `Attiva ${t.name}`} disabled={busy !== null} onClick={() => void run(t.id, () => apiSavedToolEnable(t.id, !t.enabled))} data-testid="saved-toggle">
                  <Power className="h-4 w-4" />
                </Button>
                <Button variant="ghost" size="sm" aria-label={`Elimina ${t.name}`} disabled={busy !== null} onClick={() => remove(t)} data-testid="saved-delete">
                  <Trash2 className="h-4 w-4" />
                </Button>
              </div>
            </div>
            {open === t.id && (
              <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md bg-black/30 p-3 text-xs text-text-secondary" data-testid="saved-body">{t.body}</pre>
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}
