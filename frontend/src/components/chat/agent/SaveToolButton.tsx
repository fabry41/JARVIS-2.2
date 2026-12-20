"use client";

import React, { useState } from "react";
import { Wrench } from "lucide-react";
import { apiSavedToolCreate } from "@/lib/api";
import type { ActionState } from "@/lib/agui";
import { useJarvisStore } from "@/store";

/** Un comando del terminale (sandbox o host) eseguito con successo e abbastanza breve da essere uno strumento. */
export function savableCommand(a: ActionState): { kind: "sandbox" | "host"; language: string; code: string } | null {
  if (a.status !== "success" || (a.tool !== "terminal_run" && a.tool !== "host_terminal_run")) return null;
  const code = typeof a.arguments.code === "string" ? a.arguments.code.trim() : "";
  const language = typeof a.arguments.language === "string" ? a.arguments.language : a.tool === "host_terminal_run" ? "powershell" : "bash";
  const exit = (a.result as { exit_code?: unknown } | undefined)?.exit_code;
  if (!code || code.length > 8000 || (exit !== undefined && exit !== 0)) return null;
  return { kind: a.tool === "host_terminal_run" ? "host" : "sandbox", language, code };
}

/** Nome proposto: prime parole del comando, minuscole e con _ (3–40 caratteri, inizia con una lettera). */
export function suggestName(code: string): string {
  const base = code.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 28).replace(/_+$/, "");
  const n = /^[a-z]/.test(base) ? base : `cmd_${base}`;
  return n.length >= 3 ? n : `${n}_cmd`;
}

/**
 * «Salva come strumento»: compare sotto un comando riuscito. Non dipende dal modello: il clic dell'utente è l'approvazione e il
 * backend rifà gli stessi controlli (segreti, rischio, comando davvero eseguito in questa chat).
 */
export default function SaveToolButton({ action, chatId }: { action: ActionState; chatId: string | null }) {
  const storeChat = useJarvisStore((s) => s.activeChatId);
  const cmd = savableCommand(action);
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(() => suggestName(cmd?.code ?? ""));
  const [desc, setDesc] = useState(() => (typeof action.arguments.human_explanation === "string" ? action.arguments.human_explanation : ""));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const chat = chatId ?? storeChat;
  if (!cmd) return null;
  if (saved) return <p className="text-xs text-status-ok" data-testid="save-tool-done">Strumento «{saved}» salvato: lo trovi in Impostazioni → Strumenti salvati.</p>;
  if (!open) {
    return (
      <button type="button" onClick={() => setOpen(true)} data-testid="save-tool-open"
        className="inline-flex items-center gap-1.5 rounded-md py-0.5 text-xs text-text-muted transition-colors hover:text-text-secondary">
        <Wrench className="h-3.5 w-3.5" aria-hidden /> Salva come strumento
      </button>
    );
  }
  const submit = async () => {
    if (!chat) { setError("Apri la conversazione per salvare."); return; }
    setBusy(true); setError(null);
    try {
      const out = await apiSavedToolCreate({ chat_id: chat, name: name.trim(), kind: cmd.kind, description: desc.trim(), language: cmd.language, body: cmd.code });
      setSaved(out.tool.name);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Salvataggio non riuscito.");
    } finally { setBusy(false); }
  };
  return (
    <div className="space-y-2 rounded-lg border border-border bg-black/20 p-2.5 text-xs" data-testid="save-tool-form">
      <p className="text-text-muted">Salva questo comando ({cmd.kind === "host" ? "Windows" : "sandbox"}) per rilanciarlo in futuro. Non si esegue ora, e alla prossima esecuzione passa dagli stessi controlli.</p>
      <input aria-label="Nome dello strumento" value={name} onChange={(e) => setName(e.target.value)} className="w-full rounded-md border border-border bg-transparent px-2 py-1.5 text-text-primary" />
      <input aria-label="Quando usarlo" placeholder="Quando usarlo (es. elenca i container Docker)" value={desc} onChange={(e) => setDesc(e.target.value)} className="w-full rounded-md border border-border bg-transparent px-2 py-1.5 text-text-primary" />
      {error && <p className="text-status-warn" data-testid="save-tool-error">{error}</p>}
      <div className="flex gap-2">
        <button type="button" disabled={busy || !name.trim() || !desc.trim()} onClick={submit} data-testid="save-tool-submit" className="rounded-md bg-accent px-3 py-1.5 text-white disabled:opacity-40">{busy ? "Salvo…" : "Salva"}</button>
        <button type="button" disabled={busy} onClick={() => setOpen(false)} className="rounded-md px-3 py-1.5 text-text-muted hover:text-text-secondary">Annulla</button>
      </div>
    </div>
  );
}
