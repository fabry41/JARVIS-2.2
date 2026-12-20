// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest";
describe("apiBase", () => {
  const OLD = window.location;
  const setHost = (host: string) => Object.defineProperty(window, "location", { value: { hostname: host, protocol: "http:" }, writable: true, configurable: true });
  afterEach(() => Object.defineProperty(window, "location", { value: OLD, writable: true, configurable: true }));

  it("sul PC resta localhost; da un altro dispositivo usa quell'host con la porta del backend", async () => {
    const { apiBase } = await import("./api");
    setHost("localhost");
    expect(apiBase()).toBe("http://localhost:8000");
    setHost("100.101.102.103");
    expect(apiBase()).toBe("http://100.101.102.103:8000");
    setHost("pc-giovanni.tail1234.ts.net");
    expect(apiBase()).toBe("http://pc-giovanni.tail1234.ts.net:8000");
  });
});
