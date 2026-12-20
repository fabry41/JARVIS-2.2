"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Database, Layers, Loader2, Map as MapIcon, RefreshCw, ScrollText, Trash2 } from "lucide-react";
import { Button, Input, Modal, modalFooterClass } from "@/components/ui/primitives";
import LayerBadges from "@/components/documents/LayerBadges";
import EnrichModal from "@/components/documents/EnrichModal";
import MapModal from "@/components/documents/MapModal";
import DigestModal from "./DigestModal";
import FolderBrowser from "./FolderBrowser";
import { useJarvisStore } from "@/store";
import { useLayers } from "@/hooks/useLayers";
import { useDigestDocs } from "@/hooks/useDigestDocs";
import { apiDeleteMap, apiGetMap, layerStatus, LAYER_IDS, type LayerId, type LayerStatus } from "@/lib/layers";
import { knowledgeErrorMessage } from "@/lib/knowledge";
import { formatSize } from "@/lib/browse";
import {
  apiL0Files, apiL0Index, apiL0Plan, apiL0Remove, apiL0State, baseName, L0_LABEL, planSummary,
  type L0File, type L0Job, type L0Plan,
} from "@/lib/workspaceL0";
import type { DocumentItem } from "@/types";

const POLL_MS = 1200;
const asDoc = (f: L0File) => ({ id: f.document_id, filename: baseName(f.path) }) as unknown as DocumentItem;

/**
 * Studio: i file del workspace come i Documenti. L0 Base locale e gratuito (nessun consenso); L1 Mappa o Digest e L2 Grafo
 * si chiedono da «Approfondisci» con UNA stima, UN consenso e UN tetto. Ogni file è un documento «workspace» (nascosto da Documenti).
 */
export default function BasePanel() {
  const chatModel = useJarvisStore((s) => s.settings.selectedModel);
  const { layers, reload: reloadLayers } = useLayers();
  const { digests, reload: reloadDigests } = useDigestDocs();
  const [files, setFiles] = useState<L0File[] | null>(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);
  const [path, setPath] = useState("");
  const [browsing, setBrowsing] = useState(false);
  const [plan, setPlan] = useState<L0Plan | null>(null);
  const [removeMissing, setRemoveMissing] = useState(false);
  const [job, setJob] = useState<L0Job | null>(null);
  const [busy, setBusy] = useState(false);
  const [watch, setWatch] = useState<string | null>(null);
  const [enrich, setEnrich] = useState<L0File | null>(null);
  const [readMap, setReadMap] = useState<L0File | null>(null);
  const [readDigest, setReadDigest] = useState<L0File | null>(null);

  const reload = useCallback(() => apiL0Files().then(setFiles).catch((e) => setError(knowledgeErrorMessage(e))), []);
  useEffect(() => {
    void reload();
  }, [reload]);

  // Segue il lavoro in corso finché non finisce, poi ricarica l'elenco e i livelli.
  useEffect(() => {
    if (!watch) return;
    let alive = true;
    const tick = async () => {
      try {
        const j = await apiL0State(watch);
        if (!alive) return;
        setJob(j);
        if (j.state === "running") return;
        setWatch(null);
        void reload();
        void reloadLayers();
      } catch (e) {
        if (alive) {
          setError(knowledgeErrorMessage(e));
          setWatch(null);
        }
      }
    };
    const t = setInterval(() => void tick(), POLL_MS);
    void tick();
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [watch, reload, reloadLayers]);

  const statuses = (f: L0File): Record<LayerId, LayerStatus> => {
    const out = {} as Record<LayerId, LayerStatus>;
    for (const l of LAYER_IDS) out[l] = layerStatus(layers, f.document_id, l, f.state === "indexed");
    if (f.state === "stale") out.L0 = "stale";
    if (f.state === "failed") out.L0 = "failed";
    // L1 può essere la Mappa oppure il Digest.
    if (out.L1 === "none" && digests.running.includes(f.document_id)) out.L1 = "running";
    if (out.L1 === "none" && digests.done.includes(f.document_id)) out.L1 = "ready";
    return out;
  };

  const check = async (p: string) => {
    if (!p.trim()) return;
    setBusy(true);
    setError("");
    setPlan(null);
    try {
      setPlan(await apiL0Plan(p.trim()));
    } catch (e) {
      setError(knowledgeErrorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const start = async (p: string, remove = false) => {
    setBusy(true);
    setError("");
    try {
      const res = await apiL0Index(p, remove);
      setJob(res);
      setWatch(p);
      setOpen(false);
      setPlan(null);
    } catch (e) {
      setError(knowledgeErrorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const running = job?.state === "running";
  const stale = (files ?? []).filter((f) => f.state === "stale").length;

  return (
    <section className="space-y-2" data-testid="base-panel">
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs text-text-secondary">
          File del workspace, come i Documenti. <span className="font-medium text-text-primary">L0</span> locale e gratuito (nessun consenso, nulla va al cloud);
          <span className="font-medium text-text-primary"> L1 Mappa/Digest</span> e <span className="font-medium text-text-primary">L2 Grafo</span> da «Approfondisci», con un solo consenso.
        </p>
        <Button size="sm" onClick={() => setOpen(true)} disabled={running}>
          <Database className="h-3.5 w-3.5" aria-hidden /> Indicizza file
        </Button>
      </div>
      {error && <p role="alert" className="text-xs text-status-error">{error}</p>}
      {running && (
        <p className="flex items-center gap-2 text-xs text-text-secondary" data-testid="base-progress">
          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> Indicizzo {job?.done ?? 0}/{job?.total ?? 0}
          {job?.current ? ` · ${job.current}` : ""}
        </p>
      )}
      {job?.state === "done" && job.result && (
        <p className="text-xs text-status-ok" data-testid="base-done">
          Fatto: {job.result.indexed} indicizzati, {job.result.unchanged} invariati{job.result.removed ? `, ${job.result.removed} tolti` : ""}
          {job.result.failed.length ? ` · ${job.result.failed.length} con errore` : ""}.
        </p>
      )}
      {stale > 0 && !running && (
        <p className="text-xs text-status-warn" data-testid="base-stale">
          {stale} file modificati dopo l'indicizzazione: aggiornali con «Aggiorna» (il Grafo riusa i segmenti invariati).
        </p>
      )}
      {files && files.length === 0 && (
        <p className="rounded-lg border border-dashed border-border p-4 text-center text-xs text-text-muted">
          Nessun file indicizzato. Con «Indicizza file» scegli un file o una cartella del workspace.
        </p>
      )}
      {files && files.length > 0 && (
        <ul className="space-y-2">
          {files.map((f) => {
            const st = statuses(f);
            const where = f.display || f.path;
            const mapReady = layers[f.document_id]?.L1 === "ready"; // la Mappa (il Digest ha il suo pulsante)
            return (
              <li key={f.document_id} className="space-y-1.5 rounded-lg border border-border p-3 text-xs" data-testid="base-file">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="min-w-0 flex-1 truncate text-sm font-medium text-text-primary" title={where}>{baseName(f.path)}</span>
                  <LayerBadges statuses={st} />
                  <span className={f.state === "indexed" ? "text-status-ok" : f.state === "stale" ? "text-status-warn" : "text-status-error"} title={f.detail ?? undefined}>
                    {L0_LABEL[f.state]}
                  </span>
                </div>
                <p className="truncate text-2xs text-text-muted" title={where}>{where} · {f.chunks} pezzi · {formatSize(f.size)}</p>
                <div className="flex flex-wrap gap-2">
                  {(f.state === "stale" || f.state === "failed") && (
                    <Button variant="outline" size="sm" onClick={() => void start(f.path)} disabled={running} aria-label={`Aggiorna ${baseName(f.path)}`}>
                      <RefreshCw className="h-3.5 w-3.5" aria-hidden /> Aggiorna
                    </Button>
                  )}
                  {f.state !== "missing" && (
                    <Button variant="outline" size="sm" onClick={() => setEnrich(f)} aria-label={`Approfondisci ${baseName(f.path)}`}>
                      <Layers className="h-3.5 w-3.5" aria-hidden /> Approfondisci
                    </Button>
                  )}
                  {mapReady && (
                    <Button variant="outline" size="sm" onClick={() => setReadMap(f)} aria-label={`Mappa di ${baseName(f.path)}`}>
                      <MapIcon className="h-3.5 w-3.5" aria-hidden /> Mappa
                    </Button>
                  )}
                  {digests.done.includes(f.document_id) && !digests.running.includes(f.document_id) && (
                    <Button variant="outline" size="sm" onClick={() => setReadDigest(f)} aria-label={`Digest di ${baseName(f.path)}`}>
                      <ScrollText className="h-3.5 w-3.5" aria-hidden /> Digest
                    </Button>
                  )}
                  <Button variant="danger" size="sm" aria-label={`Togli ${baseName(f.path)} dallo Studio`} title="Toglie indice, Mappa, Digest e Grafo. Il file sul PC non si tocca."
                    onClick={() => void apiL0Remove(f.path).then(() => { void reload(); void reloadLayers(); void reloadDigests(); }).catch((e) => setError(knowledgeErrorMessage(e)))}>
                    <Trash2 className="h-3.5 w-3.5" />
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      <EnrichModal
        open={enrich !== null}
        doc={enrich ? { id: enrich.document_id, filename: baseName(enrich.path) } : null}
        chatModel={chatModel}
        onClose={() => setEnrich(null)}
        onStarted={() => { void reloadLayers(); void reloadDigests(); }}
      />
      <MapModal
        doc={readMap ? asDoc(readMap) : null}
        onClose={() => setReadMap(null)}
        loadMap={apiGetMap}
        onRegenerate={() => { setEnrich(readMap); setReadMap(null); }}
        onDelete={async (d) => { await apiDeleteMap(d.id); void reloadLayers(); }}
      />
      <DigestModal
        open={readDigest !== null}
        onClose={() => { setReadDigest(null); void reloadDigests(); }}
        presetPath={readDigest ? `doc:${readDigest.document_id}` : null}
        presetLabel={readDigest ? baseName(readDigest.path) : undefined}
        title="Digest del file"
        readOnly
      />

      <Modal open={open} onClose={() => setOpen(false)} title="Indicizza file del workspace (L0)" wide>
        <div className="space-y-3">
          <Input label="Percorso (file o cartella autorizzati; anche in stile Windows)" placeholder="C:\Users\te\Progetti\app" value={path}
            onChange={(e) => { setPath(e.target.value); setPlan(null); }} />
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={() => setBrowsing((v) => !v)}>{browsing ? "Chiudi l'elenco" : "Sfoglia le cartelle autorizzate"}</Button>
            <Button variant="outline" size="sm" onClick={() => void check(path)} disabled={busy || !path.trim()}>
              {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />} Controlla
            </Button>
          </div>
          {browsing && <FolderBrowser start={path.trim()} onPick={(p, shown) => { setPath(shown ?? p); setBrowsing(false); void check(p); }} />}
          {plan && (
            <div className="rounded-lg border border-border bg-surface-overlay p-3 text-xs" data-testid="base-plan">
              <p className="font-medium text-text-primary">{planSummary(plan)}</p>
              {plan.root_display && <p className="mt-0.5 truncate text-2xs text-text-muted">{plan.root_display}</p>}
              <p className="mt-1 text-text-secondary">Gratis: gli embedding si calcolano sul tuo PC. I file invariati non si rifanno.</p>
              {plan.truncated && <p className="mt-1 text-status-warn">Cartella molto grande: solo i primi file entrano nel lavoro.</p>}
              {plan.missing > 0 && (
                <label className="mt-2 flex items-center gap-2 text-text-secondary">
                  <input type="checkbox" checked={removeMissing} onChange={(e) => setRemoveMissing(e.target.checked)} />
                  Togli dall'indice i {plan.missing} file spariti dal disco
                </label>
              )}
            </div>
          )}
          <div className={`${modalFooterClass} flex justify-end gap-2`} data-testid="modal-footer">
            <Button variant="ghost" size="sm" onClick={() => setOpen(false)}>Annulla</Button>
            <Button size="sm" onClick={() => void start(path.trim(), removeMissing)} disabled={busy || !plan || (plan.to_do === 0 && !(removeMissing && plan.missing > 0))}>
              {plan && plan.to_do === 0 ? "Niente da fare" : "Indicizza"}
            </Button>
          </div>
        </div>
      </Modal>
    </section>
  );
}
