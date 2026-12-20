import { describe, expect, it } from "vitest";
import {
  cachedLayers, defaultCap, defaultSelection, layerStatus, parseCap, parseLayersSummary, selectedTotals, type EnrichEstimate,
} from "./layers";

const est = (over: Partial<EnrichEstimate["layers"]> = {}): EnrichEstimate => ({
  layers: {
    L1: { label: "Mappa", already: false, running: false, calls: 3, tokens_in: 9000, tokens_out: null, pages: 10, chars: 1, single_prompt: false, model: null },
    L2: { label: "Grafo", already: false, running: false, calls: 5, max_calls_suggested: 6, tokens_in: 20000, tokens_out: 4000, cached_segments: 0, segments: 5, pages: 10, chars: 1, model: "w" },
    ...over,
  },
  total_calls: 8,
  total_tokens_in: 29000,
});

describe("parseLayersSummary", () => {
  it("legge l'elenco e ignora righe malformate", () => {
    const s = parseLayersSummary([
      { document_id: "a", layers: [{ layer: "L0", status: "ready" }, { layer: "L1", status: null }, { layer: "L9", status: "ready" }, null] },
      { layers: [] },
      "x",
    ]);
    expect(s).toEqual({ a: { L0: "ready", L1: "none" } });
  });
  it("non esplode su un corpo non-elenco", () => {
    expect(parseLayersSummary({ a: 1 })).toEqual({});
    expect(parseLayersSummary(null)).toEqual({});
  });
});

describe("layerStatus", () => {
  it("L0 è pronto se il documento è indicizzato anche senza riga", () => {
    expect(layerStatus({}, "a", "L0", true)).toBe("ready");
    expect(layerStatus({}, "a", "L0", false)).toBe("none");
    expect(layerStatus({}, "a", "L1", true)).toBe("none");
  });
  it("la riga della tabella ha la precedenza", () => {
    expect(layerStatus({ a: { L2: "running" } }, "a", "L2", true)).toBe("running");
  });
});

describe("selezione e costi", () => {
  it("parte dai livelli non pronti né in corso", () => {
    expect(defaultSelection({ L1: "ready", L2: "none" })).toEqual(["L2"]);
    expect(defaultSelection({ L1: "running", L2: "failed" })).toEqual(["L2"]);
    expect(defaultSelection(undefined)).toEqual(["L1", "L2"]);
  });
  it("somma solo i livelli scelti e non già pronti", () => {
    expect(selectedTotals(est(), ["L1", "L2"], false)).toEqual({ calls: 8, tokensIn: 29000 });
    expect(selectedTotals(est(), ["L1"], false)).toEqual({ calls: 3, tokensIn: 9000 });
    const ready = est({ L1: { ...est().layers.L1!, already: true } });
    expect(selectedTotals(ready, ["L1", "L2"], false).calls).toBe(5);
    expect(selectedTotals(ready, ["L1", "L2"], true).calls).toBe(8);
    expect(selectedTotals(null, ["L1"], false)).toEqual({ calls: 0, tokensIn: 0 });
  });
  it("un livello già in corso non si paga due volte", () => {
    const run = est({ L2: { ...est().layers.L2!, running: true } });
    expect(selectedTotals(run, ["L1", "L2"], true).calls).toBe(3);
  });
});

describe("tetto", () => {
  it("proposto = stima", () => {
    expect(defaultCap(8)).toBe(8);
    expect(defaultCap(0)).toBe(1);
  });
  it("valida intero ≥ stima", () => {
    expect(parseCap("8", 8)).toEqual({ ok: true, value: 8 });
    expect(parseCap(" 12 ", 8)).toEqual({ ok: true, value: 12 });
    expect(parseCap("7", 8).ok).toBe(false);
    expect(parseCap("abc", 8).ok).toBe(false);
    expect(parseCap("", 8).ok).toBe(false);
    expect(parseCap("-3", 1).ok).toBe(false);
    expect(parseCap("2.5", 1).ok).toBe(false);
  });
});

describe("Mappa in cache", () => {
  const cached = (): EnrichEstimate => {
    const e = est();
    e.layers.L1 = { ...e.layers.L1!, cached: true, cached_from: "a.pdf", calls: 0, tokens_in: 0 };
    return e;
  };
  it("è gratis e si riconosce", () => {
    expect(cachedLayers(cached(), ["L1", "L2"], false)).toEqual(["L1"]);
    expect(selectedTotals(cached(), ["L1", "L2"], false)).toEqual({ calls: 5, tokensIn: 20000 });
    expect(selectedTotals(cached(), ["L1"], false)).toEqual({ calls: 0, tokensIn: 0 });
  });
  it("con «rigenera» si paga di nuovo e non è più cache", () => {
    expect(cachedLayers(cached(), ["L1"], true)).toEqual([]);
    expect(cachedLayers(est(), ["L1"], false)).toEqual([]);
    expect(cachedLayers(null, ["L1"], false)).toEqual([]);
  });
});

describe("API Mappa (L1)", () => {
  it("usa gli endpoint /layers/L1 (e non più /analysis)", async () => {
    const { vi } = await import("vitest");
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (u: string, init?: RequestInit) => {
      urls.push(`${init?.method ?? "GET"} ${String(u)}`);
      return new Response(init?.method === "GET" || !init?.method ? "{}" : null, { status: init?.method === "GET" || !init?.method ? 200 : 204, headers: { "content-type": "application/json" } });
    }));
    const { apiGetMap, apiDeleteMap, apiCancelMap } = await import("./layers");
    await apiGetMap("d1"); await apiDeleteMap("d1"); await apiCancelMap("d1");
    vi.unstubAllGlobals();
    expect(urls.map((x) => x.replace(/https?:\/\/[^/]+/, ""))).toEqual([
      "GET /documents/d1/layers/L1", "DELETE /documents/d1/layers/L1", "POST /documents/d1/layers/L1/cancel",
    ]);
    expect(urls.join()).not.toContain("analysis");
  });
});
