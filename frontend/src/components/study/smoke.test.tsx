// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";

vi.mock("@xyflow/react/dist/style.css", () => ({}));
vi.mock("@xyflow/react", () => ({
  ReactFlow: ({ nodes, edges, onNodeClick }: { nodes: { id: string; data: { label: string; dim: boolean } }[]; edges: unknown[]; onNodeClick?: (e: unknown, n: unknown) => void }) => (
    <div data-testid="rf">{nodes.length}n/{edges.length}e
      {nodes.map((n) => <button key={n.id} data-testid={`node-${n.id}`} data-dim={String(n.data.dim)} onClick={() => onNodeClick?.({}, n)}>{n.data.label}</button>)}
    </div>
  ),
  Background: () => null, Controls: () => null, MiniMap: () => null, BaseEdge: () => null, Handle: () => null,
  Position: { Top: "top" }, useInternalNode: () => null,
}));
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const SOURCES = [{ id: "s1", kind: "workspace", ref: "/projects/manuale.txt", title: "manuale.txt", status: "ready", detail: null, model: "m", segments_total: 4, segments_done: 4, segments_failed: 0, llm_calls: 4, cached_segments: 0, tokens_in: 1, tokens_out: 1, entity_count: 3, relation_count: 2, has_graph: true, updated_at: "" }];
const GRAPH = { nodes: [{ id: "a", name: "Pitagora", type: "persona", mentions: 2, description: "d" }, { id: "b", name: "Teorema", type: "formula", mentions: 1, description: "" }], edges: [{ id: "e", source: "a", target: "b", weight: 1, keywords: "k", description: "" }], total_entities: 2, total_relations: 1 };

function mockFetch() {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const body = String(url).includes("/knowledge/sources") ? SOURCES : String(url).includes("/knowledge/graph") ? GRAPH : [];
    return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
}

describe("StudyView (smoke)", () => {
  it("mostra le fonti, poi il grafo e la generazione senza errori", async () => {
    mockFetch();
    const { default: StudyView } = await import("./StudyView");
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    await act(async () => { root.render(<StudyView />); });
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(host.textContent).toContain("manuale.txt");
    expect(host.textContent).toContain("3 entità · 2 relazioni");
    const tab = (name: string) => Array.from(host.querySelectorAll("[role=tab]")).find((t) => t.textContent === name) as HTMLElement;
    await act(async () => { tab("Grafo").click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(host.querySelector("[data-testid=rf]")?.textContent).toContain("2n/1e");
    expect(host.textContent).toContain("Come leggerlo");
    await act(async () => { (host.querySelector("[data-testid=node-a]") as HTMLElement).click(); });
    expect(host.textContent).toContain("Collegamenti (1)");
    expect(host.textContent).toContain("Teorema");
    expect((host.querySelector("[data-testid=node-b]") as HTMLElement).dataset.dim).toBe("false");
    await act(async () => { (host.querySelector("[data-testid=node-a]") as HTMLElement).click(); });
    expect(host.textContent).not.toContain("Collegamenti (1)");
    expect(host.textContent).toContain("2 entità e 1 relazioni mostrate");
    await act(async () => { tab("Genera").click(); });
    expect(host.textContent).toContain("Stima il costo");
    const estimateBtn = Array.from(host.querySelectorAll("button")).find((b) => b.textContent?.includes("Stima il costo")) as HTMLButtonElement;
    expect(estimateBtn.disabled).toBe(false);
    await act(async () => { root.unmount(); });
  });
});
