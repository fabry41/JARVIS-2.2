// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import DecisionPanel from "./DecisionPanel";
import type { DecisionStats } from "@/lib/decision";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });

const base = (): DecisionStats => ({
  client: {
    enabled: true, configured: true, model: "gemini-decision-1", attempts: 10, successes: 8, errors_by_reason: { timeout: 2 }, skipped_by_reason: { privacy_blocked: 1 },
    latency_ms: { p50: 230, p95: 410, samples: 8 }, input_tokens: 1520, last_error: { reason: "timeout", detail: null, ts: 1 },
    breaker: { state: "closed", consecutive_failures: 0, opens: 0, retry_in_s: 0 },
  },
  routing: {
    total: 12, by_source: { decision: 9, "heuristic-fallback": 3 }, fallback_rate: 0.25, fallback_by_reason: { timeout: 2, low_confidence: 1 },
    agree: 7, disagree: 2, agreement_rate: 0.778, disagreements: { "direct→agent": 2 }, overrides: {},
    corrections: 1, corrections_by_pair: { "direct→agent": 1 }, corrections_on_decision: 1, corrections_on_fallback: 0,
    recent: [{ kind: "disagreement", heuristic_route: "direct", model_route: "agent", final_route: "agent", message: "Quanta memoria libera ho?" }, { kind: "correction", auto_route: "direct", manual_route: "agent" }, { kind: "fallback", reason: "timeout" }],
  },
  thresholds: { min_confidence: 0.6, timeout_s: 1.5, breaker_failures: 3, breaker_cooldown_s: 60 },
});

let stats: DecisionStats; let testResult: unknown; let calls: { url: string; method: string }[];
let host: HTMLElement; let root: Root;

beforeEach(async () => {
  stats = base(); testResult = null; calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    calls.push({ url: u, method: init?.method ?? "GET" });
    if (u.endsWith("/router/decision/test")) return new Response(JSON.stringify(testResult), { status: 200, headers: { "Content-Type": "application/json" } });
    if (u.endsWith("/router/decision")) return new Response(JSON.stringify(stats), { status: 200, headers: { "Content-Type": "application/json" } });
    return new Response("{}", { status: 404 });
  }));
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); });

const text = () => host.textContent ?? "";
const click = (label: string) => act(async () => { (host.querySelector(`button[aria-label="${label}"]`) as HTMLElement).click(); });

describe("DecisionPanel", () => {
  it("mostra stato, latenze, quota di ripiego, accordo e correzioni", async () => {
    await act(async () => { root.render(<DecisionPanel />); });
    await flush();
    expect(text()).toContain("Chiuso (normale)");
    expect(text()).toContain("230 ms / 410 ms");
    expect(text()).toContain("9 / 12");
    expect(text()).toContain("25%");
    expect(text()).toContain("78%");
    expect(text()).toContain("8 / 10");
    expect(text()).toContain("1520");
  });
  it("elenca i ripiego per motivo, i disaccordi e le correzioni con i nomi delle rotte", async () => {
    await act(async () => { root.render(<DecisionPanel />); });
    await flush();
    expect(text()).toContain("Ripiego per motivo");
    expect(text()).toContain("confidenza sotto soglia");
    expect(text()).toContain("Diretta → Grafo+Agente");
    expect(text()).toContain("Chiamate non partite");
    expect(text()).toContain("messaggio con dati riservati");
    expect(text()).toContain("Ultimo errore: timeout");
  });
  it("ultimi eventi: disaccordo con anteprima, correzione, ripiego", async () => {
    await act(async () => { root.render(<DecisionPanel />); });
    await flush();
    const items = Array.from(host.querySelectorAll('[data-testid="decision-recent"] li')).map((li) => li.textContent);
    expect(items).toHaveLength(3);
    expect(items[0]).toContain("Disaccordo: euristica Diretta · modello Grafo+Agente");
    expect(items[0]).toContain("«Quanta memoria libera ho?»");
    expect(items[1]).toContain("Correzione: Diretta → Grafo+Agente");
    expect(items[2]).toContain("Euristica (timeout)");
  });
  it("il ripiego sopra il 20% è evidenziato come allerta, sotto no", async () => {
    const valueOf = () => Array.from(host.querySelectorAll("p")).find((p) => p.previousElementSibling?.textContent === "Ripiego euristico") as HTMLElement;
    await act(async () => { root.render(<DecisionPanel />); });
    await flush();
    expect(valueOf().className).toContain("text-status-warn");
    stats.routing.fallback_rate = 0.1;
    await click("Aggiorna contatori Decision 1");
    await flush();
    expect(valueOf().textContent).toBe("10%");
    expect(valueOf().className).not.toContain("text-status-warn");
  });
  it("interruttore aperto: avviso con i secondi che mancano", async () => {
    stats.client.breaker = { state: "open", consecutive_failures: 3, opens: 1, retry_in_s: 41.2 };
    await act(async () => { root.render(<DecisionPanel />); });
    await flush();
    expect(text()).toContain("Aperto (si usa l'euristica)");
    expect(text()).toContain("dopo 3 errori consecutivi: nuova prova tra 42 s");
  });
  it("chiave assente o uso disattivato: lo stato lo dice", async () => {
    stats.client.configured = false;
    await act(async () => { root.render(<DecisionPanel />); });
    await flush();
    expect(text()).toContain("Chiave assente");
    stats.client.enabled = false;
    await click("Aggiorna contatori Decision 1");
    await flush();
    expect(text()).toContain("Disattivato");
  });
  it("«Prova» fa una chiamata vera, mostra l'esito e rilegge i contatori", async () => {
    testResult = { ok: true, reason: null, detail: null, http_status: 200, latency_ms: 231, tokens: 190, route: "agent", confidence: 0.9915 };
    await act(async () => { root.render(<DecisionPanel />); });
    await flush();
    await click("Prova Decision 1");
    await flush();
    expect(calls.filter((c) => c.method === "POST" && c.url.endsWith("/router/decision/test"))).toHaveLength(1);
    expect(host.querySelector('[data-testid="decision-test"]')?.textContent).toContain("Funziona: rotta «Grafo+Agente» con confidenza 0,99 in 231 ms");
    expect(calls.filter((c) => c.url.endsWith("/router/decision") && c.method === "GET").length).toBeGreaterThanOrEqual(2);
  });
  it("prova fallita: motivo leggibile, stato HTTP e dettaglio", async () => {
    testResult = { ok: false, reason: "not_found", detail: "not_found: Requested model not found", http_status: 404, latency_ms: 90, tokens: null, route: null, confidence: null };
    await act(async () => { root.render(<DecisionPanel />); });
    await flush();
    await click("Prova Decision 1");
    await flush();
    const t = host.querySelector('[data-testid="decision-test"]')?.textContent ?? "";
    expect(t).toContain("Non funziona: modello non trovato (404) (HTTP 404)");
    expect(t).toContain("Requested model not found");
  });
  it("backend non raggiungibile: messaggio, nessun crash", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("rete"); }));
    await act(async () => { root.render(<DecisionPanel />); });
    await flush();
    expect(text()).toContain("Impossibile leggere i contatori di Decision 1");
  });
});
