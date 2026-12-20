import { describe, expect, it } from "vitest";
import { correctionFor, engineBadge, engineFrom, messageRouteFrom, routeLabel } from "./route";
import { fallbackText, millis, percent, topPairs } from "./decision";

const decisionEv = { route: "agent", source: "decision", engine: { source: "decision", reason: null, model_route: "agent", model_confidence: 0.9915, heuristic_route: "direct", agree: false, latency_ms: 226 } };

describe("engineFrom", () => {
  it("legge il motore dall'evento route_decided", () => {
    expect(engineFrom(decisionEv.engine)).toEqual({ source: "decision", reason: null, modelRoute: "agent", modelConfidence: 0.9915, heuristicRoute: "direct", agree: false, latencyMs: 226 });
  });
  it("ripiego con motivo", () => {
    expect(engineFrom({ source: "heuristic-fallback", reason: "timeout", heuristic_route: "direct" })).toMatchObject({ source: "heuristic-fallback", reason: "timeout", modelRoute: null, agree: null });
  });
  it("assente, malformato o di una fonte sconosciuta → null", () => {
    for (const bad of [undefined, null, "x", 3, {}, { source: "altro" }]) expect(engineFrom(bad)).toBeNull();
  });
  it("campi di tipo sbagliato diventano null, mai errori", () => {
    expect(engineFrom({ source: "decision", model_confidence: "0.9", latency_ms: NaN, agree: "sì" })).toMatchObject({ modelConfidence: null, latencyMs: null, agree: null });
  });
});

describe("messageRouteFrom con engine", () => {
  it("lo porta nel dato della risposta", () => {
    expect(messageRouteFrom({ event: "route_decided", ...decisionEv })?.engine?.source).toBe("decision");
  });
  it("senza engine il dato resta identico a prima (nessuna chiave in più)", () => {
    expect(messageRouteFrom({ route: "agent", source: "heuristic" })).toEqual({ route: "agent", origin: "auto", degradedReason: null, suggested: null });
    expect("engine" in messageRouteFrom({ route: "agent", source: "heuristic" })!).toBe(false);
  });
  it("la scelta manuale non ha mai un badge, nemmeno se arrivasse un engine", () => {
    const info = messageRouteFrom({ route: "agent", source: "forced", engine: decisionEv.engine })!;
    expect(engineBadge(info)).toBeNull();
  });
  it("la riga «Rotta: …» non cambia con il motore", () => {
    expect(routeLabel(messageRouteFrom(decisionEv)!)).toBe("Rotta: Grafo+Agente · auto");
  });
});

describe("engineBadge", () => {
  it("decisione del modello: nome e confidenza con la virgola; il titolo dice cosa avrebbe scelto l'euristica", () => {
    const b = engineBadge(messageRouteFrom(decisionEv)!)!;
    expect(b.text).toBe("Decision 1 · 0,99");
    expect(b.fallback).toBe(false);
    expect(b.title).toContain("L'euristica avrebbe scelto «Diretta»");
  });
  it("se concordano il titolo non cita l'euristica", () => {
    const b = engineBadge(messageRouteFrom({ route: "direct", source: "decision", engine: { source: "decision", model_confidence: 0.8, agree: true, heuristic_route: "direct" } })!)!;
    expect(b.title).not.toContain("euristica avrebbe");
  });
  it("ripiego: «Euristica · motivo» e segnalato come ripiego", () => {
    const b = engineBadge(messageRouteFrom({ route: "direct", source: "heuristic", engine: { source: "heuristic-fallback", reason: "rate_limited" } })!)!;
    expect(b).toMatchObject({ text: "Euristica · limite 429", fallback: true });
  });
  it("privacy_blocked: l'etichetta si mostra come ripiego", () => {
    const b = engineBadge(messageRouteFrom({ route: "direct", source: "heuristic", engine: { source: "heuristic-fallback", reason: "privacy_blocked" } })!)!;
    expect(b).toMatchObject({ text: "Euristica · dati riservati", fallback: true });
  });
  it("ripiego per confidenza bassa mostra cosa proponeva il modello", () => {
    const b = engineBadge(messageRouteFrom({ route: "direct", source: "heuristic", engine: { source: "heuristic-fallback", reason: "low_confidence", model_route: "agent", model_confidence: 0.55 } })!)!;
    expect(b.title).toContain("Il modello proponeva «Grafo+Agente»");
  });
  it("motivo sconosciuto: si mostra il codice, mai un testo vuoto", () => {
    expect(engineBadge(messageRouteFrom({ route: "direct", engine: { source: "heuristic-fallback", reason: "nuovo_codice" } })!)!.text).toBe("Euristica · nuovo_codice");
    expect(engineBadge(messageRouteFrom({ route: "direct", engine: { source: "heuristic-fallback" } })!)!.text).toBe("Euristica · motivo sconosciuto");
  });
  it("senza engine (messaggi vecchi) nessun badge", () => {
    expect(engineBadge({ route: "direct", origin: "auto" })).toBeNull();
  });
});

describe("correctionFor", () => {
  const auto = { route: "direct", origin: "auto" as const, engine: engineFrom({ source: "decision" })! };
  it("rotta manuale diversa dopo una risposta automatica = correzione, con la fonte che aveva deciso", () => {
    expect(correctionFor(auto, "agent")).toEqual({ auto_route: "direct", manual_route: "agent", engine_source: "decision" });
    expect(correctionFor({ route: "direct", origin: "auto" }, "web")).toEqual({ auto_route: "direct", manual_route: "web" });
  });
  it("non è una correzione: Auto, stessa rotta, risposta già manuale, nessuna risposta precedente, valori non validi", () => {
    expect(correctionFor(auto, "auto")).toBeNull();
    expect(correctionFor(auto, undefined)).toBeNull();
    expect(correctionFor(auto, "direct")).toBeNull();
    expect(correctionFor({ route: "direct", origin: "manual" }, "agent")).toBeNull();
    expect(correctionFor(undefined, "agent")).toBeNull();
    expect(correctionFor({ route: "boh", origin: "auto" }, "agent")).toBeNull();
    expect(correctionFor(auto, "hack")).toBeNull();
  });
});

describe("lib/decision", () => {
  it("testi dei motivi e formattazione tollerante", () => {
    expect(fallbackText("timeout")).toBe("timeout");
    expect(fallbackText("xyz")).toBe("xyz");
    expect(fallbackText(null)).toBe("motivo sconosciuto");
    expect(percent(0.256)).toBe("26%");
    expect(percent(null)).toBe("—");
    expect(millis(226.4)).toBe("226 ms");
    expect(millis(undefined)).toBe("—");
  });
  it("topPairs ordina per frequenza, poi per nome, e taglia", () => {
    expect(topPairs({ "a→b": 1, "c→d": 3, "e→f": 3 }, 2)).toEqual([["c→d", 3], ["e→f", 3]]);
    expect(topPairs(undefined)).toEqual([]);
  });
});
