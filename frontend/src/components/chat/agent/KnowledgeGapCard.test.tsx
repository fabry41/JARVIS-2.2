// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { pendingApprovals, pendingKnowledgeGaps } from "@/lib/agui";

vi.mock("@/lib/api", () => ({ apiDecideApproval: vi.fn() }));
import { apiDecideApproval } from "@/lib/api";
import { useAgentStore } from "@/store/agent";
import KnowledgeGapCard from "./KnowledgeGapCard";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLElement;
let root: Root;
const $ = (id: string) => host.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;

const approval = (tool: string, extra: Record<string, unknown> = {}) => ({
  id: "ap1", tool, summary: "Nei tuoi documenti non ho trovato abbastanza per rispondere.", reasons: [], details: extra,
  status: "pending", expires_at: new Date(Date.now() + 300_000).toISOString(),
});

function start(tool: string, extra: Record<string, unknown> = {}) {
  const { dispatch, begin } = useAgentStore.getState();
  begin();
  dispatch({ event: "run_started", run_id: "r1", chat_id: "c1" });
  dispatch({ event: "action_proposed", action_id: "r1-a2", step: 1, tool, category: "knowledge", arguments: {}, may_require_approval: true });
  dispatch({ event: "action_running", action_id: "r1-a2" });
  dispatch({ event: "human_approval_required", action_id: "r1-a2", approval: approval(tool, extra) });
}

const mount = async () => { await act(async () => { root.render(<KnowledgeGapCard run={useAgentStore.getState().run} />); }); };

beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  vi.mocked(apiDecideApproval).mockReset();
  vi.mocked(apiDecideApproval).mockResolvedValue(undefined as never);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); useAgentStore.getState().reset(); });

describe("KnowledgeGapCard", () => {
  it("mostra le due scelte e «Cerca sul web» approva", async () => {
    start("knowledge_gap", { options: { approve: "Cerca sul web", reject: "Solo i miei documenti" } });
    await mount();
    expect($("knowledge-gap-card")).not.toBeNull();
    expect($("knowledge-gap-summary")?.textContent).toContain("non ho trovato abbastanza");
    await act(async () => { $("knowledge-gap-web")!.click(); });
    expect(apiDecideApproval).toHaveBeenCalledWith("ap1", true, undefined, "once");
  });

  it("«Solo i miei documenti» rifiuta", async () => {
    start("knowledge_gap");
    await mount();
    await act(async () => { $("knowledge-gap-docs")!.click(); });
    expect(apiDecideApproval).toHaveBeenCalledWith("ap1", false, undefined, "once");
  });

  it("non compare per un permesso di sicurezza e il modale non lo prende", async () => {
    start("terminal_run");
    await mount();
    expect($("knowledge-gap-card")).toBeNull();
    const run = useAgentStore.getState().run;
    expect(pendingApprovals(run)).toHaveLength(1);
    expect(pendingKnowledgeGaps(run)).toHaveLength(0);
  });

  it("la richiesta di scelta non apre il modale dei permessi", () => {
    start("knowledge_gap");
    const run = useAgentStore.getState().run;
    expect(pendingApprovals(run)).toHaveLength(0);
    expect(pendingKnowledgeGaps(run)).toHaveLength(1);
  });

  it("sparisce dopo la risposta del backend", async () => {
    start("knowledge_gap");
    await mount();
    act(() => {
      useAgentStore.getState().dispatch({ event: "approval_resolved", action_id: "r1-a2", approval: { ...approval("knowledge_gap"), status: "rejected" } });
    });
    await mount();
    expect($("knowledge-gap-card")).toBeNull();
  });

  it("senza esecuzione non mostra nulla", async () => {
    await act(async () => { root.render(<KnowledgeGapCard run={null} />); });
    expect(host.innerHTML).toBe("");
  });
});
