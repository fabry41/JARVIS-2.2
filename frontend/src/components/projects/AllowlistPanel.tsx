"use client";

import React, { useState } from "react";
import { FolderPlus, Loader2, Trash2 } from "lucide-react";
import { Button, Card, Input, SectionLabel } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import { formatWhen, rootStatusInfo, validateRootInput } from "@/lib/tools";
import { useToolsStore } from "@/store/tools";
import ConfirmDialog from "./ConfirmDialog";

export default function AllowlistPanel() {
  const policy = useToolsStore((s) => s.policy);
  const busy = useToolsStore((s) => s.busy);
  const addRoot = useToolsStore((s) => s.addRoot);
  const removeRoot = useToolsStore((s) => s.removeRoot);
  const [path, setPath] = useState("");
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);

  const roots = policy?.allowlist ?? [];
  const adding = !!busy["root:add"];

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const problem = validateRootInput(path);
    setFieldError(problem);
    if (problem) return;
    if (await addRoot(path.trim())) setPath("");
  };

  const confirmRemove = async () => {
    const target = removing;
    setRemoving(null);
    if (target) await removeRoot(target);
  };

  return (
    <section aria-labelledby="al-title" className="flex flex-col gap-3">
      <SectionLabel>
        <span id="al-title">Cartelle autorizzate</span>
      </SectionLabel>
      <Card className="flex flex-col gap-4 p-4">
        <p className="text-xs leading-relaxed text-text-secondary">
          L&apos;agente può leggere solo i file dentro queste cartelle, e solo se il kill switch «File» è attivo. I percorsi sono quelli
          visti dal backend: in Docker la cartella del progetto deve essere montata come volume.
        </p>

        {!policy ? (
          <p className="text-xs text-text-muted">Elenco non disponibile: lo stato dei permessi non è stato letto.</p>
        ) : roots.length === 0 ? (
          <p className="rounded-lg border border-dashed border-border-strong px-3 py-4 text-center text-xs text-text-muted" data-testid="al-empty">
            Nessuna cartella autorizzata: l&apos;agente non può leggere alcun file.
          </p>
        ) : (
          <ul className="flex flex-col gap-2" data-testid="al-list">
            {roots.map((root) => {
              const info = rootStatusInfo(root.status);
              const removingThis = !!busy[`root:remove:${root.path}`];
              return (
                <li
                  key={root.path}
                  className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-white/5 bg-surface-overlay px-3 py-2"
                >
                  <code className="min-w-0 flex-1 break-all font-mono text-xs text-text-primary">{root.display || root.path}</code>
                  <span
                    title={info.hint}
                    className={cn(
                      "rounded-full border px-2 py-0.5 text-2xs font-medium",
                      info.level === "ok" && "border-status-ok/20 bg-status-ok/10 text-status-ok",
                      info.level === "warn" && "border-status-warn/30 bg-status-warn/10 text-status-warn",
                      info.level === "error" && "border-status-error/30 bg-status-error/10 text-status-error",
                      info.level === "unknown" && "border-white/10 bg-white/5 text-text-muted"
                    )}
                  >
                    {info.label}
                  </span>
                  <span className="text-2xs text-text-muted">{formatWhen(root.added_at)}</span>
                  <Button
                    size="sm"
                    variant="danger"
                    onClick={() => setRemoving(root.path)}
                    disabled={removingThis}
                    aria-label={`Revoca ${root.path}`}
                  >
                    {removingThis ? <Loader2 className="h-3 w-3 animate-spin" aria-hidden /> : <Trash2 className="h-3 w-3" aria-hidden />}
                    Revoca
                  </Button>
                </li>
              );
            })}
          </ul>
        )}

        <form onSubmit={submit} className="flex flex-col gap-2 sm:flex-row sm:items-end" noValidate>
          <div className="flex-1">
            <Input
              label="Aggiungi cartella"
              value={path}
              onChange={(e) => {
                setPath(e.target.value);
                if (fieldError) setFieldError(null);
              }}
              placeholder="C:\Users\te\Progetti\app  oppure  /workspace/app"
              error={fieldError ?? undefined}
              autoComplete="off"
              spellCheck={false}
              disabled={adding}
            />
          </div>
          <Button type="submit" disabled={adding || !policy} aria-label="Autorizza cartella">
            {adding ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <FolderPlus className="h-4 w-4" aria-hidden />}
            Autorizza
          </Button>
        </form>
      </Card>

      <ConfirmDialog
        open={removing !== null}
        title="Revocare la cartella?"
        confirmLabel="Revoca"
        tone="danger"
        onConfirm={() => void confirmRemove()}
        onCancel={() => setRemoving(null)}
      >
        L&apos;agente non potrà più leggere i file in <code className="break-all font-mono text-text-primary">{removing}</code>. I file non
        vengono toccati.
      </ConfirmDialog>
    </section>
  );
}
