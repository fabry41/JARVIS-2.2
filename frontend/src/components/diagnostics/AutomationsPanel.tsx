"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Loader2, Pencil, Play, Plus, Power, Trash2 } from "lucide-react";
import { Button, Card, SectionLabel } from "@/components/ui/primitives";
import {
  apiAutomationCreate, apiAutomationDelete, apiAutomationEnable, apiAutomationRun, apiAutomations, apiAutomationsDisableAll, apiAutomationUpdate,
  apiSavedTools, type AutomationInfo, type AutomationList, type SavedToolInfo,
} from "@/lib/api";
import { WEEKDAYS, STATUS_LABEL, bodyFromForm, emptyForm, formFromAutomation, whenText, type AutomationForm } from "@/lib/automations";
import { cn } from "@/lib/utils";

const FIELD = "w-full rounded-md border border-border bg-transparent px-2.5 py-1.5 text-sm text-text-primary";

/** Impostazioni → Automazioni: compiti che JARVIS esegue da soli, a orario o quando carichi un documento. */
export default function AutomationsPanel() {
  const [data, setData] = useState<AutomationList | null>(null);
  const [tools, setTools] = useState<SavedToolInfo[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [form, setForm] = useState<AutomationForm | null>(null);
  const [editing, setEditing] = useState<AutomationInfo | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      setData(await apiAutomations());   // non azzera l'errore: un rifiuto del server appena mostrato non deve sparire alla rilettura
    } catch (e) {
      setError(e instanceof Error ? e.message : "Non riesco a leggere le automazioni.");
    }
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => { apiSavedTools().then((r) => setTools(r.tools.filter((t) => t.kind !== "recipe" && t.enabled))).catch(() => setTools([])); }, []);

  const run = async (key: string, fn: () => Promise<unknown>, done?: string) => {
    setBusy(key); setNote(null);
    try { await fn(); if (done) setNote(done); setError(null); } catch (e) { setError(e instanceof Error ? e.message : "Operazione non riuscita."); }
    await refresh(); setBusy(null);
  };

  const save = async () => {
    if (!form) return;
    const r = bodyFromForm(form, editing?.enabled ?? true);
    if ("error" in r) { setError(r.error); return; }
    setBusy("save"); setError(null);
    try {
      if (editing) await apiAutomationUpdate(editing.id, r.body); else await apiAutomationCreate(r.body);
      setForm(null); setEditing(null);
    } catch (e) { setError(e instanceof Error ? e.message : "Non sono riuscito a salvare."); }
    await refresh(); setBusy(null);
  };

  const set = <K extends keyof AutomationForm>(k: K, v: AutomationForm[K]) => setForm((f) => (f ? { ...f, [k]: v } : f));
  const list = data?.automations ?? [];

  return (
    <Card className="flex flex-col gap-3 p-5" data-testid="automations-panel">
      <div className="flex items-center justify-between gap-2">
        <SectionLabel>Automazioni</SectionLabel>
        <div className="flex gap-1">
          {list.some((a) => a.enabled) && <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void run("all", apiAutomationsDisableAll)} data-testid="auto-disable-all">Ferma tutte</Button>}
          {!form && <Button size="sm" disabled={!data || list.length >= (data?.max ?? 0)} onClick={() => { setEditing(null); setForm(emptyForm()); }} data-testid="auto-new"><Plus className="h-3.5 w-3.5" aria-hidden /> Nuova</Button>}
        </div>
      </div>
      <p className="text-sm text-text-secondary">
        JARVIS esegue un compito da solo, a un orario o quando carichi un documento. Ogni esecuzione è una chat «⚙ nome · data» e ha gli stessi permessi di una chat normale:
        se serve un&apos;approvazione, aspetta e ti avvisa sul telefono.{data && !data.enabled && " Le automazioni sono disattivate dal server (AUTOMATIONS_ENABLED)."}
      </p>
      {error && <p className="text-sm text-status-error" role="alert" data-testid="auto-error">{error}</p>}
      {note && <p className="text-sm text-status-ok">{note}</p>}

      {form && (
        <div className="space-y-2.5 rounded-lg border border-border bg-black/20 p-3" data-testid="auto-form">
          <input aria-label="Nome" placeholder="Nome (es. Riepilogo del mattino)" value={form.name} onChange={(e) => set("name", e.target.value)} className={FIELD} maxLength={60} />
          <div className="flex gap-3 text-sm">
            {(["prompt", "saved_tool"] as const).map((k) => (
              <label key={k} className="flex items-center gap-1.5"><input type="radio" name="auto-kind" checked={form.kind === k} onChange={() => set("kind", k)} />{k === "prompt" ? "Un compito da scrivere" : "Uno strumento salvato"}</label>
            ))}
          </div>
          {form.kind === "prompt" ? (
            <textarea aria-label="Che cosa deve fare" placeholder="Che cosa deve fare? (es. Riassumi cosa devo studiare oggi)" value={form.prompt} onChange={(e) => set("prompt", e.target.value)} rows={3} className={FIELD} maxLength={4000} />
          ) : (
            <select aria-label="Strumento salvato" value={form.toolName} onChange={(e) => set("toolName", e.target.value)} className={FIELD}>
              <option value="">Scegli uno strumento…</option>
              {tools.map((t) => <option key={t.id} value={t.name}>{t.name} — {t.description}</option>)}
            </select>
          )}
          <select aria-label="Quando parte" value={form.trigger} onChange={(e) => set("trigger", e.target.value as AutomationForm["trigger"])} className={FIELD}>
            <option value="schedule">A orario</option>
            <option value="event">Quando carico un documento</option>
          </select>
          {form.trigger === "schedule" && (
            <div className="space-y-2">
              <select aria-label="Ogni" value={form.every} onChange={(e) => set("every", e.target.value as AutomationForm["every"])} className={FIELD}>
                <option value="daily">Ogni giorno a un&apos;ora</option>
                <option value="interval">Ogni tot minuti</option>
              </select>
              {form.every === "daily" ? (
                <>
                  <input aria-label="Ora" type="time" value={form.time} onChange={(e) => set("time", e.target.value)} className={FIELD} />
                  <div className="flex flex-wrap gap-1.5" aria-label="Giorni">
                    {WEEKDAYS.map((d, i) => {
                      const on = form.weekdays.includes(i);
                      return <button type="button" key={d} aria-pressed={on} onClick={() => set("weekdays", on ? form.weekdays.filter((x) => x !== i) : [...form.weekdays, i])}
                        className={cn("rounded-md border px-2 py-1 text-xs", on ? "border-accent bg-accent/15 text-accent" : "border-border text-text-muted")}>{d}</button>;
                    })}
                    <span className="self-center text-xs text-text-muted">{form.weekdays.length === 0 ? "tutti i giorni" : ""}</span>
                  </div>
                </>
              ) : (
                <input aria-label="Minuti" type="number" min={data?.min_interval_min ?? 5} value={form.minutes} onChange={(e) => set("minutes", Number(e.target.value))} className={FIELD} />
              )}
            </div>
          )}
          <select aria-label="Avvisami" value={form.notify} onChange={(e) => set("notify", e.target.value as AutomationForm["notify"])} className={FIELD}>
            <option value="problems">Avvisami solo se c&apos;è un problema</option>
            <option value="always">Avvisami sempre</option>
            <option value="never">Non avvisarmi</option>
          </select>
          <div className="flex gap-2">
            <Button size="sm" onClick={() => void save()} disabled={busy !== null} data-testid="auto-save">{busy === "save" ? "Salvo…" : editing ? "Salva modifiche" : "Crea"}</Button>
            <Button variant="ghost" size="sm" onClick={() => { setForm(null); setEditing(null); setError(null); }}>Annulla</Button>
          </div>
        </div>
      )}

      {data && list.length === 0 && !form && <p className="text-sm text-text-muted">Nessuna automazione. Crea la prima con «Nuova».</p>}
      <ul className="flex flex-col gap-2">
        {list.map((a) => (
          <li key={a.id} data-testid="automation" className="rounded-lg border border-border p-3">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <p className={cn("truncate text-sm font-medium", !a.enabled && "text-text-muted")}>{a.name}</p>
                <p className="text-xs text-text-muted">
                  {a.trigger === "event" ? a.event_text : a.schedule_text}
                  {a.kind === "saved_tool" ? ` · strumento «${a.tool_name}»` : ""}
                  {a.enabled && a.next_run_at ? ` · prossima: ${whenText(a.next_run_at)}` : !a.enabled ? " · spenta" : ""}
                </p>
                {a.last_run_at && <p className="text-xs text-text-muted">Ultima: {whenText(a.last_run_at)} — {STATUS_LABEL[a.last_status ?? ""] ?? "finita"}{a.last_chat_id && <> · <a className="underline" href={`/?chat=${a.last_chat_id}`}>apri la chat</a></>}</p>}
              </div>
              <div className="flex flex-shrink-0 gap-0.5">
                <button type="button" title="Esegui ora" aria-label={`Esegui ora ${a.name}`} disabled={busy !== null} onClick={() => void run(a.id, () => apiAutomationRun(a.id), "Avviata: il risultato compare in una nuova chat.")} className="rounded-md p-1.5 text-text-muted hover:bg-white/5"><Play className="h-4 w-4" aria-hidden /></button>
                <button type="button" title={a.enabled ? "Spegni" : "Accendi"} aria-label={`${a.enabled ? "Spegni" : "Accendi"} ${a.name}`} aria-pressed={a.enabled} disabled={busy !== null} onClick={() => void run(a.id, () => apiAutomationEnable(a.id, !a.enabled))} className={cn("rounded-md p-1.5 hover:bg-white/5", a.enabled ? "text-accent" : "text-text-muted")}>{busy === a.id ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <Power className="h-4 w-4" aria-hidden />}</button>
                <button type="button" title="Modifica" aria-label={`Modifica ${a.name}`} disabled={busy !== null} onClick={() => { setEditing(a); setForm(formFromAutomation(a)); }} className="rounded-md p-1.5 text-text-muted hover:bg-white/5"><Pencil className="h-4 w-4" aria-hidden /></button>
                <button type="button" title="Elimina" aria-label={`Elimina ${a.name}`} disabled={busy !== null} onClick={() => { if (typeof window === "undefined" || window.confirm(`Eliminare l'automazione «${a.name}»?`)) void run(a.id, () => apiAutomationDelete(a.id)); }} className="rounded-md p-1.5 text-text-muted hover:bg-white/5"><Trash2 className="h-4 w-4" aria-hidden /></button>
              </div>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}
