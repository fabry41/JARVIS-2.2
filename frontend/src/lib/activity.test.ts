import { describe, expect, it } from "vitest";
import { agentOf, hydrateMessages, restartPoint } from "@/lib/activity";
import { runFromEvents } from "@/lib/agui";
import type { ChatMessage } from "@/types";

const EVENTS = [
  { event: "run_started", run_id: "r1", seq: 1, model: "m", tools: ["fs_list_roots"] },
  { event: "action_proposed", run_id: "r1", seq: 2, step: 1, action_id: "a1", tool: "fs_list_roots", args: {} },
  { event: "action_success", run_id: "r1", seq: 3, step: 1, action_id: "a1", tool: "fs_list_roots", result: { ok: true } },
  { event: "artifact", run_id: "r1", seq: 4, action_id: "a1", kind: "quiz", artifact: { type: "quiz", questions: [] } },
];
const ROUTE = { stream: "agui", route: "agent", source: "heuristic", degraded_reason: null, suggested: null };
const msg = (over: Partial<ChatMessage>): ChatMessage => ({ id: "m", role: "assistant", content: "ok", created_at: "", ...over });

describe("runFromEvents", () => {
  it("ricostruisce azioni e schede e chiude un'esecuzione rimasta a metà (niente spinner eterno)", () => {
    const run = runFromEvents(EVENTS as never)!;
    expect(run.actions).toHaveLength(1);
    expect(run.actions[0].status).toBe("success");
    expect(run.artifacts).toHaveLength(1);
    expect(run.status).toBe("completed");
  });
  it("senza eventi o con eventi estranei non c'è esecuzione", () => {
    expect(runFromEvents([])).toBeNull();
    expect(runFromEvents([{ event: "action_success", run_id: "x", seq: 1 }] as never)).toBeNull();
  });
});

describe("hydrateMessages", () => {
  it("la risposta dell'agente riottiene rotta e attività; il campo del server sparisce", () => {
    const [m] = hydrateMessages([msg({ activity: { route: ROUTE, events: EVENTS as never } })]);
    expect(m.route).toEqual({ route: "agent", origin: "auto", degradedReason: null, suggested: null });
    expect(m.agent?.run.actions).toHaveLength(1);
    expect("activity" in m).toBe(false);
  });
  it("risposta diretta: solo la rotta", () => {
    const [m] = hydrateMessages([msg({ activity: { route: { stream: "completions", route: "direct", source: "forced" }, events: [] } })]);
    expect(m.route).toMatchObject({ route: "direct", origin: "manual" });
    expect(m.agent).toBeUndefined();
  });
  it("messaggi dell'utente e vecchi messaggi senza attività restano come sono", () => {
    const user = msg({ role: "user", activity: { route: ROUTE, events: EVENTS as never } });
    const old = msg({ id: "old", activity: null });
    const out = hydrateMessages([user, old]);
    expect(out[0].route).toBeUndefined();
    expect(out[0].agent).toBeUndefined();
    expect(out[1]).toEqual({ id: "old", role: "assistant", content: "ok", created_at: "" });
  });
  it("attività rovinata: non rompe la chat", () => {
    const out = hydrateMessages([msg({ activity: { route: null, events: [{ event: 3 }, null, "x"] as never } }), msg({ activity: { route: ROUTE, events: "no" as never } })]);
    expect(out[0].agent).toBeUndefined();
    expect(out[1].route?.route).toBe("agent");
  });
});

describe("agentOf e restartPoint", () => {
  it("agentOf: niente per un'esecuzione vuota", () => {
    expect(agentOf(null)).toBeUndefined();
    expect(agentOf(runFromEvents([{ event: "run_started", run_id: "r", seq: 1 }] as never))).toBeUndefined();
    expect(agentOf(runFromEvents(EVENTS as never))?.run.artifacts).toHaveLength(1);
  });
  it("restartPoint: solo i messaggi dell'utente, con posizione e contenuto da sostituire", () => {
    const list = [msg({ id: "1", role: "user", content: "a" }), msg({ id: "2" }), msg({ id: "3", role: "user", content: "b" })];
    expect(restartPoint(list, 2)).toEqual({ keep: 2, role: "user", content: "b" });
    expect(restartPoint(list, 1)).toBeNull();
    expect(restartPoint(list, 9)).toBeNull();
    expect(restartPoint(list, -1)).toBeNull();
  });
});
