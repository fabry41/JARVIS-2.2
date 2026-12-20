// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import SavedToolsPanel from "./SavedToolsPanel";
import type { SavedToolInfo } from "@/lib/api";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });

const tool = (over: Partial<SavedToolInfo> = {}): SavedToolInfo => ({
  id: "t1", name: "stato_docker", kind: "host", description: "Elenca i container", language: "powershell",
  body: "docker ps --format json", enabled: true, use_count: 2, created_at: null, last_used_at: null, ...over,
});

let tools: SavedToolInfo[]; let calls: { url: string; method: string; body?: string }[]; let host: HTMLElement; let root: Root;

beforeEach(async () => {
  tools = [tool(), tool({ id: "t2", name: "ricetta_audit", kind: "recipe", language: null, description: "Audit", body: "1. leggi", enabled: false, use_count: 0 })];
  calls = [];
  vi.stubGlobal("confirm", vi.fn(() => true));
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url); const method = init?.method ?? "GET";
    calls.push({ url: u, method, body: init?.body as string | undefined });
    if (u.endsWith("/saved-tools") && method === "GET") return new Response(JSON.stringify({ tools, max: 100 }), { status: 200, headers: { "Content-Type": "application/json" } });
    return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
  await act(async () => root.render(<SavedToolsPanel />)); await flush();
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); });

const q = (sel: string) => host.querySelectorAll<HTMLElement>(sel);
const click = async (el: Element) => { await act(async () => { el.dispatchEvent(new MouseEvent("click", { bubbles: true })); }); await flush(); };

describe("SavedToolsPanel", () => {
  it("elenca gli strumenti con tipo, descrizione, usi e stato", () => {
    const items = q('[data-testid="saved-tool"]');
    expect(items).toHaveLength(2);
    expect(items[0].textContent).toContain("stato_docker");
    expect(items[0].textContent).toContain("Comando Windows · powershell");
    expect(items[0].textContent).toContain("Usato 2 volte");
    expect(items[1].textContent).toContain("Ricetta");
    expect(items[1].textContent).toContain("Disattivato");
  });

  it("il contenuto compare solo quando lo apri", async () => {
    expect(q('[data-testid="saved-body"]')).toHaveLength(0);
    await click(q('[data-testid="saved-tool"]')[0].querySelector("button")!);
    expect(q('[data-testid="saved-body"]')[0].textContent).toBe("docker ps --format json");
  });

  it("disattiva e attiva con PATCH sul id giusto", async () => {
    await click(q('[data-testid="saved-toggle"]')[0]);
    expect(calls.find((c) => c.method === "PATCH")).toMatchObject({ url: expect.stringContaining("/saved-tools/t1"), body: JSON.stringify({ enabled: false }) });
    await click(q('[data-testid="saved-toggle"]')[1]);
    expect(calls.filter((c) => c.method === "PATCH")[1].body).toBe(JSON.stringify({ enabled: true }));
  });

  it("elimina solo dopo la conferma", async () => {
    vi.stubGlobal("confirm", vi.fn(() => false));
    await click(q('[data-testid="saved-delete"]')[0]);
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    vi.stubGlobal("confirm", vi.fn(() => true));
    await click(q('[data-testid="saved-delete"]')[0]);
    expect(calls.find((c) => c.method === "DELETE")?.url).toContain("/saved-tools/t1");
  });

  it("«Disattiva tutti» compare solo se c'è qualcosa di attivo", async () => {
    expect(q('[data-testid="saved-disable-all"]')).toHaveLength(1);
    await click(q('[data-testid="saved-disable-all"]')[0]);
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/saved-tools/disable-all"))).toBe(true);
    tools = tools.map((t) => ({ ...t, enabled: false }));
    await act(async () => root.render(<SavedToolsPanel key="b" />)); await flush();
    expect(q('[data-testid="saved-disable-all"]')).toHaveLength(0);
  });

  it("senza strumenti mostra lo stato vuoto", async () => {
    tools = [];
    await act(async () => root.render(<SavedToolsPanel key="c" />)); await flush();
    expect(q('[data-testid="saved-empty"]')).toHaveLength(1);
  });
});
