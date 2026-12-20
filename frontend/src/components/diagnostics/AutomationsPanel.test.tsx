// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AutomationsPanel from "./AutomationsPanel";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });
const auto = (over = {}) => ({
  id: "a1", name: "Riepilogo", kind: "prompt", prompt: "Riassumi", tool_name: null, model: "auto", trigger: "schedule",
  schedule: { type: "daily", time: "08:00" }, schedule_text: "ogni giorno alle 08:00", event: null, event_text: "", notify: "problems", enabled: true,
  next_run_at: new Date(Date.now() + 3600_000).toISOString(), last_run_at: new Date(Date.now() - 3600_000).toISOString(), last_status: "completed",
  last_chat_id: "chat9", run_count: 3, ...over,
});

let list: ReturnType<typeof auto>[]; let calls: { url: string; method: string; body?: string }[]; let failCreate: boolean; let host: HTMLElement; let root: Root;
beforeEach(async () => {
  list = [auto()]; calls = []; failCreate = false;
  vi.stubGlobal("confirm", vi.fn(() => true));
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url); const method = init?.method ?? "GET";
    calls.push({ url: u, method, body: init?.body as string | undefined });
    const json = (o: unknown, status = 200) => new Response(JSON.stringify(o), { status, headers: { "Content-Type": "application/json" } });
    if (u.endsWith("/automations") && method === "GET") return json({ automations: list, max: 30, enabled: true, events: {}, min_interval_min: 5, timezone: "Europe/Rome" });
    if (u.endsWith("/saved-tools")) return json({ tools: [{ id: "t1", name: "stato_docker", kind: "host", description: "Container", enabled: true }], max: 100 });
    if (u.endsWith("/automations") && method === "POST") return failCreate ? json({ detail: { code: "name_taken", message: "Esiste già un'automazione «Nuova»." } }, 422) : json({ automation: auto() });
    return json({});
  }));
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
  await act(async () => root.render(<AutomationsPanel />)); await flush();
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); });
const q = (s: string) => host.querySelector<HTMLElement>(s)!;
const click = async (el: Element) => { await act(async () => { el.dispatchEvent(new MouseEvent("click", { bubbles: true })); }); await flush(); };
const type = async (el: HTMLInputElement | HTMLTextAreaElement, v: string) => { await act(async () => {
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, v); el.dispatchEvent(new Event("input", { bubbles: true })); }); };

describe("AutomationsPanel", () => {
  it("elenca con orario, prossima esecuzione, ultimo esito e link alla chat", () => {
    const t = q('[data-testid="automation"]').textContent!;
    expect(t).toContain("Riepilogo"); expect(t).toContain("ogni giorno alle 08:00"); expect(t).toContain("andata bene");
    expect(q('[data-testid="automation"] a').getAttribute("href")).toBe("/?chat=chat9");
  });
  it("esegui ora, spegni ed elimina chiamano il server", async () => {
    await click(host.querySelector('[aria-label="Esegui ora Riepilogo"]')!);
    await click(host.querySelector('[aria-label="Spegni Riepilogo"]')!);
    await click(host.querySelector('[aria-label="Elimina Riepilogo"]')!);
    const sent = calls.filter((c) => c.method !== "GET").map((c) => `${c.method} ${c.url.split("/automations")[1]}`);
    expect(sent).toEqual(["POST /a1/run", "PATCH /a1", "DELETE /a1"]);
  });
  it("crea un'automazione dal modulo", async () => {
    await click(q('[data-testid="auto-new"]'));
    await type(host.querySelector('[aria-label="Nome"]') as HTMLInputElement, "Nuova");
    await type(host.querySelector('[aria-label="Che cosa deve fare"]') as HTMLTextAreaElement, "Dimmi la data");
    await click(q('[data-testid="auto-save"]'));
    const post = calls.find((c) => c.method === "POST")!;
    expect(JSON.parse(post.body!)).toMatchObject({ name: "Nuova", kind: "prompt", prompt: "Dimmi la data", trigger: "schedule", schedule: { type: "daily", time: "08:00" }, notify: "problems" });
    expect(host.querySelector('[data-testid="auto-form"]')).toBeNull();
  });
  it("non invia un modulo incompleto e mostra l'errore del server", async () => {
    await click(q('[data-testid="auto-new"]'));
    await click(q('[data-testid="auto-save"]'));
    expect(q('[data-testid="auto-error"]').textContent).toContain("nome");
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    failCreate = true;
    await type(host.querySelector('[aria-label="Nome"]') as HTMLInputElement, "Nuova");
    await type(host.querySelector('[aria-label="Che cosa deve fare"]') as HTMLTextAreaElement, "x");
    await click(q('[data-testid="auto-save"]'));
    expect(q('[data-testid="auto-error"]').textContent).toContain("Esiste già");
    expect(host.querySelector('[data-testid="auto-form"]')).not.toBeNull();
  });
});
