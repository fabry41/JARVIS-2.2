"use client";

import React, { useEffect, useMemo, useState } from "react";
import { Brain, Eye, Plus, Search } from "lucide-react";
import { Button } from "@/components/ui/primitives";
import ConfirmDialog from "@/components/projects/ConfirmDialog";
import { CATEGORY_META, matchesMemoryQuery } from "@/lib/userMemory";
import { useUserMemoryStore } from "@/store/userMemory";
import { USER_MEMORY_CATEGORIES, type UserMemoryCategory, type UserMemoryItem } from "@/types";
import ContextPreviewModal from "./ContextPreviewModal";
import MemoryCard from "./MemoryCard";
import MemoryEditorModal from "./MemoryEditorModal";
import ProposalCard from "./ProposalCard";

export default function MemoryView() {
  const s = useUserMemoryStore();
  const [tab, setTab] = useState<UserMemoryCategory>("profilo");
  const [query, setQuery] = useState("");
  const [editor, setEditor] = useState<{ open: boolean; item: UserMemoryItem | null }>({ open: false, item: null });
  const [toDelete, setToDelete] = useState<UserMemoryItem | null>(null);
  const [preview, setPreview] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    useUserMemoryStore.getState().dismissToast(); // chi apre la vista vede già le proposte
    void useUserMemoryStore.getState().load();
  }, []);

  const active = useMemo(() => s.active.filter((i) => i.category === tab && matchesMemoryQuery(i, query)), [s.active, tab, query]);
  const pending = useMemo(() => s.pending.filter((i) => i.category === tab && matchesMemoryQuery(i, query)), [s.pending, tab, query]);
  const total = s.active.length;
  const meta = CATEGORY_META[tab];

  return (
    <div className="mx-auto flex h-full w-full max-w-3xl flex-col gap-4 overflow-y-auto px-4 py-6 sm:px-6">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-lg font-semibold tracking-tight text-text-primary">
            <Brain className="h-5 w-5 text-accent-hover" /> Memoria JARVIS
          </h1>
          <p className="mt-1 text-sm text-text-secondary">Ciò che JARVIS ricorda di te. Solo le voci attive arrivano al modello.</p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={() => setPreview(true)}>
            <Eye className="h-3.5 w-3.5" /> Anteprima per il modello
          </Button>
          <Button size="sm" onClick={() => setEditor({ open: true, item: null })}>
            <Plus className="h-3.5 w-3.5" /> Aggiungi memoria
          </Button>
        </div>
      </header>

      <div className="flex flex-wrap items-center gap-3">
        <div role="tablist" className="inline-flex rounded-lg border border-border bg-surface-raised p-0.5">
          {USER_MEMORY_CATEGORIES.map((c) => (
            <button
              key={c}
              role="tab"
              aria-selected={tab === c}
              onClick={() => setTab(c)}
              className={
                "flex items-center gap-1.5 rounded-md px-3 py-1.5 text-sm transition-colors " +
                (tab === c ? "bg-accent/15 text-text-primary" : "text-text-muted hover:text-text-primary")
              }
            >
              {CATEGORY_META[c].label}
              <span className="text-xs text-text-muted" data-testid={`count-${c}`}>{s.counts[c].active}</span>
              {s.counts[c].pending > 0 && (
                <span data-testid={`pending-${c}`} className="rounded-full bg-accent px-1.5 text-[10px] font-semibold text-white">
                  {s.counts[c].pending}
                </span>
              )}
            </button>
          ))}
        </div>
        <label className="relative min-w-[10rem] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-text-muted" />
          <input
            type="search"
            aria-label="Cerca nella memoria"
            placeholder="Cerca…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            className="h-9 w-full rounded-lg border border-border bg-surface-overlay pl-8 pr-3 text-sm text-text-primary placeholder:text-text-muted focus:border-accent/70 focus:outline-none focus:ring-2 focus:ring-accent/20"
          />
        </label>
        {s.maxItems > 0 && (
          <span data-testid="usage" className="text-xs text-text-muted">{total} / {s.maxItems} voci</span>
        )}
      </div>

      {notice && (
        <p role="status" className="rounded-lg border border-status-ok/30 bg-status-ok/5 px-3 py-2 text-xs text-text-secondary">{notice}</p>
      )}
      {s.actionError && (
        <p role="alert" className="rounded-lg border border-status-error/30 bg-status-error/5 px-3 py-2 text-xs text-status-error">{s.actionError}</p>
      )}

      {s.loadState === "loading" && <p className="text-sm text-text-muted">Carico la memoria…</p>}
      {s.loadState === "error" && (
        <div role="alert" className="rounded-xl border border-status-error/30 bg-status-error/5 p-4 text-sm text-status-error">
          Non riesco a leggere la memoria: {s.loadError}
          <div className="mt-3">
            <Button size="sm" variant="outline" onClick={() => void s.load()}>Riprova</Button>
          </div>
        </div>
      )}

      {s.loadState === "ready" && (
        <>
          {pending.length > 0 && (
            <section aria-label="Proposte in attesa" className="space-y-2">
              <h2 className="text-xs font-semibold uppercase tracking-wide text-text-muted">Proposte in attesa ({pending.length})</h2>
              <ul className="space-y-2">
                {pending.map((p) => (
                  <ProposalCard
                    key={p.id}
                    item={p}
                    busy={!!s.busy[`approve:${p.id}`] || !!s.busy[`reject:${p.id}`]}
                    onApprove={(i) => void s.approve(i.id)}
                    onReject={(i) => void s.reject(i.id)}
                    onEdit={(i) => setEditor({ open: true, item: i })}
                  />
                ))}
              </ul>
            </section>
          )}
          <section aria-label={meta.label} className="space-y-2">
            <p className="text-xs text-text-muted">{meta.hint}</p>
            {active.length === 0 ? (
              <p data-testid="empty" className="rounded-xl border border-dashed border-border px-4 py-8 text-center text-sm text-text-muted">
                {query.trim() ? "Nessuna voce corrisponde alla ricerca." : meta.empty}
              </p>
            ) : (
              <ul className="space-y-2">
                {active.map((i) => (
                  <MemoryCard
                    key={i.id}
                    item={i}
                    busy={!!s.busy[`update:${i.id}`] || !!s.busy[`delete:${i.id}`]}
                    onEdit={(it) => setEditor({ open: true, item: it })}
                    onDelete={setToDelete}
                  />
                ))}
              </ul>
            )}
          </section>
        </>
      )}

      <MemoryEditorModal
        open={editor.open}
        item={editor.item}
        defaultCategory={tab}
        onClose={() => setEditor({ open: false, item: null })}
        onSaved={(n) => {
          setEditor({ open: false, item: null });
          setNotice(n);
        }}
      />
      <ConfirmDialog
        open={!!toDelete}
        title="Eliminare questa voce?"
        confirmLabel="Elimina"
        tone="danger"
        busy={toDelete ? !!s.busy[`delete:${toDelete.id}`] : false}
        onCancel={() => setToDelete(null)}
        onConfirm={async () => {
          if (toDelete) await s.remove(toDelete.id);
          setToDelete(null);
        }}
      >
        <p data-testid="delete-text">{toDelete?.content}</p>
        <p className="mt-2 text-xs text-text-muted">JARVIS smetterà di usarla e non la riproporrà.</p>
      </ConfirmDialog>
      <ContextPreviewModal open={preview} onClose={() => setPreview(false)} />
    </div>
  );
}
