import React from "react";
import { createRoot, Root } from "react-dom/client";
import { act } from "react-dom/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { splitReasoning } from "@/lib/reasoning";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const tick = (ms = 60) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });

let root: Root | null = null;
let host: HTMLDivElement | null = null;
let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
const enc = new TextEncoder();
const sse = (obj: unknown) => `data: ${JSON.stringify(obj)}\n\n`;
const push = async (text: string) => { controller!.enqueue(enc.encode(text)); await tick(); };

function mockFetch() {
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url).replace("http://localhost:8000", "");
    if (u === "/chat/completions") {
      const body = new ReadableStream<Uint8Array>({ start(c) { controller = c; } });
      return { ok: true, status: 200, body } as any;
    }
    return { ok: true, status: 200, statusText: "ok", json: async () => [] } as any;
  }));
}

async function mount(el: React.ReactElement) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => { root!.render(el); });
}

beforeEach(() => {
  localStorage.clear();
  vi.resetModules();
  mockFetch();
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(async () => {
  if (root) { await act(async () => root!.unmount()); root = null; }
  host?.remove();
  vi.unstubAllGlobals();
});

async function freshStore() {
  localStorage.setItem("jarvis-store", JSON.stringify({ state: { token: "t", username: "u" }, version: 0 }));
  // Questi test verificano la chat classica (/chat/completions): la modalità agente ha i suoi test in agui.test.tsx.
  const st = (await import("@/store")).useJarvisStore;
  st.getState().updateSettings({ agentMode: false });
  return st;
}

describe("splitReasoning", () => {
  it("testo normale: invariato", () => {
    expect(splitReasoning("Ciao **mondo**")).toEqual({ reasoning: "", answer: "Ciao **mondo**", thinking: false });
  });
  it("blocco chiuso", () => {
    expect(splitReasoning("<think>penso</think>\n\nRisposta")).toEqual({ reasoning: "penso", answer: "Risposta", thinking: false });
  });
  it("blocco ancora aperto = sta pensando", () => {
    expect(splitReasoning("<think>sto pensando")).toEqual({ reasoning: "sto pensando", answer: "", thinking: true });
  });
  it("tag a metà non compare nella risposta", () => {
    expect(splitReasoning("<thi").answer).toBe("");
    expect(splitReasoning("<think").answer).toBe("");
    expect(splitReasoning("<b>ciao</b>").answer).toBe("<b>ciao</b>");
  });
  it("tag maiuscoli e alternativi", () => {
    expect(splitReasoning("<THINKING>x</THINKING>ok").answer).toBe("ok");
    expect(splitReasoning("<reasoning>x</reasoning>ok").reasoning).toBe("x");
  });
});

describe("chat con modello che ragiona", () => {
  it("il pensiero arriva a parte: si vede in diretta, si chiude da solo e non finisce nella risposta", async () => {
    const store = await freshStore();
    const { default: ChatView } = await import("@/components/chat/ChatView");
    await mount(<ChatView />);

    const suggestion = Array.from(host!.querySelectorAll("button")).find((b) => b.textContent?.includes("FFT"))!;
    await act(async () => { suggestion.click(); });
    await tick();
    expect(host!.querySelector('[role="status"]')).toBeTruthy();                    // Thinking Orb prima di qualsiasi chunk

    await push(sse({ chat_id: "c1", event: "session_ready" }));
    await push(sse({ event: "reasoning", content: "Okay, devo spiegare la FFT. " }));
    expect(host!.textContent).toContain("Sto ragionando");
    expect(host!.textContent).toContain("Okay, devo spiegare la FFT.");
    const toggle = () => host!.querySelector("button[aria-expanded]") as HTMLButtonElement;
    expect(toggle().getAttribute("aria-expanded")).toBe("true");                    // aperto mentre pensa

    await push(sse({ event: "reasoning", content: "Partirò dalla definizione." }));
    expect(store.getState().streamingMessage?.reasoning).toBe("Okay, devo spiegare la FFT. Partirò dalla definizione.");

    await push(sse({ choices: [{ delta: { content: "La FFT è " } }] }));
    await push(sse({ choices: [{ delta: { content: "un algoritmo veloce." } }] }));
    expect(toggle().getAttribute("aria-expanded")).toBe("false");                   // si chiude quando inizia la risposta
    expect(toggle().textContent).toContain("Ragionamento");
    expect(store.getState().streamingMessage?.content).toBe("La FFT è un algoritmo veloce.");

    await push("data: [DONE]\n\n");
    controller!.close();
    await tick(100);
    const last = store.getState().messages.at(-1)!;
    expect(last.role).toBe("assistant");
    expect(last.content).toBe("La FFT è un algoritmo veloce.");                    // nessun pensiero nella risposta
    expect(last.reasoning).toContain("Okay, devo spiegare la FFT.");
    expect(store.getState().isStreaming).toBe(false);
    expect(host!.textContent).toContain("La FFT è un algoritmo veloce.");

    // l'utente può riaprire il blocco a mano
    await act(async () => { toggle().click(); });
    expect(toggle().getAttribute("aria-expanded")).toBe("true");
  });

  it("modello senza ragionamento: nessun blocco", async () => {
    const store = await freshStore();
    const { default: ChatView } = await import("@/components/chat/ChatView");
    await mount(<ChatView />);
    const suggestion = Array.from(host!.querySelectorAll("button")).find((b) => b.textContent?.includes("FFT"))!;
    await act(async () => { suggestion.click(); });
    await tick();
    await push(sse({ choices: [{ delta: { content: "Risposta secca." } }] }));
    await push("data: [DONE]\n\n");
    controller!.close();
    await tick(100);
    const reasoningToggle = Array.from(host!.querySelectorAll("button")).find((b) => /agionamento|ragionando/.test(b.textContent ?? ""));
    expect(reasoningToggle).toBeUndefined();
    expect(host!.textContent).toContain("Risposta secca.");
    expect(store.getState().messages.at(-1)!.reasoning).toBeUndefined();
  });

  it("messaggi salvati in passato con <think> nel testo: si mostra la risposta e il pensiero va nel blocco", async () => {
    const store = await freshStore();
    const { default: ChatView } = await import("@/components/chat/ChatView");
    await mount(<ChatView />);
    await act(async () => {
      store.getState().setMessages([
        { id: "a", role: "user", content: "domanda", created_at: "x" },
        { id: "b", role: "assistant", content: "<think>Okay, l'utente chiede un pensiero.</think>\n\nEcco il pensiero ragionato.", created_at: "x" },
      ] as any);
    });
    expect(host!.textContent).toContain("Ecco il pensiero ragionato.");
    expect(host!.textContent).not.toContain("<think>");
    const toggle = host!.querySelector("button[aria-expanded]") as HTMLButtonElement;
    expect(toggle.textContent).toContain("Ragionamento");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
  });

  it("appendStreamChunk non perde il ragionamento già ricevuto", async () => {
    const store = await freshStore();
    store.getState().appendStreamReasoning("pensiero");
    store.getState().appendStreamChunk("risposta");
    expect(store.getState().streamingMessage).toEqual({ role: "assistant", content: "risposta", isStreaming: true, reasoning: "pensiero" });
  });
});
