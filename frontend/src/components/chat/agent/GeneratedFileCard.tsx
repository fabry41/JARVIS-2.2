"use client";

import React, { useEffect, useState } from "react";
import { Download, FileText, ImageIcon } from "lucide-react";
import { apiFetchFile } from "@/lib/api";
import type { GeneratedFile } from "@/lib/agui";

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10 * 1024 ? 1 : 0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function expiryNote(expires: number, now: number): string {
  if (!expires) return "";
  const days = Math.ceil((expires * 1000 - now) / 86_400_000);
  if (days <= 0) return "scaduto";
  return days === 1 ? "disponibile ancora 1 giorno" : `disponibile ancora ${days} giorni`;
}

/** Scheda di un file o di un'immagine creati da JARVIS: anteprima per le immagini, pulsante «Scarica» con il token. */
export default function GeneratedFileCard({ file }: { file: GeneratedFile }) {
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const isImage = file.kind === "image";

  useEffect(() => {
    if (!isImage) return;
    let revoked: string | null = null;
    let cancelled = false;
    apiFetchFile(file.id)
      .then((blob) => {
        if (cancelled) return;
        revoked = URL.createObjectURL(blob);
        setUrl(revoked);
      })
      .catch((e: Error) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
      if (revoked) URL.revokeObjectURL(revoked);
    };
  }, [file.id, isImage]);

  async function download() {
    setBusy(true);
    setError(null);
    try {
      const blob = await apiFetchFile(file.id);
      const href = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = href;
      a.download = file.name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(href), 1000);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Impossibile scaricare il file.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="my-2 max-w-md overflow-hidden rounded-lg border border-border bg-surface-raised" data-testid="generated-file">
      {isImage && url && (
        // eslint-disable-next-line @next/next/no-img-element
        <img src={url} alt={file.name} className="max-h-80 w-full object-contain bg-black/20" data-testid="generated-image" />
      )}
      <div className="flex items-center gap-3 p-3">
        {isImage ? <ImageIcon className="h-5 w-5 shrink-0 text-text-muted" /> : <FileText className="h-5 w-5 shrink-0 text-text-muted" />}
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm text-text-primary" title={file.name}>{file.name}</p>
          <p className="text-xs text-text-muted">
            {formatSize(file.size)}
            {expiryNote(file.expires, Date.now()) ? ` · ${expiryNote(file.expires, Date.now())}` : ""}
          </p>
        </div>
        <button
          type="button"
          onClick={download}
          disabled={busy}
          aria-label={`Scarica ${file.name}`}
          className="flex shrink-0 items-center gap-1.5 rounded-md border border-border px-2.5 py-1.5 text-xs text-text-secondary hover:bg-white/5 disabled:opacity-50"
        >
          <Download className="h-3.5 w-3.5" />
          Scarica
        </button>
      </div>
      {error && <p className="px-3 pb-2 text-xs text-status-warn" data-testid="generated-file-error">{error}</p>}
    </div>
  );
}
