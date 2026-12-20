// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ est: vi.fn(), state: vi.fn(), run: vi.fn(), cancel: vi.fn() }));
vi.mock("@/lib/digest", async (orig) => ({
  ...(await orig<typeof import("@/lib/digest")>()),
  apiDigestEstimate: api.est, apiDigestState: api.state, apiDigestRun: api.run, apiDigestCancel: api.cancel,
}));
import DigestModal from "./DigestModal";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });
const $ = (id: string) => document.body.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;
const btn = (t: string) => Array.from(document.body.querySelectorAll("button")).find((b) => b.textContent?.includes(t)) as HTMLButtonElement;

const COV = { files_total: 2, digested: 0, complete: 0, partial_count: 0, stale_count: 0, missing_count: 2, failed_count: 0, skipped_count: 0, percent: 0, note: "" };
const REP = { path: "/w/p", model: "fast", coverage: COV, to_do: 2, in_this_run: 2, per_run_limit: 150, calls_estimate: 2, max_calls_suggested: 3,
  tokens_in_estimate: 900, tokens_out_estimate: 1000, partial_files: 0, running: false, items: [] };
let host: HTMLElement; let root: Root; const onClose = vi.fn();

beforeEach(() => {
  Object.values(api).forEach((f) => f.mockReset()); onClose.mockReset();
  api.est.mockResolvedValue(REP); api.state.mockResolvedValue(REP); api.run.mockResolvedValue({ ...REP, started: true, running: true });
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(() => { act(() => root.unmount()); host.remove(); });
const mount = async () => { await act(async () => { root.render(<DigestModal open onClose={onClose} presetPath="/w/p" />); }); await flush(); };

describe("DigestModal", () => {
  it("mostra stima e copertura, e non parte senza consenso", async () => {
    await mount();
    expect($("digest-cost")!.textContent).toContain("2 richieste");
    expect($("digest-coverage")!.textContent).toContain("0 di 2 file riassunti");
    expect(btn("Avvia Digest").disabled).toBe(true);
    expect(api.run).not.toHaveBeenCalled();
  });
  it("con il consenso avvia con il tetto approvato e passa a «in corso»", async () => {
    await mount();
    const check = document.body.querySelector('input[type="checkbox"]') as HTMLInputElement;
    await act(async () => { check.click(); });
    expect(btn("Avvia Digest").disabled).toBe(false);
    api.state.mockResolvedValue({ ...REP, running: true });
    await act(async () => { btn("Avvia Digest").click(); });
    await flush();
    expect(api.run).toHaveBeenCalledWith("/w/p", 3);
    expect($("digest-running")).not.toBeNull();
  });
  it("un tetto sotto la stima blocca l'avvio", async () => {
    await mount();
    const check = document.body.querySelector('input[type="checkbox"]') as HTMLInputElement;
    await act(async () => { check.click(); });
    const input = document.body.querySelector('input[inputmode="numeric"]') as HTMLInputElement;
    await act(async () => {
      const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      set.call(input, "1"); input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(btn("Avvia Digest").disabled).toBe(true);
  });
  it("con tutto aggiornato dice che non costa nulla e mostra l'anteprima dei riassunti", async () => {
    const done = { ...REP, in_this_run: 0, to_do: 0, calls_estimate: 0, coverage: { ...COV, digested: 2, missing_count: 0, percent: 100 },
      items: [{ path: "/w/p/a.py", state: "aggiornato", partial: false, ts: null, error: null, preview: "Riassunto breve", summary: "Riassunto completo lungo" }] };
    api.est.mockResolvedValue(done); api.state.mockResolvedValue(done);
    await mount();
    expect($("digest-uptodate")).not.toBeNull();
    expect($("digest-items")!.textContent).toContain("Riassunto breve");
    await act(async () => { $("digest-items")!.querySelector("button")!.click(); });
    expect($("digest-items")!.textContent).toContain("Riassunto completo lungo");
    expect(btn("Avvia Digest").disabled).toBe(true);
  });
  it("mostra l'errore del server (es. Kill Switch)", async () => {
    api.est.mockRejectedValue(new Error("Kill Switch FileSystem attivo"));
    await mount();
    expect(document.body.textContent).toContain("Kill Switch FileSystem attivo");
  });
});
