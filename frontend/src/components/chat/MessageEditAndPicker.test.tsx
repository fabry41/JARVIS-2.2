// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import MessageBubble from "./MessageBubble";
import DocumentPicker from "./DocumentPicker";
import { useJarvisStore } from "@/store";
import { useKnowledgeStore } from "@/store/knowledge";
import { graphScope } from "@/hooks/useChat";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });
let host: HTMLElement; let root: Root;
beforeEach(() => { host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host); });
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); });

describe("modifica del prompt", () => {
  const msg = { id: "m1", role: "user", content: "riga uno\nriga due\n" + "parola ".repeat(120), created_at: "" } as never;
  it("la scheda di modifica occupa tutta la larghezza e cresce con il testo", async () => {
    await act(async () => { root.render(<MessageBubble message={msg} onEdit={() => undefined} />); });
    await act(async () => { (host.querySelector('button[title="Modifica"]') as HTMLElement).click(); });
    const ta = host.querySelector('[data-testid="edit-textarea"]') as HTMLTextAreaElement;
    expect(ta).not.toBeNull();
    expect(Number(ta.getAttribute("rows"))).toBeGreaterThan(3);
    expect(ta.closest("div.flex-col.min-w-0")!.className).toContain("w-full");
    expect(ta.closest("div.flex-col.min-w-0")!.className).not.toContain("max-w-[85%]");
  });
  it("un testo breve ha comunque almeno 3 righe", async () => {
    await act(async () => { root.render(<MessageBubble message={{ ...(msg as object), content: "ciao" } as never} onEdit={() => undefined} />); });
    await act(async () => { (host.querySelector('button[title="Modifica"]') as HTMLElement).click(); });
    expect((host.querySelector('[data-testid="edit-textarea"]') as HTMLTextAreaElement).getAttribute("rows")).toBe("3");
  });
});

describe("selettore documenti della chat", () => {
  it("mostra i livelli L0/L1/L2 di ogni documento", async () => {
    const docs = [{ id: "d1", filename: "a.pdf", status: "indexed", page_count: 3 }, { id: "d2", filename: "b.pdf", status: "indexed", page_count: 5 }];
    useJarvisStore.setState({ documents: docs as never, documentsLoaded: true });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      const u = String(url);
      const body = u.includes("source=workspace") ? [] : u.split("?")[0].endsWith("/documents") ? docs : u.endsWith("/layers") ? [
        { document_id: "d1", layers: [{ layer: "L0", status: "ready" }, { layer: "L1", status: "ready" }, { layer: "L2", status: "none" }] },
        { document_id: "d2", layers: [{ layer: "L0", status: "ready" }, { layer: "L2", status: "ready" }] },
      ] : [];
      return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
    await act(async () => { root.render(<DocumentPicker />); });
    await act(async () => { (host.querySelector('button[aria-label="Documenti della chat"]') as HTMLElement).click(); });
    await flush();
    const rows = Array.from(document.body.querySelectorAll('[data-testid="picker-layers"]'));
    expect(rows).toHaveLength(2);
    const st = (r: Element) => Array.from(r.querySelectorAll("[data-layer]")).map((e) => `${e.getAttribute("data-layer")}:${e.getAttribute("data-status")}`);
    expect(st(rows[0])).toEqual(["L0:ready", "L1:ready", "L2:none"]);
    expect(st(rows[1])).toEqual(["L0:ready", "L1:none", "L2:ready"]);
  });

  it("i file del workspace compaiono in una sezione a parte e si scelgono come i documenti", async () => {
    const docs = [{ id: "d1", filename: "a.pdf", status: "indexed", page_count: 3 }];
    const ws = [{ id: "w1", filename: "main.py", status: "indexed", page_count: 1, source_kind: "workspace" }];
    useJarvisStore.setState({ documents: docs as never, workspaceDocuments: ws as never, documentsLoaded: true, selectedDocIds: [] });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      const u = String(url);
      const body = u.includes("source=workspace") ? ws : u.split("?")[0].endsWith("/documents") ? docs : [];
      return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
    await act(async () => { root.render(<DocumentPicker />); });
    await act(async () => { (host.querySelector('button[aria-label="Documenti della chat"]') as HTMLElement).click(); });
    await flush();
    const section = document.body.querySelector('[data-testid="workspace-docs"]') as HTMLElement;
    expect(section.textContent).toContain("File del workspace");
    expect(section.textContent).toContain("main.py");
    expect(document.body.querySelector('[data-testid="doc-list"]')!.textContent).toContain("a.pdf");
    await act(async () => { (section.querySelector('[role="checkbox"]') as HTMLElement).click(); });
    expect(useJarvisStore.getState().selectedDocIds).toEqual(["w1"]);
  });

  it("l'interruttore «tutti i file del workspace» è a parte da quello dei documenti", async () => {
    const docs = [{ id: "d1", filename: "a.pdf", status: "indexed", page_count: 3 }];
    const ws = [{ id: "w1", filename: "main.py", status: "indexed", page_count: 1, source_kind: "workspace" }];
    useJarvisStore.setState({ documents: docs as never, workspaceDocuments: ws as never, documentsLoaded: true, selectedDocIds: [], searchAll: false, searchAllWorkspace: false });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      const body = String(url).includes("source=workspace") ? ws : String(url).split("?")[0].endsWith("/documents") ? docs : [];
      return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
    await act(async () => { root.render(<DocumentPicker />); });
    await act(async () => { (host.querySelector('button[aria-label="Documenti della chat"]') as HTMLElement).click(); });
    await flush();
    await act(async () => { (document.body.querySelector('button[aria-label="Cerca in tutti i file del workspace"]') as HTMLElement).click(); });
    expect(useJarvisStore.getState().searchAllWorkspace).toBe(true);
    expect(useJarvisStore.getState().searchAll).toBe(false);          // l'altro interruttore non si muove
    expect(host.textContent).toContain("Tutto il workspace");
  });
});


describe("fonti del grafo nel selettore", () => {
  const SRC = (id: string, title: string, kind = "workspace", status = "ready") => ({ id, kind, ref: `/w/${title}`, title, status, entity_count: 4 }) as never;
  beforeEach(() => {
    useJarvisStore.setState({ selectedSourceIds: [], searchAllGraphs: false, documents: [], documentsLoaded: true });
    vi.stubGlobal("fetch", vi.fn(async () => new Response("[]", { status: 200, headers: { "Content-Type": "application/json" } })));
  });
  const open = async () => {
    await act(async () => { root.render(<DocumentPicker />); });
    await act(async () => { (host.querySelector('button[aria-label="Documenti della chat"]') as HTMLElement).click(); });
    await flush();
  };
  const mockSources = (list: unknown[]) => useKnowledgeStore.setState({ sources: list as never, sourcesLoaded: true, loadSources: async () => undefined } as never);

  it("elenca solo le fonti di progetto pronte e si scelgono più fonti", async () => {
    mockSources([SRC("s1", "note.md"), SRC("s2", "codice.py"), SRC("s3", "vecchia.md", "workspace", "failed"), SRC("s4", "manuale.pdf", "document")]);
    await open();
    const items = Array.from(document.body.querySelectorAll('[data-testid="graph-source"]')) as HTMLElement[];
    expect(items.map((e) => e.textContent)).toEqual([expect.stringContaining("note.md"), expect.stringContaining("codice.py")]);
    await act(async () => { items[0].click(); items[1].click(); });
    expect(useJarvisStore.getState().selectedSourceIds).toEqual(["s1", "s2"]);
    expect(host.textContent).toContain("2 fonti");
  });
  it("«Cerca in tutti i grafi dei progetti» si accende e batte la scelta nella richiesta", async () => {
    mockSources([SRC("s1", "note.md")]);
    await open();
    await act(async () => { (document.body.querySelector('button[aria-label="Cerca in tutti i grafi dei progetti"]') as HTMLElement).click(); });
    expect(useJarvisStore.getState().searchAllGraphs).toBe(true);
    expect(host.textContent).toContain("Tutti i grafi");
    expect(graphScope(true, ["s1"])).toEqual({ search_all_graphs: true });
    expect(graphScope(false, ["s1"])).toEqual({ graph_sources: ["s1"] });
    expect(graphScope(false, [])).toEqual({});
  });
  it("gli elenchi hanno più spazio: documenti alti almeno 12rem, fonti fino a 16rem", async () => {
    mockSources([SRC("s1", "note.md")]);
    await open();
    expect(document.body.querySelector('[data-testid="doc-list"]')!.className).toContain("min-h-[12rem]");
    expect(document.body.querySelector('[data-testid="graph-list"]')!.className).toContain("max-h-64");
    expect(document.body.querySelector('[role="dialog"]')!.className).toContain("max-h-[min(44rem,75vh)]");
  });
  it("senza fonti di progetto nel grafo la sezione non compare", async () => {
    mockSources([SRC("s4", "manuale.pdf", "document")]);
    await open();
    expect(document.body.querySelector('[data-testid="graph-sources"]')).toBeNull();
  });
});
