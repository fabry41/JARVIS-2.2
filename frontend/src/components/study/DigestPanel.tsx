"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, Loader2 } from "lucide-react";
import { Button, Input } from "@/components/ui/primitives";
import { knowledgeErrorMessage } from "@/lib/knowledge";
import FolderBrowser from "./FolderBrowser";
import {
  apiDigestCancel, apiDigestEstimate, apiDigestRun, apiDigestState, coverageLine, digestCost, parseDigestCap,
  type DigestReport,
} from "@/lib/digest";

export interface DigestPanelProps {
  /** `true` finché il pannello è visibile (la modale aperta): all'apertura si rilegge lo stato. */
  open: boolean;
  onClose: () => void;
  /** Percorso già noto: salta la scelta e mostra subito stato e stima. «doc:<id>» = documento caricato. */
  presetPath?: string | null;
  /** Nome da mostrare al posto del percorso. */
  presetLabel?: string;
  /** Dentro un'altra modale (Approfondisci) il pulsante «Chiudi» non serve. */
  embedded?: boolean;
  /** Sola lettura: niente stima, consenso né «Avvia Digest» (per rifarlo si usa «Approfondisci»). */
  readOnly?: boolean;
}

/**
 * Digest di una fonte senza passare dalla chat: 1) stato e stima (nessun modello), 2) consenso con il tetto di
 * richieste, 3) avanzamento e anteprima dei riassunti. Il testo va al modello cloud: lo si dice prima del consenso.
 */
export default function DigestPanel({ open, onClose, presetPath = null, presetLabel, embedded = false, readOnly = false }: DigestPanelProps) {
  const [path, setPath] = useState("");
  const [report, setReport] = useState<DigestReport | null>(null);
  const [maxCalls, setMaxCalls] = useState("");
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState<"load" | "run" | "cancel" | null>(null);
  const [error, setError] = useState("");
  const [openItem, setOpenItem] = useState<string | null>(null);
  const [browsing, setBrowsing] = useState(false);
  const current = (presetPath ?? path).trim();
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  const load = useCallback(async (target: string, fresh = false) => {
    if (!target) return;
    setBusy((b) => b ?? "load");
    setError("");
    try {
      const data = fresh ? await apiDigestEstimate(target).then(async (e) => ({ ...(await apiDigestState(target)), ...e })) : await apiDigestState(target);
      setReport(data);
      if (fresh) {
        setMaxCalls(String(Math.max(data.calls_estimate, data.max_calls_suggested, 1)));
        setConsent(false);
      }
    } catch (err) {
      setReport(null);
      setError(knowledgeErrorMessage(err));
    } finally {
      setBusy((b) => (b === "load" ? null : b));
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    setReport(null);
    setConsent(false);
    setError("");
    setOpenItem(null);
    if (presetPath) void load(presetPath, true);
  }, [open, presetPath, load]);

  // Finché il Digest è in corso si ricarica lo stato ogni 3 secondi.
  useEffect(() => {
    if (timer.current) clearInterval(timer.current);
    timer.current = null;
    if (open && report?.running && current) {
      timer.current = setInterval(() => void apiDigestState(current).then(setReport).catch(() => undefined), 3000);
    }
    return () => {
      if (timer.current) clearInterval(timer.current);
    };
  }, [open, report?.running, current]);

  const cap = report ? parseDigestCap(maxCalls, report.calls_estimate) : null;
  const nothingToDo = !!report && report.in_this_run === 0;
  const canStart = !!report && !report.running && !nothingToDo && consent && cap !== null && !busy;

  const start = async () => {
    if (!report || !canStart || cap === null) return;
    setBusy("run");
    setError("");
    try {
      await apiDigestRun(current, cap);
      setConsent(false);
      await load(current);
    } catch (err) {
      setError(knowledgeErrorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const cancel = async () => {
    setBusy("cancel");
    try {
      await apiDigestCancel(current);
      await load(current);
    } catch (err) {
      setError(knowledgeErrorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-4" data-testid="digest-panel">
        {presetPath ? (
          <p className="text-xs text-text-secondary"><span className="font-medium text-text-primary">{presetLabel ?? presetPath}</span></p>
        ) : (
          <>
            <Input
              label="Percorso (dentro la allowlist dei tool)"
              placeholder="/workspace/progetto/src"
              value={path}
              onChange={(e) => { setPath(e.target.value); setReport(null); setConsent(false); setError(""); }}
            />
            <div className="flex gap-2">
              <Button variant="outline" size="sm" onClick={() => setBrowsing((v) => !v)}>
                {browsing ? "Chiudi l'elenco" : "Sfoglia"}
              </Button>
              <Button variant="outline" size="sm" onClick={() => void load(current, true)} disabled={!current || busy !== null}>
                {busy === "load" && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
                Stima il costo
              </Button>
            </div>
            {browsing && (
              <FolderBrowser
                start={path.trim()}
                onPick={(p) => {
                  setPath(p);
                  setBrowsing(false);
                  setReport(null);
                  setConsent(false);
                  setError("");
                  void load(p, true);
                }}
              />
            )}
          </>
        )}
        {presetPath && busy === "load" && !report && (
          <p className="flex items-center gap-2 text-xs text-text-muted"><Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />Calcolo il costo…</p>
        )}

        {report && (
          <div className="space-y-3 rounded-lg border border-border bg-surface-overlay p-3 text-xs" aria-live="polite">
            <p data-testid="digest-coverage" className="font-medium text-text-primary">{coverageLine(report.coverage)}</p>
            {report.running ? (
              <p data-testid="digest-running" className="flex items-center gap-2 text-text-secondary">
                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />Digest in corso…
                <Button variant="ghost" size="sm" onClick={() => void cancel()} disabled={busy === "cancel"}>Annulla</Button>
              </p>
            ) : readOnly ? (
              nothingToDo ? null : <p className="text-text-secondary">Alcune parti sono cambiate o mancano: per aggiornare il Digest usa «Approfondisci».</p>
            ) : nothingToDo ? (
              <p data-testid="digest-uptodate" className="text-status-ok">Tutti i riassunti sono aggiornati: niente da pagare.</p>
            ) : (
              <>
                <p data-testid="digest-cost" className="text-text-primary">{digestCost(report)}</p>
                {report.to_do > report.in_this_run && (
                  <p className="text-text-secondary">Questa esecuzione copre {report.in_this_run} file su {report.to_do}: poi puoi rilanciarlo per il resto.</p>
                )}
                <div className="flex items-start gap-2 rounded-md bg-status-warn/10 p-2 text-status-warn">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" aria-hidden />
                  <span>Il testo dei file viene inviato al modello cloud di OmniRoute e consuma richieste a pagamento.</span>
                </div>
                <Input
                  label="Tetto di richieste che approvi"
                  inputMode="numeric"
                  value={maxCalls}
                  onChange={(e) => setMaxCalls(e.target.value)}
                  error={cap === null ? `Almeno ${Math.max(1, report.calls_estimate)} (la stima)` : undefined}
                />
                <label className="flex items-start gap-2 text-text-primary">
                  <input type="checkbox" className="mt-0.5" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
                  <span>Acconsento a questa spesa, entro il tetto indicato</span>
                </label>
              </>
            )}
          </div>
        )}

        {report?.items && report.items.length > 0 && (
          <ul className="max-h-64 space-y-1 overflow-y-auto text-xs" data-testid="digest-items">
            {report.items.map((it) => (
              <li key={it.path} className="rounded-md border border-border p-2">
                <button
                  className="flex w-full items-center gap-2 text-left"
                  onClick={() => setOpenItem(openItem === it.path ? null : it.path)}
                  aria-expanded={openItem === it.path}
                >
                  <span className="min-w-0 flex-1 truncate font-medium text-text-primary" title={it.path}>{it.path.startsWith("doc:") && presetLabel ? presetLabel : it.path.split("/").slice(-2).join("/")}</span>
                  <span className={it.state === "aggiornato" ? "text-status-ok" : it.state === "errore" ? "text-status-error" : "text-status-warn"}>
                    {it.state}{it.partial ? " · parziale" : ""}
                  </span>
                </button>
                <p className="mt-1 whitespace-pre-wrap text-text-secondary">{it.error ? it.error : openItem === it.path ? it.summary : it.preview}</p>
              </li>
            ))}
          </ul>
        )}

        {error && <p role="alert" className="text-xs text-status-error">{error}</p>}

        <div className="flex justify-end gap-2">
          {!embedded && <Button variant="ghost" size="sm" onClick={onClose} disabled={busy === "run"}>Chiudi</Button>}
          {!readOnly && (
            <Button size="sm" onClick={() => void start()} disabled={!canStart}>
              {busy === "run" && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
              Avvia Digest
            </Button>
          )}
        </div>
      </div>
  );
}
