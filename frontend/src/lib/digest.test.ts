import { describe, expect, it } from "vitest";
import { coverageLine, digestCost, parseDigestCap } from "./digest";

const COV = { files_total: 10, digested: 7, complete: 6, partial_count: 1, stale_count: 2, missing_count: 1, failed_count: 0, skipped_count: 3, percent: 70, note: "" };

describe("digest", () => {
  it("coverageLine riassume copertura e anomalie", () => {
    expect(coverageLine(COV)).toBe("7 di 10 file riassunti (70%) · 1 parziali · 2 cambiati dopo il digest · 1 da fare · 3 esclusi");
    expect(coverageLine({ ...COV, partial_count: 0, stale_count: 0, missing_count: 0, skipped_count: 0 })).toBe("7 di 10 file riassunti (70%)");
  });
  it("digestCost dichiara richieste, token e modello", () => {
    expect(digestCost({ calls_estimate: 1, tokens_in_estimate: 3400, tokens_out_estimate: 500, model: "m" })).toContain("1 richiesta ·");
    expect(digestCost({ calls_estimate: 12, tokens_in_estimate: 3400, tokens_out_estimate: 500, model: "m" })).toContain("12 richieste");
  });
  it("il tetto non può stare sotto la stima", () => {
    expect(parseDigestCap("5", 5)).toBe(5);
    expect(parseDigestCap("4", 5)).toBeNull();
    expect(parseDigestCap("abc", 5)).toBeNull();
    expect(parseDigestCap("2.5", 1)).toBeNull();
  });
});
