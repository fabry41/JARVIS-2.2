// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ChatSearchResults, { SEARCH_DEBOUNCE_MS } from "./ChatSearchResults";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const HIT = { id: "c1", title: "Processi RAM", is_pinned: false, updated_at: "2026-11-27T10:00:00", title_match: false, match_count: 2,
  snippet: "quali processi usano più memoria?", snippet_role: "user", message_id: "m1" };

let host: HTMLDivElement;
let root: Root;
let urls: string[];
let reply: unknown;

beforeEach(() => {
  vi.useFakeTimers();
  urls = [];
  reply = [HIT];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    urls.push(String(url));
    return new Response(JSON.stringify(reply), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const render = (q: string, onOpen = vi.fn()) => act(async () => root.render(<ChatSearchResults query={q} activeChatId={null} onOpen={onOpen} />));
const settle = async () => { await act(async () => { await vi.advanceTimersByTimeAsync(SEARCH_DEBOUNCE_MS + 10); }); };

describe("ChatSearchResults", () => {
  it("non chiama il server finché la ricerca è troppo corta", async () => {
    await render("a");
    await settle();
    expect(urls).toEqual([]);
  });

  it("aspetta la pausa di scrittura (una sola richiesta), mostra titolo, anteprima evidenziata e conteggio", async () => {
    await render("pro");
    await render("proc");
    await render("processi");
    await settle();
    expect(urls).toHaveLength(1);
    expect(urls[0]).toContain("/chats/search?q=processi");
    expect(host.querySelectorAll('[data-testid="search-hit"]')).toHaveLength(1);
    expect(host.textContent).toContain("2 messaggi");
    expect(Array.from(host.querySelectorAll("mark")).map((m) => m.textContent)).toContain("processi");
  });

  it("il clic apre la chat trovata", async () => {
    const onOpen = vi.fn();
    await render("processi", onOpen);
    await settle();
    await act(async () => (host.querySelector('[data-testid="search-hit"]') as HTMLElement).click());
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ id: "c1" }));
  });

  it("nessun risultato e errore sono messaggi chiari", async () => {
    reply = [];
    await render("inesistente");
    await settle();
    expect(host.querySelector('[data-testid="search-empty"]')?.textContent).toContain("inesistente");
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 500 })));
    await render("altra ricerca");
    await settle();
    expect(host.querySelector('[role="alert"]')).not.toBeNull();
  });
});
