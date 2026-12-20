"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, Check, Loader2 } from "lucide-react";
import { Button, Input, Modal, Select, modalFooterClass } from "@/components/ui/primitives";
import { apiDigestEstimate, apiDigestRun, digestCost, type DigestReport } from "@/lib/digest";
import { cn } from "@/lib/utils";
import { ApiError } from "@/lib/api";
import { formatTokens } from "@/lib/documents";
import {
  ENRICH_LAYERS, LAYER_HELP, LAYER_NAME, STATUS_TEXT, apiEnrich, apiEnrichEstimate, apiGetDocumentLayers, defaultCap,
  cachedLayers, defaultSelection, parseCap, selectedTotals,
  type EnrichEstimate, type EnrichLayerId, type LayerId, type LayerStatus,
} from "@/lib/layers";

export interface EnrichDoc {
  id: string;
  filename: string;
}

interface EnrichModalProps {
  open: boolean;
  onClose: () => void;
  /** Documento da approfondire. Se manca, si sceglie tra `choices` (uso dallo Studio). */
  doc?: EnrichDoc | null;
  choices?: EnrichDoc[];
  /** Modello della chat: serve alla Mappa (L1), che usa lo stesso motore dell'analisi. */
  chatModel: string;
  /** Dopo l'avvio: chi ascolta ricarica i livelli e/o le fonti del grafo. */
  onStarted: (docId: string, layers: EnrichLayerId[]) => void;
  /** Contenuto in testa alla modale (nello Studio: il selettore Documento / Workspace). */
  extraTop?: React.ReactNode;
}

function errText(err: unknown): string {
  if (err instanceof ApiError || err instanceof Error) return err.message || "Operazione non riuscita.";
  return "Operazione non riuscita.";
}

/**
 * «Approfondisci»: UNA modale per i livelli del documento (Mappa e Grafo). Mostra la stima per livello, un solo
 * consenso e il tetto di chiamate. Il testo va al cloud (OmniRoute) solo dopo il consenso esplicito.
 */
export default function EnrichModal({ open, onClose, doc = null, choices = [], chatModel, onStarted, extraTop }: EnrichModalProps) {
  const [pickedId, setPickedId] = useState("");
  const target: EnrichDoc | null = doc ?? choices.find((c) => c.id === pickedId) ?? null;
  const [statuses, setStatuses] = useState<Partial<Record<LayerId, LayerStatus>>>({});
  const [layerNote, setLayerNote] = useState<Partial<Record<LayerId, string>>>({});
  const [selected, setSelected] = useState<EnrichLayerId[]>([]);
  const [force, setForce] = useState(false);
  // L1 si sceglie fra due strade che si escludono: Mappa (selected contiene L1) oppure Digest (digestOn).
  const [digestOn, setDigestOn] = useState(false);
  const [estimate, setEstimate] = useState<EnrichEstimate | null>(null);
  const [digestEst, setDigestEst] = useState<DigestReport | null>(null);
  const [cap, setCap] = useState("");
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState<"load" | "estimate" | "start" | null>(null);
  const [error, setError] = useState("");
  const targetId = target?.id ?? "";

  // Apertura / cambio documento: stato dei livelli dal backend e scelta di partenza (quelli ancora da fare).
  useEffect(() => {
    if (!open) return;
    setEstimate(null);
    setConsent(false);
    setForce(false);
    setError("");
    setSelected([]);
    setDigestOn(false);
    setDigestEst(null);
    setStatuses({});
    setLayerNote({});
    if (!targetId) return;
    let alive = true;
    setBusy("load");
    apiGetDocumentLayers(targetId)
      .then((rows) => {
        if (!alive) return;
        const st: Partial<Record<LayerId, LayerStatus>> = {};
        const notes: Partial<Record<LayerId, string>> = {};
        for (const r of rows) {
          st[r.layer] = r.status;
          if (r.detail) notes[r.layer] = r.detail;
        }
        setStatuses(st);
        setLayerNote(notes);
        setSelected(defaultSelection(st));
      })
      .catch((e) => alive && setError(errText(e)))
      .finally(() => alive && setBusy(null));
    return () => {
      alive = false;
    };
  }, [open, targetId]);

  // La stima si rifà quando cambia la scelta: il consenso vale per QUELLA stima.
  const selKey = selected.join(",");
  useEffect(() => {
    setConsent(false);
    setEstimate(null);
    if (!open || !targetId || selected.length === 0) return;
    let alive = true;
    setBusy("estimate");
    setError("");
    apiEnrichEstimate(targetId, selected, force)
      .then((est) => {
        if (!alive) return;
        setEstimate(est);
        setCap(String(defaultCap(selectedTotals(est, selected, force).calls)));
      })
      .catch((e) => alive && setError(errText(e)))
      .finally(() => alive && setBusy(null));
    return () => {
      alive = false;
    };
  }, [open, targetId, selKey, force]); // eslint-disable-line react-hooks/exhaustive-deps

  // Digest scelto: la sua stima si prende qui, così il consenso e il tetto sono UNO solo insieme al Grafo.
  useEffect(() => {
    setConsent(false);
    setDigestEst(null);
    if (!open || !targetId || !digestOn) return;
    let alive = true;
    setBusy("estimate");
    setError("");
    apiDigestEstimate(`doc:${targetId}`)
      .then((est) => alive && setDigestEst(est))
      .catch((e) => alive && setError(errText(e)))
      .finally(() => alive && setBusy(null));
    return () => {
      alive = false;
    };
  }, [open, targetId, digestOn]);

  const enrichTotals = useMemo(() => selectedTotals(estimate, selected, force), [estimate, selected, force]);
  const digestCalls = digestOn && digestEst && digestEst.in_this_run > 0 ? digestEst.calls_estimate : 0;
  const totals = useMemo(
    () => ({ calls: enrichTotals.calls + digestCalls, tokensIn: enrichTotals.tokensIn + (digestCalls ? digestEst?.tokens_in_estimate ?? 0 : 0) }),
    [enrichTotals, digestCalls, digestEst]
  );
  const anything = selected.length > 0 || digestOn;
  const estimated = (selected.length === 0 || !!estimate) && (!digestOn || !!digestEst);
  const digestRunning = digestOn && !!digestEst?.running;
  // Il tetto proposto segue il totale combinato (Digest + Grafo), anche quando una stima arriva dopo l'altra.
  useEffect(() => {
    if (estimated && anything) setCap(String(defaultCap(totals.calls)));
  }, [estimated, anything, totals.calls]);
  const capCheck = parseCap(cap, totals.calls);
  const fromCache = useMemo(() => cachedLayers(estimate, selected, force), [estimate, selected, force]);
  const nothingToDo = estimated && anything && totals.calls === 0 && fromCache.length === 0;
  const payNothing = estimated && anything && totals.calls === 0;      // niente al cloud: solo recupero dalla cache (o niente da fare)
  const anyReady = ENRICH_LAYERS.some((l) => statuses[l] === "ready");
  const needsModel = selected.includes("L1") && !chatModel;
  const canStart =
    estimated && anything && !digestRunning && (consent || payNothing) && busy === null && !nothingToDo && (payNothing || capCheck.ok) && (!needsModel || payNothing);

  const toggle = useCallback((l: EnrichLayerId) => {
    setSelected((cur) => (cur.includes(l) ? cur.filter((x) => x !== l) : [...cur, l]));
  }, []);

  const pickMap = () => {
    setDigestOn(false);
    setSelected((cur) => (cur.includes("L1") ? cur.filter((x) => x !== "L1") : [...cur, "L1"]));
  };
  // Il Digest sta al posto della Mappa; il Grafo si può aggiungere: stima, tetto e consenso restano uno solo.
  const pickDigest = () => {
    if (digestOn) {
      setDigestOn(false);
      return;
    }
    setDigestOn(true);
    setSelected((cur) => cur.filter((x) => x !== "L1"));
  };

  const start = async () => {
    if (!canStart || !target || !capCheck.ok) return;
    setBusy("start");
    setError("");
    try {
      const total = payNothing ? 0 : capCheck.value;
      // Un solo tetto: al Grafo la sua stima, al Digest il resto (mai meno della sua stima).
      if (digestCalls > 0) await apiDigestRun(`doc:${target.id}`, Math.max(digestCalls, total - enrichTotals.calls));
      if (selected.length > 0) {
        await apiEnrich(target.id, { layers: selected, consent: true, max_calls: payNothing ? 0 : enrichTotals.calls || total, model: selected.includes("L1") ? chatModel : null, force });
      }
      onStarted(target.id, selected);
      onClose();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <Modal open={open} onClose={() => busy !== "start" && onClose()} title="Approfondisci il documento" wide>
      <div className="space-y-4">
        {extraTop}
        {doc ? (
          <p className="text-xs text-text-secondary">
            <span className="font-medium text-text-primary">{doc.filename}</span>: scegli quali livelli generare. Il documento resta
            cercabile in ogni caso; i livelli in più servono a rispondere meglio.
          </p>
        ) : (
          <Select
            label="Documento"
            value={pickedId}
            onChange={(e) => setPickedId(e.target.value)}
          >
            <option value="">{choices.length ? "Scegli un documento…" : "Nessun documento pronto"}</option>
            {choices.map((d) => (
              <option key={d.id} value={d.id}>{d.filename}</option>
            ))}
          </Select>
        )}

        {target && (
          <ul className="space-y-2" aria-label="Livelli">
            <li className="flex items-start gap-2 rounded-lg border border-border bg-surface-overlay p-3 text-xs">
              <Check className="mt-0.5 h-3.5 w-3.5 flex-shrink-0 text-status-ok" aria-hidden />
              <span className="min-w-0 flex-1">
                <span className="font-medium text-text-primary">L0 {LAYER_NAME.L0}</span>
                <span className="text-text-muted"> · sempre attivo</span>
                <span className="block text-text-secondary">{LAYER_HELP.L0}</span>
              </span>
            </li>
            <li data-testid="l1-choice">
              <div className="grid items-stretch gap-2 sm:grid-cols-[1fr_auto_1fr]" role="radiogroup" aria-label="L1: come leggere il documento">
                <L1Card
                  id="map"
                  title="L1 Mappa"
                  state={statuses.L1 ?? "none"}
                  active={selected.includes("L1") && !digestOn}
                  disabled={busy === "start" || statuses.L1 === "running" || (statuses.L1 === "ready" && !force)}
                  onPick={pickMap}
                  when="Per testi lunghi e discorsivi: libri, dispense, articoli. Il modello legge tutto e ne ricava l'indice degli argomenti, con le pagine."
                  options={[
                    "Si può generare di nuovo anche se già pronta (spunta «Rigenera»).",
                    "Se esiste già per lo stesso file si recupera dalla cache, gratis.",
                    "Usa il modello scelto nella chat.",
                  ]}
                  extra={(() => {
                    const est = estimate?.layers.L1;
                    return est && selected.includes("L1") ? `${est.calls} chiamat${est.calls === 1 ? "a" : "e"} al modello · ${formatTokens(est.tokens_in)} in ingresso` : null;
                  })()}
                />
                <span className="flex items-center justify-center text-xs font-medium text-text-muted" aria-hidden>o</span>
                <L1Card
                  id="digest"
                  title="L1 Digest"
                  state={"none"}
                  active={digestOn}
                  disabled={busy === "start"}
                  onPick={pickDigest}
                  when="Per documenti di lavoro: handoff, specifiche, note di progetto, log. Un riassunto strutturato per sezioni, che conserva nomi, numeri e decisioni."
                  options={[
                    "Stima del costo prima di avviare; scegli tu il tetto di richieste.",
                    "Si rilancia solo per le parti cambiate o mancanti.",
                    "Per file `.txt` e `.md` legge il file originale.",
                  ]}
                  extra={digestOn && digestEst ? (digestEst.running ? "Digest già in corso." : digestEst.in_this_run === 0 ? "Già aggiornato: niente da pagare." : digestCost(digestEst)) : null}
                />
              </div>
              <p className="mt-1.5 text-2xs text-text-muted">Scegli l'una o l'altra (o nessuna): sono due modi diversi di leggere lo stesso testo.</p>
            </li>
            {(() => {
              const l = "L2" as const;
              const st = statuses[l] ?? "none";
              const running = st === "running";
              const est = estimate?.layers[l];
              const locked = running || (st === "ready" && !force);
              return (
                <li key={l} className="rounded-lg border border-border bg-surface-overlay p-3 text-xs">
                  <label className="flex items-start gap-2">
                    <input
                      type="checkbox"
                      className="mt-0.5"
                      checked={selected.includes(l) && !locked}
                      disabled={locked || busy === "start"}
                      onChange={() => toggle(l)}
                      aria-label={`${l} ${LAYER_NAME[l]}`}
                    />
                    <span className="min-w-0 flex-1">
                      <span className="font-medium text-text-primary">{l} {LAYER_NAME[l]}</span>
                      <span className={st === "ready" ? "text-status-ok" : st === "failed" ? "text-status-error" : "text-text-muted"}>
                        {" "}· {STATUS_TEXT[st]}
                      </span>
                      <span className="block text-text-secondary">{LAYER_HELP[l]}</span>
                      {st === "ready" && layerNote[l] && (
                        <span className="mt-1 block text-text-secondary" data-testid="layer-note">{layerNote[l]}</span>
                      )}
                      {est && selected.includes(l) && !locked && (
                        <span className="mt-1 block text-text-primary">
                          {est.calls} chiamat{est.calls === 1 ? "a" : "e"} al modello · {formatTokens(est.tokens_in)} in ingresso
                          {"cached_segments" in est && est.cached_segments > 0 && ` · ${est.cached_segments} segmenti già in cache (gratis)`}
                        </span>
                      )}
                    </span>
                  </label>
                </li>
              );
            })()}
            {anyReady && (
              <li>
                <label className="flex items-center gap-2 text-xs text-text-secondary">
                  <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
                  Rigenera anche i livelli già pronti
                </label>
              </li>
            )}
          </ul>
        )}

        {busy === "load" || busy === "estimate" ? (
          <p className="flex items-center gap-2 text-xs text-text-muted">
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
            {busy === "load" ? "Leggo lo stato dei livelli…" : "Calcolo la stima (nessuna richiesta al modello)…"}
          </p>
        ) : null}

        {estimated && anything && (
          <div className="space-y-3 rounded-lg border border-border bg-surface-overlay p-3 text-xs" aria-live="polite">
            <p className="font-medium text-text-primary">
              {nothingToDo
                ? "Niente da pagare: i livelli scelti sono già pronti."
                : fromCache.length > 0 && payNothing
                  ? `La Mappa è già stata generata per questo file (${estimate?.layers.L1?.cached_from ?? "copia in cache"}): si recupera gratis, senza inviare nulla al cloud.`
                  : `Totale stimato${digestCalls > 0 && enrichTotals.calls > 0 ? " (Digest + Grafo)" : ""}: ${totals.calls} chiamat${totals.calls === 1 ? "a" : "e"}, ${formatTokens(totals.tokensIn)} in ingresso.`}
            </p>
            {fromCache.length > 0 && !payNothing && (
              <p className="text-text-secondary">La Mappa si recupera dalla cache senza costo ({estimate?.layers.L1?.cached_from}); il resto è a pagamento.</p>
            )}
            {!nothingToDo && !payNothing && (
              <>
                <div className="flex items-start gap-2 rounded-md bg-status-warn/10 p-2 text-status-warn">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" aria-hidden />
                  <span>
                    Il testo del documento viene inviato al modello cloud di OmniRoute
                    {digestOn && <> (il Digest usa il modello <span className="font-medium">{digestEst?.model ?? "dei riassunti"}</span>)</>}
                    {selected.includes("L1") && <> (la Mappa usa il modello della chat: <span className="font-medium">{chatModel || "nessuno scelto"}</span>)</>}
                    {" "}e consuma richieste a pagamento.
                  </span>
                </div>
                <Input
                  label="Tetto di chiamate che approvi"
                  inputMode="numeric"
                  value={cap}
                  onChange={(e) => setCap(e.target.value)}
                  error={capCheck.ok ? undefined : capCheck.error}
                />
                <label className="flex items-start gap-2 text-text-primary">
                  <input type="checkbox" className="mt-0.5" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
                  <span>Acconsento a inviare il testo al cloud e a questa spesa, entro il tetto indicato</span>
                </label>
              </>
            )}
          </div>
        )}

        {digestRunning && <p role="alert" className="text-xs text-status-warn">Il Digest di questo documento è già in corso: attendi che finisca.</p>}

        {needsModel && <p role="alert" className="text-xs text-status-error">Per la Mappa scegli prima un modello nella chat.</p>}
        {error && <p role="alert" className="text-xs text-status-error">{error}</p>}

        <div className={`${modalFooterClass} flex justify-end gap-2`} data-testid="modal-footer">
          <Button variant="ghost" size="sm" onClick={onClose} disabled={busy === "start"}>Annulla</Button>
          <Button size="sm" onClick={start} disabled={!canStart}>
            {busy === "start" && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
            Approfondisci
          </Button>
        </div>
      </div>
    </Modal>
  );
}

interface L1CardProps {
  id: string;
  title: string;
  state: LayerStatus;
  active: boolean;
  disabled: boolean;
  onPick: () => void;
  when: string;
  options: string[];
  extra: string | null;
}

/** Uno dei due «quadrati» di L1: titolo, stato, quando serve e le opzioni. Si sceglie (o si toglie) con un clic. */
function L1Card({ id, title, state, active, disabled, onPick, when, options, extra }: L1CardProps) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={active}
      aria-label={title}
      data-testid={`l1-${id}`}
      disabled={disabled}
      onClick={onPick}
      className={cn(
        "flex h-full flex-col gap-1.5 rounded-lg border p-3 text-left text-xs transition-colors",
        active ? "border-accent bg-accent-muted" : "border-border bg-surface-overlay hover:border-text-muted",
        disabled && "cursor-not-allowed opacity-60"
      )}
    >
      <span className="flex items-center gap-2">
        <span className={cn("h-3 w-3 flex-shrink-0 rounded-full border", active ? "border-accent bg-accent" : "border-text-muted")} aria-hidden />
        <span className="font-medium text-text-primary">{title}</span>
        {state !== "none" && (
          <span className={state === "ready" ? "text-status-ok" : state === "failed" ? "text-status-error" : "text-text-muted"}>· {STATUS_TEXT[state]}</span>
        )}
      </span>
      <span className="text-text-secondary"><span className="font-medium text-text-primary">Quando serve: </span>{when}</span>
      <ul className="list-disc space-y-0.5 pl-4 text-text-muted">
        {options.map((o) => <li key={o}>{o}</li>)}
      </ul>
      {extra && <span className="mt-auto text-text-primary">{extra}</span>}
    </button>
  );
}
