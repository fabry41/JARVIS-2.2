// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot, type Root } from "react-dom/client";
import { act } from "react";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const W = vi.hoisted(() => ({
  files: [] as { document_id: string; path: string; state: string; chunks: number; size: number; indexed_at: string; detail: null }[],
  plan: { root: "/w", new: 1, changed: 1, unchanged: 2, missing: 0, to_do: 2, skipped: {}, too_large: [], truncated: false, changed_files: [], new_files: [], missing_files: [] },
  index: vi.fn(),
  state: vi.fn(),
}));

vi.mock("@/lib/workspaceL0", async (orig) => {
  const real = await orig<typeof import("@/lib/workspaceL0")>();
  return {
    ...real,
    apiL0Files: () => Promise.resolve(W.files),
    apiL0Plan: () => Promise.resolve(W.plan),
    apiL0Index: (...a: unknown[]) => W.index(...a),
    apiL0State: (...a: unknown[]) => W.state(...a),
    apiL0Remove: () => Promise.resolve(),
  };
});
vi.mock("./FolderBrowser", () => ({ default: () => null }));
vi.mock("@/hooks/useLayers", () => ({ useLayers: () => ({ layers: {}, reload: () => Promise.resolve() }) }));
vi.mock("@/hooks/useDigestDocs", () => ({ useDigestDocs: () => ({ digests: { done: ["d1"], running: [] }, reload: () => Promise.resolve() }) }));
vi.mock("@/components/documents/EnrichModal", () => ({ default: ({ open, doc }: { open: boolean; doc?: { id: string } | null }) => (open ? <div data-testid="enrich-open">{doc?.id}</div> : null) }));
vi.mock("@/components/documents/MapModal", () => ({ default: () => null }));
vi.mock("./DigestModal", () => ({ default: ({ open, presetPath }: { open: boolean; presetPath: string | null }) => (open ? <div data-testid="digest-open">{presetPath}</div> : null) }));

import BasePanel from "./BasePanel";

let root: Root;
let host: HTMLElement;
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });
const q = (s: string) => host.ownerDocument.body.querySelector(s) as HTMLElement | null;
const click = async (el: Element | null) => { await act(async () => { (el as HTMLElement).click(); }); };
const type = async (el: HTMLInputElement, v: string) => {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, v);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
};

beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  W.index.mockReset();
  W.state.mockReset();
});
afterEach(() => { act(() => root.unmount()); host.remove(); document.body.innerHTML = ""; });

describe("BasePanel (L0 del workspace)", () => {
  it("mostra lo stato dei file e avvisa dei modificati; «Aggiorna» reindicizza quel file", async () => {
    W.files = [
      { document_id: "d1", path: "/w/a.md", state: "indexed", chunks: 3, size: 10, indexed_at: "2026-11-28T10:00:00Z", detail: null },
      { document_id: "d2", path: "/w/b.md", state: "stale", chunks: 2, size: 10, indexed_at: "2026-11-28T10:00:00Z", detail: null },
    ];
    W.index.mockResolvedValue({ started: true, state: "running", done: 0, total: 1, current: "", result: null, error: null });
    W.state.mockResolvedValue({ state: "running", done: 0, total: 1, current: "b.md", result: null, error: null });
    await act(async () => { root.render(<BasePanel />); });
    await flush();
    expect(host.querySelectorAll('[data-testid="base-file"]').length).toBe(2);
    expect(host.textContent).toContain("modificato");
    expect(q('[data-testid="base-stale"]')?.textContent).toContain("1 file modificati");
    await click(host.querySelector('button[aria-label="Aggiorna b.md"]'));
    expect(W.index).toHaveBeenCalledWith("/w/b.md", false);
  });

  it("ogni file ha i badge L0/L1/L2 e apre Approfondisci / Digest sull'id del documento", async () => {
    W.files = [{ document_id: "d1", path: "/w/a.md", state: "indexed", chunks: 3, size: 10, indexed_at: "2026-11-28T10:00:00Z", detail: null }];
    await act(async () => { root.render(<BasePanel />); });
    await flush();
    const badges = Array.from(host.querySelectorAll("[data-layer]")).map((b) => `${b.getAttribute("data-layer")}:${b.getAttribute("data-status")}`);
    expect(badges).toEqual(["L0:ready", "L1:ready", "L2:none"]);   // L1 pronto grazie al Digest
    await click(host.querySelector('button[aria-label="Approfondisci a.md"]'));
    expect(q('[data-testid="enrich-open"]')?.textContent).toBe("d1");
    await click(host.querySelector('button[aria-label="Digest di a.md"]'));
    expect(q('[data-testid="digest-open"]')?.textContent).toBe("doc:d1");
    expect(host.querySelector('button[aria-label="Mappa di a.md"]')).toBeNull();   // nessuna Mappa generata
  });

  it("controlla il percorso (nuovi/modificati/invariati) e avvia senza chiedere consenso", async () => {
    W.files = [];
    W.index.mockResolvedValue({ started: true, state: "running", done: 0, total: 2, current: "", result: null, error: null });
    W.state.mockResolvedValue({ state: "running", done: 1, total: 2, current: "x.md", result: null, error: null });
    await act(async () => { root.render(<BasePanel />); });
    await flush();
    await click(Array.from(host.querySelectorAll("button")).find((b) => b.textContent?.includes("Indicizza file")) ?? null);
    await type(q("input") as HTMLInputElement, "/w");
    await click(Array.from(document.body.querySelectorAll("button")).find((b) => b.textContent?.includes("Controlla")) ?? null);
    await flush();
    expect(q('[data-testid="base-plan"]')?.textContent).toContain("1 nuovi · 1 modificati · 2 invariati");
    expect(document.body.querySelector('input[type="checkbox"]')).toBeNull(); // nessun consenso di spesa
    const go = Array.from(document.body.querySelectorAll("button")).find((b) => b.textContent === "Indicizza") as HTMLButtonElement;
    await click(go);
    expect(W.index).toHaveBeenCalledWith("/w", false);
    await flush();
    expect(q('[data-testid="base-progress"]')?.textContent).toContain("1/2");
  });
});
