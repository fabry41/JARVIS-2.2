// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useJarvisStore } from "@/store";
import { useAgentStore } from "@/store/agent";
import { reconcileRun, recoverAfterDrop, resetRunStream, touchRunStream } from "@/lib/runStream";

const enc = new TextEncoder();
const sse = (events: object[]) =>
  new Response(new ReadableStream({ start(c) { events.forEach((e) => c.enqueue(enc.encode(`data: ${JSON.stringify(e)}\n\n`))); c.close(); } }), {
    status: 200, headers: { "Content-Type": "text/event-stream" },
  });
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

let calls: string[];
function mockFetch(handler: (url: string) => Response | Promise<Response>) {
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    return handler(url);
  }));
}

const CHAT_WITH_ANSWER = { id: "c1", title: "t", messages: [{ role: "user", content: "x" }, { role: "assistant", content: "Fatto." }], doc_ids: [] };

beforeEach(() => {
  resetRunStream();
  useAgentStore.getState().reset();
  useJarvisStore.setState({ token: "tok", activeChatId: "c1", isStreaming: false, messages: [], streamingMessage: null });
});
afterEach(() => vi.unstubAllGlobals());

describe("riattacco dell'esecuzione in background", () => {
  it("esecuzione viva e nessuno stream locale (pagina ricaricata): riattacca da seq 0 e a fine corsa rilegge la chat", async () => {
    mockFetch((url) => {
      if (url.includes("/agent/runs/r1/events")) {
        return sse([
          { event: "reattached", run_id: "r1", chat_id: "c1", after: 0, finished: false },
          { event: "run_started", run_id: "r1", seq: 1, chat_id: "c1", model: "m", max_steps: 5, tools: [] },
          { event: "run_finished", run_id: "r1", seq: 2, status: "completed" },
        ]);
      }
      if (url.endsWith("/agent/runs")) return json({ runs: [{ run_id: "r1", chat_id: "c1", attached: 0, last_seq: 1, waiting_approval: false }] });
      if (url.includes("/chats/c1")) return json(CHAT_WITH_ANSWER);
      return json({}, 404);
    });
    await reconcileRun();
    expect(calls.some((u) => u.includes("/agent/runs/r1/events?after=0"))).toBe(true);
    expect(useJarvisStore.getState().messages.at(-1)?.content).toBe("Fatto.");
    expect(useJarvisStore.getState().isStreaming).toBe(false);
    expect(useAgentStore.getState().run).toBeNull();
  });

  it("stream locale sano (evento appena ricevuto): non riattacca", async () => {
    useAgentStore.getState().dispatch({ event: "run_started", run_id: "r1", chat_id: "c1" });
    useJarvisStore.setState({ isStreaming: true });
    touchRunStream();
    mockFetch((url) => (url.endsWith("/agent/runs") ? json({ runs: [{ run_id: "r1", chat_id: "c1", attached: 1, last_seq: 3, waiting_approval: false }] }) : json({}, 404)));
    await reconcileRun();
    expect(calls.some((u) => u.includes("/events"))).toBe(false);
  });

  it("riattacco con run già in corso: chiede solo gli eventi dopo l'ultimo seq visto", async () => {
    useAgentStore.getState().dispatch({ event: "run_started", run_id: "r1", chat_id: "c1" });
    useAgentStore.getState().dispatch({ event: "thought", run_id: "r1", seq: 4, step: 1, content: "…" });
    useJarvisStore.setState({ isStreaming: true });                 // nessun evento recente: stream morto
    mockFetch((url) => {
      if (url.includes("/events")) return sse([{ event: "run_finished", run_id: "r1", seq: 5, status: "completed" }]);
      if (url.endsWith("/agent/runs")) return json({ runs: [{ run_id: "r1", chat_id: "c1", attached: 0, last_seq: 4, waiting_approval: true }] });
      return json(CHAT_WITH_ANSWER);
    });
    await reconcileRun();
    expect(calls.some((u) => u.includes("/events?after=4"))).toBe(true);
  });

  it("nessuna esecuzione viva ma lo schermo credeva che girasse: rilegge la risposta dal database", async () => {
    useAgentStore.getState().dispatch({ event: "run_started", run_id: "r1", chat_id: "c1" });
    useAgentStore.getState().dispatch({ event: "route_decided", route: "agent", stream: "agui" });
    useJarvisStore.setState({ isStreaming: true });
    mockFetch((url) => (url.endsWith("/agent/runs") ? json({ runs: [] }) : json(CHAT_WITH_ANSWER)));
    await reconcileRun();
    expect(useJarvisStore.getState().messages.at(-1)?.content).toBe("Fatto.");
    expect(useJarvisStore.getState().isStreaming).toBe(false);
    expect(useAgentStore.getState().run).toBeNull();
  });

  it("server non raggiungibile: non cambia nulla (si riprova al prossimo ritorno)", async () => {
    useJarvisStore.setState({ isStreaming: true });
    mockFetch(() => { throw new TypeError("Load failed"); });
    await reconcileRun();
    expect(useJarvisStore.getState().isStreaming).toBe(true);
  });

  it("errore di rete mentre l'app era in primo piano e server muto: errore subito, senza attese", async () => {
    mockFetch(() => { throw new TypeError("Load failed"); });
    const t0 = Date.now();
    await recoverAfterDrop("c1", new Error("boom"));
    expect(Date.now() - t0).toBeLessThan(500);
    expect(useAgentStore.getState().run?.status).toBe("failed");
  });

  it("errore di rete ma l'esecuzione è viva: nessun errore rosso, si riattacca", async () => {
    mockFetch((url) => {
      if (url.includes("/events")) return sse([{ event: "run_started", run_id: "r9", seq: 1, chat_id: "c1" }, { event: "run_finished", run_id: "r9", seq: 2, status: "completed" }]);
      if (url.endsWith("/agent/runs")) return json({ runs: [{ run_id: "r9", chat_id: "c1", attached: 0, last_seq: 1, waiting_approval: false }] });
      return json(CHAT_WITH_ANSWER);
    });
    await recoverAfterDrop("c1", new Error("Load failed"));
    expect(useAgentStore.getState().run?.error).toBeUndefined();
    expect(useJarvisStore.getState().messages.at(-1)?.content).toBe("Fatto.");
  });
});
