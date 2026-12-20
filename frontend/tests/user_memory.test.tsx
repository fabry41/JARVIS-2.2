import React from "react";
import { createRoot, Root } from "react-dom/client";
import { act } from "react-dom/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

// ---- finto backend con stato -------------------------------------------------------------------------------------
type Item = Record<string, any>;
let items: Item[];
let calls: { method: string; url: string; body: any }[];
let failNext: { status: number; body: any } | null;
let nextId: number;
const MAX_CHARS = 100;

const mk = (over: Item): Item => ({
  id: `m${nextId++}`, category: "profilo", content: "x", topic: null, status: "active", source: "manual",
  confidence: null, evidence: null, source_chat_id: null, supersedes_id: null, supersedes_content: null,
  created_at: "2026-10-01T10:00:00", updated_at: "2026-10-01T10:00:00", ...over,
});

function listBody(status: string | null) {
  const counts: any = {};
  for (const c of ["profilo", "progetti", "studio"]) {
    counts[c] = {
      active: items.filter((i) => i.category === c && i.status === "active").length,
      pending: items.filter((i) => i.category === c && i.status === "pending").length,
    };
  }
  return {
    items: items.filter((i) => (status ? i.status === status : true)), counts,
    pending_total: items.filter((i) => i.status === "pending").length, max_items: 50, max_item_chars: MAX_CHARS,
  };
}

function mockFetch() {
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url).replace("http://localhost:8000", "");
    const body = init?.body ? JSON.parse(init.body as string) : undefined;
    const method = init?.method ?? "GET";
    calls.push({ method, url: u, body });
    const reply = (status: number, data: unknown) => ({ ok: status < 400, status, statusText: "x", json: async () => data }) as any;
    if (failNext && method !== "GET") { const f = failNext; failNext = null; return reply(f.status, f.body); }
    if (u.startsWith("/memory/context")) return reply(200, { enabled: true, shown: 1, omitted: 0, chars: 40, max_chars: 2000, text: "## Memoria dell'utente\n- Mi chiamo Giovanni" });
    const path = u.split("?")[0];
    if (method === "GET" && path === "/memory") {
      const st = new URLSearchParams(u.split("?")[1] ?? "").get("status");
      return reply(200, listBody(st));
    }
    if (method === "POST" && path === "/memory") {
      const mode = body.on_conflict;
      const clash = items.find((i) => i.status === "active" && i.category === body.category && body.content.includes("NO") && i.content.includes("SI"));
      if (clash && mode === "ask") return reply(409, { message: "Contraddice una voce esistente.", code: "conflict", conflicts_with: clash });
      if (clash && mode === "replace") items = items.filter((i) => i.id !== clash.id);
      const it = mk({ category: body.category, content: body.content, topic: body.topic });
      items.push(it);
      return reply(201, { ...it, outcome: clash && mode === "replace" ? "replaced" : "created" });
    }
    const m = path.match(/^\/memory\/([^/]+)(?:\/(approve|reject))?$/);
    if (m) {
      const it = items.find((i) => i.id === m[1]);
      if (!it) return reply(404, { message: "Voce non trovata.", code: "not_found" });
      if (method === "DELETE") { items = items.filter((i) => i !== it); return { ok: true, status: 204, statusText: "x", json: async () => undefined } as any; }
      if (m[2] === "approve") { if (it.supersedes_id) items = items.filter((i) => i.id !== it.supersedes_id); it.status = "active"; return reply(200, it); }
      if (m[2] === "reject") { it.status = "rejected"; items = items.filter((i) => i !== it); return reply(200, it); }
      if (method === "PUT") { Object.assign(it, { content: body.content ?? it.content, category: body.category ?? it.category, topic: "topic" in body ? body.topic : it.topic }); return reply(200, it); }
    }
    return reply(404, { message: "?", code: "not_found" });
  }));
}

const tick = (ms = 30) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });
let root: Root | null = null;
let host: HTMLDivElement | null = null;
async function mount(el: React.ReactElement) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => { root!.render(el); });
  await tick();
}
const $ = (sel: string, scope: ParentNode = document) => scope.querySelector(sel) as any;
const $$ = (sel: string, scope: ParentNode = document) => Array.from(scope.querySelectorAll(sel)) as HTMLElement[];
const byText = (sel: string, text: string) => $$(sel).find((e) => (e.textContent ?? "").includes(text)) as HTMLElement | undefined;
async function click(el: HTMLElement | null | undefined) { expect(el).toBeTruthy(); await act(async () => { el!.dispatchEvent(new MouseEvent("click", { bubbles: true })); }); await tick(320); }  // 320 ms: le uscite animate dei Modal finiscono
async function type(el: HTMLElement | null, value: string) {
  expect(el).toBeTruthy();
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, value);
    el!.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

beforeEach(() => {
  localStorage.clear();
  vi.resetModules();
  items = []; nextId = 1; failNext = null;
  mockFetch();
  window.scrollTo = vi.fn() as any;
});
afterEach(async () => {
  if (root) { await act(async () => root!.unmount()); root = null; }
  host?.remove();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

async function view() {
  const MemoryView = (await import("@/components/memory/MemoryView")).default;
  await mount(<MemoryView />);
}

// ---- helper puri ---------------------------------------------------------------------------------------------------
describe("lib/userMemory", () => {
  it("failureOf legge codice e voce in conflitto dal corpo dell'errore", async () => {
    const { ApiError } = await import("@/lib/api");
    const { failureOf } = await import("@/lib/userMemory");
    const existing = mk({ content: "Uso SI" });
    const f = failureOf(new ApiError(409, "Contraddice", { code: "conflict", conflicts_with: existing }));
    expect(f.code).toBe("conflict");
    expect(f.conflictsWith!.id).toBe(existing.id);
    expect(failureOf(new ApiError(500, "boom")).code).toBe("http_500");
    expect(failureOf(new ApiError(409, "x", { code: "duplicate", conflicts_with: { nope: 1 } })).conflictsWith).toBeNull();
    expect(failureOf(new Error("rete")).code).toBe("network");
    expect(failureOf("strano").message).toBe("Errore sconosciuto.");
  });

  it("outcomeNotice, confidenceLabel, relativeDate, draftProblem, matchesMemoryQuery", async () => {
    const u = await import("@/lib/userMemory");
    expect(u.outcomeNotice("created")).toBeNull();
    expect(u.outcomeNotice(undefined)).toBeNull();
    expect(u.outcomeNotice("updated")).toContain("affinato");
    expect(u.outcomeNotice("replaced")).toContain("sostituito");
    expect(u.outcomeNotice("restored")).toContain("ripristinata");
    expect(u.confidenceLabel(null)).toBeNull();
    expect(u.confidenceLabel(0.9)).toEqual({ label: "Molto sicura · 90%", level: "high" });
    expect(u.confidenceLabel(0.6)!.level).toBe("medium");
    expect(u.confidenceLabel(0.59)!.level).toBe("low");
    const now = new Date(2026, 9, 31, 12);
    expect(u.relativeDate(new Date(2026, 9, 31, 8).toISOString(), now)).toBe("oggi");
    expect(u.relativeDate(new Date(2026, 9, 30, 8).toISOString(), now)).toBe("ieri");
    expect(u.relativeDate(new Date(2026, 9, 28, 8).toISOString(), now)).toBe("3 giorni fa");
    expect(u.relativeDate(new Date(2026, 8, 12, 8).toISOString(), now)).toBe("12 set");
    expect(u.relativeDate(new Date(2025, 8, 12, 8).toISOString(), now)).toBe("12 set 2025");
    expect(u.relativeDate("non una data", now)).toBe("");
    expect(u.draftProblem("   ", 100)).toContain("Scrivi");
    expect(u.draftProblem("a".repeat(101), 100)).toContain("101 caratteri su 100");
    expect(u.draftProblem("a  b\n c", 100)).toBeNull();
    expect(u.cleanLength("a  b\n c")).toBe(5);
    const it = mk({ content: "Uso FastAPI", topic: "Backend" });
    expect(u.matchesMemoryQuery(it as any, "  fastapi ")).toBe(true);
    expect(u.matchesMemoryQuery(it as any, "backend")).toBe(true);
    expect(u.matchesMemoryQuery(it as any, "react")).toBe(false);
    expect(u.matchesMemoryQuery(it as any, "")).toBe(true);
  });
});

// ---- store ---------------------------------------------------------------------------------------------------------
describe("store userMemory", () => {
  it("load separa attive e proposte e riporta limiti e contatori", async () => {
    items = [mk({ content: "a" }), mk({ content: "b", status: "pending", category: "studio" })];
    const { useUserMemoryStore } = await import("@/store/userMemory");
    await act(async () => { await useUserMemoryStore.getState().load(); });
    const s = useUserMemoryStore.getState();
    expect(s.loadState).toBe("ready");
    expect(s.active.map((i) => i.content)).toEqual(["a"]);
    expect(s.pending.map((i) => i.content)).toEqual(["b"]);
    expect(s.counts.studio.pending).toBe(1);
    expect(s.maxItems).toBe(50);
    expect(s.maxItemChars).toBe(MAX_CHARS);
  });

  it("una lettura più vecchia non sovrascrive quella più recente", async () => {
    const { useUserMemoryStore } = await import("@/store/userMemory");
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const original = (globalThis.fetch as any);
    let first = true;
    vi.stubGlobal("fetch", vi.fn(async (...args: any[]) => {
      if (first) { first = false; await gate; items = [mk({ content: "vecchia" })]; }
      return original(...args);
    }));
    items = [];
    const slow = useUserMemoryStore.getState().load();
    items = [mk({ content: "nuova" })];
    await act(async () => { await useUserMemoryStore.getState().load(); });
    release();
    await act(async () => { await slow; });
    expect(useUserMemoryStore.getState().active.map((i) => i.content)).toEqual(["nuova"]);
  });

  it("un errore di lettura con dati già presenti non svuota la lista", async () => {
    items = [mk({ content: "a" })];
    const { useUserMemoryStore } = await import("@/store/userMemory");
    await act(async () => { await useUserMemoryStore.getState().load(); });
    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("rete giù"); }));
    await act(async () => { await useUserMemoryStore.getState().load(); });
    const s = useUserMemoryStore.getState();
    expect(s.loadState).toBe("ready");
    expect(s.loadError).toBe("rete giù");
    expect(s.active).toHaveLength(1);
  });

  it("al primo caricamento fallito lo stato è error", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("rete giù"); }));
    const { useUserMemoryStore } = await import("@/store/userMemory");
    await act(async () => { await useUserMemoryStore.getState().load(); });
    expect(useUserMemoryStore.getState().loadState).toBe("error");
  });

  it("create restituisce l'esito, rilegge e libera busy; il conflitto torna al chiamante senza toccare la lista", async () => {
    items = [mk({ content: "Uso SI" })];
    const { useUserMemoryStore } = await import("@/store/userMemory");
    await act(async () => { await useUserMemoryStore.getState().load(); });
    let r: any;
    await act(async () => { r = await useUserMemoryStore.getState().create({ category: "profilo", content: "Uso NO", topic: null }); });
    expect(r.ok).toBe(false);
    expect(r.failure.code).toBe("conflict");
    expect(r.failure.conflictsWith.content).toBe("Uso SI");
    expect(useUserMemoryStore.getState().active).toHaveLength(1);
    expect(useUserMemoryStore.getState().busy).toEqual({});
    await act(async () => { r = await useUserMemoryStore.getState().create({ category: "profilo", content: "Uso NO", topic: null }, "replace"); });
    expect(r).toEqual({ ok: true, outcome: "replaced" });
    expect(useUserMemoryStore.getState().active.map((i) => i.content)).toEqual(["Uso NO"]);
  });

  it("approve di una sostituzione rilegge: la voce vecchia sparisce", async () => {
    const old = mk({ content: "vecchia" });
    items = [old, mk({ content: "nuova", status: "pending", supersedes_id: old.id, supersedes_content: "vecchia" })];
    const { useUserMemoryStore } = await import("@/store/userMemory");
    await act(async () => { await useUserMemoryStore.getState().load(); });
    await act(async () => { expect(await useUserMemoryStore.getState().approve(items[1].id)).toBe(true); });
    const s = useUserMemoryStore.getState();
    expect(s.active.map((i) => i.content)).toEqual(["nuova"]);
    expect(s.pending).toEqual([]);
  });

  it("un errore di approvazione va in actionError; not_found rilegge", async () => {
    items = [mk({ content: "a", status: "pending" })];
    const { useUserMemoryStore } = await import("@/store/userMemory");
    await act(async () => { await useUserMemoryStore.getState().load(); });
    const id = items[0].id;
    items = [];
    let ok = true;
    await act(async () => { ok = await useUserMemoryStore.getState().approve(id); });
    expect(ok).toBe(false);
    expect(useUserMemoryStore.getState().actionError).toBe("Voce non trovata.");
    expect(useUserMemoryStore.getState().pending).toEqual([]);
    useUserMemoryStore.getState().clearActionError();
    expect(useUserMemoryStore.getState().actionError).toBeNull();
  });
});

// ---- vista ---------------------------------------------------------------------------------------------------------
describe("MemoryView", () => {
  it("mostra le schede della categoria, i contatori e l'uso", async () => {
    items = [mk({ content: "Mi chiamo Giovanni", topic: "Nome" }), mk({ content: "Uso FastAPI", category: "progetti" })];
    await view();
    expect($$("[data-testid=memory-card]")).toHaveLength(1);
    expect($("[data-testid=memory-card]")!.textContent).toContain("Mi chiamo Giovanni");
    expect($("[data-testid=memory-card]")!.textContent).toContain("Nome");
    expect($("[data-testid=count-progetti]")!.textContent).toBe("1");
    expect($("[data-testid=usage]")!.textContent).toBe("2 / 50 voci");
    await click(byText("[role=tab]", "Progetti"));
    expect($("[data-testid=memory-card]")!.textContent).toContain("Uso FastAPI");
  });

  it("stato vuoto, ricerca senza risultati e stato di errore con «Riprova»", async () => {
    await view();
    expect($("[data-testid=empty]")!.textContent).toContain("non sa ancora nulla");
    items = [mk({ content: "Mi chiamo Giovanni" })];
    await act(async () => { root!.unmount(); }); root = null; host!.remove();
    await view();
    await type($("input[type=search]"), "zzz");
    expect($("[data-testid=empty]")!.textContent).toContain("Nessuna voce corrisponde");
    await type($("input[type=search]"), "fabr");
    expect($$("[data-testid=memory-card]")).toHaveLength(1);
  });

  it("errore di caricamento: messaggio e Riprova", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("backend spento"); }));
    await view();
    expect($("[role=alert]")!.textContent).toContain("backend spento");
    mockFetch();
    items = [mk({ content: "ok" })];
    await click(byText("button", "Riprova"));
    expect($$("[data-testid=memory-card]")).toHaveLength(1);
  });

  it("aggiunta manuale: contatore caratteri, salva e compare la scheda", async () => {
    await view();
    await click(byText("button", "Aggiungi memoria"));
    const ta = $("textarea");
    await type(ta, "Preferisco risposte brevi");
    expect($("[data-testid=char-counter]")!.textContent).toBe("25 / 100");
    await click(byText("button", "Salva"));
    expect(calls.filter((c) => c.method === "POST")[0].body).toMatchObject({ category: "profilo", content: "Preferisco risposte brevi", topic: null, on_conflict: "ask" });
    expect($$("[data-testid=memory-card]").map((c) => c.textContent).join()).toContain("Preferisco risposte brevi");
    expect($("textarea")).toBeNull();
  });

  it("testo troppo lungo: Salva è disabilitato e rosso; testo vuoto: errore senza chiamata", async () => {
    await view();
    await click(byText("button", "Aggiungi memoria"));
    await type($("textarea"), "a".repeat(101));
    expect($("[data-testid=char-counter]")!.className).toContain("text-status-error");
    expect((byText("button", "Salva") as HTMLButtonElement).disabled).toBe(true);
    await type($("textarea"), "   ");
    await act(async () => { $("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })); });
    expect($("[role=alert]")!.textContent).toContain("Scrivi cosa deve ricordare");
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
  });

  it("errori del backend (secret, duplicate, limit_reached) restano nel modulo con il testo giusto", async () => {
    await view();
    await click(byText("button", "Aggiungi memoria"));
    await type($("textarea"), "la mia password è hunter2");
    for (const [code, expected] of [["secret", "password o una chiave"], ["duplicate", "già una voce uguale"], ["limit_reached", "numero massimo"]] as const) {
      failNext = { status: code === "secret" ? 422 : 409, body: { message: "msg backend", code } };
      await click(byText("button", "Salva"));
      expect($("[role=alert]")!.textContent).toContain(expected);
      expect($("textarea")!.value).toBe("la mia password è hunter2");
    }
    failNext = { status: 422, body: { message: "Testo non valido.", code: "invalid" } };
    await click(byText("button", "Salva"));
    expect($("[role=alert]")!.textContent).toBe("Testo non valido.");
  });

  it("conflitto: dialogo con le due voci; Sostituisci rimanda con on_conflict=replace e mostra la frase", async () => {
    items = [mk({ content: "Uso SI" })];
    await view();
    await click(byText("button", "Aggiungi memoria"));
    await type($("textarea"), "Uso NO");
    await click(byText("button", "Salva"));
    expect($("[data-testid=conflict-existing]")!.textContent).toBe("Uso SI");
    expect($("[data-testid=conflict-incoming]")!.textContent).toBe("Uso NO");
    await click(byText("button", "Sostituisci"));
    const posts = calls.filter((c) => c.method === "POST");
    expect(posts.map((p) => p.body.on_conflict)).toEqual(["ask", "replace"]);
    expect($$("[data-testid=memory-card]").map((c) => c.textContent)).toHaveLength(1);
    expect($("[data-testid=memory-card]")!.textContent).toContain("Uso NO");
    expect($("[role=status]")!.textContent).toContain("sostituito");
  });

  it("conflitto: «Tieni entrambe» invia keep_both e «Annulla» torna al modulo senza scrivere", async () => {
    items = [mk({ content: "Uso SI" })];
    await view();
    await click(byText("button", "Aggiungi memoria"));
    await type($("textarea"), "Uso NO");
    await click(byText("button", "Salva"));
    await click(byText("button", "Annulla"));
    expect($("textarea")!.value).toBe("Uso NO");
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(1);
    await click(byText("button", "Salva"));
    await click(byText("button", "Tieni entrambe"));
    expect(calls.filter((c) => c.method === "POST").map((p) => p.body.on_conflict)).toEqual(["ask", "ask", "keep_both"]);
  });

  it("modifica: precompila, invia PUT con testo e argomento (null se svuotato)", async () => {
    items = [mk({ content: "Vecchio testo", topic: "Tema" })];
    await view();
    await click($("[aria-label='Modifica voce']"));
    expect($("textarea")!.value).toBe("Vecchio testo");
    await type($("textarea"), "Testo nuovo");
    await type($("input:not([type=search])"), "");
    await click(byText("button", "Salva"));
    const put = calls.find((c) => c.method === "PUT")!;
    expect(put.url).toBe("/memory/m1");
    expect(put.body).toMatchObject({ content: "Testo nuovo", topic: null, category: "profilo", on_conflict: "ask" });
    expect($("[data-testid=memory-card]")!.textContent).toContain("Testo nuovo");
  });

  it("elimina: chiede conferma e poi cancella; annulla non scrive", async () => {
    items = [mk({ content: "Da eliminare" })];
    await view();
    await click($("[aria-label='Elimina voce']"));
    expect($("[data-testid=delete-text]")!.textContent).toBe("Da eliminare");
    await click(byText("button", "Annulla"));
    expect(calls.filter((c) => c.method === "DELETE")).toHaveLength(0);
    await click($("[aria-label='Elimina voce']"));
    await click(byText("button", "Elimina"));
    expect(calls.filter((c) => c.method === "DELETE")[0].url).toBe("/memory/m1");
    expect($$("[data-testid=memory-card]")).toHaveLength(0);
  });

  it("proposte: badge sul tab, riquadro «Sostituirà», approva e ignora", async () => {
    const old = mk({ content: "Uso Python 3.12" });
    items = [
      old,
      mk({ content: "Uso Python 3.13", status: "pending", source: "reflection", confidence: 0.9, evidence: "ora uso la 3.13", supersedes_id: old.id, supersedes_content: "Uso Python 3.12" }),
      mk({ content: "Mi piacciono i test", status: "pending", source: "reflection", confidence: 0.5 }),
    ];
    await view();
    expect($("[data-testid=pending-profilo]")!.textContent).toBe("2");
    const cards = $$("[data-testid=proposal-card]");
    expect(cards).toHaveLength(2);
    expect($("[data-testid=supersedes]")!.textContent).toContain("Uso Python 3.12");
    expect(cards[0].textContent).toContain("Molto sicura · 90%");
    expect(cards[0].textContent).toContain("«ora uso la 3.13»");
    expect(cards[1].textContent).toContain("Incerta · 50%");
    expect(byText("button", "Approva e sostituisci")).toBeTruthy();
    await click(byText("button", "Approva e sostituisci"));
    expect(calls.some((c) => c.method === "POST" && c.url === "/memory/m2/approve")).toBe(true);
    expect($$("[data-testid=memory-card]").map((c) => c.textContent).join()).not.toContain("3.12");
    await click(byText("button", "Ignora"));
    expect(calls.some((c) => c.method === "POST" && c.url === "/memory/m3/reject")).toBe(true);
    expect($$("[data-testid=proposal-card]")).toHaveLength(0);
  });

  it("le proposte si vedono solo nel tab della loro categoria", async () => {
    items = [mk({ content: "Esame di Analisi", status: "pending", category: "studio", source: "reflection", confidence: 0.8 })];
    await view();
    expect($$("[data-testid=proposal-card]")).toHaveLength(0);
    expect($("[data-testid=pending-studio]")!.textContent).toBe("1");
    await click(byText("[role=tab]", "Studio"));
    expect($$("[data-testid=proposal-card]")).toHaveLength(1);
  });

  it("modifica prima di approvare: la proposta si corregge con PUT", async () => {
    items = [mk({ content: "Uso Python", status: "pending", source: "reflection", confidence: 0.8 })];
    await view();
    await click(byText("button", "Modifica"));
    await type($("textarea"), "Uso Python 3.13");
    await click(byText("button", "Salva"));
    expect(calls.find((c) => c.method === "PUT")!.body.content).toBe("Uso Python 3.13");
    expect($$("[data-testid=proposal-card]")[0].textContent).toContain("Uso Python 3.13");
  });

  it("anteprima per il modello: mostra testo e statistiche; stato disattivato e vuoto", async () => {
    await view();
    await click(byText("button", "Anteprima per il modello"));
    expect($("[data-testid=preview-text]")!.textContent).toContain("Mi chiamo Giovanni");
    expect($("[data-testid=preview-stats]")!.textContent).toContain("1 voci · 40 / 2000");
    await click(byText("button", "Chiudi"));
    const real = globalThis.fetch as any;
    vi.stubGlobal("fetch", vi.fn(async (u: string, i: any) => String(u).includes("/memory/context")
      ? ({ ok: true, status: 200, statusText: "x", json: async () => ({ enabled: false, shown: 0, omitted: 0, chars: 0, max_chars: 2000, text: "" }) } as any)
      : real(u, i)));
    await click(byText("button", "Anteprima per il modello"));
    expect(document.body.textContent).toContain("disattivato");
  });
});

// ---- badge nella sidebar e polling ----------------------------------------------------------------------------------
describe("badge «Memoria N» e polling", () => {
  async function sidebar() {
    const store = (await import("@/store")).useJarvisStore;
    store.getState().setSidebarOpen(true);
    const { default: Sidebar } = await import("@/components/sidebar/Sidebar");
    await mount(<Sidebar onNewChat={() => {}} />);
  }
  const pendingItems = (n: number) => Array.from({ length: n }, (_, i) => mk({ content: `proposta ${i}`, status: "pending", source: "reflection", confidence: 0.8 }));

  it("la sidebar mostra il numero di proposte e lo nasconde a zero", async () => {
    await sidebar();
    expect($("[data-testid=memory-badge]")).toBeNull();
    const { useUserMemoryStore } = await import("@/store/userMemory");
    await act(async () => { useUserMemoryStore.setState({ pendingTotal: 2 }); });
    expect($("[data-testid=memory-badge]")!.textContent).toBe("2");
    expect($("[data-testid=memory-badge]")!.getAttribute("aria-label")).toBe("2 proposte di memoria da verificare");
    await act(async () => { useUserMemoryStore.setState({ pendingTotal: 150 }); });
    expect($("[data-testid=memory-badge]")!.textContent).toBe("99+");
    await act(async () => { useUserMemoryStore.setState({ pendingTotal: 0 }); });
    expect($("[data-testid=memory-badge]")).toBeNull();
  });

  it("refreshPendingCount aggiorna solo il contatore e ignora gli errori", async () => {
    items = pendingItems(3);
    const { useUserMemoryStore } = await import("@/store/userMemory");
    await act(async () => { await useUserMemoryStore.getState().refreshPendingCount(); });
    expect(useUserMemoryStore.getState().pendingTotal).toBe(3);
    expect(useUserMemoryStore.getState().active).toEqual([]);
    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("rete giù"); }));
    await act(async () => { await useUserMemoryStore.getState().refreshPendingCount(); });
    expect(useUserMemoryStore.getState().pendingTotal).toBe(3);
    expect(useUserMemoryStore.getState().loadError).toBeNull();
  });

  it("una risposta del badge arrivata dopo un reset (logout) non ripopola lo store", async () => {
    items = pendingItems(4);
    const { useUserMemoryStore } = await import("@/store/userMemory");
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const real = globalThis.fetch as any;
    vi.stubGlobal("fetch", vi.fn(async (...a: any[]) => { await gate; return real(...a); }));
    const pending = useUserMemoryStore.getState().refreshPendingCount();
    useUserMemoryStore.getState().reset();
    release();
    await act(async () => { await pending; });
    expect(useUserMemoryStore.getState().pendingTotal).toBe(0);
  });

  it("il polling legge all'avvio, ripete a intervalli, rilegge tutto a vista aperta e si ferma senza sessione", async () => {
    const { usePendingMemoryPoll } = await import("@/hooks/usePendingMemoryPoll");
    const { useUserMemoryStore } = await import("@/store/userMemory");
    function Probe({ on, open }: { on: boolean; open: boolean }) { usePendingMemoryPoll(on, open, 40); return null; }
    const gets = () => calls.filter((c) => c.method === "GET").map((c) => c.url);
    items = pendingItems(1);
    await mount(<Probe on open={false} />);
    expect(useUserMemoryStore.getState().pendingTotal).toBe(1);
    const afterStart = gets().length;
    expect(afterStart).toBe(1);
    items = pendingItems(2);
    await tick(120);
    expect(useUserMemoryStore.getState().pendingTotal).toBe(2);
    expect(gets().every((u) => u === "/memory?status=pending")).toBe(true);
    await act(async () => { root!.render(<Probe on open />); });
    await tick(120);
    expect(gets().some((u) => u === "/memory?status=active")).toBe(true);
    expect(useUserMemoryStore.getState().loadState).toBe("ready");
    await act(async () => { root!.render(<Probe on={false} open={false} />); });
    const before = gets().length;
    await tick(120);
    expect(gets().length).toBe(before);
    expect(useUserMemoryStore.getState().pendingTotal).toBe(0);
    expect(useUserMemoryStore.getState().loadState).toBe("idle");
  });
});
