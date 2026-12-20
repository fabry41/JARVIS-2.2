// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import EnrichModal from "./EnrichModal";
import LayerBadges from "./LayerBadges";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });
const q = (sel: string, text?: string) =>
  Array.from(document.body.querySelectorAll(sel)).find((e) => !text || e.textContent?.includes(text)) as HTMLElement;
const click = async (el: HTMLElement) => { await act(async () => { el.click(); }); await flush(); };
const typeInto = async (el: HTMLInputElement, v: string) => {
  await act(async () => {
    const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    set.call(el, v);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
};

const EST = {
  layers: {
    L1: { label: "Mappa", already: false, running: false, calls: 2, tokens_in: 8000, tokens_out: null, pages: 5, chars: 1, single_prompt: false, model: null },
    L2: { label: "Grafo", already: false, running: false, calls: 6, max_calls_suggested: 7, tokens_in: 30000, tokens_out: 5000, cached_segments: 1, segments: 7, pages: 5, chars: 1, model: "w" },
  },
  total_calls: 8, total_tokens_in: 38000,
};
let calls: { url: string; body: unknown }[] = [];
const DIGEST = { path: "doc:d1", model: "m", coverage: { files_total: 1, digested: 0, complete: 0, partial_count: 0, stale_count: 0, missing_count: 1, failed_count: 0, skipped_count: 0, percent: 0, note: "" },
  to_do: 1, in_this_run: 1, per_run_limit: 50, calls_estimate: 1, max_calls_suggested: 2, tokens_in_estimate: 500, tokens_out_estimate: 200, partial_files: 0, running: false, items: [] };
let layersRows: unknown[];
let enrichStatus = 202;
let host: HTMLElement;
let root: Root;
const onStarted = vi.fn();
const onClose = vi.fn();

beforeEach(() => {
  calls = []; onStarted.mockClear(); onClose.mockClear(); enrichStatus = 202;
  layersRows = [{ layer: "L0", status: "ready" }, { layer: "L1", status: "none" }, { layer: "L2", status: "none" }];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    calls.push({ url: u, body: init?.body ? JSON.parse(String(init.body)) : null });
    let body: unknown = {};
    let status = 200;
    if (u.includes("/knowledge/digest")) body = DIGEST;
    else if (u.endsWith("/layers")) body = { layers: layersRows };
    else if (u.endsWith("/enrich/estimate")) body = EST;
    else if (u.endsWith("/enrich")) { status = enrichStatus; body = enrichStatus === 202 ? { started: ["L1", "L2"], skipped: [], refused: [] } : { detail: "Tetto troppo basso" }; }
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  }));
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove(); document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

async function open(model = "jarvis-chat") {
  await act(async () => {
    root.render(<EnrichModal open doc={{ id: "d1", filename: "manuale.pdf" }} chatModel={model} onClose={onClose} onStarted={onStarted} />);
  });
  await flush(); await flush();
}

describe("EnrichModal", () => {
  it("mostra L0 sempre attivo, stima per livello e totale; nulla parte senza consenso", async () => {
    await open();
    const t = document.body.textContent ?? "";
    expect(t).toContain("L0 Base");
    expect(t).toContain("2 chiamate al modello");
    expect(t).toContain("6 chiamate al modello");
    expect(t).toContain("Totale stimato: 8 chiamate");
    expect(t).toContain("inviato al modello cloud di OmniRoute");
    const go = q("button", "Approfondisci") as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    expect(calls.some((c) => c.url.endsWith("/enrich"))).toBe(false);
  });

  it("L2 pronto mostra la nota con i segmenti di servizio saltati; senza nota non mostra nulla", async () => {
    layersRows = [{ layer: "L0", status: "ready" }, { layer: "L1", status: "none" },
      { layer: "L2", status: "ready", detail: "2 segmenti di servizio non analizzati (indice 2 [pagine 1–3, pagine 4–6]): nessuna richiesta spesa." }];
    await open();
    expect(q('[data-testid="layer-note"]')?.textContent).toContain("2 segmenti di servizio non analizzati (indice 2 [pagine 1–3, pagine 4–6])");
    await act(async () => root.unmount());
    root = createRoot(host);
    layersRows = [{ layer: "L0", status: "ready" }, { layer: "L1", status: "none" }, { layer: "L2", status: "ready", detail: null }];
    await open();
    expect(q('[data-testid="layer-note"]')).toBeUndefined();
  });

  it("con consenso invia livelli, tetto e modello della chat (L1)", async () => {
    await open("gpt-x");
    await click(q('input[type="checkbox"]:not([aria-label])') as HTMLElement); // consenso
    const go = Array.from(document.body.querySelectorAll("button")).filter((b) => b.textContent === "Approfondisci").pop() as HTMLButtonElement;
    expect(go.disabled).toBe(false);
    await click(go);
    const post = calls.find((c) => c.url.endsWith("/enrich"))!;
    expect(post.body).toEqual({ force: false, layers: ["L1", "L2"], consent: true, max_calls: 8, model: "gpt-x" });
    expect(onStarted).toHaveBeenCalledWith("d1", ["L1", "L2"]);
    expect(onClose).toHaveBeenCalled();
  });

  it("deselezionando L1 la stima si rifà solo per L2, senza modello, e il consenso si azzera", async () => {
    await open();
    await click(q('button[aria-label="L1 Mappa"]'));
    const est = calls.filter((c) => c.url.endsWith("/enrich/estimate")).pop()!;
    expect(est.body).toEqual({ layers: ["L2"], force: false });
    const consent = q('input[type="checkbox"]:not([aria-label])') as HTMLInputElement;
    expect(consent.checked).toBe(false);
  });

  it("tetto sotto la stima blocca l'avvio", async () => {
    await open();
    await click(q('input[type="checkbox"]:not([aria-label])'));
    await typeInto(q('input[inputmode="numeric"]') as HTMLInputElement, "3");
    await flush();
    const go = Array.from(document.body.querySelectorAll("button")).filter((b) => b.textContent === "Approfondisci").pop() as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    expect(document.body.textContent).toContain("non può essere sotto le 8");
  });

  it("senza modello della chat la Mappa non parte", async () => {
    await open("");
    await click(q('input[type="checkbox"]:not([aria-label])'));
    const go = Array.from(document.body.querySelectorAll("button")).filter((b) => b.textContent === "Approfondisci").pop() as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    expect(document.body.textContent).toContain("scegli prima un modello");
  });

  it("L1 si sceglie fra Mappa e Digest (si escludono); col Digest il Grafo resta scelto e il consenso è uno solo", async () => {
    await open();
    const map = () => q('button[aria-label="L1 Mappa"]') as HTMLElement;
    const digest = () => q('button[aria-label="L1 Digest"]') as HTMLElement;
    expect(map().getAttribute("aria-checked")).toBe("true");
    expect(document.body.textContent).toContain("Quando serve");
    await click(digest());
    expect(digest().getAttribute("aria-checked")).toBe("true");
    expect(map().getAttribute("aria-checked")).toBe("false");
    const l2 = q('input[aria-label="L2 Grafo"]') as HTMLInputElement;
    expect(l2.disabled).toBe(false);
    expect(l2.checked).toBe(true);
    expect(calls.some((c) => c.url.includes("/knowledge/digest/estimate") && (c.body as { path?: string } | null)?.path === "doc:d1")).toBe(true);
    // Totale combinato (Digest 1 + Grafo 6 = 7) e UNA sola casella di consenso.
    expect(document.body.textContent).toContain("Totale stimato (Digest + Grafo): 7 chiamate");
    expect(document.body.querySelectorAll('input[type="checkbox"]:not([aria-label])').length).toBe(1);
    await click(q('input[type="checkbox"]:not([aria-label])') as HTMLElement);
    const go = Array.from(document.body.querySelectorAll("button")).filter((b) => b.textContent === "Approfondisci").pop() as HTMLButtonElement;
    await click(go);
    const run = calls.find((c) => c.url.endsWith("/knowledge/digest/run"))!;
    expect(run.body).toEqual({ path: "doc:d1", consent: true, max_calls: 1, force: false });
    const enrich = calls.find((c) => c.url.endsWith("/enrich"))!;
    expect(enrich.body).toEqual({ force: false, layers: ["L2"], consent: true, max_calls: 6, model: null });
    expect(calls.findIndex((c) => c === run)).toBeLessThan(calls.findIndex((c) => c === enrich));
    expect(onStarted).toHaveBeenCalledWith("d1", ["L2"]);
    await open();
    await click(digest());
    await click(map());                                  // tornare alla Mappa toglie il Digest
    expect(map().getAttribute("aria-checked")).toBe("true");
    await click(map());                                  // e un secondo clic la toglie (nessuna delle due)
    expect(map().getAttribute("aria-checked")).toBe("false");
  });

  it("livelli già pronti: non selezionabili, niente da pagare", async () => {
    layersRows = [{ layer: "L1", status: "ready" }, { layer: "L2", status: "ready" }];
    await open();
    expect((q('button[aria-label="L1 Mappa"]') as HTMLButtonElement).disabled).toBe(true);
    expect(calls.some((c) => c.url.endsWith("/enrich/estimate"))).toBe(false);
    expect(document.body.textContent).toContain("Rigenera anche i livelli già pronti");
  });

  it("errore del backend mostrato e modale aperta", async () => {
    enrichStatus = 409;
    await open();
    await click(q('input[type="checkbox"]:not([aria-label])'));
    const go = Array.from(document.body.querySelectorAll("button")).filter((b) => b.textContent === "Approfondisci").pop() as HTMLButtonElement;
    await click(go);
    expect(document.body.textContent).toContain("Tetto troppo basso");
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe("Mappa già in cache (stesso file analizzato in passato)", () => {
  const CACHED = {
    layers: { L1: { ...EST.layers.L1, cached: true, cached_from: "manuale.pdf", calls: 0, tokens_in: 0 } },
    total_calls: 0, total_tokens_in: 0,
  };
  const withCache = () => {
    (fetch as unknown as ReturnType<typeof vi.fn>).mockImplementation(async (url: string, init?: RequestInit) => {
      const u = String(url);
      calls.push({ url: u, body: init?.body ? JSON.parse(String(init.body)) : null });
      let body: unknown = {};
      if (u.endsWith("/layers")) body = { layers: [{ layer: "L1", status: "none" }, { layer: "L2", status: "ready" }] };
      else if (u.endsWith("/enrich/estimate")) body = CACHED;
      else if (u.endsWith("/enrich")) body = { started: [], restored: ["L1"], skipped: [], refused: [] };
      return new Response(JSON.stringify(body), { status: u.endsWith("/enrich") ? 202 : 200, headers: { "Content-Type": "application/json" } });
    });
  };

  it("si recupera senza consenso, senza tetto e senza modello: niente va al cloud", async () => {
    withCache();
    await open("");                                   // anche senza modello scelto
    expect(document.body.textContent).toContain("si recupera gratis, senza inviare nulla al cloud");
    expect(document.body.textContent).not.toContain("inviato al modello cloud");
    const go = Array.from(document.body.querySelectorAll("button")).filter((b) => b.textContent === "Approfondisci").pop() as HTMLButtonElement;
    expect(go.disabled).toBe(false);
    await click(go);
    const post = calls.find((c) => c.url.endsWith("/enrich"))!;
    expect(post.body).toMatchObject({ layers: ["L1"], max_calls: 0, consent: true });
    expect(onStarted).toHaveBeenCalled();
  });
});

describe("LayerBadges", () => {
  it("un badge per livello con lo stato giusto", async () => {
    await act(async () => { root.render(<LayerBadges statuses={{ L0: "ready", L1: "running", L2: "none" }} />); });
    const get = (l: string) => host.querySelector(`[data-layer="${l}"]`)!;
    expect(get("L0").getAttribute("data-status")).toBe("ready");
    expect(get("L1").getAttribute("data-status")).toBe("running");
    expect(get("L2").getAttribute("data-status")).toBe("none");
    expect(get("L2").getAttribute("title")).toContain("non generato");
  });
});
