import { describe, expect, it } from "vitest";
import { ApiError } from "./api";
import {
  buildGenRequest, canRetry, costSummary, defaultMaxCalls, hasActiveSources, isActiveStatus, knowledgeErrorMessage, layoutGraph,
  nodeBox, forceLayout, rectBorderPoint, connectionsOf, parseMaxCalls, sourceProgress, statusLabel, typeColor, validateGenRequest, type KgSource, type Placed,
} from "./knowledge";

const n = (id: string, mentions: number, name = id) => ({ id, mentions, name });

describe("layoutGraph", () => {
  it("vuoto → vuoto; un nodo → al centro", () => {
    expect(layoutGraph([])).toEqual([]);
    expect(layoutGraph([n("a", 1)])).toEqual([{ id: "a", x: 0, y: 0 }]);
  });
  it("il più citato è al centro, gli altri su un anello alla distanza prevista", () => {
    const out = layoutGraph([n("a", 1), n("b", 5), n("c", 2)], 100);
    expect(out[0]).toEqual({ id: "b", x: 0, y: 0 });
    for (const p of out.slice(1)) expect(Math.round(Math.hypot(p.x, p.y))).toBe(100);
  });
  it("deterministico e indipendente dall'ordine di arrivo", () => {
    const nodes = [n("a", 2), n("b", 2), n("c", 3), n("d", 1)];
    expect(layoutGraph(nodes)).toEqual(layoutGraph([...nodes].reverse()));
  });
  it("ogni nodo ha una posizione unica, anche con molti nodi (più anelli)", () => {
    const nodes = Array.from({ length: 80 }, (_, i) => n(`n${i}`, i % 7));
    const out = layoutGraph(nodes);
    expect(out).toHaveLength(80);
    expect(new Set(out.map((p) => `${p.x},${p.y}`)).size).toBe(80);
    expect(new Set(out.map((p) => p.id)).size).toBe(80);
    expect(Math.max(...out.map((p) => Math.hypot(p.x, p.y)))).toBeGreaterThan(150);
  });
});

describe("nodeBox", () => {
  it("il nome intero ci sta: un nome lungo va a capo (più alto) senza superare la larghezza massima", () => {
    const short = nodeBox("Pitagora", 1, 5);
    const long = nodeBox("Teorema fondamentale dell'aritmetica applicato ai triangoli rettangoli", 1, 5);
    expect(short.w).toBeLessThan(long.w);
    expect(long.w).toBeLessThanOrEqual(190);
    expect(long.h).toBeGreaterThan(short.h);
  });
  it("il corpo del testo cresce con le citazioni, entro 11–15", () => {
    expect(nodeBox("x", 1, 10).font).toBe(11);
    expect(nodeBox("x", 10, 10).font).toBe(15);
    expect(nodeBox("x", 5, 10).font).toBeGreaterThan(11);
    expect(nodeBox("x", 1, 1).font).toBe(11);
    expect(nodeBox("x", 99, 10).font).toBe(15);
  });
});

const fl = (id: string, mentions = 1, name = id) => ({ id, mentions, name, box: nodeBox(name, mentions, 5) });
const overlap = (a: Placed, b: Placed, na: ReturnType<typeof fl>, nb: ReturnType<typeof fl>) =>
  Math.abs(a.x - b.x) < (na.box.w + nb.box.w) / 2 && Math.abs(a.y - b.y) < (na.box.h + nb.box.h) / 2;

describe("forceLayout", () => {
  it("vuoto / un nodo", () => {
    expect(forceLayout([], [])).toEqual([]);
    expect(forceLayout([fl("a")], [])).toEqual([{ id: "a", x: 0, y: 0 }]);
  });
  it("deterministico e finito", () => {
    const nodes = ["a", "b", "c", "d", "e"].map((id) => fl(id));
    const edges = [{ source: "a", target: "b", weight: 1 }, { source: "b", target: "c", weight: 2 }];
    const first = forceLayout(nodes, edges);
    expect(forceLayout(nodes, edges)).toEqual(first);
    expect(first.every((p) => Number.isFinite(p.x) && Number.isFinite(p.y))).toBe(true);
  });
  it("nessuna sovrapposizione fra i nodi, anche con tanti nomi lunghi", () => {
    const nodes = Array.from({ length: 40 }, (_, i) => fl(`n${i}`, 1 + (i % 4), `Concetto numero ${i} piuttosto lungo`));
    const edges = nodes.slice(1).map((nd, i) => ({ source: nodes[i % 7].id, target: nd.id, weight: 1 }));
    const out = forceLayout(nodes, edges);
    for (let i = 0; i < nodes.length; i++) for (let j = i + 1; j < nodes.length; j++) expect(overlap(out[i], out[j], nodes[i], nodes[j])).toBe(false);
  });
  it("i collegati stanno più vicini dei non collegati (due gruppi distinti)", () => {
    const ids = ["a1", "a2", "a3", "a4", "b1", "b2", "b3", "b4"];
    const nodes = ids.map((id) => fl(id));
    const edges = [["a1", "a2"], ["a2", "a3"], ["a3", "a4"], ["a1", "a4"], ["b1", "b2"], ["b2", "b3"], ["b3", "b4"], ["b1", "b4"]].map(([source, target]) => ({ source, target, weight: 1 }));
    const pos = new Map(forceLayout(nodes, edges).map((p) => [p.id, p]));
    const d = (u: string, v: string) => Math.hypot(pos.get(u)!.x - pos.get(v)!.x, pos.get(u)!.y - pos.get(v)!.y);
    const within = (d("a1", "a2") + d("a2", "a3") + d("b1", "b2") + d("b2", "b3")) / 4;
    const across = (d("a1", "b1") + d("a2", "b2") + d("a3", "b3") + d("a4", "b4")) / 4;
    expect(within).toBeLessThan(across);
  });
  it("archi verso nodi inesistenti o su se stessi vengono ignorati senza errori", () => {
    const nodes = [fl("a"), fl("b")];
    expect(forceLayout(nodes, [{ source: "a", target: "zzz", weight: 1 }, { source: "a", target: "a", weight: 1 }])).toHaveLength(2);
  });
});

describe("rectBorderPoint", () => {
  const box = { w: 100, h: 40 };
  it("esce dal lato giusto in orizzontale, in verticale e in diagonale", () => {
    expect(rectBorderPoint({ x: 0, y: 0 }, box, { x: 300, y: 0 })).toEqual({ x: 50, y: 0 });
    expect(rectBorderPoint({ x: 0, y: 0 }, box, { x: 0, y: -90 })).toEqual({ x: 0, y: -20 });
    expect(rectBorderPoint({ x: 0, y: 0 }, box, { x: 100, y: 100 })).toEqual({ x: 20, y: 20 });
    expect(rectBorderPoint({ x: 10, y: 10 }, box, { x: 10, y: 10 })).toEqual({ x: 10, y: 10 });
  });
});

describe("connectionsOf", () => {
  const nodes = [{ id: "a", name: "A" }, { id: "b", name: "B" }, { id: "c", name: "C" }];
  const e = (id: string, source: string, target: string, weight: number) => ({ id, source, target, weight, keywords: "k", description: "d" });
  it("elenca l'altro estremo, dal legame più forte, in entrambe le direzioni", () => {
    const out = connectionsOf("a", nodes, [e("1", "a", "b", 1), e("2", "c", "a", 3), e("3", "b", "c", 9)]);
    expect(out.map((c) => c.other)).toEqual(["C", "B"]);
  });
  it("nessun collegamento → vuoto", () => {
    expect(connectionsOf("a", nodes, [e("3", "b", "c", 1)])).toEqual([]);
  });
});

describe("stato delle fonti", () => {
  const base: KgSource = {
    id: "s", kind: "document", ref: "r", title: "t", status: "indexing", detail: null, model: null, segments_total: 10, segments_done: 3,
    segments_failed: 1, llm_calls: 0, cached_segments: 0, tokens_in: 0, tokens_out: 0, entity_count: 0, relation_count: 0, has_graph: false, updated_at: "",
  };
  it("avanzamento: elaborati+falliti su totali, 100 se pronta, 0 senza segmenti", () => {
    expect(sourceProgress(base)).toBe(40);
    expect(sourceProgress({ ...base, status: "ready", segments_done: 0 })).toBe(100);
    expect(sourceProgress({ ...base, segments_total: 0 })).toBe(0);
    expect(sourceProgress({ ...base, segments_done: 99 })).toBe(100);
  });
  it("attive = in coda o in indicizzazione", () => {
    expect(isActiveStatus("pending") && isActiveStatus("indexing")).toBe(true);
    expect(isActiveStatus("ready") || isActiveStatus("failed")).toBe(false);
    expect(hasActiveSources([{ ...base, status: "ready" }])).toBe(false);
    expect(hasActiveSources([{ ...base, status: "ready" }, base])).toBe(true);
  });
  it("etichette italiane, stato sconosciuto invariato", () => {
    expect(statusLabel("ready")).toBe("Pronta");
    expect(statusLabel("boh")).toBe("boh");
  });
});

describe("canRetry", () => {
  it("riprovabile se fallita, annullata, parziale o pronta con segmenti saltati; mai mentre è attiva", () => {
    expect(canRetry({ status: "failed", segments_failed: 0 })).toBe(true);
    expect(canRetry({ status: "cancelled", segments_failed: 0 })).toBe(true);
    expect(canRetry({ status: "partial", segments_failed: 0 })).toBe(true);
    expect(canRetry({ status: "ready", segments_failed: 1 })).toBe(true);
    expect(canRetry({ status: "ready", segments_failed: 0 })).toBe(false);
    expect(canRetry({ status: "indexing", segments_failed: 3 })).toBe(false);
    expect(canRetry({ status: "pending", segments_failed: 3 })).toBe(false);
  });
});

describe("costi e consenso", () => {
  const est = { calls_estimate: 12, max_calls_suggested: 15, tokens_in_estimate: 3400, tokens_out_estimate: 2000, model: "jarvis-worker" };
  it("riepilogo con singolare/plurale e modello", () => {
    expect(costSummary(est)).toContain("12 richieste");
    expect(costSummary(est)).toContain("modello jarvis-worker");
    expect(costSummary({ ...est, calls_estimate: 1 })).toContain("1 richiesta ·");
  });
  it("tetto proposto: il suggerito, mai sotto la stima né sotto 1", () => {
    expect(defaultMaxCalls(est)).toBe(15);
    expect(defaultMaxCalls({ calls_estimate: 5, max_calls_suggested: 0 })).toBe(5);
    expect(defaultMaxCalls({ calls_estimate: 0, max_calls_suggested: 0 })).toBe(1);
  });
  it("tetto scritto a mano: intero e almeno la stima, altrimenti null", () => {
    expect(parseMaxCalls("12", est)).toBe(12);
    expect(parseMaxCalls(" 20 ", est)).toBe(20);
    for (const bad of ["11", "abc", "", "12.5", "-3", "100001"]) expect(parseMaxCalls(bad, est)).toBeNull();
  });
});

describe("generazione", () => {
  it("serve esattamente una tra fonte e argomento", () => {
    expect(validateGenRequest({ sourceId: "s1", topic: "", count: 5 })).toBeNull();
    expect(validateGenRequest({ sourceId: "", topic: "Pitagora", count: 5 })).toBeNull();
    expect(validateGenRequest({ sourceId: "", topic: "", count: 5 })).toMatch(/fonte oppure/);
    expect(validateGenRequest({ sourceId: "s", topic: "Pitagora", count: 5 })).toMatch(/fonte oppure/);
    expect(validateGenRequest({ sourceId: "", topic: "a", count: 5 })).toMatch(/fonte oppure/);
  });
  it("il numero di elementi rispetta il tetto", () => {
    expect(validateGenRequest({ sourceId: "s", topic: "", count: 0 })).toMatch(/da 1 a 20/);
    expect(validateGenRequest({ sourceId: "s", topic: "", count: 21 })).toMatch(/da 1 a 20/);
    expect(validateGenRequest({ sourceId: "s", topic: "", count: 2.5 })).not.toBeNull();
    expect(validateGenRequest({ sourceId: "s", topic: "", count: 30 }, 50)).toBeNull();
  });
  it("il corpo contiene solo il campo scelto e la lingua di default", () => {
    expect(buildGenRequest({ sourceId: "s1", topic: "ignorato", count: 4, difficulty: "media", language: " " })).toEqual({
      source_id: "s1", count: 4, difficulty: "media", language: "italiano",
    });
    expect(buildGenRequest({ sourceId: "", topic: " Pitagora ", count: 3, difficulty: "difficile", language: "inglese" })).toEqual({
      topic: "Pitagora", count: 3, difficulty: "difficile", language: "inglese",
    });
  });
});

describe("errori e colori", () => {
  it("codici noti hanno un testo chiaro", () => {
    expect(knowledgeErrorMessage(new ApiError(503, "x"))).toMatch(/KNOWLEDGE_ENABLED/);
    expect(knowledgeErrorMessage(new ApiError(429, "x"))).toMatch(/riprova/);
    expect(knowledgeErrorMessage(new ApiError(423, "Kill Switch attivo"))).toBe("Kill Switch attivo");
    expect(knowledgeErrorMessage(new ApiError(404, "Fonte non trovata."))).toBe("Fonte non trovata.");
    expect(knowledgeErrorMessage(new Error("boom"))).toBe("boom");
    expect(knowledgeErrorMessage(null)).toBe("Operazione non riuscita.");
  });
  it("tipo sconosciuto → grigio", () => {
    expect(typeColor("concetto")).not.toBe(typeColor("altro"));
    expect(typeColor("???")).toBe("#a1a1aa");
  });
});
