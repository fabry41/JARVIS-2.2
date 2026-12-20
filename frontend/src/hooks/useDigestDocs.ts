import { useCallback, useEffect, useState } from "react";
import { apiDigestDocuments } from "@/lib/digest";

/** Documenti con Digest pronto/in corso (L1 alternativo alla Mappa). Si rilegge ogni 3 s finché uno è in corso. */
export function useDigestDocs(): { digests: { done: string[]; running: string[] }; reload: () => Promise<void> } {
  const [digests, setDigests] = useState<{ done: string[]; running: string[] }>({ done: [], running: [] });
  const reload = useCallback(() => apiDigestDocuments().then((d) => setDigests({ done: d?.done ?? [], running: d?.running ?? [] })).catch(() => undefined), []);
  useEffect(() => {
    void reload();
  }, [reload]);
  const running = digests.running.length > 0;
  useEffect(() => {
    if (!running) return;
    const t = setInterval(() => void reload(), 3000);
    return () => clearInterval(t);
  }, [running, reload]);
  return { digests, reload };
}
