"use client";

import React, { useState } from "react";
import { FolderOpen, Loader2, Plus, RotateCw, ScrollText, Trash2, XCircle } from "lucide-react";
import { Button, Card } from "@/components/ui/primitives";
import { useKnowledgeStore } from "@/store/knowledge";
import { canRetry, isActiveStatus, sourceProgress, statusLabel, type KgSource } from "@/lib/knowledge";
import ConfirmDialog from "@/components/projects/ConfirmDialog";
import IndexModal from "./IndexModal";
import DigestModal from "./DigestModal";
import BasePanel from "./BasePanel";

export default function SourcesPanel() {
  const allSources = useKnowledgeStore((s) => s.sources);
  // Studio mostra solo le fonti del workspace: quelle dei documenti caricati si gestiscono da Documenti (Approfondisci).
  const sources = React.useMemo(() => allSources.filter((s) => s.kind === "workspace"), [allSources]);
  const loaded = useKnowledgeStore((s) => s.sourcesLoaded);
  const error = useKnowledgeStore((s) => s.sourcesError);
  const actionError = useKnowledgeStore((s) => s.actionError);
  const busy = useKnowledgeStore((s) => s.busy);
  const { loadSources, cancelSource, deleteSource } = useKnowledgeStore.getState();
  const [modal, setModal] = useState(false);
  const [retry, setRetry] = useState<KgSource | null>(null);
  const [digest, setDigest] = useState<{ path: string | null } | null>(null);
  const [toDelete, setToDelete] = useState<string | null>(null);
  const deleting = sources.find((s) => s.id === toDelete);

  return (
    <div className="space-y-3">
      <BasePanel />
      <details className="rounded-lg border border-white/5 p-3" data-testid="legacy-sources">
      <summary className="cursor-pointer text-xs text-text-secondary">Fonti del grafo indicizzate per cartella (modo precedente)</summary>
      <div className="space-y-3 pt-3">
      <div className="flex items-center justify-between">
        <p className="text-xs text-text-secondary">Le fonti del workspace già nel grafo. Indicizzare costa richieste al modello: si dichiara prima.</p>
        <div className="flex gap-2">
          <Button size="sm" variant="outline" onClick={() => setDigest({ path: null })} title="Riassume i file di una cartella del workspace: stima, consenso e anteprima">
            <ScrollText className="h-3.5 w-3.5" aria-hidden /> Digest
          </Button>
          <Button size="sm" onClick={() => setModal(true)}>
            <Plus className="h-3.5 w-3.5" aria-hidden /> Indicizza
          </Button>
        </div>
      </div>

      {error && <p role="alert" className="text-xs text-status-error">{error}</p>}
      {actionError && <p role="alert" className="text-xs text-status-error">{actionError}</p>}
      {!loaded && <p className="text-xs text-text-muted">Caricamento…</p>}
      {loaded && !error && sources.length === 0 && (
        <Card className="p-6 text-center text-sm text-text-secondary">
          Nessuna fonte nel grafo. Con «Indicizza» scegli un file o una cartella del workspace. I documenti caricati si approfondiscono da Documenti.
        </Card>
      )}

      <ul className="space-y-2">
        {sources.map((s) => {
          const active = isActiveStatus(s.status);
          const Icon = FolderOpen;
          return (
            <li key={s.id}>
              <Card className="space-y-2 p-3">
                <div className="flex items-center gap-2">
                  <Icon className="h-4 w-4 flex-shrink-0 text-text-muted" aria-hidden />
                  <span className="min-w-0 flex-1 truncate text-sm font-medium text-text-primary" title={s.ref}>{s.title}</span>
                  <span className={`text-2xs ${s.status === "ready" ? "text-status-ok" : s.status === "failed" ? "text-status-error" : "text-text-muted"}`}>
                    {statusLabel(s.status)}
                  </span>
                  {active ? (
                    <Button variant="ghost" size="sm" onClick={() => void cancelSource(s.id)} disabled={!!busy[s.id]} aria-label={`Annulla l'indicizzazione di ${s.title}`}>
                      {busy[s.id] ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <XCircle className="h-3.5 w-3.5" />}
                    </Button>
                  ) : (
                    <>
                    {canRetry(s) && (
                      <Button variant="outline" size="sm" onClick={() => setRetry(s)} disabled={!!busy[s.id]} aria-label={`Riprova i segmenti mancanti di ${s.title}`}>
                        <RotateCw className="h-3.5 w-3.5" aria-hidden /> Riprova
                      </Button>
                    )}
                    <Button variant="outline" size="sm" onClick={() => setDigest({ path: s.ref })} aria-label={`Digest di ${s.title}`}>
                      <ScrollText className="h-3.5 w-3.5" aria-hidden /> Digest
                    </Button>
                    <Button variant="danger" size="sm" onClick={() => setToDelete(s.id)} disabled={!!busy[s.id]} aria-label={`Elimina ${s.title} dal grafo`}>
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                    </>
                  )}
                </div>
                {active && (
                  <div className="h-1.5 overflow-hidden rounded-full bg-white/5" role="progressbar" aria-valuenow={sourceProgress(s)} aria-valuemin={0} aria-valuemax={100}>
                    <div className="h-full bg-accent transition-[width] duration-300" style={{ width: `${sourceProgress(s)}%` }} />
                  </div>
                )}
                <p className="text-2xs text-text-muted">
                  {s.entity_count} entità · {s.relation_count} relazioni · {s.llm_calls} richieste ({s.cached_segments} segmenti da cache)
                  {s.segments_failed > 0 && ` · ${s.segments_failed} segmenti falliti`}
                  {s.detail ? ` · ${s.detail}` : ""}
                </p>
              </Card>
            </li>
          );
        })}
      </ul>

      <IndexModal open={modal} onClose={() => setModal(false)} onStarted={() => void loadSources()} />
      <IndexModal
        open={!!retry}
        preset={retry ? { kind: retry.kind, ref: retry.ref, title: retry.title } : null}
        onClose={() => setRetry(null)}
        onStarted={() => void loadSources()}
      />
      <DigestModal open={!!digest} presetPath={digest?.path ?? null} onClose={() => setDigest(null)} />
      <ConfirmDialog
        open={!!deleting}
        title="Eliminare la fonte dal grafo?"
        confirmLabel="Elimina"
        tone="danger"
        onCancel={() => setToDelete(null)}
        onConfirm={() => {
          const id = toDelete;
          setToDelete(null);
          if (id) void deleteSource(id);
        }}
      >
        «{deleting?.title ?? ""}» e il suo contributo al grafo verranno rimossi. Il file originale non viene toccato.
      </ConfirmDialog>
      </div>
      </details>
    </div>
  );
}
