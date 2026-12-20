"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, Loader2, RefreshCw, XCircle } from "lucide-react";
import { Button, Modal, Textarea, modalFooterClass } from "@/components/ui/primitives";
import { apiCompactChatMemory, apiGetChatMemory, apiUpdateChatMemory } from "@/lib/api";
import {
  MEMORY_LIST_SECTIONS, compactionStatusLabel, compactionSummary, memoryFromDraft, memorySize, toLines,
  type MemoryListKey,
} from "@/lib/memory";
import type { SessionMemory, SessionMemoryResponse } from "@/types";

type Draft = { obiettivo: string } & Record<MemoryListKey, string>;

function draftFrom(memory: SessionMemory): Draft {
  return {
    obiettivo: memory.obiettivo,
    decisioni: toLines(memory.decisioni),
    vincoli: toLines(memory.vincoli),
    fatti: toLines(memory.fatti),
    da_fare: toLines(memory.da_fare),
  };
}

const errorText = (err: unknown, fallback: string) => (err instanceof Error && err.message ? err.message : fallback);

interface MemoryInspectorProps {
  open: boolean;
  chatId: string | null;
  onClose: () => void;
}

/**
 * Inspector della memoria di sessione: lo scratchpad che il modello riceve al posto dei messaggi più vecchi.
 * Si può leggere, correggere a mano (una voce per riga) e aggiornare subito con i messaggi nuovi.
 */
export default function MemoryInspector({ open, chatId, onClose }: MemoryInspectorProps) {
  const [data, setData] = useState<SessionMemoryResponse | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [compacting, setCompacting] = useState(false);
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  const apply = useCallback((response: SessionMemoryResponse) => {
    setData(response);
    setDraft(draftFrom(response.memory));
  }, []);

  useEffect(() => {
    if (!open || !chatId) return;
    let cancelled = false;
    setData(null);
    setDraft(null);
    setError("");
    setInfo("");
    setLoading(true);
    apiGetChatMemory(chatId)
      .then((r) => !cancelled && apply(r))
      .catch((err) => !cancelled && setError(errorText(err, "Lettura della memoria non riuscita.")))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [open, chatId, apply]);

  const edited = useMemo(() => (draft ? memoryFromDraft(draft) : null), [draft]);
  const dirty = useMemo(
    () => !!data && !!edited && JSON.stringify(edited) !== JSON.stringify(data.memory),
    [data, edited]
  );
  const size = edited ? memorySize(edited) : 0;
  const max = data?.max_chars ?? 0;
  const tooBig = max > 0 && size > max;
  const busy = saving || compacting;

  const setField = (key: keyof Draft, value: string) => {
    setDraft((d) => (d ? { ...d, [key]: value } : d));
    setInfo("");
  };

  const handleSave = async () => {
    if (!chatId || !edited) return;
    setSaving(true);
    setError("");
    setInfo("");
    try {
      apply(await apiUpdateChatMemory(chatId, edited));
      setInfo("Memoria salvata.");
    } catch (err) {
      setError(errorText(err, "Salvataggio non riuscito."));
    } finally {
      setSaving(false);
    }
  };

  const handleCompact = async () => {
    if (!chatId) return;
    setCompacting(true);
    setError("");
    setInfo("");
    try {
      const result = await apiCompactChatMemory(chatId);
      apply(result);
      const detail = result.detail ? ` (${result.detail})` : "";
      if (result.status === "updated" || result.status === "unchanged" || result.status === "not_enough_messages") {
        setInfo(compactionStatusLabel(result.status) + ".");
      } else {
        setError(compactionStatusLabel(result.status) + detail + ".");
      }
    } catch (err) {
      setError(errorText(err, "Aggiornamento non riuscito."));
    } finally {
      setCompacting(false);
    }
  };

  const compaction = data?.compaction ?? null;

  return (
    <Modal open={open} onClose={() => !busy && onClose()} title="Memoria della chat" wide>
      <p className="-mt-2 mb-3 text-xs leading-relaxed text-text-secondary">
        È il promemoria che il modello legge a ogni risposta al posto dei messaggi più vecchi. Puoi correggerlo:
        una voce per riga.
      </p>

      <div className="max-h-[55vh] min-h-[8rem] overflow-y-auto pr-1" aria-busy={loading}>
        {loading && (
          <div className="flex items-center gap-2 py-6 text-xs text-text-muted" role="status">
            <Loader2 className="h-4 w-4 animate-spin" />
            Carico la memoria…
          </div>
        )}

        {draft && (
          <div className="flex flex-col gap-3">
            <Textarea
              label="Obiettivo"
              rows={2}
              value={draft.obiettivo}
              onChange={(e) => setField("obiettivo", e.target.value)}
              disabled={busy}
              placeholder="Che cosa state cercando di ottenere in questa chat"
            />
            {MEMORY_LIST_SECTIONS.map(({ key, label, hint }) => (
              <div key={key} className="flex flex-col gap-1">
                <Textarea
                  label={label}
                  rows={3}
                  value={draft[key]}
                  onChange={(e) => setField(key, e.target.value)}
                  disabled={busy}
                  placeholder="Una voce per riga"
                />
                <span className="text-2xs text-text-muted">{hint}</span>
              </div>
            ))}
          </div>
        )}
      </div>

      {data && (
        <div className="mt-3 flex flex-col gap-1.5 text-2xs leading-relaxed text-text-muted">
          <p className={tooBig ? "text-status-error" : undefined} aria-live="polite">
            Dimensione: {size} di {max} caratteri{tooBig ? " — troppo lunga, accorcia qualche voce per poter salvare" : ""}.
          </p>
          {compaction && (
            <p>
              Ultimo aggiornamento automatico: {compactionStatusLabel(compaction.last_status)}
              {compaction.last_at ? ` · ${new Date(compaction.last_at).toLocaleString("it-IT", { dateStyle: "short", timeStyle: "short" })}` : ""}
              . {compactionSummary(compaction)}
            </p>
          )}
          {compaction && !compaction.healthy && (
            <p role="alert" className="flex items-start gap-1.5 text-status-warn">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" />
              La memoria non si aggiorna da {compaction.consecutive_failures} tentativi
              {compaction.last_detail ? ` (${compaction.last_detail})` : ""}. Controlla il modello del compattatore.
            </p>
          )}
        </div>
      )}

      {error && (
        <p role="alert" className="mt-3 flex items-start gap-1.5 text-xs text-status-error">
          <XCircle className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" />
          {error}
        </p>
      )}
      {info && !error && (
        <p role="status" className="mt-3 text-xs text-status-ok">
          {info}
        </p>
      )}

      <div className={`${modalFooterClass} flex flex-wrap items-center justify-end gap-2`} data-testid="modal-footer">
        <Button
          variant="outline"
          size="sm"
          onClick={handleCompact}
          disabled={!data || busy || dirty}
          title={dirty ? "Salva prima le modifiche: l'aggiornamento riparte dalla memoria salvata" : "Riassume nella memoria i messaggi non ancora assorbiti"}
        >
          {compacting ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-label="Aggiornamento in corso" /> : <RefreshCw className="h-3.5 w-3.5" />}
          Aggiorna ora
        </Button>
        <Button size="sm" onClick={handleSave} disabled={!data || busy || !dirty || tooBig}>
          {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-label="Salvataggio in corso" /> : null}
          Salva
        </Button>
        <Button variant="ghost" size="sm" onClick={onClose} disabled={busy}>
          Chiudi
        </Button>
      </div>
    </Modal>
  );
}
