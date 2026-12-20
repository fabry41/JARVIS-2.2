import { useCallback, useEffect, useRef, useState } from "react";
import { apiListLayers, type LayersSummary } from "@/lib/layers";

export const LAYERS_POLL_MS = 3000;

/** Sintesi dei livelli di tutti i documenti (per i badge). Si rilegge ogni pochi secondi finché un livello è «in corso». */
export function useLayers(): { layers: LayersSummary; reload: () => Promise<void> } {
  const [layers, setLayers] = useState<LayersSummary>({});
  const alive = useRef(true);

  const reload = useCallback(async () => {
    try {
      const next = await apiListLayers();
      if (alive.current) setLayers(next);
    } catch {
      // i badge sono un'informazione in più: se la chiamata fallisce restano quelli già noti
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    void reload();
    return () => {
      alive.current = false;
    };
  }, [reload]);

  const anyRunning = Object.values(layers).some((per) => Object.values(per).includes("running"));
  useEffect(() => {
    if (!anyRunning) return;
    const t = setInterval(() => void reload(), LAYERS_POLL_MS);
    return () => clearInterval(t);
  }, [anyRunning, reload]);

  return { layers, reload };
}
