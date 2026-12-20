import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  apiKgSources: vi.fn(), apiKgGraph: vi.fn(), apiKgCancel: vi.fn(), apiKgDelete: vi.fn(),
}));
vi.mock("@/lib/knowledge", async (orig) => ({ ...(await orig<typeof import("@/lib/knowledge")>()), ...api }));
vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiRequest: vi.fn() }));

import { ApiError } from "@/lib/api";
import { useKnowledgeStore } from "./knowledge";

const src = (id: string) => ({ id, title: id, status: "ready" }) as never;
const graph = (n: number) => ({ nodes: Array.from({ length: n }, (_, i) => ({ id: `n${i}` })), edges: [], total_entities: n, total_relations: 0 }) as never;
const deferred = <T,>() => {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
};

beforeEach(() => {
  Object.values(api).forEach((f) => f.mockReset());
  useKnowledgeStore.getState().reset();
});

describe("useKnowledgeStore", () => {
  it("loadSources: carica e segnala l'errore con il testo del backend", async () => {
    api.apiKgSources.mockResolvedValueOnce([src("a")]);
    await useKnowledgeStore.getState().loadSources();
    expect(useKnowledgeStore.getState()).toMatchObject({ sourcesLoaded: true, sourcesError: null });
    expect(useKnowledgeStore.getState().sources).toHaveLength(1);
    api.apiKgSources.mockRejectedValueOnce(new ApiError(503, "x"));
    await useKnowledgeStore.getState().loadSources();
    expect(useKnowledgeStore.getState().sourcesError).toMatch(/KNOWLEDGE_ENABLED/);
    expect(useKnowledgeStore.getState().sources).toHaveLength(1); // l'elenco precedente non sparisce per un errore
  });

  it("una risposta più vecchia non sovrascrive una più recente (fonti)", async () => {
    const slow = deferred<unknown[]>();
    api.apiKgSources.mockReturnValueOnce(slow.promise).mockResolvedValueOnce([src("nuova")]);
    const first = useKnowledgeStore.getState().loadSources();
    await useKnowledgeStore.getState().loadSources();
    slow.resolve([src("vecchia")]);
    await first;
    expect(useKnowledgeStore.getState().sources.map((s) => s.id)).toEqual(["nuova"]);
  });

  it("una risposta più vecchia non sovrascrive una più recente (grafo)", async () => {
    const slow = deferred<unknown>();
    api.apiKgGraph.mockReturnValueOnce(slow.promise).mockResolvedValueOnce(graph(3));
    const first = useKnowledgeStore.getState().loadGraph("a");
    await useKnowledgeStore.getState().loadGraph("b");
    slow.resolve(graph(1));
    await first;
    expect(useKnowledgeStore.getState().graph?.nodes).toHaveLength(3);
    expect(useKnowledgeStore.getState().graphSourceId).toBe("b");
    expect(useKnowledgeStore.getState().graphLoading).toBe(false);
  });

  it("loadGraph: errore → grafo svuotato e messaggio", async () => {
    api.apiKgGraph.mockRejectedValueOnce(new ApiError(404, "Fonte non trovata."));
    await useKnowledgeStore.getState().loadGraph("zzz");
    expect(useKnowledgeStore.getState()).toMatchObject({ graph: null, graphError: "Fonte non trovata.", graphLoading: false });
  });

  it("deleteSource: elimina, ricarica le fonti e, se il grafo mostrato era di quella fonte, torna al grafo intero", async () => {
    useKnowledgeStore.setState({ graphSourceId: "a" });
    api.apiKgDelete.mockResolvedValueOnce(undefined);
    api.apiKgSources.mockResolvedValue([]);
    api.apiKgGraph.mockResolvedValueOnce(graph(0));
    expect(await useKnowledgeStore.getState().deleteSource("a")).toBe(true);
    expect(api.apiKgDelete).toHaveBeenCalledWith("a");
    expect(api.apiKgGraph).toHaveBeenCalledWith(null);
    expect(useKnowledgeStore.getState().busy).toEqual({});
  });

  it("deleteSource di un'altra fonte non tocca il grafo mostrato", async () => {
    useKnowledgeStore.setState({ graphSourceId: "a" });
    api.apiKgDelete.mockResolvedValueOnce(undefined);
    api.apiKgSources.mockResolvedValue([]);
    await useKnowledgeStore.getState().deleteSource("b");
    expect(api.apiKgGraph).not.toHaveBeenCalled();
  });

  it("azione in corso: un secondo click sulla stessa fonte è ignorato", async () => {
    const slow = deferred<undefined>();
    api.apiKgDelete.mockReturnValueOnce(slow.promise);
    api.apiKgSources.mockResolvedValue([]);
    const first = useKnowledgeStore.getState().deleteSource("a");
    expect(await useKnowledgeStore.getState().deleteSource("a")).toBe(false);
    expect(api.apiKgDelete).toHaveBeenCalledTimes(1);
    slow.resolve(undefined);
    expect(await first).toBe(true);
  });

  it("azione fallita: messaggio d'errore, occupato rilasciato, false", async () => {
    api.apiKgCancel.mockRejectedValueOnce(new ApiError(409, "Già finita."));
    expect(await useKnowledgeStore.getState().cancelSource("a")).toBe(false);
    expect(useKnowledgeStore.getState()).toMatchObject({ actionError: "Già finita.", busy: {} });
    useKnowledgeStore.getState().clearActionError();
    expect(useKnowledgeStore.getState().actionError).toBeNull();
  });

  it("reset: svuota tutto e invalida le richieste in volo", async () => {
    const slow = deferred<unknown[]>();
    api.apiKgSources.mockReturnValueOnce(slow.promise);
    const pending = useKnowledgeStore.getState().loadSources();
    useKnowledgeStore.getState().reset();
    slow.resolve([src("a")]);
    await pending;
    expect(useKnowledgeStore.getState().sources).toEqual([]);
  });
});
