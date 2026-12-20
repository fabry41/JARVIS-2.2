import React from "react";
import { cn } from "@/lib/utils";
import { LAYER_IDS, layerBadgeTitle, type LayerId, type LayerStatus } from "@/lib/layers";

/** Badge L0/L1/L2 di un documento: pieno = pronto, tratteggiato = non generato, animato = in corso. */
export default function LayerBadges({ statuses }: { statuses: Record<LayerId, LayerStatus> }) {
  return (
    <span className="inline-flex items-center gap-1" role="list" aria-label="Livelli di conoscenza">
      {LAYER_IDS.map((l) => {
        const st = statuses[l];
        return (
          <span
            key={l}
            role="listitem"
            title={layerBadgeTitle(l, st)}
            data-layer={l}
            data-status={st}
            className={cn(
              "rounded-full border px-1.5 py-0.5 text-2xs font-medium leading-none",
              st === "ready" && "border-status-ok/30 bg-status-ok/10 text-status-ok",
              st === "running" && "animate-pulse border-accent/40 bg-accent-muted text-accent-hover",
              st === "failed" && "border-status-error/30 bg-status-error/10 text-status-error",
              st === "stale" && "border-status-warn/30 bg-status-warn/10 text-status-warn",
              st === "none" && "border-dashed border-white/15 text-text-muted"
            )}
          >
            {l}
            <span className="sr-only"> {st}</span>
          </span>
        );
      })}
    </span>
  );
}
