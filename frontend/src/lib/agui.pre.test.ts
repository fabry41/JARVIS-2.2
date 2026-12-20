import { describe, expect, it } from "vitest";
import { applyAguiEvent, newRun, type AguiEvent } from "./agui";

describe("ricerca preventiva (Retrieve-Then-Act)", () => {
  const start = { event: "run_started", run_id: "r1" } as unknown as AguiEvent;
  const act = (extra: Record<string, unknown>) =>
    applyAguiEvent(newRun(start), { event: "action_proposed", action_id: "a1", step: 0, tool: "knowledge_search", category: "knowledge", arguments: {}, ...extra } as unknown as AguiEvent)!;

  it("l'azione porta il flag preRetrieval solo se il backend lo dice", () => {
    expect(act({ pre_retrieval: true }).actions[0].preRetrieval).toBe(true);
    expect(act({}).actions[0].preRetrieval).toBeUndefined();
  });
});
