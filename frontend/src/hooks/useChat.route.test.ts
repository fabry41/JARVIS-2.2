// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { buildAutoBody, documentScope, runAuto } from "./useChat";
import { useJarvisStore } from "@/store";
import { useAgentStore } from "@/store/agent";

function sseResponse(events: unknown[]): Response {
  const text = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("") + "data: [DONE]\n\n";
  return new Response(new TextEncoder().encode(text), { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

function chunk(content: string) {
  return { choices: [{ delta: { content } }] };
}

async function run(events: unknown[], choice: "auto" | "direct" | "rag" | "agent" | "web" = "auto", forceRoute?: string) {
  const fetchMock = vi.fn(async () => sseResponse(events));
  vi.stubGlobal("fetch", fetchMock);
  useJarvisStore.setState({ messages: [], isStreaming: true, streamingMessage: null, routeChoice: choice });
  await new Promise<void>((resolve) => {
    const unsubscribe = useJarvisStore.subscribe((state) => {
      if (!state.isStreaming) {
        unsubscribe();
        resolve();
      }
    });
    runAuto({
      body: { message: "ciao", force_route: forceRoute },
      token: "t",
      signal: new AbortController().signal,
      isNewChat: false,
      loadChats: async () => {},
    });
  });
  return fetchMock;
}

describe("rotta nella risposta", () => {
  beforeEach(() => useAgentStore.getState().reset());
  afterEach(() => vi.unstubAllGlobals());

  it("auto: la risposta classica porta l'etichetta della rotta scelta dal router", async () => {
    await run([{ event: "route_decided", stream: "completions", route: "rag", source: "heuristic" }, chunk("Ecco"), chunk(" fatto")]);
    const last = useJarvisStore.getState().messages.at(-1)!;
    expect(last.content).toBe("Ecco fatto");
    expect(last.route).toEqual({ route: "rag", origin: "auto", degradedReason: null, suggested: null });
  });

  it("manuale + degradata: l'etichetta dice cosa è stato eseguito e cosa si voleva", async () => {
    await run([
      { event: "route_decided", stream: "completions", route: "direct", source: "forced", degraded_reason: "terminal_blocked", suggested: "agent" },
      chunk("ok"),
    ]);
    expect(useJarvisStore.getState().messages.at(-1)!.route).toMatchObject({ route: "direct", origin: "manual", degradedReason: "terminal_blocked", suggested: "agent" });
  });

  it("agente (AG-UI): anche la risposta dell'agente riceve l'etichetta", async () => {
    await run([
      { event: "route_decided", stream: "agui", route: "agent", source: "llm" },
      { event: "run_started", run_id: "r1", chat_id: "c1" },
      { event: "message", run_id: "r1", step: 1, content: "Risposta dell'agente" },
    ]);
    const last = useJarvisStore.getState().messages.at(-1)!;
    expect(last.content).toBe("Risposta dell'agente");
    expect(last.route).toMatchObject({ route: "agent", origin: "auto" });
  });

  it("senza route_decided nessuna etichetta inventata", async () => {
    await run([chunk("solo testo")]);
    expect(useJarvisStore.getState().messages.at(-1)!.route).toBeUndefined();
  });

  it("force_route parte nel corpo solo quando è stato scelto a mano", async () => {
    const forced = await run([{ event: "route_decided", route: "direct", stream: "completions", source: "forced" }, chunk("x")], "direct", "direct");
    expect(JSON.parse((forced.mock.calls[0] as unknown as [string, { body: string }])[1].body).force_route).toBe("direct");
    const auto = await run([chunk("x")]);
    expect(JSON.parse((auto.mock.calls[0] as unknown as [string, { body: string }])[1].body)).not.toHaveProperty("force_route");
  });
});

describe("buildAutoBody", () => {
  const input = { content: "domanda", chatId: "c1", images: [] as string[] };

  it("Auto non manda force_route", () => {
    useJarvisStore.setState({ routeChoice: "auto" });
    expect(buildAutoBody(useJarvisStore.getState(), input)).not.toHaveProperty("force_route");
  });

  it("ogni rotta manuale viene inviata così com'è", () => {
    for (const r of ["direct", "rag", "agent", "web"] as const) {
      useJarvisStore.setState({ routeChoice: r });
      expect(buildAutoBody(useJarvisStore.getState(), input).force_route).toBe(r);
    }
  });

  it("il resto del corpo non cambia: messaggio, chat e modello scelto", () => {
    useJarvisStore.setState({ routeChoice: "rag" });
    const body = buildAutoBody(useJarvisStore.getState(), { ...input, model: "m-x" });
    expect(body).toMatchObject({ message: "domanda", chat_id: "c1", model: "m-x", force_route: "rag" });
  });

  it("agente: a fine risposta azioni e schede passano al messaggio e il pannello live si svuota", async () => {
    await run([
      { event: "route_decided", stream: "agui", route: "agent", source: "heuristic" },
      { event: "run_started", run_id: "r1", seq: 1, model: "m", tools: ["study_create"] },
      { event: "action_proposed", run_id: "r1", seq: 2, step: 1, action_id: "a1", tool: "study_create", args: {} },
      { event: "action_success", run_id: "r1", seq: 3, step: 1, action_id: "a1", tool: "study_create", result: {} },
      { event: "artifact", run_id: "r1", seq: 4, action_id: "a1", kind: "quiz", artifact: { type: "quiz", questions: [] } },
      { event: "message", run_id: "r1", seq: 5, step: 1, content: "Pronto." },
      { event: "run_finished", run_id: "r1", seq: 6, status: "completed", steps: 1, tool_calls: 1, duration_ms: 5 },
    ]);
    const last = useJarvisStore.getState().messages.at(-1)!;
    expect(last.content).toBe("Pronto.");
    expect(last.agent?.run.actions).toHaveLength(1);
    expect(last.agent?.run.artifacts).toHaveLength(1);
    expect(last.route?.route).toBe("agent");
    expect(useAgentStore.getState().run).toBeNull(); // nessun duplicato: la prossima domanda parte da zero
  });
});

describe("trasparenza: dati e grafo", () => {
  beforeEach(() => useAgentStore.getState().reset());
  afterEach(() => vi.unstubAllGlobals());

  it("graph_context + asse dati finiscono nella rotta del messaggio", async () => {
    await run([
      { event: "route_decided", stream: "completions", route: "rag", source: "heuristic", data: { documents: [], origin: "corpus", pre_retrieval: false } },
      { event: "graph_context", entities: 8, relations: 8, evidence: 5 },
      chunk("Risposta"),
    ]);
    const last = useJarvisStore.getState().messages.at(-1)!;
    expect(last.route?.graph).toEqual({ entities: 8, relations: 8, evidence: 5 });
    expect(last.route?.data).toEqual({ documents: 0, sources: 0, origin: "corpus", preRetrieval: false });
    expect(last.content).toBe("Risposta");
  });

  it("senza graph_context nessun indicatore del grafo", async () => {
    await run([{ event: "route_decided", stream: "completions", route: "rag", source: "heuristic" }, chunk("ok")]);
    expect(useJarvisStore.getState().messages.at(-1)!.route?.graph).toBeUndefined();
  });
});

describe("richiesta: perimetro dei grafi", () => {
  const body = () => buildAutoBody(useJarvisStore.getState(), { content: "ciao", chatId: null, images: [] });
  it("le fonti scelte e «tutti i grafi» viaggiano nella richiesta automatica", () => {
    useJarvisStore.setState({ selectedSourceIds: ["s1", "s2"], searchAllGraphs: false });
    expect(body().graph_sources).toEqual(["s1", "s2"]);
    expect(body().search_all_graphs).toBeUndefined();
    useJarvisStore.setState({ searchAllGraphs: true });
    expect(body().search_all_graphs).toBe(true);
    expect(body().graph_sources).toBeUndefined();
    useJarvisStore.setState({ selectedSourceIds: [], searchAllGraphs: false });
    expect(body().graph_sources).toBeUndefined();
  });
});


describe("documentScope con i file del workspace", () => {
  const ws = { all: true, workspaceIds: ["w1", "w2"], uploadedIds: ["d1", "d2"] };
  it("senza l'interruttore del workspace resta come prima", () => {
    expect(documentScope(true, ["x"], { ...ws, all: false })).toEqual({ search_all: true });
    expect(documentScope(false, ["d1"], { ...ws, all: false })).toEqual({ doc_filters: { doc_ids: ["d1"] } });
    expect(documentScope(false, [])).toEqual({});
  });
  it("tutti i file del workspace: gli id del workspace più la scelta dei documenti caricati", () => {
    expect(documentScope(false, ["d1", "w1"], ws)).toEqual({ doc_filters: { doc_ids: ["d1", "w1", "w2"] } });
    expect(documentScope(false, [], ws)).toEqual({ doc_filters: { doc_ids: ["w1", "w2"] } });
  });
  it("con anche «tutti i documenti» si elencano tutti i caricati e tutti i file del workspace", () => {
    expect(documentScope(true, [], ws)).toEqual({ doc_filters: { doc_ids: ["d1", "d2", "w1", "w2"] } });
  });
  it("senza file del workspace indicizzati l'interruttore non cambia nulla", () => {
    expect(documentScope(true, [], { all: true, workspaceIds: [], uploadedIds: ["d1"] })).toEqual({ search_all: true });
  });
});
