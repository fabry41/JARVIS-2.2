import { describe, expect, it } from "vitest";
import { ROUTE_CHOICES, forceRouteFor, isRouteChoice, messageRouteFrom, routeLabel, routeName } from "./route";

describe("messageRouteFrom", () => {
  it("auto: route_decided del router → origin auto", () => {
    expect(messageRouteFrom({ event: "route_decided", route: "agent", source: "heuristic" })).toEqual({
      route: "agent", origin: "auto", degradedReason: null, suggested: null,
    });
  });
  it("manuale: source forced → origin manual", () => {
    expect(messageRouteFrom({ route: "rag", source: "forced", suggested: "rag" })?.origin).toBe("manual");
  });
  it("spareggio del modello conta come auto", () => {
    expect(messageRouteFrom({ route: "web", source: "llm" })?.origin).toBe("auto");
  });
  it("senza rotta (o non stringa) → null", () => {
    expect(messageRouteFrom({ event: "route_decided" })).toBeNull();
    expect(messageRouteFrom({ route: 3 })).toBeNull();
  });
  it("suggested uguale alla rotta eseguita viene scartato", () => {
    expect(messageRouteFrom({ route: "rag", suggested: "rag" })?.suggested).toBeNull();
    expect(messageRouteFrom({ route: "direct", suggested: "agent" })?.suggested).toBe("agent");
  });
});

describe("routeLabel", () => {
  it("formato «Rotta: Grafo+Agente · auto»", () => {
    expect(routeLabel({ route: "agent", origin: "auto" })).toBe("Rotta: Grafo+Agente · auto");
  });
  it("scelta manuale", () => {
    expect(routeLabel({ route: "direct", origin: "manual" })).toBe("Rotta: Diretta · manuale");
  });
  it("degradata con motivo leggibile e rotta voluta", () => {
    expect(routeLabel({ route: "direct", origin: "manual", degradedReason: "terminal_blocked", suggested: "agent" })).toBe(
      "Rotta: Diretta · manuale (voleva Grafo+Agente: Kill Switch «Terminale» attivo)"
    );
  });
  it("degradata senza rotta voluta e con motivo sconosciuto", () => {
    expect(routeLabel({ route: "rag", origin: "auto", degradedReason: "boh" })).toBe("Rotta: RAG · auto (boh)");
  });
  it("rotta sconosciuta: mai vuota", () => {
    expect(routeName("")).toBe("—");
    expect(routeName("nuova")).toBe("nuova");
  });
});

describe("forceRouteFor / scelte", () => {
  it("Auto e valori non validi non forzano nulla", () => {
    expect(forceRouteFor("auto")).toBeUndefined();
    expect(forceRouteFor(undefined)).toBeUndefined();
    expect(forceRouteFor("hack")).toBeUndefined();
  });
  it("le quattro rotte reali passano così come sono", () => {
    for (const r of ["direct", "rag", "agent", "web"] as const) expect(forceRouteFor(r)).toBe(r);
  });
  it("le scelte del selettore sono Auto/Diretta/RAG/Grafo+Agente/Web e ognuna è valida", () => {
    expect(ROUTE_CHOICES.map((c) => c.label)).toEqual(["Auto", "Diretta", "RAG", "Grafo+Agente", "Web"]);
    expect(ROUTE_CHOICES.every((c) => isRouteChoice(c.id))).toBe(true);
    expect(isRouteChoice("x")).toBe(false);
  });
});

import { graphUsageFrom, routeDataFrom, transparencyLabels } from "./route";

describe("asse dati e grafo (trasparenza)", () => {
  it("messageRouteFrom porta l'asse dati", () => {
    const r = messageRouteFrom({ route: "agent", data: { documents: ["a", "b"], origin: "named", pre_retrieval: true } });
    expect(r?.data).toEqual({ documents: 2, sources: 0, origin: "named", preRetrieval: true });
  });
  it("dato malformato o assente: nessun asse", () => {
    expect(messageRouteFrom({ route: "rag" })?.data).toBeUndefined();
    expect(routeDataFrom({ origin: "boh" })).toBeNull();
    expect(routeDataFrom(null)).toBeNull();
  });
  it("graphUsageFrom: solo se ci sono entità", () => {
    expect(graphUsageFrom({ entities: 8, relations: 8, evidence: 5 })).toEqual({ entities: 8, relations: 8, evidence: 5 });
    expect(graphUsageFrom({ entities: 0 })).toBeNull();
    expect(graphUsageFrom({ entities: "8" })).toBeNull();
  });
  it("fonti del grafo scelte e «tutti i grafi»", () => {
    const base = { route: "agent", origin: "auto" as const };
    const r = messageRouteFrom({ route: "agent", data: { documents: [], sources: ["note.md", "a.py"], origin: "graph_sources", pre_retrieval: true } });
    expect(r?.data).toEqual({ documents: 0, sources: 2, origin: "graph_sources", preRetrieval: true });
    expect(transparencyLabels({ ...base, data: r!.data })).toEqual(["Dati: fonti del grafo scelte (2)", "Ricerca preventiva"]);
    expect(transparencyLabels({ ...base, data: { documents: 0, sources: 0, origin: "all_graphs", preRetrieval: true } })).toEqual(["Dati: tutti i grafi dei progetti", "Ricerca preventiva"]);
    expect(transparencyLabels({ ...base, data: { documents: 1, sources: 2, origin: "selected", preRetrieval: false } })).toEqual(["Dati: documenti scelti per la chat (1)", "Fonti del grafo scelte (2)"]);
  });
  it("etichette", () => {
    const base = { route: "rag", origin: "auto" as const };
    expect(transparencyLabels(base)).toEqual([]);
    expect(transparencyLabels({ ...base, data: { documents: 3, sources: 0, origin: "selected", preRetrieval: false } })).toEqual(["Dati: documenti scelti per la chat (3)"]);
    expect(transparencyLabels({ ...base, data: { documents: 0, sources: 0, origin: "corpus", preRetrieval: true }, graph: { entities: 8, relations: 8, evidence: 5 } })).toEqual([
      "Dati: tutta la raccolta", "Ricerca preventiva", "Grafo usato (8 entità)",
    ]);
    expect(transparencyLabels({ ...base, data: { documents: 0, sources: 0, origin: "none", preRetrieval: false } })).toEqual([]);
  });
});
