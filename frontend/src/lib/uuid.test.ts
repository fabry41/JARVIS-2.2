import { afterEach, describe, expect, it, vi } from "vitest";
import { newId } from "./uuid";

const V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

describe("newId", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("contesto sicuro: usa randomUUID", () => {
    vi.stubGlobal("crypto", { randomUUID: () => "11111111-2222-4333-8444-555555555555" });
    expect(newId()).toBe("11111111-2222-4333-8444-555555555555");
  });

  it("http su telefono (randomUUID assente): non lancia e dà un UUID v4 valido e diverso ogni volta", () => {
    vi.stubGlobal("crypto", { getRandomValues: (a: Uint8Array) => { for (let i = 0; i < a.length; i++) a[i] = Math.floor(Math.random() * 256); return a; } });
    const ids = Array.from({ length: 50 }, () => newId());
    expect(ids.every((i) => V4.test(i))).toBe(true);
    expect(new Set(ids).size).toBe(50);
  });

  it("randomUUID che lancia (contesto non sicuro) → ripiego", () => {
    vi.stubGlobal("crypto", { randomUUID: () => { throw new TypeError("insecure"); }, getRandomValues: (a: Uint8Array) => a.fill(7) });
    expect(newId()).toMatch(V4);
  });

  it("senza crypto affatto → ancora un UUID valido", () => {
    vi.stubGlobal("crypto", undefined);
    expect(newId()).toMatch(V4);
  });
});
