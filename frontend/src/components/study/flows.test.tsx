// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useJarvisStore } from "@/store";
import { useKnowledgeStore } from "@/store/knowledge";

vi.mock("@xyflow/react/dist/style.css", () => ({}));
vi.mock("@xyflow/react", () => ({ ReactFlow: () => null, Background: () => null, Controls: () => null, MiniMap: () => null, BaseEdge: () => null, Handle: () => null, Position: { Top: "top" }, useInternalNode: () => null }));
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 15)); });
const find = (host: Element, sel: string, text?: string) =>
  Array.from(host.querySelectorAll(sel)).find((e) => !text || e.textContent?.includes(text)) as HTMLElement;

const EST = { segments: 10, cached_segments: 2, calls_estimate: 8, max_calls_suggested: 10, tokens_in_estimate: 4000, tokens_out_estimate: 1600, model: "jarvis-worker", title: "manuale.pdf" };
let calls: { url: string; init?: RequestInit }[] = [];
let sourcesBody: unknown[] = [];
let host: HTMLElement;
let root: Root;

beforeEach(() => {
  calls = [];
  sourcesBody = [];
  useKnowledgeStore.getState().reset();
  useJarvisStore.setState({ documents: [{ id: "d1", filename: "manuale.pdf", status: "indexed" } as never] });
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url: String(url), init });
    const u = String(url);
    const body = u.includes("/knowledge/estimate") ? EST : u.includes("/knowledge/index") ? { id: "s1" } : u.includes("/knowledge/sources") ? sourcesBody : [];
    return new Response(JSON.stringify(body), { status: u.includes("/knowledge/index") ? 202 : 200, headers: { "Content-Type": "application/json" } });
  }));
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("modale di indicizzazione: stima → consenso → avvio", () => {
  it("workspace: senza consenso non parte nulla; col consenso invia consent=true e il tetto approvato", async () => {
    const { default: IndexModal } = await import("./IndexModal");
    const onStarted = vi.fn();
    const onClose = vi.fn();
    await act(async () => root.render(<IndexModal open onClose={onClose} onStarted={onStarted} />));
    await flush();
    // nello Studio si indicizza solo il workspace: nessuna scelta del tipo di fonte
    expect(document.body.textContent).not.toContain("Documento caricato");
    const start = () => find(document.body, "button", "Indicizza") as HTMLButtonElement;
    const pathInput = document.body.querySelector("input[placeholder='/workspace/progetto/src']") as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(pathInput, "/workspace/x");
      pathInput.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => find(document.body, "button", "Stima il costo").click());
    await flush();
    expect(document.body.textContent).toContain("8 richieste");
    expect(document.body.textContent).toContain("cloud");
    expect(start().disabled).toBe(true);                                        // stima fatta ma niente consenso
    await act(async () => start().click());
    expect(calls.some((c) => c.url.includes("/knowledge/index"))).toBe(false);
    await act(async () => (Array.from(document.body.querySelectorAll("input[type=checkbox]")).pop() as HTMLInputElement).click());
    expect(start().disabled).toBe(false);
    await act(async () => start().click());
    await flush();
    const sent = calls.find((c) => c.url.includes("/knowledge/index"))!;
    expect(JSON.parse(String(sent.init?.body))).toEqual({ kind: "workspace", ref: "/workspace/x", consent: true, max_calls: 10 });
    expect(onStarted).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("un tetto sotto la stima blocca l'avvio", async () => {
    const { default: IndexModal } = await import("./IndexModal");
    await act(async () => root.render(<IndexModal open onClose={() => undefined} onStarted={() => undefined} />));
    await flush();
    const pathInput = document.body.querySelector("input[placeholder='/workspace/progetto/src']") as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(pathInput, "/workspace/x");
      pathInput.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => find(document.body, "button", "Stima il costo").click());
    await flush();
    const cap = document.body.querySelector("input[inputmode=numeric]") as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(cap, "3");
      cap.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => (Array.from(document.body.querySelectorAll("input[type=checkbox]")).pop() as HTMLInputElement).click());
    expect((find(document.body, "button", "Indicizza") as HTMLButtonElement).disabled).toBe(true);
    expect(document.body.textContent).toContain("Almeno 8");
  });
});

describe("Studio: aggiornamento durante l'indicizzazione", () => {
  it("finché c'è una fonte in indicizzazione rilegge lo stato; a fonti pronte smette", async () => {
    vi.useFakeTimers();
    sourcesBody = [{ id: "s1", kind: "workspace", ref: "/projects/x.txt", title: "x.txt", status: "indexing", segments_total: 4, segments_done: 1, segments_failed: 0, entity_count: 0, relation_count: 0, llm_calls: 0, cached_segments: 0, has_graph: false }];
    const { default: StudyView } = await import("./StudyView");
    await act(async () => root.render(<StudyView />));
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    const count = () => calls.filter((c) => c.url.includes("/knowledge/sources")).length;
    expect(count()).toBe(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    expect(count()).toBe(2);
    expect(host.querySelector("[role=progressbar]")).not.toBeNull();
    sourcesBody = [{ ...(sourcesBody[0] as object), status: "ready", segments_done: 4, has_graph: true, entity_count: 5 }];
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    const afterReady = count();
    await act(async () => { await vi.advanceTimersByTimeAsync(6500); });
    expect(count()).toBe(afterReady);
    expect(host.querySelector("[role=progressbar]")).toBeNull();
  });
});


describe("Riprova i segmenti mancanti", () => {
  const failed = { id: "s9", kind: "workspace", ref: "/projects/ostico.txt", title: "ostico.txt", status: "ready", segments_total: 5, segments_done: 4, segments_failed: 1, entity_count: 7, relation_count: 5, llm_calls: 5, cached_segments: 0, has_graph: true, detail: "1 segmenti su 5 saltati" };

  it("solo le fonti con segmenti saltati hanno il tasto; il clic stima subito e l'avvio richiede il consenso", async () => {
    sourcesBody = [failed, { ...failed, id: "ok", title: "perfetto.pdf", segments_failed: 0 }];
    const { default: SourcesPanel } = await import("./SourcesPanel");
    await act(async () => root.render(<SourcesPanel />));
    await act(async () => { await useKnowledgeStore.getState().loadSources(); });
    const buttons = Array.from(host.querySelectorAll("button")).filter((b) => b.getAttribute("aria-label")?.startsWith("Riprova"));
    expect(buttons.map((b) => b.getAttribute("aria-label"))).toEqual(["Riprova i segmenti mancanti di ostico.txt"]);
    await act(async () => buttons[0].click());
    await flush();
    const estimateCall = calls.find((c) => c.url.includes("/knowledge/estimate"))!;
    expect(JSON.parse(String(estimateCall.init?.body))).toEqual({ kind: "workspace", ref: "/projects/ostico.txt" });
    expect(document.body.textContent).toContain("Riprova i segmenti mancanti");
    expect(document.body.textContent).toContain("8 richieste");
    // Il pulsante «Indicizza» del modale è l'ultimo (il primo è quello del pannello).
    const start = () => Array.from(document.body.querySelectorAll("button")).filter((b) => b.textContent?.trim() === "Indicizza").pop() as HTMLButtonElement;
    expect(start().disabled).toBe(true);
    await act(async () => (Array.from(document.body.querySelectorAll("input[type=checkbox]")).pop() as HTMLInputElement).click());
    expect(start().disabled).toBe(false);
    await act(async () => start().click());
    await flush();
    const sent = calls.find((c) => c.url.includes("/knowledge/index"))!;
    expect(JSON.parse(String(sent.init?.body))).toEqual({ kind: "workspace", ref: "/projects/ostico.txt", consent: true, max_calls: 10 });
  });
});

describe("Studio: solo fonti del workspace", () => {
  it("la modale non offre i documenti caricati", async () => {
    const { default: IndexModal } = await import("./IndexModal");
    await act(async () => root.render(<IndexModal open onClose={() => undefined} onStarted={() => undefined} />));
    await flush();
    expect(document.body.textContent).not.toContain("manuale.pdf");
    expect(document.body.querySelector("[role=tablist]")).toBeNull();
    expect(calls.some((c) => c.url.includes("/knowledge/estimate"))).toBe(false);
  });
});
