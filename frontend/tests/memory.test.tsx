import React from "react";
import { createRoot, Root } from "react-dom/client";
import { act } from "react-dom/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fromLines, memoryFromDraft, memorySize } from "@/lib/memory";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

type Reply = { status?: number; body?: unknown };
let routes: Record<string, (init?: RequestInit) => Reply>;
let calls: { key: string; init?: RequestInit }[];

beforeEach(() => {
  routes = {};
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${String(url).replace("http://localhost:8000", "")}`;
    calls.push({ key, init });
    const r = routes[key]?.(init) ?? { status: 200, body: {} };
    const status = r.status ?? 200;
    return { ok: status < 400, status, statusText: "x", json: async () => r.body ?? {}, text: async () => JSON.stringify(r.body ?? {}) } as any;
  }));
});
let root: Root | null = null;
let host: HTMLDivElement | null = null;
afterEach(async () => {
  if (root) { await act(async () => root!.unmount()); root = null; }
  host?.remove();
  vi.unstubAllGlobals();
});

const tick = (ms = 40) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });
const compaction = (over = {}) => ({
  last_status: "updated", last_detail: null, last_at: "2026-10-10T10:00:00", consecutive_failures: 0,
  pending_messages: 2, every: 6, enabled: true, healthy: true, ...over,
});
const resp = (memory: object = {}, over: object = {}) => ({
  chat_id: "c1",
  memory: { obiettivo: "Configurare Docker", decisioni: ["Usare Compose"], vincoli: [], fatti: [], da_fare: ["Testare"], ...memory },
  size_chars: 100, max_chars: 4000, compaction: compaction(), ...over,
});

async function mountInspector(chatId: string | null = "c1") {
  const { default: MemoryInspector } = await import("@/components/chat/MemoryInspector");
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  const onClose = vi.fn();
  await act(async () => { root!.render(<MemoryInspector open chatId={chatId} onClose={onClose} />); });
  await tick();
  return onClose;
}
const q = (sel: string) => document.body.querySelector(sel) as HTMLElement | null;
const btn = (text: string) => [...document.body.querySelectorAll("button")].find((b) => b.textContent?.includes(text)) as HTMLButtonElement;
async function type(id: string, value: string) {
  const el = document.getElementById(id) as HTMLTextAreaElement;
  const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
  await act(async () => { setter.call(el, value); el.dispatchEvent(new Event("input", { bubbles: true })); });
}

describe("helper memoria", () => {
  it("fromLines toglie righe vuote e doppioni", () => {
    expect(fromLines("a  b\n\n a b \nc")).toEqual(["a b", "c"]);
  });
  it("memorySize coincide col JSON compatto", () => {
    const m = memoryFromDraft({ obiettivo: "x", decisioni: "d", vincoli: "", fatti: "", da_fare: "" });
    expect(memorySize(m)).toBe(JSON.stringify(m).length);
  });
});

describe("MemoryInspector", () => {
  it("carica e mostra la memoria con righe", async () => {
    routes["GET /chats/c1/memory"] = () => ({ body: resp() });
    await mountInspector();
    expect((document.getElementById("obiettivo") as HTMLTextAreaElement).value).toBe("Configurare Docker");
    expect((document.getElementById("decisioni-prese") as HTMLTextAreaElement).value).toBe("Usare Compose");
    expect(document.body.textContent).toContain("di 4000 caratteri");
    expect(btn("Salva").disabled).toBe(true);
    expect(btn("Aggiorna ora").disabled).toBe(false);
  });

  it("salva le modifiche con PUT {memory} e blocca 'Aggiorna ora' finché è modificata", async () => {
    routes["GET /chats/c1/memory"] = () => ({ body: resp() });
    routes["PUT /chats/c1/memory"] = (init) => ({ body: resp({ decisioni: JSON.parse(init!.body as string).memory.decisioni }) });
    await mountInspector();
    await type("decisioni-prese", "Usare Compose\nNiente Kubernetes\n\nNiente Kubernetes");
    expect(btn("Aggiorna ora").disabled).toBe(true);
    expect(btn("Salva").disabled).toBe(false);
    await act(async () => { btn("Salva").click(); });
    await tick();
    const put = calls.find((c) => c.key === "PUT /chats/c1/memory")!;
    expect(JSON.parse(put.init!.body as string).memory.decisioni).toEqual(["Usare Compose", "Niente Kubernetes"]);
    expect(document.body.textContent).toContain("Memoria salvata");
    expect(btn("Aggiorna ora").disabled).toBe(false);
  });

  it("mostra l'errore del server (422)", async () => {
    routes["GET /chats/c1/memory"] = () => ({ body: resp() });
    routes["PUT /chats/c1/memory"] = () => ({ status: 422, body: { message: "Memoria troppo lunga" } });
    await mountInspector();
    await type("obiettivo", "Nuovo");
    await act(async () => { btn("Salva").click(); });
    await tick();
    expect(q('[role="alert"]')?.textContent).toContain("Memoria troppo lunga");
  });

  it("compatta ora: aggiorna il contenuto e mostra l'esito", async () => {
    routes["GET /chats/c1/memory"] = () => ({ body: resp() });
    routes["POST /chats/c1/memory/compact"] = () => ({ body: { ...resp({ fatti: ["Porta 8000"] }), status: "updated", detail: null } });
    await mountInspector();
    await act(async () => { btn("Aggiorna ora").click(); });
    await tick();
    expect((document.getElementById("fatti-accertati") as HTMLTextAreaElement).value).toBe("Porta 8000");
    expect(document.body.textContent).toContain("Aggiornata.");
  });

  it("compattazione fallita: errore con dettaglio", async () => {
    routes["GET /chats/c1/memory"] = () => ({ body: resp() });
    routes["POST /chats/c1/memory/compact"] = () => ({ body: { ...resp(), status: "failed", detail: "timeout" } });
    await mountInspector();
    await act(async () => { btn("Aggiorna ora").click(); });
    await tick();
    expect(q('[role="alert"]')?.textContent).toContain("timeout");
  });

  it("segnala la memoria che non si aggiorna", async () => {
    routes["GET /chats/c1/memory"] = () => ({ body: resp({}, { compaction: compaction({ healthy: false, consecutive_failures: 3 }) }) });
    await mountInspector();
    expect(q('[role="alert"]')?.textContent).toContain("3 tentativi");
  });

  it("errore di lettura", async () => {
    routes["GET /chats/c1/memory"] = () => ({ status: 404, body: { message: "Chat non trovata" } });
    await mountInspector();
    expect(q('[role="alert"]')?.textContent).toContain("Chat non trovata");
    expect(btn("Salva").disabled).toBe(true);
  });
});
