import React from "react";
import { createRoot, Root } from "react-dom/client";
import { act } from "react-dom/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { applyAguiEvent, planProgress, runProblem, type AguiEvent, type RunState } from "@/lib/agui";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

// ================================================================================== piano: reducer
let seq = 0;
const ev = (event: string, extra: Record<string, unknown> = {}): AguiEvent => ({ event, run_id: "r1", chat_id: "c1", seq: ++seq, ts: "t", ...extra });
const started = () => ev("run_started", { model: "m", max_steps: 8, tools: ["terminal_run"] });
const plan = (revision: number, steps: [string, string][], extra: Record<string, unknown> = {}) =>
  ev("plan", { step: 1, revision, steps: steps.map(([title, status]) => ({ title, status })), ...extra });
function play(events: AguiEvent[]): RunState {
  let s: RunState | null = null;
  for (const e of events) s = applyAguiEvent(s, e);
  return s as RunState;
}
beforeEach(() => { seq = 0; });

describe("evento plan", () => {
  it("registra il piano e lo sostituisce per intero a ogni evento", () => {
    const s = play([started(), plan(1, [["Scrivere lo script", "in_progress"], ["Eseguirlo", "pending"]]), plan(1, [["Scrivere lo script", "done"], ["Eseguirlo", "in_progress"]])]);
    expect(s.plan).toEqual({ revision: 1, steps: [{ title: "Scrivere lo script", status: "done" }, { title: "Eseguirlo", status: "in_progress" }] });
    expect(planProgress(s.plan)).toEqual({ done: 1, total: 2 });
  });

  it("conserva il motivo della revisione", () => {
    const s = play([started(), plan(1, [["A", "pending"]]), plan(2, [["A", "failed"], ["B", "pending"]], { reason: "Manca il modulo" })]);
    expect(s.plan!.revision).toBe(2);
    expect(s.plan!.reason).toBe("Manca il modulo");
  });

  it("una revisione più vecchia arrivata in ritardo non sostituisce quella nuova", () => {
    const s = play([started(), plan(2, [["Nuovo", "pending"]]), plan(1, [["Vecchio", "pending"]])]);
    expect(s.plan!.steps[0].title).toBe("Nuovo");
  });

  it("voci non valide: titolo vuoto scartato, stato sconosciuto → pending, tetto alle voci", () => {
    const many = Array.from({ length: 20 }, (_, i) => [`voce ${i}`, "pending"] as [string, string]);
    const s = play([started(), plan(1, [["  ", "done"], ["Valida", "boh"], ...many])]);
    expect(s.plan!.steps[0]).toEqual({ title: "Valida", status: "pending" });
    expect(s.plan!.steps).toHaveLength(12);
  });

  it("un piano senza voci valide non cancella quello che c'è", () => {
    const s = play([started(), plan(1, [["A", "done"]]), ev("plan", { revision: 2, steps: [] }), ev("plan", { revision: 3, steps: "no" })]);
    expect(s.plan!.steps[0].title).toBe("A");
    expect(planProgress(undefined)).toBeNull();
  });

  it("le voci saltate contano come concluse", () => {
    expect(planProgress(play([started(), plan(1, [["A", "done"], ["B", "skipped"], ["C", "failed"]])]).plan)).toEqual({ done: 2, total: 3 });
  });
});

describe("tentativi esauriti (reason: max_attempts)", () => {
  const failed = (id: string) => [
    ev("action_proposed", { action_id: id, step: 1, tool: "terminal_run", category: "terminal", arguments: { command: id } }),
    ev("action_failed", { action_id: id, code: "exit_nonzero", message: "x", recoverable: true }),
  ];
  it("max_steps con reason max_attempts: riquadro «Tentativi esauriti», anche con 3 errori di fila", () => {
    const s = play([started(), ...failed("a"), ...failed("b"), ...failed("c"), ev("run_finished", { status: "max_steps", reason: "max_attempts", steps: 4, tool_calls: 3, duration_ms: 10 })]);
    expect(s.finish!.reason).toBe("max_attempts");
    const p = runProblem(s)!;
    expect(p.kind).toBe("max_attempts");
    expect(p.title).toBe("Tentativi esauriti");
  });
  it("max_steps senza reason resta «Passi esauriti»; reason sconosciuto non cambia nulla", () => {
    const s = play([started(), ev("run_finished", { status: "max_steps", steps: 8 })]);
    expect(s.finish!.reason).toBeUndefined();
    expect(runProblem(s)!.kind).toBe("max_steps");
    expect(runProblem(play([started(), ev("run_finished", { status: "max_steps", reason: "boh" })]))!.kind).toBe("max_steps");
  });
  it("reason con status diverso da max_steps non crea il riquadro", () => {
    expect(runProblem(play([started(), ev("run_finished", { status: "completed", reason: "max_attempts" })]))).toBeNull();
  });
});

// ==================================================================================== componenti
let root: Root | null = null;
let host: HTMLDivElement | null = null;
const tick = (ms = 30) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });
async function mount(el: React.ReactElement) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => { root!.render(el); });
  await tick();
}
const $ = (sel: string) => document.querySelector(sel) as any;
const $$ = (sel: string) => Array.from(document.querySelectorAll(sel)) as HTMLElement[];
const byText = (sel: string, text: string) => $$(sel).find((e) => (e.textContent ?? "").includes(text));
async function click(el: HTMLElement | null | undefined, wait = 320) {
  expect(el).toBeTruthy();
  await act(async () => { el!.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
  await tick(wait);
}

describe("PlanChecklist nel pannello", () => {
  it("mostra le voci con stato, il progresso e il motivo della revisione", async () => {
    const run = play([started(), plan(2, [["Scrivere lo script", "done"], ["Eseguirlo", "in_progress"], ["Riassumere", "pending"], ["Opzionale", "skipped"], ["Fallita", "failed"]], { reason: "Manca il modulo" })]);
    const { default: Panel } = await import("@/components/chat/agent/AgentRunPanel");
    await mount(<Panel run={run} />);
    expect($$("[data-testid=plan-step]").map((e) => e.getAttribute("data-status"))).toEqual(["done", "in_progress", "pending", "skipped", "failed"]);
    expect($("[data-testid=plan-progress]").textContent).toBe("2 / 5");
    expect($("[data-testid=plan-reason]").textContent).toContain("Manca il modulo");
    expect($("[data-testid=agent-plan]").textContent).toContain("rivisto 1 volta");
    expect($("[data-testid=agent-plan] .animate-spin")).toBeTruthy();
  });

  it("a esecuzione finita la voce «in corso» non gira più; prima revisione senza motivo", async () => {
    const run = play([started(), plan(1, [["A", "in_progress"]], { reason: "ignorato alla prima revisione" }), ev("run_finished", { status: "failed" })]);
    const { default: Panel } = await import("@/components/chat/agent/AgentRunPanel");
    await mount(<Panel run={run} />);
    expect($("[data-testid=agent-plan]")).toBeTruthy();
    expect($("[data-testid=agent-plan] .animate-spin")).toBeNull();
    expect($("[data-testid=plan-reason]")).toBeNull();
  });

  it("senza piano il pannello non lo mostra; con max_attempts il riquadro è visibile", async () => {
    const run = play([started(), ev("run_finished", { status: "max_steps", reason: "max_attempts" })]);
    const { default: Panel } = await import("@/components/chat/agent/AgentRunPanel");
    await mount(<Panel run={run} />);
    expect($("[data-testid=agent-plan]")).toBeNull();
    expect($("[data-testid=agent-error]").getAttribute("data-kind")).toBe("max_attempts");
    expect($("[data-testid=agent-error]").textContent).toContain("Tentativi esauriti");
  });
});

// ======================================================================================== toast
type Item = Record<string, any>;
let items: Item[];
let calls: { method: string; url: string }[];
let n = 1;
const mk = (o: Item): Item => ({
  id: `p${n++}`, category: "profilo", content: "x", topic: null, status: "pending", source: "reflection", confidence: 0.8, evidence: null,
  source_chat_id: null, supersedes_id: null, supersedes_content: null, created_at: "2026-10-01T10:00:00", updated_at: "2026-10-01T10:00:00", ...o,
});
function mockFetch() {
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url).replace("http://localhost:8000", "");
    const method = init?.method ?? "GET";
    calls.push({ method, url: u });
    const reply = (status: number, data: unknown) => ({ ok: status < 400, status, statusText: "x", json: async () => data }) as any;
    const path = u.split("?")[0];
    if (method === "GET" && path === "/memory") {
      const st = new URLSearchParams(u.split("?")[1] ?? "").get("status");
      const counts: any = {};
      for (const c of ["profilo", "progetti", "studio"]) counts[c] = { active: items.filter((i) => i.category === c && i.status === "active").length, pending: items.filter((i) => i.category === c && i.status === "pending").length };
      return reply(200, { items: items.filter((i) => !st || i.status === st), counts, pending_total: items.filter((i) => i.status === "pending").length, max_items: 50, max_item_chars: 500 });
    }
    const m = path.match(/^\/memory\/([^/]+)\/(approve|reject)$/);
    if (m && method === "POST") {
      const it = items.find((i) => i.id === m[1]);
      if (!it) return reply(404, { message: "Voce non trovata.", code: "not_found" });
      if (m[2] === "approve") { if (it.supersedes_id) items = items.filter((i) => i.id !== it.supersedes_id); it.status = "active"; } else items = items.filter((i) => i !== it);
      return reply(200, it);
    }
    return reply(404, { message: "?", code: "not_found" });
  }));
}
beforeEach(() => { localStorage.clear(); vi.resetModules(); items = []; n = 1; mockFetch(); window.scrollTo = vi.fn() as any; });
afterEach(async () => {
  if (root) { await act(async () => root!.unmount()); root = null; }
  host?.remove(); document.body.innerHTML = ""; vi.unstubAllGlobals();
});

async function stores() {
  const { useUserMemoryStore } = await import("@/store/userMemory");
  const { useJarvisStore } = await import("@/store");
  return { mem: useUserMemoryStore, app: useJarvisStore };
}
const refresh = async (mem: any) => { await act(async () => { await mem.getState().refreshPendingCount(); }); };

describe("coda del toast nello store", () => {
  it("il primo controllo fa da base: le proposte già presenti non fanno toast; quelle nuove sì, una volta sola", async () => {
    const { mem } = await stores();
    items = [mk({ content: "vecchia" })];
    await refresh(mem);
    expect(mem.getState().pendingTotal).toBe(1);
    expect(mem.getState().toastQueue).toEqual([]);
    items.push(mk({ content: "nuova" }));
    await refresh(mem);
    expect(mem.getState().toastQueue.map((i: any) => i.content)).toEqual(["nuova"]);
    mem.getState().dismissToast();
    await refresh(mem);
    expect(mem.getState().toastQueue).toEqual([]); // già annunciata
  });

  it("una proposta decisa altrove esce dalla coda; load() non ne aggiunge e non annuncia di nuovo", async () => {
    const { mem } = await stores();
    await refresh(mem);
    items = [mk({ content: "A" }), mk({ content: "B" })];
    await refresh(mem);
    expect(mem.getState().toastQueue).toHaveLength(2);
    items = items.filter((i) => i.content !== "A");
    await refresh(mem);
    expect(mem.getState().toastQueue.map((i: any) => i.content)).toEqual(["B"]);
    items.push(mk({ content: "C" }));
    await act(async () => { await mem.getState().load(); });
    expect(mem.getState().toastQueue.map((i: any) => i.content)).toEqual(["B"]);
    await refresh(mem);
    expect(mem.getState().toastQueue.map((i: any) => i.content)).toEqual(["B"]); // C era già stata vista
  });

  it("reset (logout) azzera coda e base", async () => {
    const { mem } = await stores();
    await refresh(mem);
    items = [mk({ content: "A" })];
    await refresh(mem);
    mem.getState().reset();
    expect(mem.getState().toastQueue).toEqual([]);
    await refresh(mem); // di nuovo il primo controllo: base silenziosa
    expect(mem.getState().toastQueue).toEqual([]);
  });
});

describe("MemoryProposalToast", () => {
  async function withToast(durationMs?: number) {
    const s = await stores();
    s.app.getState().setView("chat");
    const { default: Toast } = await import("@/components/memory/MemoryProposalToast");
    await mount(<Toast durationMs={durationMs} />);
    await refresh(s.mem);
    return s;
  }
  const newProposal = async (s: any, o: Item = {}) => { items.push(mk(o)); await refresh(s.mem); await tick(250); };

  it("appare con la proposta nuova; Salva la approva e il toast si chiude", async () => {
    const s = await withToast();
    expect($("[data-testid=memory-toast]")).toBeNull();
    await newProposal(s, { content: "Preferisco il tema scuro" });
    expect($("[data-testid=toast-content]").textContent).toBe("Preferisco il tema scuro");
    await click(byText("button", "Salva"));
    expect(calls.some((c) => c.method === "POST" && c.url === "/memory/p1/approve")).toBe(true);
    expect($("[data-testid=memory-toast]")).toBeNull();
    expect(s.mem.getState().active.map((i: any) => i.content)).toEqual(["Preferisco il tema scuro"]);
  });

  it("Ignora rifiuta la proposta; con più proposte passa alla successiva", async () => {
    const s = await withToast();
    items.push(mk({ content: "Prima" }), mk({ content: "Seconda" }));
    await refresh(s.mem); await tick(250);
    expect(byText("button", "Vedi tutte (+1)")).toBeTruthy();
    await click(byText("button", "Ignora"));
    expect(calls.some((c) => c.method === "POST" && c.url === "/memory/p1/reject")).toBe(true);
    expect($("[data-testid=toast-content]").textContent).toBe("Seconda");
  });

  it("proposta che sostituisce: mostra «Sostituirà» e «Salva e sostituisci»", async () => {
    const s = await withToast();
    await newProposal(s, { content: "Uso Python 3.13", supersedes_id: "old", supersedes_content: "Uso Python 3.12" });
    expect($("[data-testid=toast-supersedes]").textContent).toContain("Uso Python 3.12");
    expect(byText("button", "Salva e sostituisci")).toBeTruthy();
  });

  it("la X chiude il toast ma la proposta resta in attesa; non riappare", async () => {
    const s = await withToast();
    await newProposal(s, { content: "Qualcosa" });
    await click($("[aria-label='Chiudi']"));
    expect($("[data-testid=memory-toast]")).toBeNull();
    expect(s.mem.getState().pendingTotal).toBe(1);
    await refresh(s.mem); await tick(250);
    expect($("[data-testid=memory-toast]")).toBeNull();
  });

  it("si ritira da solo dopo il tempo previsto", async () => {
    const s = await withToast(200);
    await newProposal(s, { content: "Temporanea" });
    expect($("[data-testid=memory-toast]")).toBeTruthy();
    await tick(600);
    expect($("[data-testid=memory-toast]")).toBeNull();
    expect(s.mem.getState().pendingTotal).toBe(1);
  });

  it("nella vista Memoria non compare; «Apri Memoria» apre la vista e chiude il toast", async () => {
    const s = await withToast();
    await newProposal(s, { content: "Qualcosa" });
    await click(byText("button", "Apri Memoria"));
    expect(s.app.getState().activeView).toBe("memory");
    expect($("[data-testid=memory-toast]")).toBeNull();
    s.app.getState().setView("chat");
    await tick(250);
    expect($("[data-testid=memory-toast]")).toBeNull();
    await act(async () => { s.app.getState().setView("memory"); });
    await act(async () => { s.mem.setState({ toastQueue: [mk({ content: "Z" }) as any] }); });
    await tick(250);
    expect($("[data-testid=memory-toast]")).toBeNull();
  });
});

describe("ricontrollo dopo ogni risposta", () => {
  it("quando lo streaming finisce ricontrolla dopo i ritardi stabiliti, non prima", async () => {
    const s = await stores();
    const { usePendingMemoryPoll } = await import("@/hooks/usePendingMemoryPoll");
    function Probe() { usePendingMemoryPoll(true, false, 60_000, [60, 160]); return null; }
    await mount(<Probe />);
    const gets = () => calls.filter((c) => c.method === "GET").length;
    const start = gets();
    await act(async () => { s.app.setState({ isStreaming: true }); });
    await tick(250);
    expect(gets()).toBe(start); // durante la risposta nessun ricontrollo
    await act(async () => { s.app.setState({ isStreaming: false }); });
    await tick(30);
    expect(gets()).toBe(start);
    await tick(60);
    expect(gets()).toBe(start + 1);
    await tick(120);
    expect(gets()).toBe(start + 2);
  });

  it("senza nessuna risposta in corso non ci sono ricontrolli extra", async () => {
    await stores();
    const { usePendingMemoryPoll } = await import("@/hooks/usePendingMemoryPoll");
    function Probe() { usePendingMemoryPoll(true, false, 60_000, [40, 80]); return null; }
    await mount(<Probe />);
    const start = calls.filter((c) => c.method === "GET").length;
    await tick(250);
    expect(calls.filter((c) => c.method === "GET").length).toBe(start);
  });
});
