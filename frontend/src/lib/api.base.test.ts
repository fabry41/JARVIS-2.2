import { afterEach, describe, expect, it, vi } from "vitest";
import { apiBase } from "./api";

function at(href: string) {
  const u = new URL(href);
  vi.stubGlobal("window", { location: { hostname: u.hostname, protocol: u.protocol } });
}
afterEach(() => vi.unstubAllGlobals());

describe("apiBase", () => {
  it("pagina http da un altro host → stesso host, porta del backend (comportamento di sempre)", () => {
    at("http://100.64.0.5:3000/");
    expect(apiBase()).toBe("http://100.64.0.5:8000");
  });
  it("pagina HTTPS (Tailscale) → backend in HTTPS sulla porta 8443", () => {
    at("https://pc.tail1234.ts.net/");
    expect(apiBase()).toBe("https://pc.tail1234.ts.net:8443");
  });
  it("sul PC (localhost) non cambia niente", () => {
    at("http://localhost:3000/");
    expect(apiBase()).toBe("http://localhost:8000");
  });
});
