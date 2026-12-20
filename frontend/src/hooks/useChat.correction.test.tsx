// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useChat } from "./useChat";
import { useJarvisStore } from "@/store";
import { useAgentStore } from "@/store/agent";
import type { ChatMessage } from "@/types";
import type { MessageRoute } from "@/lib/route";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const u = (id: string, content: string): ChatMessage => ({ id, role: "user", content, created_at: "" });
const a = (id: string, content: string, route?: MessageRoute): ChatMessage => ({ id, role: "assistant", content, created_at: "", ...(route ? { route } : {}) });
let api: ReturnType<typeof useChat>;
let calls: { url: string; body?: Record<string, unknown> }[];
let failCorrection = false;
let host: HTMLElement; let root: Root;
function Probe() { api = useChat(); return null; }

const AUTO: MessageRoute = { route: "direct", origin: "auto", engine: { source: "decision", reason: null, modelRoute: "direct", modelConfidence: 0.9, heuristicRoute: "direct", agree: true, latencyMs: 200 } };

function setup(routeChoice: string, answerRoute: MessageRoute | undefined) {
  useJarvisStore.setState({ token: "t", activeChatId: "c1", isStreaming: false, streamingMessage: null, routeChoice: routeChoice as never,
    messages: [u("1", "Quanta memoria libera ho?"), a("2", "Non lo so", answerRoute)] });
}

beforeEach(async () => {
  calls = []; failCorrection = false;
  useAgentStore.getState().reset();
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const s = String(url);
    calls.push({ url: s, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const json = (o: unknown, status = 200) => new Response(JSON.stringify(o), { status, headers: { "Content-Type": "application/json" } });
    if (s.endsWith("/router/corrections")) return failCorrection ? json({ message: "boom" }, 500) : json({ recorded: true }, 202);
    if (s.includes("/truncate")) return json({ kept: 0, deleted: 2 });
    if (s.endsWith("/chats")) return json([]);
    return new Response(new TextEncoder().encode('data: {"event":"route_decided","stream":"completions","route":"agent","source":"forced"}\n\ndata: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'), { status: 200, headers: { "Content-Type": "text/event-stream" } });
  }));
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
  await act(async () => { root.render(<Probe />); });
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); useJarvisStore.setState({ routeChoice: "auto" as never }); });

const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 40)); });
const corrections = () => calls.filter((c) => c.url.endsWith("/router/corrections"));

describe("correzione della rotta nella rigenerazione", () => {
  it("rigenerare con una rotta manuale diversa da quella automatica registra la correzione", async () => {
    setup("agent", AUTO);
    await act(async () => { await api.restartFrom(0); });
    await settle();
    expect(corrections()).toHaveLength(1);
    expect(corrections()[0].body).toEqual({ auto_route: "direct", manual_route: "agent", engine_source: "decision", message: "Quanta memoria libera ho?", chat_id: "c1" });
    expect(calls.some((c) => c.url.endsWith("/chat/auto"))).toBe(true);        // la rigenerazione parte comunque
  });
  it.each([
    ["Auto: nessuna scelta manuale", "auto", AUTO],
    ["stessa rotta", "direct", AUTO],
    ["la risposta era già manuale", "agent", { ...AUTO, origin: "manual" as const }],
    ["la risposta non ha dati di rotta", "agent", undefined],
  ])("nessuna correzione: %s", async (_n, choice, route) => {
    setup(choice, route as MessageRoute | undefined);
    await act(async () => { await api.restartFrom(0); });
    await settle();
    expect(corrections()).toHaveLength(0);
    expect(calls.some((c) => c.url.endsWith("/chat/auto"))).toBe(true);
  });
  it("se la registrazione fallisce la rigenerazione va avanti lo stesso", async () => {
    failCorrection = true;
    setup("web", AUTO);
    let ok = false;
    await act(async () => { ok = await api.restartFrom(0); });
    await settle();
    expect(ok).toBe(true);
    expect(corrections()).toHaveLength(1);
    expect(useJarvisStore.getState().messages.at(-1)?.content).toBe("ok");
  });
});
