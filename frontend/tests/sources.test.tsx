import React from "react";
import { createRoot, Root } from "react-dom/client";
import { act } from "react-dom/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { citedNumbers, confidenceOf, linkifyCitations, parseSources } from "@/lib/sources";
import MarkdownRenderer from "@/components/chat/MarkdownRenderer";
import MessageBubble from "@/components/chat/MessageBubble";
import type { SourceRef } from "@/types";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const src = (n: number, over: Partial<SourceRef> = {}): SourceRef => ({
  n,
  doc_id: `d${n}`,
  filename: `appunti-${n}.pdf`,
  pagina: n + 2,
  chunk_index: n,
  text: `Testo del passaggio ${n}.`,
  similarity: 0.5,
  relevance: null,
  by_position: false,
  ...over,
});

let root: Root | null = null;
let host: HTMLDivElement | null = null;
async function mount(el: React.ReactElement) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => { root!.render(el); });
}
const tick = (ms = 60) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });
const badge = (n: number) => host!.querySelector(`button[aria-label^="Fonte ${n}:"]`) as HTMLButtonElement | null;
const dialog = () => document.body.querySelector('[role="dialog"]') as HTMLElement | null;
const click = (el: Element) => act(async () => { el.dispatchEvent(new MouseEvent("click", { bubbles: true })); });

beforeEach(() => {
  localStorage.clear();
  vi.resetModules();
  window.scrollTo = vi.fn() as any;
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(async () => {
  if (root) { await act(async () => root!.unmount()); root = null; }
  host?.remove();
  vi.unstubAllGlobals();
});

// ---------------------------------------------------------------------------
describe("funzioni sulle fonti", () => {
  it("parseSources scarta le voci malformate e completa i campi mancanti", () => {
    const out = parseSources([
      { n: 1, doc_id: "d", filename: "a.pdf", pagina: 2, chunk_index: 0, text: "t", similarity: 0.4, relevance: 0.9, by_position: true },
      { n: 2, filename: "b.pdf", text: "t" },
      { n: "3", filename: "c.pdf", text: "t" },
      null,
      "x",
    ]);
    expect(out.map((s) => s.n)).toEqual([1, 2]);
    expect(out[0]).toMatchObject({ relevance: 0.9, by_position: true });
    expect(out[1]).toMatchObject({ pagina: 0, similarity: 0, relevance: null, by_position: false });
    expect(parseSources(undefined)).toEqual([]);
    expect(parseSources({})).toEqual([]);
  });

  it("linkifyCitations trasforma solo i numeri esistenti e non tocca codice né link veri", () => {
    const sources = [src(1), src(2)];
    expect(linkifyCitations("Vale così [1] e [2].", sources)).toBe("Vale così [1](#fonte-1) e [2](#fonte-2).");
    expect(linkifyCitations("Due fonti [1, 2].", sources)).toBe("Due fonti [1](#fonte-1)[2](#fonte-2).");
    expect(linkifyCitations("Non esiste [7] né [1, 7].", sources)).toBe("Non esiste [7] né [1, 7].");
    expect(linkifyCitations("Un array `a[1]` resta, ma [1] no.", sources)).toBe("Un array `a[1]` resta, ma [1](#fonte-1) no.");
    expect(linkifyCitations("```js\nx[1]\n```\ndopo [2]", sources)).toBe("```js\nx[1]\n```\ndopo [2](#fonte-2)");
    expect(linkifyCitations("```js\nx[1]", sources)).toBe("```js\nx[1]");                // blocco ancora aperto (streaming)
    expect(linkifyCitations("vedi [1](https://esempio.it)", sources)).toBe("vedi [1](https://esempio.it)");
    expect(linkifyCitations("Niente fonti [1]", [])).toBe("Niente fonti [1]");
    expect(linkifyCitations("Niente fonti [1]", null)).toBe("Niente fonti [1]");
  });

  it("citedNumbers elenca le fonti citate in ordine di comparsa, senza doppioni", () => {
    const sources = [src(1), src(2), src(3)];
    expect(citedNumbers("Prima [3], poi [1, 3] e `[2]`.", sources)).toEqual([3, 1]);
    expect(citedNumbers("Nulla qui", sources)).toEqual([]);
    expect(citedNumbers("[9]", sources)).toEqual([]);
  });

  it("confidenceOf usa la pertinenza del reranker se c'è, altrimenti la somiglianza, e dice 'posizione' senza punteggio", () => {
    expect(confidenceOf(src(1, { relevance: 0.873 }))).toMatchObject({ kind: "relevance", percent: 87, level: "high" });
    expect(confidenceOf(src(1, { relevance: null, similarity: 0.45 }))).toMatchObject({ kind: "similarity", percent: 45, level: "medium" });
    expect(confidenceOf(src(1, { relevance: 0.1 }))).toMatchObject({ level: "low" });
    expect(confidenceOf(src(1, { by_position: true }))).toEqual({ kind: "position", label: "Letto per posizione" });
    expect(confidenceOf(src(1, { relevance: 3 })).percent).toBe(100);
  });
});

// ---------------------------------------------------------------------------
describe("badge e popover nel testo", () => {
  it("i [N] diventano badge accessibili; un numero sconosciuto resta testo", async () => {
    await mount(<MarkdownRenderer content="Dato A [1] e dato B [2], ma [9] no." sources={[src(1), src(2)]} />);
    expect(badge(1)?.getAttribute("aria-label")).toBe("Fonte 1: appunti-1.pdf, pagina 3");
    expect(badge(2)).not.toBeNull();
    expect(host!.textContent).toContain("[9]");
    expect(host!.querySelectorAll("a").length).toBe(0);
  });

  it("senza fonti il testo resta com'è, anche con [1]", async () => {
    await mount(<MarkdownRenderer content="Testo con [1] qualunque" />);
    expect(host!.querySelectorAll("button").length).toBe(0);
    expect(host!.textContent).toContain("[1]");
  });

  it("un click apre il popover con file, pagina, pertinenza e passaggio; Esc e click fuori lo chiudono", async () => {
    await mount(<MarkdownRenderer content="Risposta [1]" sources={[src(1, { relevance: 0.873 })]} />);
    expect(dialog()).toBeNull();
    await click(badge(1)!);
    const d = dialog()!;
    expect(d).not.toBeNull();
    expect(d.textContent).toContain("appunti-1.pdf");
    expect(d.textContent).toContain("pagina 3");
    expect(d.textContent).toContain("Pertinenza");
    expect(d.textContent).toContain("87%");
    expect(d.textContent).toContain("Testo del passaggio 1.");
    expect(badge(1)!.getAttribute("aria-expanded")).toBe("true");

    await act(async () => { window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })); });
    expect(dialog()).toBeNull();

    await click(badge(1)!);
    expect(dialog()).not.toBeNull();
    await act(async () => { document.body.dispatchEvent(new Event("pointerdown", { bubbles: true })); });
    expect(dialog()).toBeNull();

    await click(badge(1)!);
    await click(badge(1)!);                                   // il badge alterna apri/chiudi
    expect(dialog()).toBeNull();
  });

  it("senza reranker mostra la somiglianza; per i passaggi letti per posizione lo dice", async () => {
    await mount(
      <MarkdownRenderer
        content="A [1] B [2]"
        sources={[src(1, { similarity: 0.42 }), src(2, { by_position: true, similarity: 0 })]}
      />
    );
    await click(badge(1)!);
    expect(dialog()!.textContent).toContain("Somiglianza");
    expect(dialog()!.textContent).toContain("42%");
    await click(badge(2)!);                                   // l'altro badge ha già chiuso il primo? (click non è "fuori")
    const texts = Array.from(document.body.querySelectorAll('[role="dialog"]')).map((d) => d.textContent ?? "");
    expect(texts.some((t) => t.includes("Letto per posizione") && t.includes("non per somiglianza"))).toBe(true);
  });

  it("il badge dentro un blocco di codice non viene toccato", async () => {
    await mount(<MarkdownRenderer content={"Vedi:\n\n```\nx[1]\n```\n\nfine [1]"} sources={[src(1)]} />);
    expect(host!.querySelectorAll('button[aria-label^="Fonte"]').length).toBe(1);
    expect(host!.querySelector("pre, code")!.textContent).toContain("x[1]");
  });
});

// ---------------------------------------------------------------------------
describe("messaggio con fonti", () => {
  const message = (content: string, sources?: SourceRef[] | null) => ({
    id: "m1", role: "assistant" as const, content, created_at: "2026-10-12T10:00:00", sources,
  });

  it("sotto la risposta compare l'elenco delle sole fonti citate, ognuna apribile", async () => {
    await mount(
      <MessageBubble message={message("Così [2], come detto [2].", [src(1), src(2)])} />
    );
    const footer = host!.querySelector('[aria-label="Fonti citate"]') as HTMLElement;
    expect(footer).not.toBeNull();
    expect(footer.textContent).toContain("appunti-2.pdf · p. 4");
    expect(footer.textContent).not.toContain("appunti-1.pdf");
    await click(footer.querySelector("button")!);
    expect(dialog()!.textContent).toContain("Testo del passaggio 2.");
  });

  it("senza fonti non c'è nessun elenco; con fonti non citate compaiono come «Pagine consultate»", async () => {
    await mount(<MessageBubble message={message("Risposta generale.", [src(1)])} />);
    expect(host!.querySelector('[aria-label="Fonti citate"]')!.textContent).toContain("Pagine consultate");
    await act(async () => root!.render(<MessageBubble message={message("Come sopra [1].", null)} />));
    expect(host!.querySelector('[aria-label="Fonti citate"]')).toBeNull();
    expect(host!.querySelector('button[aria-label^="Fonte"]')).toBeNull();
  });

  it("durante lo streaming i badge ci sono ma l'elenco finale no", async () => {
    await mount(
      <MessageBubble message={{ role: "assistant", content: "Parziale [1]", isStreaming: true, sources: [src(1)] }} />
    );
    expect(badge(1)).not.toBeNull();
    expect(host!.querySelector('[aria-label="Fonti citate"]')).toBeNull();
  });
});

// ---------------------------------------------------------------------------
describe("le fonti viaggiano con la risposta", () => {
  const enc = new TextEncoder();
  function stubStream(events: (object | "[DONE]")[]) {
    vi.stubGlobal("WebSocket", class { onopen: any; onmessage: any; onclose: any; close() {} });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      const u = String(url);
      if (u.endsWith("/chat/completions")) {
        const text = events.map((e) => `data: ${e === "[DONE]" ? e : JSON.stringify(e)}\n\n`).join("");
        return { ok: true, status: 200, statusText: "x", body: new ReadableStream<Uint8Array>({ start(c) { c.enqueue(enc.encode(text)); c.close(); } }) } as any;
      }
      return { ok: true, status: 200, statusText: "x", json: async () => [] } as any;
    }));
  }
  async function hookChat() {
    const { useChat } = await import("@/hooks/useChat");
    const ref: { current: ReturnType<typeof useChat> } = { current: undefined as any };
    function Harness() { ref.current = useChat(); return null; }
    await mount(<Harness />);
    return ref;
  }
  async function freshStore() {
    localStorage.setItem("jarvis-store", JSON.stringify({ state: { token: "t", username: "u" }, version: 0 }));
    // Questi test verificano la chat classica (/chat/completions): la modalità agente ha i suoi test in agui.test.tsx.
  const st = (await import("@/store")).useJarvisStore;
  st.getState().updateSettings({ agentMode: false });
  return st;
  }

  it("l'evento sources finisce nel messaggio definitivo (e lo scarto di voci rotte non rompe nulla)", async () => {
    const store = await freshStore();
    stubStream([
      { event: "session_ready", chat_id: "c1" },
      { event: "sources", sources: [src(1), { rotta: true }, src(2, { by_position: true })] },
      { choices: [{ delta: { content: "Risposta [1] e [2]." } }] },
      "[DONE]",
    ]);
    const chat = await hookChat();
    await act(async () => { await chat.current.sendMessage("domanda"); });
    await tick(100);
    const last = store.getState().messages.at(-1)!;
    expect(last.role).toBe("assistant");
    expect(last.content).toBe("Risposta [1] e [2].");
    expect(last.sources?.map((s) => s.n)).toEqual([1, 2]);
    expect(last.sources?.[1].by_position).toBe(true);
  });

  it("senza evento sources il messaggio non ha il campo", async () => {
    const store = await freshStore();
    stubStream([{ event: "session_ready", chat_id: "c1" }, { choices: [{ delta: { content: "ciao" } }] }, "[DONE]"]);
    const chat = await hookChat();
    await act(async () => { await chat.current.sendMessage("domanda"); });
    await tick(100);
    expect("sources" in store.getState().messages.at(-1)!).toBe(false);
  });

  it("le fonti arrivano al messaggio in streaming prima dei token e non si perdono quando arrivano", async () => {
    const store = await freshStore();
    store.getState().setStreamSources([src(1)]);
    expect(store.getState().streamingMessage?.sources?.[0].n).toBe(1);
    store.getState().appendStreamChunk("ciao");
    store.getState().appendStreamReasoning("penso");
    const s = store.getState().streamingMessage!;
    expect(s.content).toBe("ciao");
    expect(s.reasoning).toBe("penso");
    expect(s.sources?.length).toBe(1);
  });
});
