// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useChat } from "./useChat";
import { useJarvisStore } from "@/store";
import { useAgentStore } from "@/store/agent";
import type { ChatMessage } from "@/types";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const m = (id: string, role: "user" | "assistant", content: string): ChatMessage => ({ id, role, content, created_at: "" });
let api: ReturnType<typeof useChat>;
let calls: { url: string; body?: unknown }[];
let truncateStatus = 200;
let host: HTMLElement;
let root: Root;

function Probe() { api = useChat(); return null; }

beforeEach(async () => {
  calls = [];
  truncateStatus = 200;
  useAgentStore.getState().reset();
  useJarvisStore.setState({
    token: "t", activeChatId: "c1", isStreaming: false, streamingMessage: null,
    messages: [m("1", "user", "primo"), m("2", "assistant", "risposta 1"), m("3", "user", "secondo"), m("4", "assistant", "risposta 2")],
  });
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    calls.push({ url: u, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (u.includes("/truncate")) return new Response(JSON.stringify(truncateStatus === 200 ? { kept: 2, deleted: 2 } : { detail: "fuori sincrono" }), { status: truncateStatus, headers: { "Content-Type": "application/json" } });
    if (u.includes("/chats/c1")) return new Response(JSON.stringify({ id: "c1", title: "t", messages: [m("1", "user", "primo")], doc_ids: [] }), { status: 200, headers: { "Content-Type": "application/json" } });
    if (u.endsWith("/chats")) return new Response("[]", { status: 200, headers: { "Content-Type": "application/json" } });
    return new Response(new TextEncoder().encode('data: {"event":"route_decided","stream":"completions","route":"direct"}\n\ndata: {"choices":[{"delta":{"content":"nuova"}}]}\n\ndata: [DONE]\n\n'), { status: 200, headers: { "Content-Type": "text/event-stream" } });
  }));
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => { root.render(<Probe />); });
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); });

const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 30)); });

describe("modifica e rigenera ripartono dal messaggio", () => {
  it("modifica: taglia la cronologia a quel punto e il testo nuovo prende il posto del vecchio (nessun doppio invio)", async () => {
    let ok = false;
    await act(async () => { ok = await api.restartFrom(2, "secondo corretto"); });
    await settle();
    expect(ok).toBe(true);
    expect(calls[0]).toMatchObject({ url: expect.stringContaining("/chats/c1/truncate"), body: { keep: 2, expect_role: "user", expect_content: "secondo" } });
    const texts = useJarvisStore.getState().messages.map((x) => x.content);
    expect(texts).toEqual(["primo", "risposta 1", "secondo corretto", "nuova"]);
    expect(texts).not.toContain("secondo");
    expect(texts).not.toContain("risposta 2");
  });

  it("rigenera: stesso testo, la vecchia risposta non resta accanto alla nuova", async () => {
    await act(async () => { await api.restartFrom(2); });
    await settle();
    expect(useJarvisStore.getState().messages.map((x) => x.content)).toEqual(["primo", "risposta 1", "secondo", "nuova"]);
  });

  it("cronologia fuori sincrono (409): si ricarica quella vera e non si invia nulla", async () => {
    truncateStatus = 409;
    let ok = true;
    await act(async () => { ok = await api.restartFrom(2, "x"); });
    await settle();
    expect(ok).toBe(false);
    expect(calls.some((c) => c.url.includes("/chat/auto"))).toBe(false);
    expect(useJarvisStore.getState().messages.map((x) => x.content)).toEqual(["primo"]);
    expect(useAgentStore.getState().run?.error?.code).toBe("history_out_of_sync");
  });

  it("non parte su un messaggio dell'assistente né durante lo streaming", async () => {
    let ok = true;
    await act(async () => { ok = await api.restartFrom(1, "x"); });
    expect(ok).toBe(false);
    useJarvisStore.setState({ isStreaming: true });
    await act(async () => { ok = await api.restartFrom(2, "x"); });
    expect(ok).toBe(false);
    expect(calls).toHaveLength(0);
  });
});
