// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import FolderBrowser from "./FolderBrowser";
import SourcesPanel from "./SourcesPanel";
import { useKnowledgeStore } from "@/store/knowledge";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });
const $$ = (id: string) => Array.from(document.body.querySelectorAll(`[data-testid="${id}"]`)) as HTMLButtonElement[];

const ROOT = { path: "", parent: null, is_root: true, truncated: false, entries: [{ name: "progetto", path: "/w/progetto", kind: "dir", size: 0, indexable: true }] };
const DIR = { path: "/w/progetto", parent: "", is_root: false, truncated: false, entries: [
  { name: "src", path: "/w/progetto/src", kind: "dir", size: 0, indexable: true },
  { name: "a.py", path: "/w/progetto/a.py", kind: "file", size: 2048, indexable: true },
  { name: "img.png", path: "/w/progetto/img.png", kind: "file", size: 10, indexable: false }] };
let urls: string[] = [];
let host: HTMLElement; let root: Root;
beforeEach(() => {
  urls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const u = decodeURIComponent(String(url)); urls.push(u);
    const body = u.includes("/knowledge/browse") ? (u.endsWith("path=") ? ROOT : DIR)
      : u.endsWith("/enrich/estimate") ? { layers: { L1: { label: "Mappa", already: false, running: false, calls: 2, tokens_in: 8000, tokens_out: null, pages: 5, chars: 1, single_prompt: false, model: null } }, total_calls: 2, total_tokens_in: 8000 }
      : u.endsWith("/layers") && u.includes("/documents/") ? { layers: [{ layer: "L0", status: "ready" }, { layer: "L1", status: "none" }, { layer: "L2", status: "none" }] } : [];
    return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); });

describe("FolderBrowser", () => {
  it("parte dalle cartelle autorizzate, entra, e sceglie la cartella", async () => {
    const onPick = vi.fn();
    await act(async () => { root.render(<FolderBrowser onPick={onPick} />); }); await flush();
    expect(document.body.textContent).toContain("Cartelle autorizzate");
    await act(async () => { $$("browse-dir")[0].click(); }); await flush();
    expect(urls.at(-1)).toContain("path=/w/progetto");
    await act(async () => { Array.from(document.body.querySelectorAll("button")).find((b) => b.textContent === "Scegli questa cartella")!.click(); });
    expect(onPick).toHaveBeenCalledWith("/w/progetto", undefined);
  });
  it("un file supportato si sceglie con un clic, uno non supportato è disattivato", async () => {
    const onPick = vi.fn();
    await act(async () => { root.render(<FolderBrowser onPick={onPick} start="/w/progetto" />); }); await flush();
    const files = $$("browse-file");
    expect(files.map((f) => f.disabled)).toEqual([false, true]);
    await act(async () => { files[0].click(); });
    expect(onPick).toHaveBeenCalledWith("/w/progetto/a.py", undefined);
    await act(async () => { files[1].click(); });
    expect(onPick).toHaveBeenCalledTimes(1);
  });
  it("se il percorso di partenza non è valido riparte dalle cartelle autorizzate invece di mostrare l'errore", async () => {
    (fetch as unknown as ReturnType<typeof vi.fn>).mockImplementation(async (url: string) => {
      const u = decodeURIComponent(String(url)); urls.push(u);
      return u.endsWith("path=") ? new Response(JSON.stringify(ROOT), { status: 200, headers: { "Content-Type": "application/json" } })
        : new Response(JSON.stringify({ detail: "La cartella non esiste" }), { status: 404, headers: { "Content-Type": "application/json" } });
    });
    await act(async () => { root.render(<FolderBrowser onPick={() => undefined} start="/w/inesistente.py" />); }); await flush();
    expect(document.body.textContent).toContain("Cartelle autorizzate");
    expect(document.body.querySelector('[role="alert"]')).toBeNull();
  });
  it("«cartella superiore» torna all'elenco delle radici", async () => {
    await act(async () => { root.render(<FolderBrowser onPick={() => undefined} start="/w/progetto" />); }); await flush();
    await act(async () => { (document.body.querySelector('button[aria-label="Cartella superiore"]') as HTMLElement).click(); }); await flush();
    expect(urls.at(-1)).toMatch(/path=$/);
  });
});

describe("Pannello fonti: documenti", () => {
  it("le fonti dei documenti caricati non compaiono nello Studio: restano solo quelle del workspace, con il Digest", async () => {
    useKnowledgeStore.getState().reset();
    const base = { status: "ready", entity_count: 1, relation_count: 1, llm_calls: 1, cached_segments: 0, segments_total: 1, segments_done: 1, segments_failed: 0, detail: null };
    useKnowledgeStore.setState({ sourcesLoaded: true, sources: [
      { id: "s1", kind: "document", ref: "d1", title: "manuale.pdf", ...base } as never,
      { id: "s2", kind: "workspace", ref: "/projects/note.md", title: "note.md", ...base } as never,
    ] });
    await act(async () => { root.render(<SourcesPanel />); }); await flush();
    expect(document.body.textContent).not.toContain("manuale.pdf");
    expect(document.body.textContent).toContain("note.md");
    expect(document.body.querySelector('button[aria-label="Digest di note.md"]')).not.toBeNull();
    expect(document.body.querySelector('button[aria-label="Approfondisci manuale.pdf"]')).toBeNull();
  });
});
