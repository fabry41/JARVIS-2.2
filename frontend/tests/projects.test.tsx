import React from "react";
import { createRoot, Root } from "react-dom/client";
import { act } from "react-dom/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import {
  KILL_SWITCHES, activeCategories, formatBytes, formatWhen, killSwitchInfo, outcomeInfo, rootStatusInfo, toolsErrorMessage,
  validateRootInput,
} from "@/lib/tools";
import { errorText } from "@/lib/api";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

// ------------------------------------------------------------------------------------------ rete finta
type Reply = { status?: number; body?: unknown; delay?: number; throws?: boolean };
let routes: Record<string, (init?: RequestInit) => Reply>;
let calls: { key: string; body?: any }[];

function policy(over: Partial<Record<"terminal" | "filesystem" | "external", boolean>> = {}, roots: any[] = []) {
  return {
    kill_switches: { terminal: true, filesystem: true, external: true, ...over },
    allowlist: roots,
    limits: { fs_max_read_bytes: 1, fs_max_list_entries: 1, tool_timeout_s: 1, rate_limit_per_min: 1 },
  };
}
const TERMINAL = {
  work_dir: "/tmp/x", active_runs: 0, zombies: 0, blocked: true, ready: false, require_uid_drop: true, require_net_isolation: true,
  sessions: [{ session: "a", bytes: 2048 }], capabilities: { uid_drop: true, seccomp_net: false }, limits: { timeout_s: 30, max_timeout_s: 120, memory_mb: 256 },
};
const EXTERNAL = {
  configured: true, blocked: false, url: "http://x", has_api_key: true, allowlist: ["omniroute_web_search"],
  available: ["omniroute_web_search"], missing: [], catalog_loaded: true, last_error: null,
};

beforeEach(() => {
  routes = {};
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${String(url).replace("http://localhost:8000", "")}`;
    calls.push({ key, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const handler = routes[key] ?? routes[key.split("?")[0]];
    const r: Reply = handler ? handler(init) : defaults(key);
    if (r.throws) throw new TypeError("Failed to fetch");
    if (r.delay) await new Promise((res) => setTimeout(res, r.delay));
    const status = r.status ?? 200;
    return { ok: status < 400, status, statusText: "x", json: async () => r.body ?? {} } as any;
  }));
  window.scrollTo = vi.fn() as any;
});
function defaults(key: string): Reply {
  if (key === "GET /tools/policy") return { body: policy() };
  if (key === "GET /tools/terminal/status") return { body: TERMINAL };
  if (key === "GET /tools/external/status") return { body: EXTERNAL };
  if (key.startsWith("GET /tools/audit")) return { body: { events: [] } };
  return { body: {} };
}

let root: Root | null = null;
let host: HTMLDivElement | null = null;
afterEach(async () => {
  if (root) { await act(async () => root!.unmount()); root = null; }
  host?.remove();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});
const tick = (ms = 30) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });
async function mount(el: React.ReactElement) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => { root!.render(el); });
}
async function click(el: Element | null | undefined) {
  expect(el).toBeTruthy();
  await act(async () => { el!.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
}
const byLabel = (label: string) => document.querySelector(`[aria-label="${label}"]`);
const byText = (re: RegExp, sel = "button") => Array.from(document.querySelectorAll(sel)).find((b) => re.test(b.textContent ?? ""));
const state = (name: string) => document.querySelector(`[data-testid="ks-${name}-state"]`)?.textContent;
const callsOf = (prefix: string) => calls.filter((c) => c.key.startsWith(prefix));

async function freshStores() {
  vi.resetModules();
  localStorage.clear();
  const tools = (await import("@/store/tools")).useToolsStore;
  tools.getState().reset();
  const main = (await import("@/store")).useJarvisStore;
  return { tools, main };
}
async function openView() {
  const { tools, main } = await freshStores();
  const { default: View } = await import("@/components/projects/ProjectsView");
  await mount(<View />);
  await tick(60);
  return { tools, main };
}

// ------------------------------------------------------------------------------------------ logica pura
describe("lib/tools", () => {
  it("ci sono tre kill switch nell'ordine terminale, file, esterni", () => {
    expect(KILL_SWITCHES.map((k) => k.name)).toEqual(["terminal", "filesystem", "external"]);
    expect(killSwitchInfo("terminal").label).toBe("Terminale");
    expect(() => killSwitchInfo("rete" as any)).toThrow();
  });

  it("activeCategories: solo `false` esplicito è attivo, il resto è bloccato", () => {
    expect(activeCategories(null)).toEqual([]);
    expect(activeCategories(policy() as any)).toEqual([]);
    expect(activeCategories(policy({ terminal: false, external: false }) as any)).toEqual(["terminal", "external"]);
    const strano = { ...policy(), kill_switches: { terminal: undefined, filesystem: null, external: "no" } };
    expect(activeCategories(strano as any)).toEqual([]);
    expect(activeCategories({ ...policy(), kill_switches: {} } as any)).toEqual([]);
  });

  it.each([
    ["", /Inserisci/], ["   ", /Inserisci/], ["C:\\Users\\me", /Windows/], ["c:/dev", /Windows/], ["\\\\server\\x", /Windows/],
    ["progetti/x", /assoluto/], ["./x", /assoluto/], ["/a/../etc", /\.\./], ["/a\u0000b", /non validi/], ["/" + "a".repeat(4100), /lungo/],
  ])("validateRootInput rifiuta %j", (input, re) => {
    expect(validateRootInput(input)).toMatch(re);
  });
  it.each(["/projects/mio", "  /projects/mio  ", "/", "/a/b.c/d-e_f"])("validateRootInput accetta %j", (input) => {
    expect(validateRootInput(input)).toBeNull();
  });

  it("rootStatusInfo distingue stati usabili e non", () => {
    expect(rootStatusInfo("ok")).toMatchObject({ level: "ok", usable: true });
    expect(rootStatusInfo("missing")).toMatchObject({ level: "warn", usable: false });
    expect(rootStatusInfo("changed")).toMatchObject({ level: "error", usable: false });
    expect(rootStatusInfo("boh")).toMatchObject({ level: "unknown", usable: false });
  });

  it("formatBytes", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(1023)).toBe("1023 B");
    expect(formatBytes(1024)).toBe("1.0 KiB");
    expect(formatBytes(1536)).toBe("1.5 KiB");
    expect(formatBytes(5 * 1024 * 1024)).toBe("5.0 MiB");
    expect(formatBytes(300 * 1024 * 1024)).toBe("300 MiB");
    for (const bad of [-1, NaN, Infinity, null, undefined]) expect(formatBytes(bad as any)).toBe("—");
  });

  it("formatWhen", () => {
    expect(formatWhen(null)).toBe("—");
    expect(formatWhen("non è una data")).toBe("—");
    expect(formatWhen("2026-10-26T10:11:12Z")).toMatch(/\d{2}\/\d{2}/);
  });

  it("outcomeInfo: solo «ok» sembra un successo", () => {
    expect(outcomeInfo("ok").level).toBe("ok");
    for (const o of ["denied", "error", "timeout"]) expect(outcomeInfo(o).level).toBe("error");
    for (const o of ["blocked", "pending_approval", "rate_limited", "invalid"]) expect(outcomeInfo(o).level).toBe("warn");
    expect(outcomeInfo("started").level).toBe("unknown");
    expect(outcomeInfo("nuovo_esito")).toEqual({ label: "nuovo_esito", level: "unknown" });
    expect(outcomeInfo("").label).toBe("Sconosciuto");
  });

  it("toolsErrorMessage e errorText", () => {
    expect(toolsErrorMessage(new TypeError("Failed to fetch"))).toMatch(/non raggiungibile/);
    expect(toolsErrorMessage(new Error("Boom"))).toBe("Boom");
    expect(toolsErrorMessage("x")).toBe("Operazione non riuscita.");
    expect(errorText({ message: "m", detail: "d" }, "f")).toBe("m");
    expect(errorText({ detail: "d" }, "f")).toBe("d");
    expect(errorText({ detail: [{ msg: "a" }, { msg: "b" }, {}] }, "f")).toBe("a; b");
    expect(errorText({ detail: [] }, "f")).toBe("f");
    expect(errorText(null, "f")).toBe("f");
    expect(errorText({ detail: 5 }, "f")).toBe("f");
  });
});

// ------------------------------------------------------------------------------------------ store
describe("store degli strumenti", () => {
  it("carica policy, sandbox, esterni e audit", async () => {
    const { tools } = await freshStores();
    routes["GET /tools/audit"] = () => ({ body: { events: [{ id: "1", ts: "2026-01-01T00:00:00Z", tool: "fs_list_dir", outcome: "ok", actor: "u", origin: "agent" }] } });
    await act(async () => { await tools.getState().loadAll(); });
    const s = tools.getState();
    expect(s.policyState).toBe("ready");
    expect(s.policy?.kill_switches.terminal).toBe(true);
    expect(s.terminal?.ready).toBe(false);
    expect(s.external?.configured).toBe(true);
    expect(s.audit).toHaveLength(1);
    expect(callsOf("GET /tools/audit")[0].key).toBe("GET /tools/audit?limit=30");
  });

  it("se la policy non si legge resta in errore SENZA inventare uno stato", async () => {
    const { tools } = await freshStores();
    routes["GET /tools/policy"] = () => ({ throws: true });
    await act(async () => { await tools.getState().loadAll(); });
    const s = tools.getState();
    expect(s.policy).toBeNull();
    expect(s.policyState).toBe("error");
    expect(s.policyError).toMatch(/non raggiungibile/);
    expect(s.terminal).not.toBeNull(); // le altre sezioni non vengono svuotate
  });

  it("un errore su una sezione secondaria non cancella le altre", async () => {
    const { tools } = await freshStores();
    routes["GET /tools/terminal/status"] = () => ({ status: 500, body: { detail: "sandbox giù" } });
    await act(async () => { await tools.getState().loadAll(); });
    const s = tools.getState();
    expect(s.terminalError).toBe("sandbox giù");
    expect(s.external).not.toBeNull();
    expect(s.policy).not.toBeNull();
  });

  it("una policy già nota resta (con avviso) se un ricaricamento fallisce", async () => {
    const { tools } = await freshStores();
    await act(async () => { await tools.getState().loadPolicy(); });
    routes["GET /tools/policy"] = () => ({ throws: true });
    await act(async () => { await tools.getState().loadPolicy(); });
    expect(tools.getState().policy).not.toBeNull();
    expect(tools.getState().policyState).toBe("ready");
    expect(tools.getState().policyError).toMatch(/non raggiungibile/);
  });

  it("sbloccare invia solo il campo richiesto e NON è ottimistico", async () => {
    const { tools } = await freshStores();
    await act(async () => { await tools.getState().loadPolicy(); });
    routes["PUT /tools/kill-switches"] = () => ({ delay: 80, body: policy({ terminal: false }) });
    let pending: Promise<boolean>;
    await act(async () => { pending = tools.getState().setBlocked("terminal", false); await new Promise((r) => setTimeout(r, 10)); });
    expect(tools.getState().policy?.kill_switches.terminal).toBe(true); // ancora bloccato finché il backend non conferma
    expect(tools.getState().busy["kill:terminal"]).toBe(true);
    await act(async () => { expect(await pending!).toBe(true); });
    expect(callsOf("PUT /tools/kill-switches")[0].body).toEqual({ terminal: false });
    expect(tools.getState().policy?.kill_switches.terminal).toBe(false);
    expect(tools.getState().busy).toEqual({});
  });

  it("se la modifica fallisce mostra l'errore e rilegge lo stato reale", async () => {
    const { tools } = await freshStores();
    await act(async () => { await tools.getState().loadPolicy(); });
    routes["PUT /tools/kill-switches"] = () => ({ status: 503, body: { detail: "La modifica è stata applicata ma il registro di audit non è scrivibile." } });
    routes["GET /tools/policy"] = () => ({ body: policy({ terminal: false }) }); // il backend l'aveva applicata davvero
    await act(async () => { expect(await tools.getState().setBlocked("terminal", false)).toBe(false); });
    await tick(30);
    expect(tools.getState().actionError).toMatch(/audit non è scrivibile/);
    expect(tools.getState().policy?.kill_switches.terminal).toBe(false);
  });

  it("una risposta più vecchia non sovrascrive una più recente", async () => {
    const { tools } = await freshStores();
    await act(async () => { await tools.getState().loadPolicy(); });
    let n = 0;
    routes["PUT /tools/kill-switches"] = () => {
      n += 1;
      // la 1ª richiesta (lenta) riporta lo stato vecchio, la 2ª (veloce) quello nuovo
      return n === 1 ? { delay: 100, body: policy({ terminal: false }) } : { delay: 5, body: policy({ terminal: false, filesystem: false }) };
    };
    await act(async () => {
      const a = tools.getState().setBlocked("terminal", false);
      const b = tools.getState().setBlocked("filesystem", false);
      await Promise.all([a, b]);
    });
    expect(tools.getState().policy?.kill_switches).toEqual({ terminal: false, filesystem: false, external: true });
  });

  it("blockAll blocca tutte le categorie", async () => {
    const { tools } = await freshStores();
    await act(async () => { await tools.getState().blockAll(); });
    expect(callsOf("PUT /tools/kill-switches")[0].body).toEqual({ terminal: true, filesystem: true, external: true });
  });

  it("addRoot mostra il motivo del rifiuto del backend e removeRoot codifica il percorso", async () => {
    const { tools } = await freshStores();
    routes["POST /tools/allowlist"] = () => ({ status: 422, body: { detail: "La cartella «/x» non esiste." } });
    await act(async () => { expect(await tools.getState().addRoot("/x")).toBe(false); });
    expect(tools.getState().actionError).toBe("La cartella «/x» non esiste.");
    await act(async () => { await tools.getState().removeRoot("/projects/a b&c"); });
    expect(callsOf("DELETE /tools/allowlist")[0].key).toBe("DELETE /tools/allowlist?path=%2Fprojects%2Fa%20b%26c");
  });

  it("refreshExternal aggiorna lo stato o riporta l'errore senza toccare la policy", async () => {
    const { tools } = await freshStores();
    routes["POST /tools/external/refresh"] = () => ({ body: { ...EXTERNAL, available: ["a", "b"] } });
    await act(async () => { expect(await tools.getState().refreshExternal()).toBe(true); });
    expect(tools.getState().external?.available).toEqual(["a", "b"]);
    routes["POST /tools/external/refresh"] = () => ({ status: 409, body: { detail: "Il kill switch dei tool esterni è attivo." } });
    await act(async () => { expect(await tools.getState().refreshExternal()).toBe(false); });
    expect(tools.getState().externalError).toMatch(/kill switch/);
    expect(tools.getState().busy).toEqual({});
  });
});

// ------------------------------------------------------------------------------------------ vista
describe("vista Progetti", () => {
  it("all'apertura mostra tutto bloccato, cartelle vuote e sandbox", async () => {
    await openView();
    for (const n of ["terminal", "filesystem", "external"]) expect(state(n)).toBe("Bloccato");
    expect(document.querySelector('[data-testid="al-empty"]')?.textContent).toMatch(/non può leggere alcun file/);
    expect(document.querySelector('[data-testid="sandbox-ready"]')?.textContent).toBe("Bloccata dal kill switch");
    expect(document.querySelector('[data-testid="external-state"]')?.textContent).toBe("Catalogo caricato");
    expect(document.querySelector('[data-testid="audit-empty"]')).toBeTruthy();
    expect((byLabel("Blocca tutti gli strumenti") as HTMLButtonElement).disabled).toBe(true); // niente da bloccare
  });

  it("una categoria assente dalla risposta conta come BLOCCATA (fail-closed)", async () => {
    routes["GET /tools/policy"] = () => ({ body: { ...policy(), kill_switches: { terminal: false } } });
    await openView();
    expect(state("terminal")).toBe("Attivo");
    expect(state("filesystem")).toBe("Bloccato");
    expect(state("external")).toBe("Bloccato");
  });

  it("sbloccare chiede conferma, annullare non chiama il backend", async () => {
    await openView();
    await click(byLabel("Sblocca Terminale"));
    await tick(250);
    expect(document.body.textContent).toContain("Sbloccare «Terminale»?");
    expect(document.body.textContent).toContain("approvazione");
    await click(byText(/^Annulla$/));
    await tick(250);
    expect(callsOf("PUT /tools/kill-switches")).toHaveLength(0);
    expect(state("terminal")).toBe("Bloccato");
  });

  it("confermando si sblocca solo quella categoria e lo stato arriva dal backend", async () => {
    routes["PUT /tools/kill-switches"] = () => ({ body: policy({ filesystem: false }) });
    await openView();
    await click(byLabel("Sblocca File"));
    await tick(250);
    await click(byText(/^Sblocca$/));
    await tick(80);
    expect(callsOf("PUT /tools/kill-switches")[0].body).toEqual({ filesystem: false });
    expect(state("filesystem")).toBe("Attivo");
    expect(state("terminal")).toBe("Bloccato");
    expect(byLabel("Blocca File")).toBeTruthy();
    expect((byLabel("Blocca tutti gli strumenti") as HTMLButtonElement).disabled).toBe(false);
  });

  it("bloccare è immediato, senza conferma", async () => {
    routes["GET /tools/policy"] = () => ({ body: policy({ external: false }) });
    routes["PUT /tools/kill-switches"] = () => ({ body: policy() });
    await openView();
    expect(state("external")).toBe("Attivo");
    await click(byLabel("Blocca Strumenti esterni"));
    await tick(80);
    expect(callsOf("PUT /tools/kill-switches")[0].body).toEqual({ external: true });
    expect(state("external")).toBe("Bloccato");
  });

  it("«Blocca tutto» chiede conferma e invia tutte le categorie", async () => {
    routes["GET /tools/policy"] = () => ({ body: policy({ terminal: false, filesystem: false }) });
    routes["PUT /tools/kill-switches"] = () => ({ body: policy() });
    await openView();
    await click(byLabel("Blocca tutti gli strumenti"));
    await tick(250);
    expect(document.body.textContent).toContain("Le esecuzioni già in corso non vengono interrotte");
    await click(byText(/^Blocca tutto$/, "div[class*='justify-end'] button"));
    await tick(80);
    expect(callsOf("PUT /tools/kill-switches")[0].body).toEqual({ terminal: true, filesystem: true, external: true });
    expect(state("terminal")).toBe("Bloccato");
  });

  it("un errore del backend compare nel riquadro rosso e si può chiudere", async () => {
    routes["PUT /tools/kill-switches"] = () => ({ status: 500, body: { detail: "Impossibile salvare la policy" } });
    await openView();
    await click(byLabel("Sblocca Terminale"));
    await tick(250);
    await click(byText(/^Sblocca$/));
    await tick(80);
    expect(document.querySelector('[data-testid="action-error"]')?.textContent).toContain("Impossibile salvare la policy");
    expect(state("terminal")).toBe("Bloccato");
    await click(byLabel("Chiudi l'avviso"));
    expect(document.querySelector('[data-testid="action-error"]')).toBeNull();
  });

  it("se lo stato non si legge non mostra Bloccato né Attivo, ma permette di bloccare tutto", async () => {
    routes["GET /tools/policy"] = () => ({ throws: true });
    await openView();
    expect(document.querySelector('[data-testid="policy-error"]')).toBeTruthy();
    for (const n of ["terminal", "filesystem", "external"]) expect(state(n)).toBe("Stato sconosciuto");
    expect((byLabel("Sblocca Terminale") as HTMLButtonElement).disabled).toBe(true); // non si sblocca al buio
    expect((byLabel("Blocca tutti gli strumenti") as HTMLButtonElement).disabled).toBe(false);
    expect(document.body.textContent).toContain("Elenco non disponibile");
  });

  it("allowlist: elenca le cartelle con il loro stato", async () => {
    routes["GET /tools/policy"] = () => ({ body: policy({}, [
      { path: "/projects/a", added_at: "2026-10-26T10:00:00Z", status: "ok" },
      { path: "/projects/b", added_at: "2026-10-26T10:00:00Z", status: "missing" },
      { path: "/projects/c", added_at: "2026-10-26T10:00:00Z", status: "changed" },
    ]) });
    await openView();
    const items = Array.from(document.querySelectorAll('[data-testid="al-list"] li')).map((li) => li.textContent ?? "");
    expect(items).toHaveLength(3);
    expect(items[0]).toContain("Autorizzata");
    expect(items[1]).toContain("Cartella mancante");
    expect(items[2]).toContain("Percorso cambiato");
  });

  it("allowlist: un percorso Windows non parte nemmeno e mostra il perché", async () => {
    await openView();
    const input = document.querySelector("#aggiungi-cartella") as HTMLInputElement;
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      setter.call(input, "C:\\Users\\me\\progetto");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await click(byLabel("Autorizza cartella"));
    expect(document.body.textContent).toContain("percorso Windows");
    expect(callsOf("POST /tools/allowlist")).toHaveLength(0);
  });

  it("allowlist: aggiunge una cartella valida e svuota il campo; il rifiuto del backend si vede", async () => {
    let nth = 0;
    routes["POST /tools/allowlist"] = () => {
      nth += 1;
      return nth === 1 ? { status: 201, body: policy({}, [{ path: "/projects/x", added_at: "2026-10-26T10:00:00Z", status: "ok" }]) } : { status: 422, body: { detail: "Cartella protetta." } };
    };
    await openView();
    const input = document.querySelector("#aggiungi-cartella") as HTMLInputElement;
    const type = async (v: string) => act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, v);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await type("  /projects/x ");
    await click(byLabel("Autorizza cartella"));
    await tick(60);
    expect(callsOf("POST /tools/allowlist")[0].body).toEqual({ path: "/projects/x" });
    expect(input.value).toBe("");
    expect(document.body.textContent).toContain("/projects/x");
    await type("/etc");
    await click(byLabel("Autorizza cartella"));
    await tick(60);
    expect(document.querySelector('[data-testid="action-error"]')?.textContent).toContain("Cartella protetta.");
    expect(input.value).toBe("/etc"); // il testo resta per poterlo correggere
  });

  it("allowlist: revocare chiede conferma e usa il percorso nella query", async () => {
    routes["GET /tools/policy"] = () => ({ body: policy({}, [{ path: "/projects/a b", added_at: "2026-10-26T10:00:00Z", status: "ok" }]) });
    routes["DELETE /tools/allowlist"] = () => ({ body: policy() });
    await openView();
    await click(byLabel("Revoca /projects/a b"));
    await tick(250);
    expect(document.body.textContent).toContain("Revocare la cartella?");
    await click(byText(/^Annulla$/));
    await tick(250);
    expect(callsOf("DELETE /tools/allowlist")).toHaveLength(0);
    await click(byLabel("Revoca /projects/a b"));
    await tick(250);
    await click(byText(/^Revoca$/, "div[class*='justify-end'] button"));
    await tick(80);
    expect(callsOf("DELETE /tools/allowlist")[0].key).toBe("DELETE /tools/allowlist?path=%2Fprojects%2Fa%20b");
    expect(document.querySelector('[data-testid="al-empty"]')).toBeTruthy();
  });

  it("sandbox e strumenti esterni: stati e avvisi", async () => {
    routes["GET /tools/terminal/status"] = () => ({ body: { ...TERMINAL, blocked: false, ready: false } });
    routes["GET /tools/external/status"] = () => ({ body: { ...EXTERNAL, last_error: "Il server MCP non ha risposto", missing: ["omniroute_web_fetch"] } });
    await openView();
    expect(document.querySelector('[data-testid="sandbox-ready"]')?.textContent).toBe("Non pronta: isolamento incompleto");
    const card = document.querySelector('[data-testid="sandbox-card"]')!.textContent!;
    expect(card).toContain("Rete bloccata (seccomp)");
    expect(card).toContain("2.0 KiB");
    expect(document.querySelector('[data-testid="external-last-error"]')?.textContent).toContain("Il server MCP non ha risposto");
    expect(document.querySelector('[data-testid="external-card"]')!.textContent).toContain("omniroute_web_fetch");
  });

  it("Aggiorna (esterni) è disabilitato con il kill switch attivo", async () => {
    routes["GET /tools/external/status"] = () => ({ body: { ...EXTERNAL, blocked: true } });
    await openView();
    expect((byLabel("Aggiorna il catalogo degli strumenti esterni") as HTMLButtonElement).disabled).toBe(true);
    expect(document.querySelector('[data-testid="external-state"]')?.textContent).toBe("Bloccati dal kill switch");
  });

  it("audit: mostra gli ultimi eventi con esito leggibile", async () => {
    routes["GET /tools/audit"] = () => ({ body: { events: [
      { id: "1", ts: "2026-10-26T10:00:00Z", tool: "terminal_run", outcome: "denied", actor: "u", origin: "agent", message: "Rifiutato dall'utente" },
      { id: "2", ts: "2026-10-26T09:00:00Z", tool: "fs_list_dir", outcome: "ok", actor: "u", origin: "agent" },
    ] } });
    await openView();
    const rows = Array.from(document.querySelectorAll('[data-testid="audit-list"] li')).map((l) => l.textContent ?? "");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toContain("terminal_run");
    expect(rows[0]).toContain("Negato");
    expect(rows[0]).toContain("Rifiutato dall'utente");
    expect(rows[1]).toContain("Eseguito");
  });
});

// ------------------------------------------------------------------------------------------ semaforo
describe("semaforo nell'intestazione", () => {
  async function chip(policyBody: any | "errore", token: string | null = "t") {
    routes["GET /tools/policy"] = () => (policyBody === "errore" ? { throws: true } : { body: policyBody });
    const { main } = await freshStores();
    if (token) main.getState().setAuth(token, "u");
    const { default: Chip } = await import("@/components/projects/ToolsStatusChip");
    await mount(<Chip />);
    await tick(60);
    return { main, el: document.querySelector('[data-testid="tools-chip"]') as HTMLButtonElement | null };
  }

  it("tutto bloccato", async () => {
    const { el } = await chip(policy());
    expect(el?.getAttribute("aria-label")).toBe("Strumenti bloccati");
  });
  it("elenca le categorie attive", async () => {
    const { el } = await chip(policy({ terminal: false, external: false }));
    expect(el?.getAttribute("aria-label")).toBe("Strumenti attivi: Terminale, Strumenti esterni");
    expect(el?.textContent).toContain("2 attivi");
  });
  it("stato sconosciuto se la policy non si legge", async () => {
    const { el } = await chip("errore");
    expect(el?.getAttribute("aria-label")).toBe("Strumenti: stato sconosciuto");
  });
  it("non compare senza login e non chiama il backend", async () => {
    const { el } = await chip(policy(), null);
    expect(el).toBeNull();
    expect(callsOf("GET /tools/policy")).toHaveLength(0);
  });
  it("dopo il logout il semaforo sparisce anche se lo stato era già caricato", async () => {
    const { main, el } = await chip(policy({ terminal: false }));
    expect(el).not.toBeNull();
    await act(async () => { main.getState().clearAuth(); });
    expect(document.querySelector('[data-testid="tools-chip"]')).toBeNull();
  });
  it("il clic porta alla vista Progetti", async () => {
    const { main, el } = await chip(policy());
    main.getState().setView("chat");
    await click(el);
    expect(main.getState().activeView).toBe("projects");
  });
});
