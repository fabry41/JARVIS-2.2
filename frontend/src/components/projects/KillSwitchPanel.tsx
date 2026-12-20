"use client";

import React, { useState } from "react";
import { Loader2, ShieldAlert, ShieldCheck, TerminalSquare, FolderOpen, Globe, Network, Monitor } from "lucide-react";
import { Button, Card, SectionLabel } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import { KILL_SWITCHES, killSwitchInfo } from "@/lib/tools";
import { useToolsStore } from "@/store/tools";
import type { KillSwitchName } from "@/types";
import ConfirmDialog from "./ConfirmDialog";

const ICONS: Record<KillSwitchName, React.ElementType> = {
  host_terminal: Monitor,
  terminal: TerminalSquare,
  filesystem: FolderOpen,
  external: Globe,
  knowledge: Network,
};

export default function KillSwitchPanel() {
  const policy = useToolsStore((s) => s.policy);
  const busy = useToolsStore((s) => s.busy);
  const setBlocked = useToolsStore((s) => s.setBlocked);
  const [confirming, setConfirming] = useState<KillSwitchName | null>(null);

  const blockedOf = (name: KillSwitchName): boolean | null => {
    if (!policy) return null; // stato sconosciuto: non si fa credere che sia bloccato né attivo
    return policy.kill_switches?.[name] !== false; // dato mancante = bloccato (fail-closed)
  };

  const confirm = async () => {
    const name = confirming;
    if (!name) return;
    const ok = await setBlocked(name, false);
    if (ok) setConfirming(null);
    else setConfirming(null); // l'errore compare nel riquadro rosso della pagina
  };

  return (
    <section aria-labelledby="ks-title" className="flex flex-col gap-3">
      <SectionLabel>
        <span id="ks-title">Kill switch</span>
      </SectionLabel>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {KILL_SWITCHES.map((ks) => {
          const Icon = ICONS[ks.name];
          const blocked = blockedOf(ks.name);
          const working = !!busy[`kill:${ks.name}`] || !!busy["kill:all"];
          return (
            <Card key={ks.name} className="flex flex-col gap-3 p-4" data-testid={`ks-${ks.name}`}>
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="flex min-w-0 items-center gap-2">
                  <Icon className="h-4 w-4 text-text-muted" aria-hidden />
                  <h3 className="text-sm font-semibold text-text-primary">{ks.label}</h3>
                </div>
                <span
                  data-testid={`ks-${ks.name}-state`}
                  className={cn(
                    "inline-flex flex-shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border px-2 py-0.5 text-2xs font-medium",
                    blocked === true && "border-status-ok/20 bg-status-ok/10 text-status-ok",
                    blocked === false && "border-status-warn/30 bg-status-warn/10 text-status-warn",
                    blocked === null && "border-white/10 bg-white/5 text-text-muted"
                  )}
                >
                  {blocked === true ? <ShieldCheck className="h-3 w-3" aria-hidden /> : <ShieldAlert className="h-3 w-3" aria-hidden />}
                  {blocked === null ? "Stato sconosciuto" : blocked ? "Bloccato" : "Attivo"}
                </span>
              </div>
              <p className="flex-1 text-xs leading-relaxed text-text-secondary">{ks.description}</p>
              <div className="flex items-center gap-2">
                {blocked === false ? (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => void setBlocked(ks.name, true)}
                    disabled={working}
                    aria-label={`Blocca ${ks.label}`}
                  >
                    {working && <Loader2 className="h-3 w-3 animate-spin" aria-hidden />}
                    Blocca
                  </Button>
                ) : (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => setConfirming(ks.name)}
                    disabled={working || blocked === null}
                    aria-label={`Sblocca ${ks.label}`}
                  >
                    {working && <Loader2 className="h-3 w-3 animate-spin" aria-hidden />}
                    Sblocca…
                  </Button>
                )}
              </div>
            </Card>
          );
        })}
      </div>

      <ConfirmDialog
        open={confirming !== null}
        title={confirming ? `Sbloccare «${killSwitchInfo(confirming).label}»?` : ""}
        confirmLabel="Sblocca"
        onConfirm={() => void confirm()}
        onCancel={() => setConfirming(null)}
      >
        {confirming ? killSwitchInfo(confirming).unlockWarning : null}
      </ConfirmDialog>
    </section>
  );
}
