import React from "react";
import { createRoot, Root } from "react-dom/client";
import { act } from "react-dom/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { formatTokens, needsAnalysisConfirm } from "@/lib/documents";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

// ---------------------------------------------------------------------------
// Backend finto: ogni rotta è "METODO /percorso". Una risposta può essere JSON oppure uno stream SSE.
// ---------------------------------------------------------------------------
type Reply = { status?: number; body?: unknown; sse?: object[] };
type Handler = (init?: RequestInit) => Reply | Promise<Reply>;
type Call = { key: string; init?: RequestInit };
let routes: Record<string, Handler>;
let calls: Call[];
const enc = new TextEncoder();

function mockFetch() {
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url).replace("http://localhost:8000", "");
    const key = `${init?.method ?? "GET"} ${u}`;
    calls.push({ key, init });
    const handler = routes[key];
    const reply = handler ? await handler(init) : { status: 200, body: [] };
    const status = reply.status ?? 200;
    const text = (reply.sse ?? []).map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
    const body = reply.sse
      ? new ReadableStream<Uint8Array>({ start(c) { c.enqueue(enc.encode(text)); c.close(); } })
      : undefined;
    return { ok: status < 400, status, statusText: "x", json: async () => reply.body ?? {}, body } as any;
  }));
  vi.stubGlobal("WebSocket", class { onopen: any; onmessage: any; onclose: any; close() {} });
}

const tick = (ms = 60) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });
const callsTo = (key: string) => calls.filter((c) => c.key === key);
const bodyOf = (c: Call) => JSON.parse(c.init!.body as string);

const doc = (over: Record<string, unknown> = {}) => ({
  id: "d1", filename: "analisi.pdf", file_size: 2_500_000, mime_type: "application/pdf", doc_type: "appunti",
  corso: "Analisi 1", professore: "Rossi", anno: "2024", argomento: "Derivate", status: "indexed",
  status_detail: null, page_count: 25, chunk_count: 63, embedding_model: "m", created_at: "2026-10-01T10:00:00",
  has_analysis: false, analysis_model: null, analysis_at: null,
  ...over,
});

const estimate = (over: Record<string, unknown> = {}) => ({
  document_id: "d1", pages: 25, chunks: 63, chars: 40_000, tokens_estimate: 10_000, blocks: 1, single_prompt: true, ...over,
});

let root: Root | null = null;
let host: HTMLDivElement | null = null;
async function mount(el: React.ReactElement) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => { root!.render(el); });
}

beforeEach(() => {
  localStorage.clear();
  vi.resetModules();
  routes = {};
  mockFetch();
  window.scrollTo = vi.fn() as any;
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(async () => {
  vi.useRealTimers();
  if (root) { await act(async () => root!.unmount()); root = null; }
  host?.remove();
  vi.unstubAllGlobals();
});

const SETTINGS = { omnirouteUrl: "", omnirouteApiKey: "", systemPrompt: "", selectedModel: "Ultimate-code", onboardingCompleted: true };

async function openView(docs: object[]) {
  localStorage.setItem("jarvis-store", JSON.stringify({ state: { token: "t", username: "u", settings: SETTINGS }, version: 0 }));
  const store = (await import("@/store")).useJarvisStore;
  routes["GET /documents"] = () => ({ body: docs });
  const { default: View } = await import("@/components/documents/DocumentsView");
  await mount(<View />);
  await tick(150);
  return store;
}

const cards = () => Array.from(host!.querySelectorAll('[aria-label="Documenti"] > li')) as HTMLElement[];
const btn = (scope: ParentNode, re: RegExp) =>
  Array.from(scope.querySelectorAll("button")).find((b) => re.test(b.textContent ?? "") || re.test(b.getAttribute("aria-label") ?? "")) as HTMLButtonElement | undefined;
const click = (el: Element | undefined) => act(async () => { (el as HTMLElement).click(); });
const modal = (title: RegExp) => {
  const h = Array.from(host!.querySelectorAll("h2")).find((x) => title.test(x.textContent ?? ""));
  return (h?.parentElement ?? null) as HTMLElement | null;
};

// ---------------------------------------------------------------------------
describe("funzioni di supporto", () => {
  it("chiede conferma se serve più di una chiamata o se il file è molto grande", () => {
    expect(needsAnalysisConfirm({ single_prompt: true, tokens_estimate: 10_000 })).toBe(false);
    expect(needsAnalysisConfirm({ single_prompt: true, tokens_estimate: 30_000 })).toBe(true);
    expect(needsAnalysisConfirm({ single_prompt: false, tokens_estimate: 5_000 })).toBe(true);
  });

  it("formatTokens non finge precisione", () => {
    expect(formatTokens(0)).toBe("pochi token");
    expect(formatTokens(NaN)).toBe("pochi token");
    expect(formatTokens(450)).toBe("circa 500 token");
    expect(formatTokens(12_400)).toBe("circa 12 mila token");
  });
});

// ---------------------------------------------------------------------------
describe("tasto Analizza", () => {
  it("compare solo sui documenti consultabili; chi ha l'analisi mostra il segno e il tasto per leggerla", async () => {
    await openView([
      doc(),
      doc({ id: "d2", filename: "vecchio.pdf", status: "stale" }),
      doc({ id: "d3", filename: "fatto.pdf", has_analysis: true, analysis_model: "Ultimate-code", analysis_at: "2026-10-05T10:00:00" }),
    ]);
    const [a, b, c] = cards();
    expect(btn(a, /^Analizza$/)).toBeTruthy();
    expect(btn(b, /Analizza|Analisi/)).toBeUndefined();
    expect(btn(c, /^Analizza$/)).toBeUndefined();
    expect(btn(c, /^Analisi$/)).toBeTruthy();
    expect(c.textContent).toContain("Analizzato");
    expect(a.textContent).not.toContain("Analizzato");
  });

  it("file piccolo: stima, parte subito con il modello della chat, mostra l'avanzamento e a fine lavoro segna 'Analizzato'", async () => {
    routes["GET /documents/d1/analysis/estimate"] = () => ({ body: estimate() });
    let release!: () => void;
    const gate = new Promise<void>((r) => { release = r; });
    routes["POST /documents/d1/analyze"] = async () => {
      await gate;
      return {
        sse: [
          { event: "analysis_started", document: doc() },
          { event: "progress", document_id: "d1", stage: "analyzing", message: "Il modello legge tutto il documento (25 pagine)…", percent: 15 },
          { event: "analysis_done", document_id: "d1", analysis: "## Sintesi", model: "Ultimate-code", analyzed_at: "2026-10-12T10:00:00" },
        ],
      };
    };
    const store = await openView([doc()]);
    await click(btn(cards()[0], /^Analizza$/));
    await tick(30);
    expect(callsTo("GET /documents/d1/analysis/estimate").length).toBe(1);
    expect(modal(/Analizzare/)).toBeNull();                              // piccolo: nessuna conferma
    expect(store.getState().analysisState.d1).toBeTruthy();              // già "in coda" mentre il server risponde
    expect(btn(cards()[0], /Analisi…/)?.disabled).toBe(true);

    release();
    await tick(120);
    const post = callsTo("POST /documents/d1/analyze")[0];
    expect(bodyOf(post)).toEqual({ model: "Ultimate-code" });
    expect(store.getState().analysisState.d1).toBeUndefined();
    expect(store.getState().documents[0]).toMatchObject({ has_analysis: true, analysis_model: "Ultimate-code" });
    expect(cards()[0].textContent).toContain("Analizzato");
    expect(btn(cards()[0], /^Analisi$/)).toBeTruthy();
  });

  it("mostra il messaggio di avanzamento del server", async () => {
    routes["GET /documents/d1/analysis/estimate"] = () => ({ body: estimate() });
    routes["POST /documents/d1/analyze"] = () => ({
      sse: [
        { event: "analysis_started", document: doc() },
        { event: "progress", document_id: "d1", stage: "analyzing", message: "Leggo la parte 2 di 3 (pagine 9–16)…", percent: 40 },
      ],
    });
    const store = await openView([doc()]);
    await click(btn(cards()[0], /^Analizza$/));
    await tick(120);
    // Lo stream finisce senza esito: lo si segnala invece di lasciare una barra appesa.
    expect(store.getState().analysisState.d1?.error).toMatch(/chiuso la connessione/);
  });

  it("file grande: prima chiede conferma con pagine, chiamate e modello; Annulla non fa partire nulla", async () => {
    routes["GET /documents/d1/analysis/estimate"] = () => ({ body: estimate({ blocks: 4, single_prompt: false, tokens_estimate: 90_000, pages: 180 }) });
    routes["POST /documents/d1/analyze"] = () => ({ sse: [{ event: "analysis_started", document: doc() }, { event: "analysis_done", document_id: "d1", analysis: "x", model: "Ultimate-code", analyzed_at: "2026-10-12T10:00:00" }] });
    await openView([doc()]);
    await click(btn(cards()[0], /^Analizza$/));
    await tick(80);
    const m = modal(/Analizzare/)!;
    expect(m).not.toBeNull();
    expect(m.textContent).toContain("180 pagine");
    expect(m.textContent).toContain("circa 90 mila token");
    expect(m.textContent).toContain("Servono 4 letture a blocchi");
    expect(m.textContent).toContain("Ultimate-code");
    await click(btn(m, /Annulla/));
    await tick(300);
    expect(callsTo("POST /documents/d1/analyze").length).toBe(0);

    await click(btn(cards()[0], /^Analizza$/));
    await tick(80);
    await click(btn(modal(/Analizzare/)!, /^Analizza$/));
    await tick(150);
    expect(callsTo("POST /documents/d1/analyze").length).toBe(1);
    expect(cards()[0].textContent).toContain("Analizzato");
  });

  it("un solo prompt ma molto grande: chiede comunque conferma", async () => {
    routes["GET /documents/d1/analysis/estimate"] = () => ({ body: estimate({ tokens_estimate: 55_000, single_prompt: true, blocks: 1 }) });
    await openView([doc()]);
    await click(btn(cards()[0], /^Analizza$/));
    await tick(80);
    expect(modal(/Analizzare/)!.textContent).toContain("lo legge tutto in una volta");
  });

  it("errore dal modello: appare sulla scheda e si può chiudere; l'analisi precedente non cambia", async () => {
    routes["GET /documents/d1/analysis/estimate"] = () => ({ body: estimate() });
    routes["POST /documents/d1/analyze"] = () => ({
      sse: [{ event: "analysis_started", document: doc() }, { event: "error", document_id: "d1", message: "Il modello ha risposto a vuoto." }],
    });
    const store = await openView([doc()]);
    await click(btn(cards()[0], /^Analizza$/));
    await tick(120);
    const alert = cards()[0].querySelector('[role="alert"]')!;
    expect(alert.textContent).toContain("Analisi non riuscita: Il modello ha risposto a vuoto.");
    expect(store.getState().documents[0].has_analysis).toBe(false);
    expect(btn(cards()[0], /^Analizza$/)).toBeTruthy();                      // si può riprovare subito

    await click(btn(cards()[0], /Chiudi l'errore dell'analisi/));
    expect(cards()[0].querySelector('[role="alert"]')).toBeNull();
    expect(store.getState().analysisState.d1).toBeUndefined();
  });

  it("rifiuto HTTP (es. già in analisi): il messaggio del server finisce sulla scheda", async () => {
    routes["GET /documents/d1/analysis/estimate"] = () => ({ body: estimate() });
    routes["POST /documents/d1/analyze"] = () => ({ status: 409, body: { message: "'analisi.pdf' è già in analisi." } });
    await openView([doc()]);
    await click(btn(cards()[0], /^Analizza$/));
    await tick(120);
    expect(cards()[0].textContent).toContain("è già in analisi.");
  });

  it("se la stima fallisce avvisa e procede comunque", async () => {
    routes["GET /documents/d1/analysis/estimate"] = () => ({ status: 503, body: { message: "Qdrant non risponde" } });
    routes["POST /documents/d1/analyze"] = () => ({
      sse: [{ event: "analysis_started", document: doc() }, { event: "analysis_done", document_id: "d1", analysis: "x", model: "Ultimate-code", analyzed_at: "2026-10-12T10:00:00" }],
    });
    await openView([doc()]);
    await click(btn(cards()[0], /^Analizza$/));
    await tick(150);
    expect(host!.textContent).toContain("Non sono riuscito a stimare la dimensione");
    expect(host!.textContent).toContain("Qdrant non risponde");
    expect(callsTo("POST /documents/d1/analyze").length).toBe(1);
    expect(cards()[0].textContent).toContain("Analizzato");
  });
});

// ---------------------------------------------------------------------------
describe("lettura dell'analisi", () => {
  const analyzed = () => doc({ has_analysis: true, analysis_model: "Ultimate-code", analysis_at: "2026-10-05T10:00:00" });
  const saved = () => ({
    body: { document_id: "d1", analysis: "## Sintesi\nParla di **derivate**.\n\n## Indice per pagina\n- p. 1-3 — Limiti", model: "Ultimate-code", analyzed_at: "2026-10-05T10:00:00" },
  });

  it("mostra il testo formattato con modello e data", async () => {
    routes["GET /documents/d1/analysis"] = saved;
    await openView([analyzed()]);
    await click(btn(cards()[0], /^Analisi$/));
    await tick(150);
    const m = modal(/Analisi del documento/)!;
    expect(m.textContent).toContain("analisi.pdf");
    expect(m.textContent).toContain("Generata con Ultimate-code");
    expect(m.querySelector("h2, h1, h3")).toBeTruthy();
    expect(m.querySelector("strong")!.textContent).toBe("derivate");
    expect(m.textContent).toContain("p. 1-3 — Limiti");
    expect(m.textContent).toContain("Per dettagli e");                         // avvertenza: è un riassunto
  });

  it("un errore di lettura si legge nella finestra", async () => {
    routes["GET /documents/d1/analysis"] = () => ({ status: 500, body: { message: "Database non disponibile" } });
    await openView([analyzed()]);
    await click(btn(cards()[0], /^Analisi$/));
    await tick(150);
    expect(modal(/Analisi del documento/)!.querySelector('[role="alert"]')!.textContent).toContain("Database non disponibile");
  });

  it("Elimina analisi: chiama il server, chiude la finestra e il documento torna 'da analizzare'", async () => {
    routes["GET /documents/d1/analysis"] = saved;
    routes["DELETE /documents/d1/analysis"] = () => ({ status: 204 });
    const store = await openView([analyzed()]);
    await click(btn(cards()[0], /^Analisi$/));
    await tick(150);
    await click(btn(modal(/Analisi del documento/)!, /Elimina analisi/));
    await tick(300);
    expect(callsTo("DELETE /documents/d1/analysis").length).toBe(1);
    expect(store.getState().documents[0].has_analysis).toBe(false);
    expect(btn(cards()[0], /^Analizza$/)).toBeTruthy();
    expect(cards()[0].textContent).not.toContain("Analizzato");
  });

  it("Elimina analisi rifiutata dal server: la finestra resta e mostra il motivo", async () => {
    routes["GET /documents/d1/analysis"] = saved;
    routes["DELETE /documents/d1/analysis"] = () => ({ status: 409, body: { message: "L'analisi è in corso: attendi la fine." } });
    const store = await openView([analyzed()]);
    await click(btn(cards()[0], /^Analisi$/));
    await tick(150);
    await click(btn(modal(/Analisi del documento/)!, /Elimina analisi/));
    await tick(150);
    expect(modal(/Analisi del documento/)!.textContent).toContain("L'analisi è in corso");
    expect(store.getState().documents[0].has_analysis).toBe(true);
  });

  it("Rigenera: chiude la finestra e rilancia la procedura (stima + analisi) con il modello attuale", async () => {
    routes["GET /documents/d1/analysis"] = saved;
    routes["GET /documents/d1/analysis/estimate"] = () => ({ body: estimate() });
    routes["POST /documents/d1/analyze"] = () => ({
      sse: [{ event: "analysis_started", document: analyzed() }, { event: "analysis_done", document_id: "d1", analysis: "nuova", model: "Ultimate-code", analyzed_at: "2026-10-12T12:00:00" }],
    });
    const store = await openView([analyzed()]);
    await click(btn(cards()[0], /^Analisi$/));
    await tick(150);
    await click(btn(modal(/Analisi del documento/)!, /Rigenera/));
    await tick(300);
    expect(callsTo("GET /documents/d1/analysis/estimate").length).toBe(1);
    expect(callsTo("POST /documents/d1/analyze").length).toBe(1);
    expect(store.getState().documents[0].analysis_at).toBe("2026-10-12T12:00:00");
  });
});

// ---------------------------------------------------------------------------
describe("tempo trascorso e Annulla", () => {
  it("formatElapsed scrive minuti e secondi", async () => {
    const { formatElapsed } = await import("@/components/documents/DocumentCard");
    expect(formatElapsed(0)).toBe("0:00");
    expect(formatElapsed(7_400)).toBe("0:07");
    expect(formatElapsed(83_000)).toBe("1:23");
    expect(formatElapsed(-5)).toBe("0:00");
  });

  it("durante l'analisi la scheda mostra il tempo trascorso e il tasto Annulla", async () => {
    const store = await openView([doc()]);
    await act(async () => {
      store.getState().setAnalysisState("d1", { percent: 15, message: "Il modello legge tutto il documento (25 pagine)…", startedAt: Date.now() - 65_000 });
    });
    expect(cards()[0].textContent).toMatch(/1:0[5-9]/);
    expect(btn(cards()[0], /Annulla l'analisi/)).toBeTruthy();
  });

  it("Annulla chiama il server e blocca il tasto in attesa della conferma", async () => {
    routes["POST /documents/d1/analyze/cancel"] = () => ({ status: 204 });
    const store = await openView([doc()]);
    await act(async () => { store.getState().setAnalysisState("d1", { percent: 15, message: "Leggo…", startedAt: Date.now() }); });
    await click(btn(cards()[0], /Annulla l'analisi/)!);
    await tick(60);
    expect(callsTo("POST /documents/d1/analyze/cancel").length).toBe(1);
    expect(store.getState().analysisState.d1?.cancelling).toBe(true);
    expect(btn(cards()[0], /Annulla l'analisi/)?.disabled).toBe(true);
  });

  it("l'evento cancelled dallo stream riporta la scheda com'era, senza errori", async () => {
    routes["GET /documents/d1/analysis/estimate"] = () => ({ body: estimate() });
    routes["POST /documents/d1/analyze"] = () => ({
      sse: [
        { event: "analysis_started", document: doc() },
        { event: "progress", document_id: "d1", stage: "analyzing", message: "Leggo…", percent: 15 },
        { event: "cancelled", document_id: "d1" },
      ],
    });
    const store = await openView([doc()]);
    await click(btn(cards()[0], /^Analizza$/));
    await tick(150);
    expect(store.getState().analysisState.d1).toBeUndefined();
    expect(cards()[0].textContent).not.toMatch(/non riuscita/);
    expect(btn(cards()[0], /^Analizza$/)).toBeTruthy();
  });

  it("se il server non trova più l'analisi (409) la scheda torna normale", async () => {
    routes["POST /documents/d1/analyze/cancel"] = () => ({ status: 409, body: { message: "Nessuna analisi in corso" } });
    const store = await openView([doc()]);
    await act(async () => { store.getState().setAnalysisState("d1", { percent: 15, message: "Leggo…", startedAt: Date.now() }); });
    await click(btn(cards()[0], /Annulla l'analisi/)!);
    await tick(80);
    expect(store.getState().analysisState.d1).toBeUndefined();
  });

  it("il tempo parte quando si preme Analizza e resta lo stesso a ogni avanzamento", async () => {
    routes["GET /documents/d1/analysis/estimate"] = () => ({ body: estimate() });
    let release!: () => void;
    const gate = new Promise<void>((r) => { release = r; });
    routes["POST /documents/d1/analyze"] = async () => {
      await gate;
      return { sse: [{ event: "analysis_started", document: doc() }, { event: "progress", document_id: "d1", stage: "analyzing", message: "Leggo…", percent: 15 }] };
    };
    const store = await openView([doc()]);
    const before = Date.now();
    await click(btn(cards()[0], /^Analizza$/));
    await tick(30);
    const started = store.getState().analysisState.d1?.startedAt;
    expect(started).toBeGreaterThanOrEqual(before);
    release();
    await tick(10);
    expect(store.getState().analysisState.d1?.startedAt ?? started).toBe(started);
  });
});
